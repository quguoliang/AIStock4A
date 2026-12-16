"""盘中买卖点自动巡检与 Webhook 提醒引擎（持仓 + 自选）。

范围与口径：
  1. 持仓（store.load）：
       · stop_exit      现价 ≤ 动态止损线（stops.json：成本底线 / 滚动止盈 / 关键破位）
                        —— 全交易时段触发（含 09:30–09:45 早盘，不依赖量能折算）
       · stop_warn      止损线 < 现价 ≤ 止损线 × 1.03（距止损 ≤3%）
                        —— 09:45 后触发（若当日已触发 stop_exit 则抑制）
       · sell_breakdown 现价 < 前 60 日最低收盘（pivot_low60）且 预估全天量 ≥ 1.3 × MA50
                        —— 09:45 后盘中预警 + 14:35 尾盘确认各推一次
  2. 自选（watchstore.load）：
       · buy_breakout   阶段属于 S1末 / S1末临界 / S2*，现价 > 前 60 日最高收盘（next_pivot），
                        且 预估全天量 ≥ 1.3 × MA50
                        —— 09:45 后盘中预警 + 14:35 尾盘确认各推一次

防刷屏与持久化：
  · 仅在状态首次进入或从 alert（09:45–14:35）升级为 confirm（14:35–15:00）时发送；
  · 每日落盘 data/alerts/intraday-{YYYY-MM-DD}.json（含 sent_keys），重启服务不重复推送；
  · 同一轮命中多只标的时按「卖出/止损」与「买点突破」合并推送，避免撞机器人每分钟限流；
  · 所有通道均发送失败时不写入 sent_keys，改按 5 分钟退避重试，避免断网丢消息或刷屏；
  · 仅在命中新事件且同花顺可用时按需补充异动关键词（静默轮次零同花顺额度消耗）。

后台守护：
  · 随 FastAPI startup 启动（默认启用，可用 INTRADAY_ALERT_ENABLED=0 或配置页关闭）；
  · 离线自检进程（ASTOCK_OPS_SNAPSHOT=0）自动跳过，避免测试误发真实 Webhook；
  · 未配置任何 Webhook 时进入 standby 待机态（不发外部行情请求），保存后自动生效。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from datetime import datetime, time as _time, timedelta, timezone
from typing import Any

from data_paths import DATA_DIR, safe_slug
from engines.intraday_pivot import (
    WATCH_SUBS,
    _estimate_quality,
    _session_clock,
)
from engines.pivot import ATR_STOP_K, ATR_WIN, LOOKBACK, VOL_K, VOL_WIN, grade_of

CN_TZ = timezone(timedelta(hours=8))
ALERTS_DIR = os.path.join(DATA_DIR, "alerts")
CHARTS_DIR = os.path.join(DATA_DIR, "snapshot", "charts")
RULE_NAMES = {"cost": "成本底线", "trail": "滚动止盈", "pivot": "关键破位"}
KEEP_DAYS = 30
RETRY_BACKOFF_SEC = 300.0
HYDRATE_RETRY_COOLDOWN_SEC = 900.0
_STAR_PREFIXES = ("sh688", "sh689")


def _vol_to_lots(code: str, vol: float, *, price: float = 0.0,
                 amount_wan: float = 0.0, source: str = "") -> float:
    """将成交量统一换算为「手」（解决腾讯科创板返回股、同花顺/Tushare 返回手的 100× 差异）。"""
    if vol <= 0:
        return 0.0
    if price > 0 and amount_wan > 0:
        ratio = (vol * 100.0 * price) / (amount_wan * 10000.0)
        if 30.0 <= ratio <= 300.0:
            return vol / 100.0
    if str(code or "").lower().startswith(_STAR_PREFIXES) and source in ("tencent", "primary", "chart"):
        return vol / 100.0
    return vol


def _now_cn() -> datetime:
    return datetime.now(CN_TZ)


def _today_cn(now: datetime | None = None) -> str:
    return (now or _now_cn()).strftime("%Y-%m-%d")


def _f(v) -> float | None:
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        x = float(v)
        return x if x == x and abs(x) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _is_open_session(now: datetime | None = None) -> tuple[bool, int, str, str]:
    """返回 (是否处于盘中连续竞价/尾盘时段, elapsed_min, phase, phase_label)。"""
    n = now or _now_cn()
    if n.tzinfo is None:
        n = n.replace(tzinfo=CN_TZ)
    else:
        n = n.astimezone(CN_TZ)
    elapsed, phase, label = _session_clock(n)
    if phase == "closed":
        return False, elapsed, phase, label
    t = n.timetz().replace(tzinfo=None)
    if _time(11, 30) < t < _time(13, 0):
        return False, elapsed, "lunch", "午间休市"
    return True, elapsed, phase, label


def is_enabled() -> bool:
    """盘中巡检是否启用：notify.json 设置优先，其次环境变量，默认启用。"""
    import notify
    settings = notify.load_settings()
    if "enabled" in settings:
        return bool(settings["enabled"])
    env = (os.environ.get("INTRADAY_ALERT_ENABLED") or "").strip().lower()
    if not env:
        return True
    return env not in ("0", "false", "no", "off")


def interval_sec() -> int:
    """巡检间隔秒数：notify.json 设置优先，其次环境变量，默认 60 秒（15..600）。"""
    import notify
    settings = notify.load_settings()
    raw = settings.get("interval_sec")
    if raw is None:
        raw = os.environ.get("INTRADAY_ALERT_INTERVAL") or 60
    try:
        return max(15, min(600, int(raw)))
    except (TypeError, ValueError):
        return 60


def _history_path(day: str) -> str:
    return os.path.join(ALERTS_DIR, f"intraday-{day}.json")


def load_history(day: str | None = None) -> dict[str, Any]:
    d = (day or _today_cn())[:10]
    p = _history_path(d)
    try:
        with open(p, encoding="utf-8") as f:
            obj = json.load(f)
        if isinstance(obj, dict) and isinstance(obj.get("items"), list):
            obj.setdefault("date", d)
            obj.setdefault("sent_keys", [])
            return obj
    except (OSError, ValueError):
        pass
    return {"date": d, "updated_at": None, "sent_keys": [], "items": []}


def _save_history(obj: dict[str, Any]) -> None:
    d = str(obj.get("date") or _today_cn())[:10]
    os.makedirs(ALERTS_DIR, exist_ok=True)
    p = _history_path(d)
    raw_bytes = json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=f".intraday-{d}-", suffix=".tmp", dir=ALERTS_DIR)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw_bytes)
            f.flush()
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    # 清理超过 KEEP_DAYS 天的历史文件
    try:
        cutoff = (_now_cn().date() - timedelta(days=KEEP_DAYS)).isoformat()
        for fn in os.listdir(ALERTS_DIR):
            if fn.startswith("intraday-") and fn.endswith(".json"):
                fday = fn[len("intraday-"):-5]
                if len(fday) == 10 and fday < cutoff:
                    os.remove(os.path.join(ALERTS_DIR, fn))
    except OSError:
        pass


# ---------------------------------------------------------------- 基线提取（严格剔除当日 bar）
def _baseline_from_bars(code: str, bars: list[dict], today: str, *,
                        name: str = "", sub: str = "", stage: int | None = None,
                        rs60: float | None = None, slope_5w: float | None = None,
                        ma30: float | None = None, ma60: float | None = None,
                        ma120: float | None = None, vol_div: float = 1.0) -> dict[str, Any] | None:
    """用严格早于 today 的历史 bar 计算前 60 日高低点与量能基线（vol_ma50 统一折算为手）。"""
    hist = [b for b in bars if str(b.get("date") or "")[:10] < today and (b.get("close") or 0) > 0]
    if len(hist) < max(LOOKBACK, VOL_WIN):
        return None
    closes = [float(b["close"]) for b in hist]
    highs = [float(b.get("high") or b["close"]) for b in hist]
    lows = [float(b.get("low") or b["close"]) for b in hist]
    vols = [float(b.get("volume") or 0.0) for b in hist]
    div = vol_div if vol_div and vol_div > 0 else 1.0
    next_pv = round(max(closes[-LOOKBACK:]), 2)
    low60 = round(min(closes[-LOOKBACK:]), 2)
    vol_ma50 = round(sum(vols[-VOL_WIN:]) / VOL_WIN / div, 2)
    if vol_ma50 <= 0 or next_pv <= 0:
        return None
    trs = []
    for k in range(max(1, len(hist) - ATR_WIN), len(hist)):
        trs.append(max(highs[k] - lows[k], abs(highs[k] - closes[k - 1]), abs(lows[k] - closes[k - 1])))
    atr20 = round(sum(trs) / len(trs), 3) if trs else 0.0
    hi52 = round(max(closes[-250:]), 2)
    close = closes[-1]
    base_score = 10.0
    if ma60 and ma60 > 0:
        seg_c, seg_h, seg_l = closes[-LOOKBACK:], highs[-LOOKBACK:], lows[-LOOKBACK:]
        avg_c = sum(seg_c) / len(seg_c)
        if avg_c > 0:
            amp = (max(seg_h) - min(seg_l)) / avg_c
            amp_s = max(0.0, min(1.0, (0.30 - amp) / 0.30)) * 20
            flat_s = sum(1 for x in seg_c if abs(x / ma60 - 1) <= 0.08) / len(seg_c) * 20
            base_score = round(amp_s * 0.6 + flat_s * 0.4, 2)
    struct_score = 0.0
    if ma30 and ma60 and ma30 > ma60:
        struct_score += 4
    if ma60 and ma120 and ma60 > ma120:
        struct_score += 3
    if ma120 and close > ma120:
        struct_score += 2
    if (slope_5w or 0) > 0:
        struct_score += 1
    return {
        "code": code,
        "name": name or code,
        "sub": sub,
        "stage": stage or (2 if sub.startswith("S2") else 1),
        "close": round(close, 2),
        "next_pivot": next_pv,
        "pivot_low60": low60,
        "vol_ma50": vol_ma50,
        "atr20": atr20,
        "hi52": hi52,
        "rs60": float(rs60 or 0.0),
        "base_score": base_score,
        "struct_score": round(struct_score, 1),
        "last_date": str(hist[-1]["date"])[:10],
    }


def _load_chart_file(code: str) -> dict | None:
    try:
        slug = safe_slug(code, "股票代码")
    except ValueError:
        return None
    names = [f"{slug}.json"]
    up = f"{slug.upper()}.json"
    if up != names[0]:
        names.append(up)
    p = next((os.path.join(CHARTS_DIR, fn) for fn in names if os.path.isfile(os.path.join(CHARTS_DIR, fn))), None)
    if not p:
        return None
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and d.get("bars") and d.get("dates") else None
    except (OSError, ValueError):
        return None


def _chart_to_bars(ch: dict) -> list[dict]:
    dates = ch.get("dates") or []
    bars = ch.get("bars") or []
    vols = ch.get("volumes") or []
    n = min(len(dates), len(bars), len(vols))
    out = []
    for i in range(n):
        b = bars[i]
        v = vols[i]
        out.append({
            "date": dates[i],
            "open": float(b[0]), "close": float(b[1]),
            "low": float(b[2]), "high": float(b[3]),
            "volume": float(v[0] if isinstance(v, list) else (v or 0.0)),
        })
    return out


def _baseline_from_chart(code: str, ch: dict, today: str, name_hint: str = "") -> dict[str, Any] | None:
    bars = _chart_to_bars(ch)
    # 找到最后一个严格早于 today 的索引，对齐 ma30/ma60/ma120
    dates = ch.get("dates") or []
    idx = None
    for i in range(min(len(dates), len(bars)) - 1, -1, -1):
        if str(dates[i])[:10] < today:
            idx = i
            break
    if idx is None or idx + 1 < max(LOOKBACK, VOL_WIN):
        return None
    last = ch.get("last") or {}
    ma30_arr = ch.get("ma30") or []
    ma60_arr = ch.get("ma60") or []
    ma120_arr = ch.get("ma120") or []
    ma250_arr = ch.get("ma250") or []
    is_trimmed = idx < len(bars) - 1 or (bool(dates) and str(dates[-1])[:10] >= today)
    if is_trimmed:
        sub, stage = "", None
        for bd in (ch.get("bands") or []):
            if not isinstance(bd, dict):
                continue
            try:
                fi = int(bd.get("from_idx", 10 ** 9))
            except (TypeError, ValueError):
                continue
            if fi <= idx:
                sub = str(bd.get("sub") or "")
                stage = bd.get("stage")
        rs60 = None
        slope_5w = None
        if idx >= 25 and idx < len(ma250_arr):
            m0, m1 = _f(ma250_arr[idx - 25]), _f(ma250_arr[idx])
            if m0 and m0 > 0 and m1 is not None:
                slope_5w = round((m1 / m0 - 1) * 100, 2)
    else:
        sub = str(last.get("sub") or "")
        stage = last.get("stage")
        rs60 = _f(last.get("rs60"))
        slope_5w = _f(last.get("slope_5w"))
    ch_name = ch.get("name") or ""
    if ch_name.lower() == code.lower():
        ch_name = ""
    ch_src = str(ch.get("source") or "chart").lower()
    vol_div = 100.0 if (code.lower().startswith(_STAR_PREFIXES) and ch_src not in ("hithink", "tushare")) else 1.0
    return _baseline_from_bars(
        code, bars, today,
        name=name_hint or ch_name or code,
        sub=sub,
        stage=stage,
        rs60=rs60,
        slope_5w=slope_5w,
        ma30=_f(ma30_arr[idx]) if idx < len(ma30_arr) else None,
        ma60=_f(ma60_arr[idx]) if idx < len(ma60_arr) else None,
        ma120=_f(ma120_arr[idx]) if idx < len(ma120_arr) else None,
        vol_div=vol_div,
    )


_BASE_CACHE: dict[str, Any] = {"day": "", "items": {}, "bench": None, "tried": {}}
_BASE_LOCK = threading.Lock()


def _hydrate_baseline(code: str, today: str, name_hint: str = "") -> dict[str, Any] | None:
    """当某只持仓/自选尚无 charts 缓存时，按需抓日 K 计算基线（失败按冷却重试）。"""
    try:
        from datasource.base import clean_qfq_bars
        from datasource.tencent import TencentSource
        from engines.stage import compute_series
        src = TencentSource()
        with _BASE_LOCK:
            bench = _BASE_CACHE.get("bench") if _BASE_CACHE.get("day") == today else None
        if bench is None:
            b_rows = (src.fetch_kline(["sh000300"], limit=420) or {}).get("sh000300") or []
            fetched_bench = {r["date"]: r["close"] for r in b_rows if r.get("date") and r.get("close")}
            if fetched_bench:
                with _BASE_LOCK:
                    if _BASE_CACHE.get("day") == today:
                        _BASE_CACHE["bench"] = fetched_bench
                bench = fetched_bench
            else:
                bench = {}
        bars, qsrc = clean_qfq_bars(code, 420, lambda cs, limit=420: src.fetch_kline(cs, limit=limit))
        if not bars or qsrc == "unclean":
            return None
        hist = [b for b in bars if str(b.get("date") or "")[:10] < today]
        if len(hist) < max(LOOKBACK, VOL_WIN):
            return None
        series = compute_series(hist, bench) or []
        s_last = series[-1] if series else {}
        vol_div = 100.0 if (code.lower().startswith(_STAR_PREFIXES) and qsrc == "primary") else 1.0
        return _baseline_from_bars(
            code, hist, today,
            name=name_hint or code,
            sub=str(s_last.get("sub") or ""),
            stage=s_last.get("stage"),
            rs60=_f(s_last.get("rs60")),
            slope_5w=_f(s_last.get("slope_5w")),
            ma30=_f(s_last.get("ma30")),
            ma60=_f(s_last.get("ma60")),
            ma120=_f(s_last.get("ma120")),
            vol_div=vol_div,
        )
    except Exception as e:
        print(f"[intraday-alert] 补算基线失败 {code}：{type(e).__name__}: {str(e)[:120]}")
        return None


def _get_baseline(code: str, today: str, name_hint: str = "", allow_fetch: bool = True,
                  chart_cache: dict[str, dict | None] | None = None) -> dict[str, Any] | None:
    now_ts = time.time()
    with _BASE_LOCK:
        if _BASE_CACHE["day"] != today:
            _BASE_CACHE["day"] = today
            _BASE_CACHE["items"] = {}
            _BASE_CACHE["tried"] = {}
            _BASE_CACHE["bench"] = None
        if code in _BASE_CACHE["items"]:
            return _BASE_CACHE["items"][code]
    if chart_cache is not None and code in chart_cache:
        ch = chart_cache[code]
    else:
        ch = _load_chart_file(code)
        if chart_cache is not None:
            chart_cache[code] = ch
    base = _baseline_from_chart(code, ch, today, name_hint) if ch else None
    if base is None and allow_fetch:
        with _BASE_LOCK:
            next_try = float(_BASE_CACHE["tried"].get(code, 0.0))
            in_cooldown = now_ts < next_try
            if not in_cooldown:
                _BASE_CACHE["tried"][code] = now_ts + HYDRATE_RETRY_COOLDOWN_SEC
        if not in_cooldown:
            base = _hydrate_baseline(code, today, name_hint)
    if base is not None:
        with _BASE_LOCK:
            if _BASE_CACHE["day"] == today:
                _BASE_CACHE["items"][code] = base
                _BASE_CACHE["tried"].pop(code, None)
    return base


# ---------------------------------------------------------------- 规则评估与推送
def _fetch_quotes(codes: list[str]) -> tuple[dict[str, dict], list[str]]:
    uniq = list(dict.fromkeys(c for c in codes if c))
    if not uniq:
        return {}, []
    quotes: dict[str, dict] = {}
    sources: list[str] = []
    try:
        from datasource.tencent import TencentSource
        tx = TencentSource().snapshots(uniq) or {}
        if tx:
            for k, v in tx.items():
                quotes[k] = dict(v, source="tencent") if isinstance(v, dict) and not v.get("source") else v
            sources.append("tencent")
    except Exception:
        pass
    missing = [c for c in uniq if not (quotes.get(c) or {}).get("price")]
    if missing:
        try:
            from datasource import hithink
            if hithink.available():
                ht = hithink.snapshots(missing) or {}
                if ht:
                    for k, v in ht.items():
                        quotes[k] = dict(v, source="hithink") if isinstance(v, dict) and not v.get("source") else v
                    sources.append("hithink")
        except Exception:
            pass
    return quotes, sources


def _format_event_line(ev: dict[str, Any]) -> str:
    chg = ev.get("chg")
    chg_s = f"{chg:+.2f}%" if chg is not None else "—"
    dist = ev.get("dist_pct")
    dist_s = f"（偏离 {dist:+.2f}%）" if dist is not None else ""
    parts = [
        f"- **{ev['name']}（{ev['code']}）** · {ev['group_label']} · **{ev['label']}**",
        f"  现价 `{ev['price']:.2f}`（{chg_s}） | 关键位 `{ev['ref_price']:.2f}`{dist_s}",
    ]
    if ev.get("proj_vol_ratio") is not None:
        extra = f"  预估量比 `{ev['proj_vol_ratio']:.2f}×`"
        if ev.get("grade"):
            extra += f" | 预估分 `{ev.get('quality')}`（{ev['grade']}档）"
        if ev.get("stop"):
            extra += f" | 参考止损 `{ev['stop']:.2f}`"
        parts.append(extra)
    if ev.get("reason"):
        parts.append(f"  依据：{ev['reason']}")
    if ev.get("anomaly_keywords"):
        parts.append(f"  异动：{' / '.join(str(k) for k in ev['anomaly_keywords'][:3])}")
    return "\n".join(parts)


def _dispatch_batch(events: list[dict[str, Any]], now: datetime) -> dict[str, dict[str, dict[str, Any]]]:
    """将同一轮新事件按「卖出/止损」与「买点突破」合并推送，返回 {event_id: {channel: res}}。"""
    import notify
    if not events:
        return {}
    sells = [e for e in events if e["side"] == "sell"]
    buys = [e for e in events if e["side"] == "buy"]
    out: dict[str, dict[str, dict[str, Any]]] = {}
    hhmm = now.strftime("%H:%M")

    for bucket, prefix, default_lv in (
        (sells, "持仓卖出/止损提醒", "danger"),
        (buys, "自选买点突破提醒", "buy"),
    ):
        if not bucket:
            continue
        lv = default_lv
        if bucket is sells and all(e["kind"] == "stop_warn" for e in bucket):
            lv = "warn"
        phase_tag = "尾盘确认" if any(e["phase"] == "confirm" for e in bucket) else "盘中预警"
        title = f"[AIStock4A] {prefix}（{len(bucket)}只 · {phase_tag} {hhmm}）"
        body = "\n\n".join(_format_event_line(e) for e in bucket)
        body += "\n\n> 以上基于盘中快照与量能折算，仅供参考，不构成投资建议。"
        res = notify.send(title, body, level=lv)
        for e in bucket:
            out[e["id"]] = res
    return out


_RETRY_UNTIL: dict[str, float] = {}


def scan_once(*, push: bool = True, force_session: bool = False,
              now: datetime | None = None, allow_hydrate: bool = True) -> dict[str, Any]:
    """执行一次持仓 + 自选盘中买卖点巡检。

    push=False 时为纯试扫：返回当前命中的候选事件，不发送 Webhook、不修改 sent_keys。
    force_session=True 时允许在非交易时段按 confirm（scale=1.0）口径试看最新快照。
    """
    n = now or _now_cn()
    if n.tzinfo is None:
        n = n.replace(tzinfo=CN_TZ)
    else:
        n = n.astimezone(CN_TZ)
    today = _today_cn(n)
    is_open, elapsed, phase, phase_label = _is_open_session(n)
    if not is_open:
        if not force_session:
            return {"ok": True, "skipped": phase, "phase": phase, "phase_label": phase_label,
                    "new_count": 0, "pushed": False, "delivered_count": 0, "error": "", "candidates": []}
        if push:
            return {"ok": True, "skipped": "closed_no_push", "phase": phase, "phase_label": phase_label,
                    "new_count": 0, "pushed": False, "delivered_count": 0,
                    "push_reason": "非交易时段禁止强制真实推送，请改用 push=false 试扫",
                    "error": "", "candidates": []}
        phase = "confirm"
        phase_label = "盘外试扫（按最新快照）"
        scale = 1.0
    else:
        scale = 1.0 if (elapsed <= 0 or elapsed >= 240) else 240.0 / max(15.0, float(elapsed))

    import stops as stops_mod
    import store as hold_store
    import watchstore

    holdings = hold_store.load() or []
    watchlist = watchstore.load() or []
    hold_map: dict[str, dict] = {str(h["code"]).lower(): h for h in holdings if h.get("code")}
    watch_map: dict[str, dict] = {str(w["code"]).lower(): w for w in watchlist if w.get("code")}
    chart_cache: dict[str, dict | None] = {}
    td = None
    for code in hold_map:
        ch = _load_chart_file(code)
        chart_cache[code] = ch
        if ch and ch.get("dates"):
            for raw_d in reversed(ch["dates"]):
                ds = str(raw_d)[:10]
                if ds < today:
                    if td is None or ds > td:
                        td = ds
                    break
    cur_stops = stops_mod.load() or {}
    cur_sd = str(cur_stops.get("date") or "")[:10]
    if td and cur_sd < td:
        cur_stops = stops_mod.load(current_trade_date=td) or {}
    stop_items = cur_stops.get("items") or {}
    # 大小写归一
    stop_items = {str(k).lower(): v for k, v in stop_items.items() if isinstance(v, dict)}
    warn_near = float(getattr(stops_mod, "WARN_NEAR", 3.0))

    all_codes = list(dict.fromkeys(list(hold_map.keys()) + list(watch_map.keys())))
    if not all_codes:
        return {"ok": True, "phase": phase, "phase_label": phase_label,
                "scanned": 0, "new_count": 0, "pushed": False, "delivered_count": 0,
                "error": "", "candidates": []}

    quotes, sources = _fetch_quotes(all_codes)
    hist_obj = load_history(today)
    sent_set = set(hist_obj.get("sent_keys") or [])
    candidates: list[dict[str, Any]] = []

    def _name_of(code: str, q: dict) -> str:
        qn = str(q.get("name") or "").strip()
        if qn and qn.lower() != code:
            return qn
        for mp in (hold_map, watch_map):
            mn = str((mp.get(code) or {}).get("name") or "").strip()
            if mn and mn.lower() != code:
                return mn
        return code

    # 1. 持仓：动态止损/滚动止盈 + 放量破位卖点
    for code, h in hold_map.items():
        q = quotes.get(code)
        if not q or not q.get("price"):
            continue
        qdate = q.get("quote_date")
        if is_open and qdate and qdate != today:
            continue
        price = float(q["price"])
        prev = float(q.get("prev") or 0.0)
        chg = round((price / prev - 1) * 100, 2) if prev > 0 else None
        nm = _name_of(code, q)

        st = stop_items.get(code)
        if not st or not _f(st.get("stop")):
            try:
                st = stops_mod.compute_one(code, h, chart_cache.get(code))
            except Exception:
                st = None
        sp = _f((st or {}).get("stop"))
        exit_fired = f"{today}:{code}:stop_exit:once" in sent_set
        if sp and sp > 0:
            # 与 stops.py:150/177 口径保持一致：分母为现价，warn 判定 < WARN_NEAR（默认 3%）
            dist = round((price - sp) / price * 100, 2) if price > 0 else 0.0
            rule = str((st or {}).get("rule") or "cost")
            rname = RULE_NAMES.get(rule, rule)
            if price <= sp:
                exit_fired = True
                candidates.append({
                    "id": uuid.uuid4().hex[:10],
                    "key": f"{today}:{code}:stop_exit:once",
                    "time": n.strftime("%H:%M:%S"),
                    "code": code, "name": nm,
                    "group": "holding", "group_label": "持仓",
                    "side": "sell", "kind": "stop_exit",
                    "label": f"跌破{rname}止损线",
                    "phase": phase, "price": round(price, 2), "ref_price": round(sp, 2),
                    "chg": chg, "dist_pct": dist,
                    "reason": f"触发 {rname}（{sp:.2f}），按纪律提示离场",
                })
            elif dist < warn_near and phase in ("alert", "confirm") and not exit_fired:
                candidates.append({
                    "id": uuid.uuid4().hex[:10],
                    "key": f"{today}:{code}:stop_warn:once",
                    "time": n.strftime("%H:%M:%S"),
                    "code": code, "name": nm,
                    "group": "holding", "group_label": "持仓",
                    "side": "sell", "kind": "stop_warn",
                    "label": f"接近{rname}（<{warn_near:g}%）",
                    "phase": phase, "price": round(price, 2), "ref_price": round(sp, 2),
                    "chg": chg, "dist_pct": dist,
                    "reason": f"距 {rname}（{sp:.2f}）仅 {dist:.2f}%，注意风控",
                })

        # 放量破位卖点（09:45 后才检查，避免早盘量能折算放大噪音）
        if phase in ("alert", "confirm"):
            base = _get_baseline(code, today, nm, allow_fetch=allow_hydrate, chart_cache=chart_cache)
            if base and base.get("pivot_low60") and base.get("vol_ma50", 0) > 0:
                low60 = float(base["pivot_low60"])
                vol = _vol_to_lots(
                    code, float(q.get("volume") or 0.0),
                    price=price, amount_wan=float(q.get("amount") or 0.0),
                    source=str(q.get("source") or "").lower(),
                )
                proj_vr = round(vol * scale / float(base["vol_ma50"]), 2)
                if price < low60 and proj_vr >= VOL_K:
                    dist_l = round((price / low60 - 1) * 100, 2)
                    pb = "confirm" if phase == "confirm" else "alert"
                    candidates.append({
                        "id": uuid.uuid4().hex[:10],
                        "key": f"{today}:{code}:sell_breakdown:{pb}",
                        "time": n.strftime("%H:%M:%S"),
                        "code": code, "name": nm,
                        "group": "holding", "group_label": "持仓",
                        "side": "sell", "kind": "sell_breakdown",
                        "label": "放量破位（尾盘确认）" if pb == "confirm" else "放量破位预警",
                        "phase": phase, "price": round(price, 2), "ref_price": round(low60, 2),
                        "chg": chg, "dist_pct": dist_l,
                        "proj_vol_ratio": proj_vr,
                        "reason": f"跌破前 60 日最低收盘 {low60:.2f}，预估量比 {proj_vr:.2f}× ≥ {VOL_K}×",
                    })

    # 2. 自选：放量突破买点（09:45 后预警 + 14:35 尾盘确认）
    if phase in ("alert", "confirm"):
        for code in watch_map:
            q = quotes.get(code)
            if not q or not q.get("price"):
                continue
            qdate = q.get("quote_date")
            if is_open and qdate and qdate != today:
                continue
            nm = _name_of(code, q)
            base = _get_baseline(code, today, nm, allow_fetch=allow_hydrate, chart_cache=chart_cache)
            if not base:
                continue
            if base.get("sub") not in WATCH_SUBS:
                continue
            npv = float(base["next_pivot"])
            vm = float(base["vol_ma50"])
            if npv <= 0 or vm <= 0:
                continue
            price = float(q["price"])
            vol = _vol_to_lots(
                code, float(q.get("volume") or 0.0),
                price=price, amount_wan=float(q.get("amount") or 0.0),
                source=str(q.get("source") or "").lower(),
            )
            proj_vr = round(vol * scale / vm, 2)
            if price > npv and proj_vr >= VOL_K:
                prev = float(q.get("prev") or base.get("close") or price)
                high = float(q.get("high") or price)
                low = float(q.get("low") or price)
                chg = round((price / prev - 1) * 100, 2) if prev > 0 else None
                dist = round((price / npv - 1) * 100, 2)
                quality, _ = _estimate_quality(base, price, high, low, prev, proj_vr)
                grade = grade_of(quality)
                atr = float(base.get("atr20") or 0.0)
                ref_stop = round(npv - ATR_STOP_K * atr, 2) if atr > 0 else None
                pb = "confirm" if phase == "confirm" else "alert"
                candidates.append({
                    "id": uuid.uuid4().hex[:10],
                    "key": f"{today}:{code}:buy_breakout:{pb}",
                    "time": n.strftime("%H:%M:%S"),
                    "code": code, "name": nm,
                    "group": "watch", "group_label": "自选",
                    "side": "buy", "kind": "buy_breakout",
                    "label": f"放量突破 · 尾盘确认（{grade}档）" if pb == "confirm" else f"放量突破预警（{grade}档）",
                    "phase": phase, "price": round(price, 2), "ref_price": round(npv, 2),
                    "chg": chg, "dist_pct": dist,
                    "proj_vol_ratio": proj_vr, "quality": quality, "grade": grade,
                    "stop": ref_stop, "sub": base.get("sub"),
                    "reason": f"{base.get('sub')} 站上前 60 日高 {npv:.2f}，预估量比 {proj_vr:.2f}×",
                })

    # 过滤已发送与处于失败退避期的事件，并清理过期退避键
    now_ts = time.time()
    for rk in [k for k, v in _RETRY_UNTIL.items() if v <= now_ts or k[:10] < today]:
        _RETRY_UNTIL.pop(rk, None)
    new_events = [
        ev for ev in candidates
        if ev["key"] not in sent_set and now_ts >= _RETRY_UNTIL.get(ev["key"], 0.0)
    ]

    # 按需叠加同花顺异动关键词（仅在有新事件且需要推送时）
    if new_events and push:
        try:
            from datasource import hithink
            if hithink.available():
                amap = hithink.anomaly_analysis([e["code"] for e in new_events[:50]]) or {}
                for e in new_events:
                    rec = amap.get(e["code"])
                    if rec and (rec.get("date") == today or not rec.get("date")):
                        kws = rec.get("keywords") or []
                        if kws:
                            e["anomaly_keywords"] = kws[:4]
                        elif rec.get("tag"):
                            e["anomaly_keywords"] = [rec["tag"]]
        except Exception:
            pass

    delivered_map: dict[str, dict[str, dict[str, Any]]] = {}
    delivered_ok_count = 0
    fail_reasons: list[str] = []
    push_reason = ""
    if push and new_events:
        import notify
        if notify.configured_channels():
            delivered_map = _dispatch_batch(new_events, n)
            changed = False
            for ev in new_events:
                res = delivered_map.get(ev["id"]) or {}
                ev["delivered"] = res
                if any(r.get("ok") for r in res.values()):
                    sent_set.add(ev["key"])
                    _RETRY_UNTIL.pop(ev["key"], None)
                    hist_obj["items"].insert(0, ev)
                    delivered_ok_count += 1
                    changed = True
                else:
                    _RETRY_UNTIL[ev["key"]] = now_ts + RETRY_BACKOFF_SEC
                    for ch, r in res.items():
                        if not r.get("ok"):
                            fail_reasons.append(f"{ch}: {r.get('reason') or '发送失败'}")
            if changed:
                hist_obj["sent_keys"] = sorted(sent_set)
                hist_obj["updated_at"] = n.strftime("%Y-%m-%d %H:%M:%S")
                hist_obj["items"] = hist_obj["items"][:200]
                _save_history(hist_obj)
        else:
            push_reason = "未配置任何 Webhook 通道"

    error = ""
    if all_codes and len(quotes) == 0:
        error = "行情拉取全部失败（腾讯/同花顺均无返回）"
    elif push and new_events and delivered_map and delivered_ok_count == 0:
        error = "推送全部失败：" + "；".join(dict.fromkeys(fail_reasons))[:160]

    return {
        "ok": True,
        "date": today,
        "scanned_at": n.strftime("%Y-%m-%d %H:%M:%S"),
        "phase": phase,
        "phase_label": phase_label,
        "vol_scale": round(scale, 2),
        "holdings_count": len(hold_map),
        "watchlist_count": len(watch_map),
        "quoted_count": len(quotes),
        "sources": sources,
        "candidate_count": len(candidates),
        "new_count": len(new_events),
        "delivered_count": delivered_ok_count,
        "pushed": bool(push and delivered_ok_count > 0),
        "push_reason": push_reason,
        "error": error,
        "candidates": candidates,
        "new_events": new_events,
    }


# ---------------------------------------------------------------- 后台守护线程
class IntradayAlertMonitor:
    """随 FastAPI 启动的盘中定时巡检线程（每 60 秒扫一次，非交易时段休眠）。"""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._scan_lock = threading.Lock()
        self._lifecycle_lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._started = False
        self.state = "stopped"
        self.note = "尚未启动"
        self.last_scan_at: str | None = None
        self.last_error: str | None = None
        self.last_new_count = 0
        self.scan_count = 0

    def _set_state(self, state: str, note: str) -> bool:
        with self._lifecycle_lock:
            if self._stop.is_set():
                return False
            self.state = state
            self.note = note
            return True

    def _sync_passive_state(self) -> None:
        """无网络开销地即时更新暂停/待机态，避免启停或保存配置后短暂显示旧状态。"""
        with self._lifecycle_lock:
            if not self._started or self._stop.is_set():
                return
            if not is_enabled():
                self.state = "paused"
                self.note = "已在配置中关闭"
                return
            import notify
            if not notify.configured_channels():
                self.state = "standby"
                self.note = "未配置 Webhook，保存后自动生效"

    def start(self) -> bool:
        with self._lifecycle_lock:
            if (os.environ.get("ASTOCK_OPS_SNAPSHOT") or "").strip() == "0":
                self.state = "disabled_test"
                self.note = "离线自检模式已跳过"
                return False
            if self._started and self._thread and self._thread.is_alive():
                return True
            self._stop.clear()
            self._wake.clear()
            self._started = True
            self.state = "starting"
            self.note = "等待首次巡检"
            self._sync_passive_state()
            self._thread = threading.Thread(target=self._loop, name="intraday-alert", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._stop.set()
            self._wake.set()
            self._started = False
            self.state = "stopped"
            self.note = "已停止"
            t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    def wake(self) -> None:
        """配置更新后立即唤醒休眠中的巡检线程，刷新状态。"""
        self._sync_passive_state()
        self._wake.set()

    def run_now(self, *, push: bool = False, force_session: bool = True) -> dict[str, Any]:
        with self._scan_lock:
            res = scan_once(push=push, force_session=force_session)
            if not res.get("skipped"):
                self.last_scan_at = res.get("scanned_at") or _now_cn().strftime("%Y-%m-%d %H:%M:%S")
                self.last_new_count = int(res.get("new_count") or 0)
                self.scan_count += 1
                if res.get("error"):
                    self.last_error = res["error"]
                elif res.get("quoted_count"):
                    self.last_error = None
            return res

    def _loop(self) -> None:
        if self._wake.wait(5.0):
            self._wake.clear()
        if self._stop.is_set():
            return
        import notify
        while not self._stop.is_set():
            try:
                if not is_enabled():
                    if not self._set_state("paused", "已在配置中关闭"):
                        break
                elif not notify.configured_channels():
                    if not self._set_state("standby", "未配置 Webhook，保存后自动生效"):
                        break
                else:
                    is_open, _, _, label = _is_open_session()
                    if not is_open:
                        if not self._set_state("sleeping", f"{label}，等待开盘"):
                            break
                    else:
                        if not self._set_state("running", f"{label} · 巡检中"):
                            break
                        with self._scan_lock:
                            res = scan_once(push=True, force_session=False)
                        if self._stop.is_set():
                            break
                        self.last_scan_at = res.get("scanned_at")
                        self.last_new_count = int(res.get("new_count") or 0)
                        self.last_error = res.get("error") or None
                        self.scan_count += 1
            except Exception as e:  # noqa: BLE001
                if not self._stop.is_set():
                    self.last_error = f"{type(e).__name__}: {str(e)[:160]}"
            self._wake.wait(float(interval_sec()))
            self._wake.clear()

    def describe(self) -> dict[str, Any]:
        import notify
        hist = load_history()
        return {
            "enabled": is_enabled(),
            "interval_sec": interval_sec(),
            "running": bool(self._started and self._thread and self._thread.is_alive()),
            "state": self.state,
            "note": self.note,
            "last_scan_at": self.last_scan_at,
            "last_error": self.last_error,
            "last_new_count": self.last_new_count,
            "scan_count": self.scan_count,
            "today_count": len(hist.get("items") or []),
            "today_date": hist.get("date"),
            "notify": notify.state(),
        }


_MONITOR: IntradayAlertMonitor | None = None
_MON_LOCK = threading.Lock()


def get_monitor() -> IntradayAlertMonitor:
    global _MONITOR
    if _MONITOR is None:
        with _MON_LOCK:
            if _MONITOR is None:
                _MONITOR = IntradayAlertMonitor()
    return _MONITOR


__all__ = [
    "ALERTS_DIR", "IntradayAlertMonitor",
    "is_enabled", "interval_sec", "load_history", "scan_once", "get_monitor",
]
