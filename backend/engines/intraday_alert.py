"""盘中买卖点自动巡检与 Webhook 提醒引擎（持仓 + 自选）。

范围与口径：
  1. 持仓（store.load）：
       · stop_exit      现价 ≤ 动态止损线（stops.json：成本底线 / 滚动止盈 / 关键破位）
                        —— 全交易时段触发（含 09:30–09:45 早盘，不依赖量能折算）
       · stop_warn      现价高于持仓动态止损且距离小于现价的 3%
                        —— 09:45 后触发（若当日已触发 stop_exit 则抑制）
       · sell_breakdown 现价 < 前 60 日最低收盘（pivot_low60）且 预估全天量 ≥ 1.3 × MA50
                        —— 09:45 后盘中预警 + 14:35 尾盘复核各推一次
  2. 自选（watchstore.load）：
       · buy_breakout   阶段属于 S1末 / S1末临界 / S2*，现价 > 前 60 日最高收盘（next_pivot），
                        且 预估全天量 ≥ 1.3 × MA50
                        —— 09:45 后盘中预警 + 14:35 尾盘复核各推一次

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

import integrity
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
MIN_QUOTE_COVERAGE = 0.8
_STAR_PREFIXES = ("sh688", "sh689")


def _is_coverage_sufficient(quoted: int, total: int, min_ratio: float = MIN_QUOTE_COVERAGE) -> bool:
    return total <= 0 or (quoted > 0 and (quoted / total) >= min_ratio)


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


_DEFAULT_SETTINGS: dict[str, Any] = {
    "market_mode": "alert_confirm",     # alert_confirm | confirm_only | off
    "market_interval_sec": 180,         # 60..1800（默认每 3 分钟）
    "market_min_grade": "A",            # A | B
    "market_daily_cap": 15,             # 1..50（每日最多推送的去重全市场标的数）
    "s4_policy": "light_10",            # light_10 | observe | mute
    "daily_summary_enabled": True,      # 14:40 无买点尾盘小结
    "capital": 50000,                   # 总资金（元）
    "max_positions": 3,                 # 最大持仓只数
    "max_single_pct": 30.0,             # 单票最大仓位（%）
    "risk_per_trade_pct": 1.5,          # 单笔最大止损风险（%）
    "regime_cap_enabled": True,         # 按大盘阶段自动限制总仓位
    "min_order_amount": 2000,           # 最小开仓门槛（元）
}

# 与 frontend/index.html STAGE_POS 对齐的稳健总仓位上限（%）
_STAGE_CAP_PCT: dict[int, float] = {1: 20.0, 2: 80.0, 3: 40.0, 4: 10.0}
_STAGE_LABELS: dict[int, str] = {1: "S1 筑底", 2: "S2 上升", 3: "S3 顶部", 4: "S4 下跌"}


def alert_settings() -> dict[str, Any]:
    """返回完整生效的提醒与资金仓位设置（含默认值）。"""
    import notify
    saved = notify.load_settings()
    out: dict[str, Any] = dict(_DEFAULT_SETTINGS)
    for k, dv in _DEFAULT_SETTINGS.items():
        if k not in saved or saved[k] is None:
            continue
        v = saved[k]
        if isinstance(dv, bool):
            out[k] = bool(v)
        elif isinstance(dv, int):
            if not isinstance(v, bool):
                try:
                    fv = float(v)
                    if fv == fv and abs(fv) != float("inf"):
                        out[k] = int(fv)
                except (TypeError, ValueError, OverflowError):
                    pass
        elif isinstance(dv, float):
            if not isinstance(v, bool):
                try:
                    fv = float(v)
                    if fv == fv and abs(fv) != float("inf"):
                        out[k] = fv
                except (TypeError, ValueError, OverflowError):
                    pass
        elif isinstance(dv, str) and isinstance(v, str) and v.strip():
            out[k] = v.strip()
    out["enabled"] = is_enabled()
    out["interval_sec"] = interval_sec()
    out["market_interval_sec"] = max(60, min(1800, int(out["market_interval_sec"])))
    out["market_daily_cap"] = max(1, min(50, int(out["market_daily_cap"])))
    out["max_positions"] = max(1, min(50, int(out["max_positions"])))
    out["capital"] = max(1000.0, min(100_000_000.0, float(out["capital"])))
    out["max_single_pct"] = max(5.0, min(100.0, float(out["max_single_pct"])))
    out["risk_per_trade_pct"] = max(0.2, min(10.0, float(out["risk_per_trade_pct"])))
    out["min_order_amount"] = max(100.0, min(50_000.0, float(out["min_order_amount"])))
    if out["market_mode"] not in ("alert_confirm", "confirm_only", "off"):
        out["market_mode"] = "alert_confirm"
    if out["market_min_grade"] not in ("A", "B"):
        out["market_min_grade"] = "A"
    if out["s4_policy"] not in ("light_10", "observe", "mute"):
        out["s4_policy"] = "light_10"
    return out


def _market_regime() -> dict[str, Any]:
    """读取 snapshot/market.json 四大指数阶段，计算综合大盘状态与稳健仓位上限。"""
    p = os.path.join(DATA_DIR, "snapshot", "market.json")
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {"stage": None, "label": "未知（未生成快照）", "cap_pct": 50.0,
                "is_s4": False, "summary": "—", "date": None, "s2_sectors": []}
    indices = [x for x in (d.get("indices") or []) if isinstance(x, dict) and x.get("stage") and not x.get("no_data")]
    if not indices:
        return {"stage": None, "label": "未知（数据积累中）", "cap_pct": 50.0,
                "is_s4": False, "summary": "—", "date": d.get("date"), "s2_sectors": list(d.get("s2_list") or [])}
    counts: dict[int, int] = {}
    caps: list[float] = []
    for x in indices:
        try:
            st = int(x["stage"])
        except (TypeError, ValueError):
            continue
        if st in _STAGE_CAP_PCT:
            counts[st] = counts.get(st, 0) + 1
            caps.append(_STAGE_CAP_PCT[st])
    if not counts:
        return {"stage": None, "label": "未知", "cap_pct": 50.0,
                "is_s4": False, "summary": "—", "date": d.get("date"), "s2_sectors": list(d.get("s2_list") or [])}
    # 数量最多者为主阶段；并列时取更保守（阶段数字更大者），与 index.html 一致
    dom = sorted(counts.keys(), key=lambda s: (counts[s], s), reverse=True)[0]
    cap_pct = round(min(caps), 1)
    # 若四大指数分歧极大（例如 2 只 S2 + 2 只 S4），取均值并保守下调，避免死锁 10%
    if len(counts) > 1 and counts.get(2, 0) >= 2 and counts.get(4, 0) <= 2:
        cap_pct = round(sum(caps) / len(caps), 1)
    is_s4 = (dom == 4 and counts.get(4, 0) >= max(2, (len(indices) + 1) // 2) and counts.get(2, 0) < 2)
    summary = " · ".join(f"{counts[s]}只S{s}" for s in sorted(counts))
    return {
        "stage": dom,
        "label": _STAGE_LABELS.get(dom, f"S{dom}"),
        "cap_pct": cap_pct,
        "is_s4": is_s4,
        "summary": summary,
        "date": d.get("date"),
        "s2_sectors": list(d.get("s2_list") or []),
    }


def compute_position_sizing(code: str, price: float, pivot: float | None, atr20: float | None, *,
                            settings: dict[str, Any], regime: dict[str, Any],
                            used_cost: float, held_count: int) -> dict[str, Any]:
    """按「大盘总仓位 × 单票上限 × 以损定仓」计算 A 股整手建议买入股数。"""
    capital = float(settings.get("capital") or 50000.0)
    min_lot = 200 if str(code or "").lower().startswith(_STAR_PREFIXES) else 100
    if price <= 0:
        return {"shares": 0, "amount": 0, "stop": None, "stop_pct": 0.0, "max_loss": 0,
                "pct_of_cap": 0.0, "half_shares": 0, "min_lot": min_lot, "note": "现价异常"}
    atr_stop = (float(pivot) - ATR_STOP_K * float(atr20)) if (pivot and atr20 and float(atr20) > 0) else 0.0
    stop = round(max(atr_stop, price * 0.92), 2)
    if stop >= price * 0.995:
        stop = round(price * 0.95, 2)
    stop_pct = (price - stop) / price
    stop_pct_r = round(stop_pct * 100, 1)

    regime_on = bool(settings.get("regime_cap_enabled", True))
    is_s4 = bool(regime.get("is_s4"))
    s4_policy = str(settings.get("s4_policy") or "light_10")

    def _zero(note: str, cap_pct: float = 0.0, eff_pos: int = 0) -> dict[str, Any]:
        return {
            "shares": 0, "amount": 0, "stop": stop, "stop_pct": stop_pct_r, "max_loss": 0,
            "pct_of_cap": 0.0, "half_shares": 0, "min_lot": min_lot,
            "regime_cap_pct": cap_pct, "eff_max_pos": eff_pos, "held_count": held_count,
            "note": note,
        }

    if regime_on and is_s4 and s4_policy in ("observe", "mute"):
        return _zero("仅观察 · 大盘 S4 暂停开仓", cap_pct=0.0, eff_pos=0)

    if not regime_on:
        regime_cap_pct = 100.0
        eff_max_pos = int(settings.get("max_positions") or 3)
    elif is_s4:
        regime_cap_pct = min(10.0, float(regime.get("cap_pct") or 10.0))
        eff_max_pos = 1
    else:
        regime_cap_pct = float(regime.get("cap_pct") or 50.0)
        eff_max_pos = int(settings.get("max_positions") or 3)

    if held_count >= eff_max_pos:
        return _zero(f"已达持仓上限（{held_count}/{eff_max_pos} 只），建议先换仓再买", regime_cap_pct, eff_max_pos)

    avail_cash = max(0.0, capital - max(0.0, float(used_cost)))
    regime_limit_yuan = capital * (regime_cap_pct / 100.0)
    regime_avail = max(0.0, regime_limit_yuan - max(0.0, float(used_cost)))
    if regime_avail <= 0:
        return _zero(f"已达当前大盘仓位上限（{regime_cap_pct:g}%），建议观望", regime_cap_pct, eff_max_pos)
    if avail_cash <= 0:
        return _zero("账户可用资金不足，建议观望", regime_cap_pct, eff_max_pos)

    single_cap = capital * (float(settings.get("max_single_pct") or 30.0) / 100.0)
    risk_budget = capital * (float(settings.get("risk_per_trade_pct") or 1.5) / 100.0)
    risk_amt = risk_budget / stop_pct if stop_pct > 0 else single_cap
    budget = min(risk_amt, single_cap, regime_avail, avail_cash)
    min_cost = round(min_lot * price, 4)

    if min_cost > single_cap:
        return _zero(f"最低 {min_lot} 股需 {min_cost:,.0f} 元，超单票上限 {single_cap:,.0f} 元，建议跳过",
                     regime_cap_pct, eff_max_pos)
    if min_cost > budget:
        if budget == regime_avail and regime_avail < single_cap:
            tag = "大盘 S4 " if is_s4 else "当前大盘"
            return _zero(f"最低 {min_lot} 股需 {min_cost:,.0f} 元，超{tag}剩余额度 {regime_avail:,.0f} 元，建议仅观察",
                         regime_cap_pct, eff_max_pos)
        if budget == avail_cash:
            return _zero(f"最低 {min_lot} 股需 {min_cost:,.0f} 元，超可用现金 {avail_cash:,.0f} 元，建议跳过",
                         regime_cap_pct, eff_max_pos)
        return _zero(f"最低 {min_lot} 股需 {min_cost:,.0f} 元，按单笔风险 {risk_budget:,.0f} 元计算略超限，建议仅观察",
                     regime_cap_pct, eff_max_pos)

    shares = int((budget + 1e-6) // (price * 100.0)) * 100
    if shares < min_lot:
        return _zero(f"不足最低 {min_lot} 股，建议仅观察", regime_cap_pct, eff_max_pos)
    amount = int(round(shares * price))
    min_order = float(settings.get("min_order_amount") or 2000.0)
    if amount < min_order:
        return _zero(f"可买金额 {amount:,} 元低于最小开仓门槛 {min_order:,.0f} 元，建议跳过",
                     regime_cap_pct, eff_max_pos)
    max_loss = int(round(shares * (price - stop)))
    pct_of_cap = round(amount / capital * 100, 1)
    half_shares = int((shares // 2) // 100) * 100 if shares >= 2 * min_lot else 0
    remaining = int(round(max(0.0, min(avail_cash, regime_avail) - amount)))
    return {
        "shares": shares, "amount": amount, "stop": stop, "stop_pct": stop_pct_r,
        "max_loss": max_loss, "pct_of_cap": pct_of_cap, "half_shares": half_shares,
        "min_lot": min_lot, "regime_cap_pct": regime_cap_pct, "eff_max_pos": eff_max_pos,
        "held_count": held_count, "remaining_after": remaining, "note": "",
    }


def _fetch_quotes_tencent_only(codes: list[str]) -> tuple[dict[str, dict], bool]:
    """全市场临界池专用：仅走腾讯批量快照，绝不回落同花顺备源以免消耗 API 额度。"""
    uniq = list(dict.fromkeys(c for c in codes if c))
    if not uniq:
        return {}, False
    try:
        from datasource.tencent import TencentSource
        tx = TencentSource().snapshots(uniq) or {}
        out: dict[str, dict] = {}
        for k, v in tx.items():
            kl = str(k).lower()
            out[kl] = dict(v, source="tencent") if isinstance(v, dict) and not v.get("source") else v
        return out, bool(out)
    except Exception:
        return {}, False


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
    now = _now_cn()
    if _is_open_session(now)[0]:
        quotes = integrity.fresh_quotes(quotes, now)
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
    ind_tag = ""
    if ev.get("industry"):
        ind_tag = f"（{ev['industry']}{'·逆势S2' if ev.get('s2_industry') else ''}）"
    parts = [
        f"- **{ev['name']}（{ev['code']}）**{ind_tag} · {ev['group_label']} · **{ev['label']}**",
        f"  现价 `{ev['price']:.2f}`（{chg_s}） | 关键位 `{ev['ref_price']:.2f}`{dist_s}",
    ]
    if ev.get("proj_vol_ratio") is not None:
        extra = f"  预估量比 `{ev['proj_vol_ratio']:.2f}×`"
        if ev.get("grade"):
            extra += f" | 预估分 `{ev.get('quality')}`（{ev['grade']}档）"
        if ev.get("stop") and not ev.get("sizing"):
            extra += f" | 突破测算止损 `{ev['stop']:.2f}`"
        parts.append(extra)
    sz = ev.get("sizing")
    if isinstance(sz, dict):
        if sz.get("shares", 0) > 0:
            s_line = (
                f"  模拟仓位上限：**约 `{sz['shares']}` 股**（约 `{sz['amount']:,}` 元 · 占 `{sz['pct_of_cap']}%`）"
                f" | 突破测算止损 `{sz['stop']:.2f}`（-{sz['stop_pct']}%，约亏 `{sz['max_loss']:,}` 元）"
            )
            if ev.get("phase") == "alert" and sz.get("half_shares", 0) >= sz.get("min_lot", 100):
                s_line += f"；盘中观察，尚未收盘"
            parts.append(s_line)
        elif sz.get("note"):
            st_txt = f" | 突破测算止损 `{sz['stop']:.2f}`" if sz.get("stop") else ""
            parts.append(f"  建议仓位：`0` 股（{sz['note']}）{st_txt}")
    if ev.get("reason"):
        parts.append(f"  依据：{ev['reason']}")
    if ev.get("anomaly_keywords"):
        parts.append(f"  异动：{' / '.join(str(k) for k in ev['anomaly_keywords'][:3])}")
    return "\n".join(parts)


_MAX_WECOM_CARDS_PER_BATCH = 5


def _short_code(code: Any) -> str:
    s = str(code or "").strip().lower()
    for pfx in ("sh", "sz", "bj"):
        if s.startswith(pfx) and len(s) == 8 and s[2:].isdigit():
            return s[2:]
    return s


def _is_watch_only_buy(ev: dict[str, Any]) -> bool:
    if ev.get("side") != "buy":
        return False
    sz = ev.get("sizing")
    return isinstance(sz, dict) and int(sz.get("shares") or 0) <= 0


def _short_skip_reason(note: Any) -> str:
    s = str(note or "")
    for kw, tag in (
        ("暂停开仓", "弱市暂停"),
        ("持仓上限", "持仓已满"),
        ("大盘仓位上限", "超总仓上限"),
        ("可用资金不足", "资金不足"),
        ("超单票上限", "超单票上限"),
        ("S4 剩余额度", "超S4额度"),
        ("剩余额度", "超大盘额度"),
        ("超可用现金", "超可用现金"),
        ("单笔风险", "超风险预算"),
        ("最小开仓门槛", "低于门槛"),
        ("不足最低", "不足1手"),
    ):
        if kw in s:
            return tag
    return "建议观望"


def _card_link(app_url: str, path: str,
               title: str = "打开面板查看详情") -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if app_url:
        full = app_url.rstrip("/") + path
        return {"type": 1, "url": full}, [{"type": 1, "url": full, "title": title}]
    return {"type": 1, "url": "https://work.weixin.qq.com"}, []


def _build_wecom_event_card(ev: dict[str, Any], hhmm: str, *,
                            is_s4: bool, app_url: str,
                            seq: tuple[int, int] | None = None) -> dict[str, Any]:
    """把单条买卖点事件构造成企业微信 text_notice 宽卡片（白话、去重、先结论后依据）。"""
    code = str(ev.get("code") or "")
    code6 = _short_code(code)
    name = str(ev.get("name") or code6)
    price = float(ev.get("price") or 0.0)
    chg = ev.get("chg")
    chg_s = f"{chg:+.2f}%" if chg is not None else "—"
    side = ev.get("side")
    kind = str(ev.get("kind") or "")
    phase = str(ev.get("phase") or "alert")
    is_confirm = (phase == "confirm")

    if side == "sell":
        is_exit = (kind == "stop_exit")
        is_brk = (kind == "sell_breakdown")
        if seq and seq[1] > 1:
            tag = "止损" if is_exit else ("破位" if is_brk else "预警")
            src_desc = f"{tag} {seq[0]}/{seq[1]} · {hhmm}"
        else:
            src_desc = f"{'止损离场' if is_exit else ('破位预警' if is_brk else '接近止损')} · {hhmm}"
        src_color = 3 if (is_exit or is_brk) else 1
        hero_title = "建议离场" if is_exit else ("注意减仓" if is_brk else "盯紧止损")
        hero_desc = f"现价 {price:.2f}（{chg_s}）"
        sub_parts = ["持仓风控"]
        if ev.get("label"):
            sub_parts.append(str(ev["label"]))
        rows: list[dict[str, Any]] = []
        ref_p = ev.get("ref_price")
        if ref_p is not None:
            rows.append({"keyname": "跌破低点" if is_brk else "持仓动态止损", "value": f"{float(ref_p):.2f}"})
        dist = ev.get("dist_pct")
        if dist is not None:
            rows.append({"keyname": "偏离幅度" if is_brk else "距止损", "value": f"{float(dist):+.2f}%"})
        cost = ev.get("cost")
        qty = ev.get("quantity")
        if cost is not None and float(cost) > 0:
            c_val = float(cost)
            pct = (price / c_val - 1.0) * 100.0
            s3 = f"{c_val:.3f}"
            c_str = f"{c_val:.2f}" if s3.endswith("0") else s3
            rows.append({"keyname": "持仓成本", "value": c_str})
            if qty is not None and float(qty) > 0:
                amt = (price - c_val) * float(qty)
                rows.append({"keyname": "当前盈亏", "value": f"{amt:+,.0f} 元（{pct:+.2f}%）"})
            else:
                rows.append({"keyname": "当前盈亏", "value": f"{pct:+.2f}%"})
        if ev.get("proj_vol_ratio") is not None:
            rows.append({"keyname": "预估量比", "value": f"{float(ev['proj_vol_ratio']):.2f} 倍"})
        ca, jl = _card_link(app_url, f"/?hold={code}")
        card: dict[str, Any] = {
            "card_type": "text_notice",
            "source": {"desc": src_desc, "desc_color": src_color},
            "main_title": {"title": f"{name} {code6}", "desc": " · ".join(sub_parts)},
            "emphasis_content": {"title": hero_title, "desc": hero_desc},
            "quote_area": {"type": 0, "title": "触发原因", "quote_text": str(ev.get("reason") or ev.get("label") or "请核对持仓风控")},
            "horizontal_content_list": rows,
            "card_action": ca,
        }
        if jl:
            card["jump_list"] = jl
        return card

    # ---- buy ----
    is_market = (ev.get("group") == "market")
    grade = str(ev.get("grade") or "").strip()
    is_watch_only = _is_watch_only_buy(ev)
    if is_watch_only:
        src_desc = f"暂观望 {seq[0]}/{seq[1]} · {hhmm}" if (seq and seq[1] > 1) else f"暂观望 · {hhmm}"
        src_color = 0
    elif seq and seq[1] > 1:
        src_desc = f"{'确认' if is_confirm else '买点'} {seq[0]}/{seq[1]} · {hhmm}"
        src_color = 2
    else:
        src_desc = f"{'买点确认' if is_confirm else '买点预警'} · {hhmm}"
        src_color = 2
    sub_parts = []
    if ev.get("industry"):
        ind = str(ev["industry"]) + ("·逆势" if ev.get("s2_industry") else "")
        sub_parts.append(ind)
    origin_lbl = "全市场" if is_market else "自选"
    sub_parts.append(f"{origin_lbl} {grade}档" if grade else origin_lbl)

    sz = ev.get("sizing") if isinstance(ev.get("sizing"), dict) else None
    shares = int(sz.get("shares") or 0) if sz else 0
    amount = int(round(float(sz.get("amount") or 0))) if (sz and shares > 0) else 0
    if sz and shares > 0:
        hero_title = f"模拟上限 {shares:,} 股"
        hero_desc = f"现价 {price:.2f}（{chg_s}）"
    elif sz:
        hero_title = "暂观望"
        hero_desc = f"现价 {price:.2f}（{chg_s}）"
    else:
        hero_title = f"{price:.2f}"
        hero_desc = f"涨幅 {chg_s} · 放量突破"

    tip_parts = [f"{ev.get('samples', 0)} 次达标，实际量为50日均量 {ev.get('actual_vol_ratio', 0):.2f} 倍。跌回关键位则失效"]
    if sz and sz.get("note"):
        tip_parts.append(str(sz["note"]))
    if is_s4:
        tip_parts.append("当前大盘偏弱，已自动压低仓位，防假突破" if shares > 0 else "当前大盘偏弱，谨防假突破")
    if not tip_parts:
        tip_parts.append(str(ev.get("reason") or "盘中放量突破，仅供参考"))

    rows = []
    if sz and shares > 0 and amount > 0:
        pct_cap = sz.get("pct_of_cap")
        pct_s = f"（占 {float(pct_cap):g}%）" if pct_cap is not None else ""
        rows.append({"keyname": "预计投入", "value": f"约 ¥{amount:,}{pct_s}"})
    elif sz and shares > 0 and sz.get("pct_of_cap") is not None:
        rows.append({"keyname": "占总资金", "value": f"{float(sz['pct_of_cap']):g}%"})

    if sz and sz.get("stop"):
        stop_v = float(sz["stop"])
        if shares > 0 and sz.get("max_loss") is not None:
            sp_pct = sz.get("stop_pct")
            sp_s = f"-{float(sp_pct):g}%，" if sp_pct is not None else ""
            rows.append({
                "keyname": "突破测算止损",
                "value": f"{stop_v:.2f}（{sp_s}约亏 ¥{int(round(float(sz['max_loss']))):,}）",
            })
        else:
            rows.append({"keyname": "突破测算止损", "value": f"{stop_v:.2f}"})
    elif ev.get("stop"):
        rows.append({"keyname": "突破测算止损", "value": f"{float(ev['stop']):.2f}"})

    ref_p = ev.get("ref_price")
    if ref_p is not None:
        dist = ev.get("dist_pct")
        d_s = f"（偏离 {float(dist):+.1f}%）" if dist is not None else ""
        rows.append({"keyname": "突破前高", "value": f"{float(ref_p):.2f}{d_s}"})

    if ev.get("proj_vol_ratio") is not None:
        rows.append({"keyname": "预估量比", "value": f"{float(ev['proj_vol_ratio']):.2f} 倍"})

    if ev.get("quality") is not None:
        rows.append({"keyname": "综合评分", "value": f"{ev['quality']} 分"})

    kws = [str(k).strip() for k in (ev.get("anomaly_keywords") or []) if str(k).strip()]
    if kws and len(rows) < 6:
        rows.append({"keyname": "盘中异动", "value": " / ".join(kws[:2])})

    ca, jl = _card_link(app_url, f"/?tab=focus&focus={code}")
    card = {
        "card_type": "text_notice",
        "source": {"desc": src_desc, "desc_color": src_color},
        "main_title": {"title": f"{name} {code6}", "desc": " · ".join(sub_parts)},
        "emphasis_content": {"title": hero_title, "desc": hero_desc},
        "quote_area": {
            "type": 0,
            "title": "操作提示 · 大盘偏弱" if is_s4 else "操作提示",
            "quote_text": "\n".join(tip_parts),
        },
        "horizontal_content_list": rows,
        "card_action": ca,
    }
    if jl:
        card["jump_list"] = jl
    return card


def _build_wecom_overflow_card(extra: list[dict[str, Any]], hhmm: str, prefix: str,
                               is_sell: bool, app_url: str) -> dict[str, Any]:
    rows = []
    for ev in extra[:6]:
        code6 = _short_code(ev.get("code"))
        price = float(ev.get("price") or 0.0)
        chg = ev.get("chg")
        chg_s = f"{chg:+.1f}%" if chg is not None else "—"
        sz = ev.get("sizing") if isinstance(ev.get("sizing"), dict) else None
        tail = f" 买{int(sz['shares'])}股" if (not is_sell and sz and int(sz.get("shares") or 0) > 0) else ""
        rows.append({"keyname": str(ev.get("name") or code6)[:5], "value": f"{code6} {price:.2f} {chg_s}{tail}"})
    ca, jl = _card_link(app_url, "/?tab=holdings" if is_sell else "/?tab=focus")
    card: dict[str, Any] = {
        "card_type": "text_notice",
        "source": {"desc": f"更多提醒 · {hhmm}", "desc_color": 3 if is_sell else 2},
        "main_title": {"title": f"还有 {len(extra)} 只{prefix.replace('提醒', '')}", "desc": "为避免刷屏，以下合并展示"},
        "horizontal_content_list": rows,
        "card_action": ca,
    }
    if jl:
        card["jump_list"] = jl
    return card


def _build_wecom_watch_card(watch_only: list[dict[str, Any]], hhmm: str, *,
                            is_s4: bool, has_actionable: bool, app_url: str) -> dict[str, Any]:
    """将建议 0 股（暂观望/超上限）的买点合并为 1 张灰色汇总卡，避免刷屏。"""
    rows = []
    for ev in watch_only[:6]:
        code6 = _short_code(ev.get("code"))
        price = float(ev.get("price") or 0.0)
        chg = ev.get("chg")
        chg_s = f"{chg:+.1f}%" if chg is not None else "—"
        sz = ev.get("sizing") if isinstance(ev.get("sizing"), dict) else {}
        why = _short_skip_reason(sz.get("note"))
        rows.append({"keyname": str(ev.get("name") or code6)[:5], "value": f"{price:.2f} {chg_s} · {why}"})
    n = len(watch_only)
    if n == 1:
        ca, jl = _card_link(app_url, f"/?tab=focus&focus={watch_only[0].get('code') or ''}", "打开面板查看详情")
    else:
        ca, jl = _card_link(app_url, "/?tab=focus", "打开面板查看全部")
    title = f"另有 {n} 只暂观望" if has_actionable else f"{n} 只仅观察 · 不开仓"
    desc = f"仅展示前 6 只，共 {n} 只 · 建议 0 股" if n > 6 else "建议 0 股 · 点击底部进面板看详情"
    card: dict[str, Any] = {
        "card_type": "text_notice",
        "source": {"desc": f"仅观察 · {hhmm}", "desc_color": 0},
        "main_title": {"title": title, "desc": desc},
        "horizontal_content_list": rows,
        "card_action": ca,
    }
    if is_s4 and not has_actionable:
        card["quote_area"] = {
            "type": 0,
            "title": "提示",
            "quote_text": "当前大盘偏弱，以下标的因仓位或风控限制暂不建议开仓。",
        }
    if jl:
        card["jump_list"] = jl
    return card


def _build_wecom_bucket_cards(bucket: list[dict[str, Any]], hhmm: str, prefix: str, *,
                              is_sell: bool, is_s4: bool, app_url: str) -> list[dict[str, Any]]:
    """分层组装企微卡片：可买/卖出按一票一卡（最多 5 张 + 溢出卡），0 股买点合并为 1 张灰卡。"""
    if is_sell:
        primary, watch_only = list(bucket), []
    else:
        primary = [e for e in bucket if not _is_watch_only_buy(e)]
        watch_only = [e for e in bucket if _is_watch_only_buy(e)]
    total = len(primary)
    cards = [
        _build_wecom_event_card(
            e, hhmm, is_s4=(not is_sell and is_s4), app_url=app_url,
            seq=(idx + 1, total) if total > 1 else None,
        )
        for idx, e in enumerate(primary[:_MAX_WECOM_CARDS_PER_BATCH])
    ]
    if total > _MAX_WECOM_CARDS_PER_BATCH:
        cards.append(_build_wecom_overflow_card(
            primary[_MAX_WECOM_CARDS_PER_BATCH:], hhmm, prefix, is_sell, app_url
        ))
    if watch_only:
        cards.append(_build_wecom_watch_card(
            watch_only, hhmm, is_s4=is_s4, has_actionable=bool(primary), app_url=app_url
        ))
    return cards


_MAX_FEISHU_PRIMARY = 6


def _fs_esc(text: Any) -> str:
    return str(text or "").replace("*", r"\*").replace("[", r"\[").replace("]", r"\]")


def _fs_md(content: str, *, align: str | None = None) -> dict[str, Any]:
    el: dict[str, Any] = {"tag": "markdown", "content": content}
    if align:
        el["text_align"] = align
    return el


def _fs_col(elements: list[dict[str, Any]], weight: int = 1, *,
            valign: str = "top", bg: str | None = None,
            padding: str | None = None) -> dict[str, Any]:
    col: dict[str, Any] = {
        "tag": "column", "width": "weighted", "weight": weight,
        "vertical_align": valign, "elements": elements,
    }
    if bg:
        col["background_style"] = bg
    if padding:
        col["padding"] = padding
    return col


def _fs_chg_color(val: Any) -> str:
    if val is None:
        return "grey"
    f = float(val)
    return "red" if f > 0 else ("green" if f < 0 else "grey")


def _fs_fmt_cost(val: float) -> str:
    s3 = f"{val:.3f}"
    return f"{val:.2f}" if s3.endswith("0") else s3


def _fs_open_button(label: str, url: str) -> dict[str, Any]:
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": "default",
        "size": "small",
        "behaviors": [{"type": "open_url", "default_url": url}],
    }


def _fs_stock_block(ev: dict[str, Any], *, is_sell: bool, app_url: str) -> list[dict[str, Any]]:
    code = str(ev.get("code") or "")
    code6 = _short_code(code)
    name = _fs_esc(ev.get("name") or code6)
    price = float(ev.get("price") or 0.0)
    chg = ev.get("chg")
    chg_s = f"{float(chg):+.2f}%" if chg is not None else "—"
    chg_c = _fs_chg_color(chg)
    path = f"/?hold={code}" if is_sell else f"/?tab=focus&focus={code}"
    full_url = (app_url.rstrip("/") + path) if (app_url and code) else ""
    name_md = f"**[{name}]({full_url})**" if full_url else f"**{name}**"
    blocks: list[dict[str, Any]] = []

    if is_sell:
        kind = str(ev.get("kind") or "")
        is_exit = (kind == "stop_exit")
        is_brk = (kind == "sell_breakdown")
        hero = "建议离场" if is_exit else ("注意减仓" if is_brk else "盯紧止损")
        hero_c = "green" if (is_exit or is_brk) else "orange"
        sub = _fs_esc(ev.get("label") or "持仓风控")
        blocks.append({
            "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px",
            "columns": [
                _fs_col([_fs_md(f"{name_md} <font color='grey'>{code6}</font>\n<font color='grey'>{sub}</font>")], 3, valign="center"),
                _fs_col([_fs_md(f"<font color='{hero_c}'>**{hero}**</font>\n现价 **{price:.2f}** <font color='{chg_c}'>{chg_s}</font>", align="right")], 2, valign="center"),
            ],
        })
        cols: list[dict[str, Any]] = []
        ref_p = ev.get("ref_price")
        dist = ev.get("dist_pct")
        if ref_p is not None:
            d_txt = f"<font color='{_fs_chg_color(dist)}'>{float(dist):+.2f}%</font>" if dist is not None else "<font color='grey'>—</font>"
            cols.append(_fs_col([_fs_md(f"<font color='grey'>{'跌破低点' if is_brk else '持仓动态止损'}</font>\n**{float(ref_p):.2f}**\n{d_txt}")], 1))
        cost = ev.get("cost")
        qty = ev.get("quantity")
        if cost is not None and float(cost) > 0:
            c_val = float(cost)
            pct = (price / c_val - 1.0) * 100.0
            qty_s = f"{int(round(float(qty))):,} 股" if (qty is not None and float(qty) > 0) else "—"
            cols.append(_fs_col([_fs_md(f"<font color='grey'>持仓成本</font>\n**{_fs_fmt_cost(c_val)}**\n<font color='grey'>{qty_s}</font>")], 1))
            pc = _fs_chg_color(pct)
            if qty is not None and float(qty) > 0:
                amt = (price - c_val) * float(qty)
                cols.append(_fs_col([_fs_md(f"<font color='grey'>当前盈亏</font>\n<font color='{pc}'>**{amt:+,.0f} 元**</font>\n<font color='{pc}'>{pct:+.2f}%</font>")], 1))
            else:
                cols.append(_fs_col([_fs_md(f"<font color='grey'>当前盈亏</font>\n<font color='{pc}'>**{pct:+.2f}%**</font>\n<font color='grey'>—</font>")], 1))
        elif ev.get("proj_vol_ratio") is not None:
            cols.append(_fs_col([_fs_md(f"<font color='grey'>预估量比</font>\n**{float(ev['proj_vol_ratio']):.2f}×**\n<font color='grey'>放量</font>")], 1))
        if cols:
            for c in cols:
                c["padding"] = "6px 8px"
            blocks.append({
                "tag": "column_set", "flex_mode": "none", "background_style": "grey",
                "horizontal_spacing": "8px", "columns": cols,
            })
        reason = str(ev.get("reason") or "").strip()
        if reason:
            blocks.append(_fs_md(f"<font color='grey'>{_fs_esc(reason)}</font>"))
        return blocks

    # ---- buy ----
    is_confirm = (str(ev.get("phase") or "alert") == "confirm")
    is_market = (ev.get("group") == "market")
    grade = str(ev.get("grade") or "").strip()
    sub_parts = []
    if ev.get("industry"):
        sub_parts.append(_fs_esc(ev["industry"]))
    origin_lbl = "全市场" if is_market else "自选"
    sub_parts.append(f"{origin_lbl} {grade}档" if grade else origin_lbl)
    contra_tag = " <text_tag color='red'>逆势</text_tag>" if ev.get("s2_industry") else ""
    price_inline = f"**{price:.2f}** <font color='{chg_c}'>{chg_s}</font>"
    left_md = f"{name_md} <font color='grey'>{code6}</font> {price_inline}{contra_tag}\n<font color='grey'>{' · '.join(sub_parts)}</font>"

    sz = ev.get("sizing") if isinstance(ev.get("sizing"), dict) else None
    shares = int(sz.get("shares") or 0) if sz else 0
    if sz and shares > 0:
        amount = int(round(float(sz.get("amount") or 0)))
        pct_cap = sz.get("pct_of_cap")
        sub_r = f"¥{amount:,}" + (f" · {float(pct_cap):g}%" if pct_cap is not None else "")
        right_md = f"<font color='red'>**模拟上限 {shares:,} 股**</font>\n<font color='grey'>{sub_r}</font>"
    elif sz:
        right_md = "<font color='grey'>**暂观望**</font>\n<font color='grey'>建议 0 股</font>"
    else:
        right_md = f"<font color='red'>**放量突破**</font>\n<font color='grey'>{'尾盘复核' if is_confirm else '盘中预警'}</font>"

    blocks.append({
        "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "4px",
        "columns": [
            _fs_col([_fs_md(left_md)], 5, valign="top"),
            _fs_col([_fs_md(right_md, align="right")], 3, valign="top"),
        ],
    })

    ref_p = ev.get("ref_price")
    if ref_p is not None and float(ref_p) > 0:
        entry_lo = float(ref_p)
        entry_hi = round(entry_lo * 1.05, 2)
        entry_val = f"**{entry_lo:.2f}~{entry_hi:.2f}**"
    else:
        entry_val = f"**{price:.2f}**"

    stop_v = float(sz["stop"]) if (sz and sz.get("stop")) else (float(ev["stop"]) if ev.get("stop") else 0.0)
    if stop_v > 0:
        sp_pct = sz.get("stop_pct") if (sz and sz.get("stop_pct") is not None) else (
            round((price - stop_v) / price * 100, 1) if price > 0 else None
        )
        pct_s = f" <font color='grey'>(-{float(sp_pct):g}%)</font>" if sp_pct is not None else ""
        stop_val = f"**{stop_v:.2f}**{pct_s}"
    else:
        stop_val = "<font color='grey'>—</font>"

    qual = ev.get("quality")
    qual_val = f"**{qual} 分**" if qual is not None else "<font color='grey'>—</font>"

    cols = [
        _fs_col([_fs_md(f"<font color='grey'>入场参考</font>\n{entry_val}")], 4, padding="8px 8px"),
        _fs_col([_fs_md(f"<font color='grey'>突破测算止损</font>\n{stop_val}")], 4, padding="8px 6px"),
        _fs_col([_fs_md(f"<font color='grey'>评分</font>\n{qual_val}", align="right")], 2, padding="8px 8px"),
    ]
    blocks.append({
        "tag": "column_set", "flex_mode": "none", "background_style": "grey",
        "horizontal_spacing": "4px", "columns": cols,
    })

    meta_texts: list[str] = []
    if ref_p is not None:
        dist = ev.get("dist_pct")
        d_s = f" ({float(dist):+.1f}%)" if dist is not None else ""
        meta_texts.append(f"突破前高 {float(ref_p):.2f}{d_s}")
    vr = ev.get("proj_vol_ratio")
    if vr is not None:
        meta_texts.append(f"预估量比 {float(vr):.2f}×")
    meta_parts: list[str] = []
    if meta_texts:
        meta_parts.append(f"<font color='grey'>{' · '.join(meta_texts)}</font>")
    kws = [str(k).strip() for k in (ev.get("anomaly_keywords") or []) if str(k).strip()]
    if kws:
        meta_parts.append(" ".join(f"<text_tag color='neutral'>{_fs_esc(k)}</text_tag>" for k in kws[:2]))
    if meta_parts:
        blocks.append(_fs_md("  ".join(meta_parts)))

    blocks.append(_fs_md(f"{ev.get('samples', 0)} 次达标，实际量为50日均量 {ev.get('actual_vol_ratio', 0):.2f} 倍。跌回关键位则失效"))
    return blocks


def _build_feishu_batch_card(bucket: list[dict[str, Any]], hhmm: str, prefix: str, *,
                             is_sell: bool, is_s4: bool, app_url: str) -> dict[str, Any]:
    """把同一批所有股票整合进 1 张飞书 Card JSON 2.0（可买展开分栏 + 0 股底部折叠）。"""
    elements: list[dict[str, Any]] = []
    if is_sell:
        primary, watch_only = list(bucket), []
        all_warn = all(e.get("kind") == "stop_warn" for e in bucket)
        hdr_title = "接近止损提醒" if all_warn else "持仓卖出 / 止损提醒"
        hdr_sub = f"持仓风控 · {hhmm}"
        hdr_tpl = "orange" if all_warn else "green"
        hdr_tags = [{"tag": "text_tag", "text": {"tag": "plain_text", "content": f"{len(bucket)} 只"}, "color": hdr_tpl}]
        footer_path = "/?tab=holdings"
    else:
        primary = [e for e in bucket if not _is_watch_only_buy(e)]
        watch_only = [e for e in bucket if _is_watch_only_buy(e)]
        is_confirm = any(e.get("phase") == "confirm" for e in bucket)
        is_market = (bucket[0].get("group") == "market") if bucket else True
        status = ("尾盘复核" if is_confirm else "突破观察") if primary else "仅观察 · 不开仓"
        hdr_title = f"{'全市场' if is_market else '自选'} · {status}"
        sub_p = [hhmm]
        if primary:
            sub_p.append(f"{len(primary)} 只突破观察")
        if watch_only:
            sub_p.append(f"{len(watch_only)} 只暂观望")
        hdr_sub = " · ".join(sub_p)
        hdr_tpl = "red" if primary else "grey"
        hdr_tags = [{
            "tag": "text_tag",
            "text": {"tag": "plain_text", "content": ("尾盘复核" if is_confirm else "盘中预警") if primary else "暂观望"},
            "color": "red" if primary else "neutral",
        }]
        if is_s4:
            hdr_tags.append({"tag": "text_tag", "text": {"tag": "plain_text", "content": "大盘 S4"}, "color": "orange"})
            elements.append({
                "tag": "column_set", "flex_mode": "none", "background_style": "grey",
                "columns": [_fs_col([_fs_md("<text_tag color='orange'>弱市</text_tag> 大盘偏弱，已压低仓位，谨防假突破。")], 1, padding="6px 10px")],
            })
        footer_path = "/?tab=focus"

    for idx, ev in enumerate(primary[:_MAX_FEISHU_PRIMARY]):
        if idx > 0:
            elements.append({"tag": "hr"})
        elements.extend(_fs_stock_block(ev, is_sell=is_sell, app_url=app_url))

    if len(primary) > _MAX_FEISHU_PRIMARY:
        extra = primary[_MAX_FEISHU_PRIMARY:]
        ex_rows = []
        for ev in extra[:8]:
            code = str(ev.get("code") or "")
            code6 = _short_code(code)
            nm = _fs_esc(ev.get("name") or code6)
            pr = float(ev.get("price") or 0.0)
            cg = ev.get("chg")
            cgs = f"{float(cg):+.1f}%" if cg is not None else "—"
            u = (app_url.rstrip("/") + (f"/?hold={code}" if is_sell else f"/?tab=focus&focus={code}")) if (app_url and code) else ""
            nm_md = f"**[{nm}]({u})**" if u else f"**{nm}**"
            sz = ev.get("sizing") if isinstance(ev.get("sizing"), dict) else None
            r_tag = f"<text_tag color='red'>模拟上限 {int(sz['shares']):,} 股</text_tag>" if (not is_sell and sz and int(sz.get("shares") or 0) > 0) else ""
            ex_rows.append({
                "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "6px",
                "columns": [
                    _fs_col([_fs_md(f"{nm_md} <font color='grey'>{code6} · {pr:.2f}</font> <font color='{_fs_chg_color(cg)}'>{cgs}</font>")], 3, valign="center"),
                    _fs_col([_fs_md(r_tag, align="right")], 2, valign="center"),
                ],
            })
        if len(extra) > 8:
            ex_rows.append(_fs_md(f"<font color='grey'>其余 {len(extra) - 8} 只请打开面板查看</font>"))
        elements.append({
            "tag": "collapsible_panel", "expanded": False,
            "border": {"color": "grey", "corner_radius": "6px"},
            "vertical_spacing": "6px", "padding": "8px 10px 8px 10px",
            "header": {
                "title": _fs_md(f"**还有 {len(extra)} 只{'待处理' if is_sell else '观察中'}** <font color='grey'>（点击展开）</font>"),
                "vertical_align": "center", "padding": "6px 8px 6px 8px",
                "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "color": "grey", "size": "16px 16px"},
                "icon_position": "right", "icon_expanded_angle": 180,
            },
            "elements": ex_rows,
        })

    if watch_only:
        w_rows = []
        w_cap = 15 if not primary else 8
        for ev in watch_only[:w_cap]:
            code = str(ev.get("code") or "")
            code6 = _short_code(code)
            nm = _fs_esc(ev.get("name") or code6)
            pr = float(ev.get("price") or 0.0)
            cg = ev.get("chg")
            cgs = f"{float(cg):+.1f}%" if cg is not None else "—"
            u = (app_url.rstrip("/") + f"/?tab=focus&focus={code}") if (app_url and code) else ""
            nm_md = f"**[{nm}]({u})**" if u else f"**{nm}**"
            sz = ev.get("sizing") if isinstance(ev.get("sizing"), dict) else {}
            why = _short_skip_reason(sz.get("note"))
            if ev.get("ref_price") and ev.get("samples"):
                nm_md += (f"\n关键位 {ev['ref_price']:.2f} · {ev['samples']} 次达标"
                          f"\n实际量/50日均量 {ev['actual_vol_ratio']:.2f}× · 预估 {ev['proj_vol_ratio']:.2f}×")
            w_rows.append({
                "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "6px",
                "columns": [
                    _fs_col([_fs_md(f"{nm_md} <font color='grey'>{code6} · {pr:.2f}</font> <font color='{_fs_chg_color(cg)}'>{cgs}</font>")], 3, valign="center"),
                    _fs_col([_fs_md(f"<text_tag color='neutral'>{why}</text_tag>", align="right")], 2, valign="center"),
                ],
            })
        if len(watch_only) > w_cap:
            w_rows.append(_fs_md(f"<font color='grey'>其余 {len(watch_only) - w_cap} 只请打开面板查看</font>"))
        expanded = not bool(primary)
        lead = "另有 " if primary else ""
        hint = "建议 0 股 · 点击展开" if not expanded else "建议 0 股"
        elements.append({
            "tag": "collapsible_panel", "expanded": expanded,
            "background_color": "grey",
            "border": {"color": "grey", "corner_radius": "6px"},
            "vertical_spacing": "6px", "padding": "8px 10px 8px 10px",
            "header": {
                "title": _fs_md(f"**{lead}{len(watch_only)} 只暂观望** <font color='grey'>（{hint}）</font>"),
                "vertical_align": "center", "padding": "6px 8px 6px 8px",
                "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "color": "grey", "size": "16px 16px"},
                "icon_position": "right", "icon_expanded_angle": 180,
            },
            "elements": w_rows,
        })

    elements.append({"tag": "hr"})
    note_md = _fs_md("<font color='grey'>仅供参考，不构成投资建议。</font>")
    if app_url:
        elements.append({
            "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px",
            "columns": [
                _fs_col([note_md], 4, valign="center"),
                _fs_col([_fs_open_button("打开面板", app_url.rstrip("/") + footer_path)], 2, valign="center"),
            ],
        })
    else:
        elements.append(note_md)

    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True, "width_mode": "fill"},
        "header": {
            "title": {"tag": "plain_text", "content": hdr_title},
            "subtitle": {"tag": "plain_text", "content": hdr_sub},
            "text_tag_list": hdr_tags,
            "template": hdr_tpl,
        },
        "body": {"padding": "12px", "vertical_spacing": "10px", "elements": elements},
    }


def _build_feishu_summary_card(today: str, hhmm: str, *, hold_cnt: int, used_cost: float,
                               cap: float, eff_cap: float, sell_cnt: int,
                               regime_label: str, concl: str, app_url: str) -> dict[str, Any]:
    elements: list[dict[str, Any]] = [
        {
            "tag": "column_set", "flex_mode": "none", "background_style": "grey",
            "horizontal_spacing": "8px",
            "columns": [
                _fs_col([_fs_md(f"<font color='grey'>当前持仓</font>\n**{hold_cnt} 只**\n<font color='grey'>¥{used_cost:,.0f}</font>")], 1, padding="8px 10px"),
                _fs_col([_fs_md(f"<font color='grey'>仓位上限</font>\n**{eff_cap:g}%**\n<font color='grey'>¥{cap * eff_cap / 100:,.0f}</font>")], 1, padding="8px 10px"),
                _fs_col([_fs_md(f"<font color='grey'>今日提醒</font>\n**卖 {sell_cnt} · 买 0**\n<font color='grey'>无买点</font>")], 1, padding="8px 10px"),
            ],
        },
        _fs_md(f"<font color='grey'>大盘环境：</font>{_fs_esc(regime_label)}　<font color='grey'>总资金：</font>¥{cap:,.0f}"),
        _fs_md(f"<font color='grey'>今日结论：</font>{_fs_esc(concl)}"),
        {"tag": "hr"},
    ]
    note_md = _fs_md("<font color='grey'>以上仅供参考，不构成投资建议。</font>")
    if app_url:
        elements.append({
            "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px",
            "columns": [
                _fs_col([note_md], 4, valign="center"),
                _fs_col([_fs_open_button("打开面板", app_url.rstrip("/") + "/")], 2, valign="center"),
            ],
        })
    else:
        elements.append(note_md)
    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True, "width_mode": "fill"},
        "header": {
            "title": {"tag": "plain_text", "content": "今日无新增买点"},
            "subtitle": {"tag": "plain_text", "content": f"{today} · {hhmm}"},
            "text_tag_list": [{"tag": "text_tag", "text": {"tag": "plain_text", "content": "尾盘小结"}, "color": "neutral"}],
            "template": "grey",
        },
        "body": {"padding": "12px", "vertical_spacing": "10px", "elements": elements},
    }


def _dispatch_batch(events: list[dict[str, Any]], now: datetime, *,
                    regime: dict[str, Any] | None = None) -> dict[str, dict[str, dict[str, Any]]]:
    """将同一轮新事件按「卖出/止损」「自选买点」「全市场精选买点」合并推送。"""
    import notify
    if not events:
        return {}
    sells = [e for e in events if e["side"] == "sell"]
    watch_buys = [e for e in events if e["side"] == "buy" and e.get("group") != "market"]
    market_buys = [e for e in events if e["side"] == "buy" and e.get("group") == "market"]
    out: dict[str, dict[str, dict[str, Any]]] = {}
    hhmm = now.strftime("%H:%M")
    is_s4 = bool((regime or {}).get("is_s4"))

    for bucket, prefix, default_lv in (
        (sells, "持仓卖出/止损提醒", "danger"),
        (watch_buys, "自选突破观察", "buy"),
        (market_buys, "全市场突破观察", "warn" if is_s4 else "buy"),
    ):
        if not bucket:
            continue
        lv = default_lv
        if all(_is_watch_only_buy(e) for e in bucket):
            prefix, lv = "仅观察 · 不开仓", "info"
        if bucket is sells and all(e["kind"] == "stop_warn" for e in bucket):
            lv = "warn"
        phase_tag = "尾盘复核" if any(e["phase"] == "confirm" for e in bucket) else "盘中预警"
        title = f"[AIStock4A] {prefix}（{len(bucket)}只 · {phase_tag} {hhmm}）"
        head = ""
        if bucket is not sells and is_s4:
            r_sum = (regime or {}).get("summary") or "S4"
            head = f"> ⚠️ 当前大盘 **S4 下跌期**（{r_sum}），已按配置自动压低仓位上限，谨防假突破。\n\n"
        body = head + "\n\n".join(_format_event_line(e) for e in bucket)
        body += "\n\n> 以上基于盘中快照与量能折算，仅供参考，不构成投资建议。"
        app_url = notify.public_app_url()
        cards = _build_wecom_bucket_cards(
            bucket, hhmm, prefix, is_sell=(bucket is sells), is_s4=is_s4, app_url=app_url
        )
        fs_card = _build_feishu_batch_card(
            bucket, hhmm, prefix, is_sell=(bucket is sells), is_s4=is_s4, app_url=app_url
        )
        res = notify.send(title, body, level=lv, wecom_cards=cards, feishu_card=fs_card)
        for e in bucket:
            out[e["id"]] = res
    return out


_RETRY_UNTIL: dict[str, float] = {}


def _observe_breakouts(events, old, now, interval, quotes):
    """只保留本轮仍符合条件的候选。试扫不提交状态，午休、断流或跌回重计。"""
    state, ready = {}, []
    for event in events:
        if event["side"] != "buy":
            ready.append(event)
            continue
        q = quotes.get(event["code"]) or {}
        tick = integrity.fresh_tick(q, now)
        if not tick:
            continue
        key, ts = event["key"], tick.timestamp()
        prior = old.get(key)
        if (not prior or prior["pivot"] != event["ref_price"]
                or ts - prior["last"] > interval * 1.5 + 30
                or datetime.fromtimestamp(prior["last"], CN_TZ).hour < 12 <= tick.hour):
            prior = dict(first=ts, last=ts, samples=1, pivot=event["ref_price"])
        elif ts > prior["last"]:
            prior = dict(prior, last=ts, samples=prior["samples"] + 1)
        else:
            state[key] = prior
            continue
        state[key] = prior
        span = int(ts - prior["first"])
        if prior["samples"] >= 3 and span >= 300:
            event.update(observed_sec=span, samples=prior["samples"], quote_time=tick.isoformat())
            event["reason"] += (f"；{span//60} 分钟内 {prior['samples']} 次达标，"
                                f"累计量为50日均量 {event['actual_vol_ratio']:.2f} 倍。跌回关键位则突破失效")
            ready.append(event)
    return ready, state


def _price_conflicts(primary, secondary, now):
    """同一交易日且两源时间差不超过 5 秒才比较，错开时间的报价不可直接比较。"""
    other = integrity.fresh_quotes(secondary, now)
    conflicts = set()
    for code, q in integrity.fresh_quotes(primary, now).items():
        alt = other.get(code)
        if not alt or q.get("source") != "tencent" or alt.get("source") != "hithink":
            continue
        seconds = abs((integrity.fresh_tick(q, now) - integrity.fresh_tick(alt, now)).total_seconds())
        if seconds <= 5 and abs(q["price"] - alt["price"]) > max(.02, .01 * alt["price"]):
            conflicts.add(code)
    return conflicts


def scan_once(*, push: bool = True, force_session: bool = False,
              now: datetime | None = None, allow_hydrate: bool = True,
              include_market: bool = False) -> dict[str, Any]:
    """执行一次持仓 + 自选盘中买卖点巡检。

    push=False 时为纯试扫：返回当前命中的候选事件，不发送 Webhook、不修改 sent_keys。
    force_session=True 时允许在非交易时段按 confirm（scale=1.0）口径试看最新快照。
    """
    started = time.monotonic()
    n = (now or _now_cn())
    n = n.replace(tzinfo=CN_TZ) if n.tzinfo is None else n.astimezone(CN_TZ)

    def scan_clock():
        return n + timedelta(seconds=time.monotonic() - started)

    today = _today_cn(n)
    from scheduler.calendar import prev_trading_day, is_trading_day
    previous = prev_trading_day(n.date()).isoformat()
    is_open, elapsed, phase, phase_label = _is_open_session(n)
    if push and not is_trading_day(n.date()):
        return {"ok": True, "skipped": "holiday", "candidates": [], "new_count": 0}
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
    if td and str(cur_stops.get("date") or "")[:10] < td:
        cur_stops = stops_mod.load(current_trade_date=td) or {}
    cur_sd = cur_stops.get("date")
    stop_items = cur_stops.get("items") or {}
    # 大小写归一
    stop_items = {str(k).lower(): v for k, v in stop_items.items() if isinstance(v, dict)}
    warn_near = float(getattr(stops_mod, "WARN_NEAR", 3.0))

    cfg_st = alert_settings()
    regime = _market_regime()
    s2_sector_set = set(regime.get("s2_sectors") or [])
    mute_buys = bool(cfg_st["regime_cap_enabled"] and regime.get("is_s4") and cfg_st["s4_policy"] == "mute")
    held_count = len(hold_map)
    used_cost = sum(
        max(0.0, float(h.get("cost") or 0.0)) * max(0.0, float(h.get("quantity") or 0.0))
        for h in holdings if isinstance(h, dict)
    )
    want_market = (
        bool(include_market)
        and phase in ("alert", "confirm")
        and cfg_st["market_mode"] != "off"
        and not (cfg_st["market_mode"] == "confirm_only" and phase != "confirm")
        and not mute_buys
    )

    market_note = ""
    if is_open and (regime.get("date") != previous or not regime.get("stage")):
        mute_buys, want_market = True, False
        market_note = "大盘基准过期或阶段缺失，暂停突破推送"
    elif include_market and cfg_st["market_mode"] == "off":
        market_note = "全市场买点提醒已关闭"
    elif include_market and mute_buys:
        market_note = "大盘 S4 已设为暂停买点推送，已跳过买点扫描"

    all_codes = list(dict.fromkeys(list(hold_map.keys()) + list(watch_map.keys())))
    if not all_codes and not want_market:
        early_err = market_note if (is_open and market_note.startswith("大盘基准")) else ""
        return {"ok": True, "phase": phase, "phase_label": phase_label,
                "scanned": 0, "new_count": 0, "pushed": False, "delivered_count": 0,
                "market_pool_count": 0, "market_quoted_count": 0, "market_note": market_note,
                "coverage_ok": not bool(early_err), "error": early_err,
                "regime": regime, "candidates": []}

    quotes, sources = _fetch_quotes(all_codes) if all_codes else ({}, [])
    if is_open:
        quotes = integrity.fresh_quotes(quotes, scan_clock())
    event_quotes = dict(quotes)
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
        if is_open and qdate != today:
            continue
        price = float(q["price"])
        prev = float(q.get("prev") or 0.0)
        chg = round((price / prev - 1) * 100, 2) if prev > 0 else None
        nm = _name_of(code, q)

        st = stop_items.get(code) if cur_sd == previous else None
        if str(h.get("added_at") or "")[:10] == today and is_open:
            st = stops_mod.entry_stop(h, today)
        if not st or not _f(st.get("stop")):
            try:
                chart = chart_cache.get(code)
                if not chart or (chart.get("dates") or [None])[-1] != previous:
                    chart = None
                st = stops_mod.compute_one(code, h, chart)
            except Exception:
                st = None
        sp = _f((st or {}).get("stop"))
        exit_fired = f"{today}:{code}:stop_exit:once" in sent_set
        if sp and sp > 0:
            # 与 stops.py:150/177 口径保持一致：分母为现价，warn 判定 < WARN_NEAR（默认 3%）
            status, dist = stops_mod.risk(price, sp)
            rule = str((st or {}).get("rule") or "cost")
            rname = RULE_NAMES.get(rule, rule)
            if status == "exit":
                exit_fired = True
                candidates.append({
                    "id": uuid.uuid4().hex[:10],
                    "key": f"{today}:{code}:stop_exit:once",
                    "time": n.strftime("%H:%M:%S"),
                    "code": code, "name": nm,
                    "group": "holding", "group_label": "持仓",
                    "side": "sell", "kind": "stop_exit",
                    "label": f"触及{rname}止损线",
                    "phase": phase, "price": round(price, 2), "ref_price": round(sp, 2),
                    "chg": chg, "dist_pct": dist,
                    "cost": h.get("cost"), "quantity": h.get("quantity"),
                    "reason": f"触发 {rname}（{sp:.2f}），按纪律提示离场",
                })
            elif status == "warn" and phase in ("alert", "confirm") and not exit_fired:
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
                    "cost": h.get("cost"), "quantity": h.get("quantity"),
                    "reason": f"距持仓动态止损 {rname}（{sp:.2f}）仅 {dist:.2f}%，尚未触线",
                })

        # 放量破位卖点（09:45 后才检查，避免早盘量能折算放大噪音）
        if phase in ("alert", "confirm"):
            base = _get_baseline(code, today, nm, allow_fetch=allow_hydrate, chart_cache=chart_cache)
            if base and (not is_open or base.get("last_date") == previous) and base.get("pivot_low60") and base.get("vol_ma50", 0) > 0:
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
                        "label": "放量破位（尾盘复核）" if pb == "confirm" else "放量破位预警",
                        "phase": phase, "price": round(price, 2), "ref_price": round(low60, 2),
                        "chg": chg, "dist_pct": dist_l,
                        "cost": h.get("cost"), "quantity": h.get("quantity"),
                        "proj_vol_ratio": proj_vr,
                        "reason": f"跌破前 60 日最低收盘 {low60:.2f}，预估量比 {proj_vr:.2f}× ≥ {VOL_K}×",
                    })

    # 2. 自选：放量突破买点（09:45 后预警 + 14:35 尾盘复核）
    if phase in ("alert", "confirm") and not mute_buys:
        for code in watch_map:
            q = quotes.get(code)
            if not q or not q.get("price"):
                continue
            qdate = q.get("quote_date")
            if is_open and qdate != today:
                continue
            nm = _name_of(code, q)
            base = _get_baseline(code, today, nm, allow_fetch=allow_hydrate, chart_cache=chart_cache)
            if not base:
                continue
            if is_open and base.get("last_date") != previous:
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
                sizing = compute_position_sizing(
                    code, price, npv, atr,
                    settings=cfg_st, regime=regime, used_cost=used_cost, held_count=held_count,
                )
                candidates.append({
                    "id": uuid.uuid4().hex[:10],
                    "key": f"{today}:{code}:buy_breakout:{pb}",
                    "time": n.strftime("%H:%M:%S"),
                    "code": code, "name": nm,
                    "group": "watch", "group_label": "自选",
                    "side": "buy", "kind": "buy_breakout",
                    "label": f"放量突破 · 尾盘复核（{grade}档）" if pb == "confirm" else f"放量突破预警（{grade}档）",
                    "phase": phase, "price": round(price, 2), "ref_price": round(npv, 2),
                    "chg": chg, "dist_pct": dist,
                    "actual_vol_ratio": round(vol / vm, 3), "baseline_date": previous,
                    "proj_vol_ratio": proj_vr, "quality": quality, "grade": grade,
                    "stop": sizing.get("stop") or ref_stop, "sizing": sizing, "sub": base.get("sub"),
                    "reason": f"{base.get('sub')} 站上前 60 日高 {npv:.2f}，预估量比 {proj_vr:.2f}×",
                })

    if push:
        candidates, history = _observe_breakouts(candidates, hist_obj.get("watch_observations", {}),
                                                 scan_clock(), interval_sec(), quotes)
        hist_obj["watch_observations"] = history

    # 3. 全市场临界突破池（breakout_watch.json）：仅走腾讯批量快照，绝不回落同花顺备源
    market_pool_count = 0
    market_quoted_count = 0
    if want_market:
        bw_path = os.path.join(DATA_DIR, "snapshot", "breakout_watch.json")
        bw_items: list[dict] = []
        try:
            if os.path.isfile(bw_path):
                with open(bw_path, encoding="utf-8") as fh:
                    bw_obj = json.load(fh)
                if isinstance(bw_obj, dict) and isinstance(bw_obj.get("items"), list):
                    bw_items = bw_obj["items"]
        except (OSError, ValueError):
            bw_items = []
        # 剔除已在持仓或自选中的标的，避免重复提醒
        skip_codes = set(hold_map.keys()) | set(watch_map.keys())
        m_rows: list[dict] = []
        m_codes_need: list[str] = []
        for w in bw_items:
            if not isinstance(w, dict) or not w.get("code"):
                continue
            c = str(w["code"]).lower()
            if c in skip_codes:
                continue
            skip_codes.add(c)
            if w.get("sub") not in WATCH_SUBS:
                continue
            ld = str(w.get("last_date") or "")[:10]
            if is_open and ld != previous:
                continue
            m_rows.append(w)
            if c not in quotes:
                m_codes_need.append(c)
        market_pool_count = len(m_rows)
        m_quotes = dict(quotes)
        if m_codes_need:
            tx_m, tx_ok = _fetch_quotes_tencent_only(m_codes_need)
            if tx_ok:
                m_quotes.update(tx_m)
                if "tencent" not in sources:
                    sources.append("tencent")
            else:
                market_note = "全市场腾讯快照暂不可用，已跳过本轮（未消耗同花顺备源）"
        if is_open:
            m_quotes = integrity.fresh_quotes(m_quotes, scan_clock())
        event_quotes.update(m_quotes)
        allowed_grades = {"A"} if cfg_st["market_min_grade"] == "A" else {"A", "B"}
        m_hits: list[dict[str, Any]] = []
        for w in m_rows:
            c = str(w["code"]).lower()
            q = m_quotes.get(c)
            if not q or not q.get("price"):
                continue
            qdate = q.get("quote_date")
            if is_open and qdate != today:
                continue
            market_quoted_count += 1
            npv = _f(w.get("next_pivot"))
            vm_raw = _f(w.get("vol_ma50"))
            if not npv or npv <= 0 or not vm_raw or vm_raw <= 0:
                continue
            w_src = str(w.get("source") or "members").lower()
            vol_div = 100.0 if (c.startswith(_STAR_PREFIXES) and w_src not in ("hithink", "tushare")) else 1.0
            vm = vm_raw / vol_div
            if vm <= 0:
                continue
            price = float(q["price"])
            vol = _vol_to_lots(
                c, float(q.get("volume") or 0.0),
                price=price, amount_wan=float(q.get("amount") or 0.0),
                source=str(q.get("source") or "tencent").lower(),
            )
            proj_vr = round(vol * scale / vm, 2)
            if price > npv and proj_vr >= VOL_K:
                prev = float(q.get("prev") or w.get("close") or price)
                high = float(q.get("high") or price)
                low = float(q.get("low") or price)
                chg = round((price / prev - 1) * 100, 2) if prev > 0 else None
                dist = round((price / npv - 1) * 100, 2)
                quality, _ = _estimate_quality(w, price, high, low, prev, proj_vr)
                grade = grade_of(quality)
                if grade not in allowed_grades:
                    continue
                atr = float(_f(w.get("atr20")) or 0.0)
                nm = str(q.get("name") or "").strip() or str(w.get("name") or c)
                ind = str(w.get("industry") or "")
                pb = "confirm" if phase == "confirm" else "alert"
                sizing = compute_position_sizing(
                    c, price, npv, atr,
                    settings=cfg_st, regime=regime, used_cost=used_cost, held_count=held_count,
                )
                m_hits.append({
                    "id": uuid.uuid4().hex[:10],
                    "key": f"{today}:{c}:market_breakout:{pb}",
                    "time": n.strftime("%H:%M:%S"),
                    "code": c, "name": nm,
                    "group": "market", "group_label": f"全市场{grade}档",
                    "side": "buy", "kind": "market_breakout",
                    "label": f"放量突破 · 尾盘复核（{grade}档）" if pb == "confirm" else f"放量突破预警（{grade}档）",
                    "phase": phase, "price": round(price, 2), "ref_price": round(npv, 2),
                    "chg": chg, "dist_pct": dist,
                    "actual_vol_ratio": round(vol / vm, 3), "baseline_date": previous,
                    "proj_vol_ratio": proj_vr, "quality": quality, "grade": grade,
                    "stop": sizing.get("stop"), "sizing": sizing, "sub": w.get("sub"),
                    "industry": ind, "s2_industry": bool(ind and ind in s2_sector_set),
                    "reason": f"{w.get('sub')} 站上前 60 日高 {npv:.2f}，预估量比 {proj_vr:.2f}×",
                })
        if push:
            m_hits, history = _observe_breakouts(m_hits, hist_obj.get("market_observations", {}),
                                                  scan_clock(), cfg_st["market_interval_sec"], m_quotes)
            hist_obj["market_observations"] = history
        # 按预估质量分、量比倒序并套用每日去重上限（已预警过的标的在尾盘复核时不受新额度拦截）
        m_hits.sort(key=lambda e: (-(e.get("quality") or 0), -(e.get("proj_vol_ratio") or 0), e["code"]))
        used_m_codes: set[str] = set()
        for sk in sent_set:
            parts_k = sk.split(":")
            if len(parts_k) == 4 and parts_k[0] == today and parts_k[2] == "market_breakout":
                used_m_codes.add(parts_k[1])
        cap = int(cfg_st["market_daily_cap"])
        added_new_m = 0
        for ev in m_hits:
            if ev["code"] in used_m_codes or (len(used_m_codes) + added_new_m < cap):
                candidates.append(ev)
                if ev["code"] not in used_m_codes:
                    added_new_m += 1

    if push:
        _save_history(hist_obj)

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

    conflicts = set()
    if is_open and push and new_events:
        codes = sorted({e["code"] for e in new_events
                        if (event_quotes.get(e["code"]) or {}).get("source") == "tencent"})
        if codes:
            try:
                from datasource import hithink
                if hithink.available():
                    check = hithink.snapshots(codes)
                    conflicts = _price_conflicts(event_quotes, check, scan_clock())
            except Exception as exc:
                print("[雷达] 补充比价不可用", type(exc).__name__)
    if is_open:
        checked = scan_clock()
        valid = integrity.fresh_quotes(event_quotes, checked)
        for code in conflicts:
            valid.pop(code, None)
        for ev in candidates:
            q = valid.get(ev["code"])
            if q:
                tick = integrity.fresh_tick(q, checked)
                ev.update(quote_time=tick.isoformat(), quote_source=q.get("source"),
                          quote_age_sec=round((checked - tick).total_seconds(), 1))
        candidates = [e for e in candidates if e["code"] in valid]
        new_events = [e for e in new_events if e["code"] in valid and _is_open_session(checked)[0]]

    delivered_map: dict[str, dict[str, dict[str, Any]]] = {}
    delivered_ok_count = 0
    fail_reasons: list[str] = []
    push_reason = ""
    if push and new_events:
        import notify
        if notify.configured_channels():
            delivered_map = _dispatch_batch(new_events, n, regime=regime)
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

    personal_quoted_count = sum(
        1 for c in all_codes
        if (quotes.get(c) or {}).get("price")
        and (not is_open or (quotes.get(c) or {}).get("quote_date") == today)
    )
    personal_ok = _is_coverage_sufficient(personal_quoted_count, len(all_codes))
    market_ok = (not want_market) or (
        market_pool_count > 0 and _is_coverage_sufficient(market_quoted_count, market_pool_count)
    )
    coverage_ok = personal_ok and market_ok

    error = ""
    if conflicts:
        error = f"{len(conflicts)} 只股票双源报价冲突，暂停本轮对应信号，下一轮复核"
    elif all_codes and personal_quoted_count == 0:
        error = "无有效实时行情（缺失、过期或时间戳异常）"
    elif all_codes and not personal_ok:
        pct = personal_quoted_count * 100.0 / len(all_codes)
        error = f"持仓/自选实时行情覆盖不足（{personal_quoted_count}/{len(all_codes)}，{pct:.0f}%），数据不足无法判断"
    elif want_market and market_quoted_count == 0:
        error = market_note or "雷达池为空或无有效时间戳，暂停本轮判断"
    elif want_market and not market_ok:
        pct = market_quoted_count * 100.0 / market_pool_count
        error = f"全市场实时行情覆盖不足（{market_quoted_count}/{market_pool_count}，{pct:.0f}%），数据不足无法判断"
    elif is_open and market_note.startswith("大盘基准"):
        error = market_note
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
        "quoted_count": personal_quoted_count,
        "market_pool_count": market_pool_count,
        "market_quoted_count": market_quoted_count,
        "coverage_ok": coverage_ok,
        "market_note": market_note,
        "regime": regime,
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
        self._last_market_scan_ts = 0.0
        self._last_phase = ""
        self._confirm_scanned_day = ""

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

    def run_now(self, *, push: bool = False, force_session: bool = True,
                include_market: bool = False) -> dict[str, Any]:
        with self._scan_lock:
            res = scan_once(push=push, force_session=force_session, include_market=include_market)
            if not res.get("skipped"):
                self.last_scan_at = res.get("scanned_at") or _now_cn().strftime("%Y-%m-%d %H:%M:%S")
                self.last_new_count = int(res.get("new_count") or 0)
                self.scan_count += 1
                if res.get("error"):
                    self.last_error = res["error"]
                elif res.get("quoted_count") or res.get("market_quoted_count"):
                    self.last_error = None
            return res

    def _maybe_send_daily_summary(self, now: datetime, cfg_st: dict[str, Any]) -> None:
        """14:40 后若当日尚无买点提醒，发一条简明尾盘观望小结（每日最多 1 次）。"""
        if not cfg_st.get("daily_summary_enabled", True):
            return
        t = now.timetz().replace(tzinfo=None)
        if t < _time(14, 40) or t > _time(15, 0):
            return
        today = _today_cn(now)
        if self._confirm_scanned_day != today:
            return
        hist_obj = load_history(today)
        sent_set = set(hist_obj.get("sent_keys") or [])
        skey = f"{today}:__summary__:daily:once"
        if skey in sent_set or time.time() < _RETRY_UNTIL.get(skey, 0.0):
            return
        has_buy = any(
            sk.startswith(f"{today}:") and (":buy_breakout:" in sk or ":market_breakout:" in sk)
            for sk in sent_set
        )
        if has_buy:
            return
        import notify
        if not notify.configured_channels():
            return
        import store as hold_store
        holdings = hold_store.load() or []
        used_cost = sum(max(0.0, float(h.get("cost") or 0.0)) * max(0.0, float(h.get("quantity") or 0.0))
                        for h in holdings if isinstance(h, dict))
        sell_cnt = sum(1 for sk in sent_set if sk.startswith(f"{today}:") and (":stop_" in sk or ":sell_" in sk))
        regime = _market_regime()
        cap = float(cfg_st.get("capital") or 50000.0)
        eff_cap = 0.0 if (cfg_st["regime_cap_enabled"] and regime.get("is_s4") and cfg_st["s4_policy"] in ("observe", "mute")) else (
            min(10.0, float(regime.get("cap_pct") or 10.0)) if (cfg_st["regime_cap_enabled"] and regime.get("is_s4")) else (
                float(regime.get("cap_pct") or 50.0) if cfg_st["regime_cap_enabled"] else 100.0
            )
        )
        muted = bool(cfg_st["regime_cap_enabled"] and regime.get("is_s4") and cfg_st["s4_policy"] == "mute")
        concl = (
            f"当前大盘 S4 已按配置暂停新增买点推送，建议继续{'空仓' if not holdings else '持有'}观望，无需操作。"
            if muted else
            f"今日无符合条件的新增买点，建议继续{'空仓' if not holdings else '持有'}观望，无需操作。"
        )
        hhmm = now.strftime("%H:%M")
        title = f"[AIStock4A] 尾盘巡检小结（{today} {hhmm}）"
        body = (
            f"- **大盘阶段**：{regime['label']}（{regime['summary']}） | 建议总仓位上限 `{eff_cap:g}%`（约 `{cap * eff_cap / 100:,.0f}` 元）\n"
            f"- **当前持仓**：`{len(holdings)}` 只（成本约 `{used_cost:,.0f}` 元 / 总资金 `{cap:,.0f}` 元）\n"
            f"- **今日提醒**：卖出/止损 `{sell_cnt}` 条，买点 `0` 条\n"
            f"- **结论**：{concl}\n\n"
            f"> 以上仅供参考，不构成投资建议。"
        )
        app_url = notify.public_app_url()
        ca, jl = _card_link(app_url, "/")
        sum_card: dict[str, Any] = {
            "card_type": "text_notice",
            "source": {"desc": f"尾盘小结 · {hhmm}", "desc_color": 0},
            "main_title": {"title": "今日无新增买点", "desc": f"{today} · 仅供参考"},
            "emphasis_content": {"title": f"持仓 {len(holdings)} 只", "desc": f"成本约 ¥{used_cost:,.0f}"},
            "quote_area": {"type": 0, "title": "今日结论", "quote_text": concl},
            "horizontal_content_list": [
                {"keyname": "大盘环境", "value": str(regime.get("label") or "未知")},
                {"keyname": "总资金", "value": f"¥{cap:,.0f}"},
                {"keyname": "仓位上限", "value": f"{eff_cap:g}%（约 ¥{cap * eff_cap / 100:,.0f}）"},
                {"keyname": "今日提醒", "value": f"卖出/止损 {sell_cnt} 条 · 买点 0 条"},
            ],
            "card_action": ca,
        }
        if jl:
            sum_card["jump_list"] = jl
        fs_sum = _build_feishu_summary_card(
            today, hhmm, hold_cnt=len(holdings), used_cost=used_cost,
            cap=cap, eff_cap=eff_cap, sell_cnt=sell_cnt,
            regime_label=str(regime.get("label") or "未知"),
            concl=concl, app_url=app_url,
        )
        res = notify.send(title, body, level="info", wecom_cards=[sum_card], feishu_card=fs_sum)
        if any(r.get("ok") for r in res.values()):
            _RETRY_UNTIL.pop(skey, None)
            sent_set.add(skey)
            hist_obj["sent_keys"] = sorted(sent_set)
            hist_obj["updated_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
            hist_obj["items"].insert(0, {
                "id": uuid.uuid4().hex[:10], "key": skey,
                "time": now.strftime("%H:%M:%S"),
                "code": "SUMMARY", "name": "尾盘小结",
                "group": "summary", "group_label": "小结",
                "side": "info", "kind": "daily_summary",
                "label": f"无买点 · {regime['label']}",
                "price": "—", "ref_price": "—",
            })
            hist_obj["items"] = hist_obj["items"][:200]
            _save_history(hist_obj)
        else:
            _RETRY_UNTIL[skey] = time.time() + RETRY_BACKOFF_SEC

    def _loop(self) -> None:
        if self._wake.wait(5.0):
            self._wake.clear()
        if self._stop.is_set():
            return
        import notify
        while not self._stop.is_set():
            try:
                cfg_st = alert_settings()
                if not cfg_st["enabled"]:
                    if not self._set_state("paused", "已在配置中关闭"):
                        break
                elif not notify.configured_channels():
                    if not self._set_state("standby", "未配置 Webhook，保存后自动生效"):
                        break
                else:
                    now = _now_cn()
                    is_open, _, phase, label = _is_open_session(now)
                    if not is_open:
                        if not self._set_state("sleeping", f"{label}，等待开盘"):
                            break
                    else:
                        if not self._set_state("running", f"{label} · 巡检中"):
                            break
                        now_ts = time.time()
                        # 14:35 刚切入 confirm 阶段时立即执行一次全市场确认扫描，不再多等 3 分钟
                        if phase == "confirm" and self._last_phase != "confirm":
                            self._last_market_scan_ts = 0.0
                        self._last_phase = phase
                        due_market = (
                            cfg_st["market_mode"] != "off"
                            and phase in ("alert", "confirm")
                            and not (cfg_st["market_mode"] == "confirm_only" and phase != "confirm")
                            and (now_ts - self._last_market_scan_ts >= float(cfg_st["market_interval_sec"]))
                        )
                        with self._scan_lock:
                            res = scan_once(push=True, force_session=False, now=now, include_market=due_market)
                            if due_market:
                                self._last_market_scan_ts = now_ts
                            if phase == "confirm" and not res.get("error"):
                                reg_r = res.get("regime") or {}
                                mute_c = bool(cfg_st["regime_cap_enabled"] and reg_r.get("is_s4") and cfg_st["s4_policy"] == "mute")
                                if due_market or cfg_st["market_mode"] == "off" or mute_c:
                                    self._confirm_scanned_day = _today_cn(now)
                                self._maybe_send_daily_summary(now, cfg_st)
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
        cfg_st = alert_settings()
        return {
            "enabled": cfg_st["enabled"],
            "interval_sec": cfg_st["interval_sec"],
            "settings": cfg_st,
            "regime": _market_regime(),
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
    "is_enabled", "interval_sec", "alert_settings", "compute_position_sizing",
    "load_history", "scan_once", "get_monitor",
]
