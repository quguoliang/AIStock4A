"""盘中实时突破雷达（两段式：前晚预筛临界池 + 盘中轻量快照扫描）。

原理：
  1. build_watch_pool()（盘后）：从 members 快照（缺失时回退 charts + 自选/持仓）
     挑出处于 S1末 / S2 家族且距前 60 日最高收盘 next_pivot 在 -10% 以内的标的，
     落盘 data/snapshot/breakout_watch.json。
  2. scan_live()（盘中）：仅拉腾讯快照（同花顺作备源），按已开盘分钟数折算预估全天量，
     结合 engines/pivot.py 同口径六维质量分现场判定：
       · triggered        现价 > next_pivot 且 预估量 ≥ 1.3 × MA50(量)
       · breakout_low_vol 现价 > next_pivot 但量能暂不足 1.3×
       · near             距 next_pivot ∈ [-3%, 0%] 且预估量 ≥ 1.0×
     同时分时段标注：
       · confirm（14:35–15:00 或收盘后）：尾盘确认（假突破最少，最贴近日线口径）
       · alert  （09:45–14:35）         ：盘中预警（防早盘脉冲回落）
       · early  （09:30–09:45）         ：早盘波动期（成交量折算噪音大）
       · closed （其余时段）             ：非交易时段（按最近快照试看）
     若同花顺可用，顺带批量附上当日异动解读、关键词与热股榜排名。
     同时顺带扫描当前持仓是否跌破 stops.json 动态止损线（stop_alerts）。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, time as _time, timedelta, timezone
from typing import Any

from data_paths import DATA_DIR
from engines.pivot import ATR_STOP_K, LOOKBACK, VOL_K, VOL_WIN, grade_of

CN_TZ = timezone(timedelta(hours=8))
SNAP = os.path.join(DATA_DIR, "snapshot")
MEMBERS = os.path.join(SNAP, "members")
CHARTS = os.path.join(SNAP, "charts")
WATCH_FILE = os.path.join(SNAP, "breakout_watch.json")
WATCH_SUBS = {"S1末", "S1末临界", "S2尝试", "S2突破", "S2发展", "S2回调", "S2标准"}


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _f(v) -> float | None:
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        x = float(v)
        return x if x == x and abs(x) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _session_clock(now: datetime | None = None) -> tuple[int, str, str]:
    """返回 (已开盘分钟数 0..240, phase, phase_label)。"""
    n = now or datetime.now(CN_TZ)
    if n.tzinfo is None:
        n = n.replace(tzinfo=CN_TZ)
    else:
        n = n.astimezone(CN_TZ)
    is_td = n.weekday() < 5
    try:
        from scheduler import calendar as _cal
        is_td = bool(_cal.is_trading_day(n.date()))
    except Exception:
        pass
    if not is_td:
        return 240, "closed", "休市"
    t = n.timetz().replace(tzinfo=None)
    if t < _time(9, 30):
        return 0, "closed", "盘前"
    if t <= _time(11, 30):
        elapsed = (t.hour - 9) * 60 + (t.minute - 30)
    elif t < _time(13, 0):
        elapsed = 120
    elif t <= _time(15, 0):
        elapsed = 120 + (t.hour - 13) * 60 + t.minute
    else:
        elapsed = 240
    if t < _time(9, 45):
        return elapsed, "early", "早盘波动期（仅供参考）"
    if t < _time(14, 35):
        return elapsed, "alert", "盘中预警（防尾盘回落）"
    if t <= _time(15, 0):
        return elapsed, "confirm", "尾盘复核（尚未收盘）"
    return 240, "closed", "盘后（按收盘快照）"


def _row_from_chart(code: str, chart: dict, name_hint: str = "") -> dict | None:
    """从 snapshot/charts/{code}.json 提取临界池条目（members 缺失时的兜底）。"""
    dates = chart.get("dates") or []
    bars = chart.get("bars") or []      # [open, close, low, high]
    vols = chart.get("volumes") or []
    last = chart.get("last") or {}
    if len(bars) < LOOKBACK or len(vols) < VOL_WIN:
        return None
    sub = last.get("sub") or ""
    if sub not in WATCH_SUBS:
        return None
    closes = [float(b[1]) for b in bars]
    highs = [float(b[3]) for b in bars]
    lows = [float(b[2]) for b in bars]
    next_pv = round(max(closes[-LOOKBACK:]), 2)
    low60 = round(min(closes[-LOOKBACK:]), 2)
    close = closes[-1]
    if not next_pv or close <= 0:
        return None
    vol_ma50 = round(sum(float(v[0] if isinstance(v, list) else (v or 0))
                         for v in vols[-VOL_WIN:]) / VOL_WIN, 2)
    trs = []
    for k in range(len(bars) - 20, len(bars)):
        if k >= 1:
            trs.append(max(highs[k] - lows[k], abs(highs[k] - closes[k - 1]), abs(lows[k] - closes[k - 1])))
    atr20 = round(sum(trs) / len(trs), 3) if trs else 0.0
    hi52 = round(max(closes[-250:]), 2)
    ma60 = _f((chart.get("ma60") or [None])[-1])
    ma30 = _f((chart.get("ma30") or [None])[-1])
    ma120 = _f((chart.get("ma120") or [None])[-1])
    base_score = 10.0
    if ma60 and ma60 > 0:
        seg_c, seg_h, seg_l = closes[-LOOKBACK:], highs[-LOOKBACK:], lows[-LOOKBACK:]
        amp = (max(seg_h) - min(seg_l)) / (sum(seg_c) / len(seg_c))
        amp_s = _clamp((0.30 - amp) / 0.30) * 20
        flat_s = sum(1 for x in seg_c if abs(x / ma60 - 1) <= 0.08) / len(seg_c) * 20
        base_score = round(amp_s * 0.6 + flat_s * 0.4, 2)
    struct_score = 0.0
    if ma30 and ma60 and ma30 > ma60:
        struct_score += 4
    if ma60 and ma120 and ma60 > ma120:
        struct_score += 3
    if ma120 and close > ma120:
        struct_score += 2
    if (_f(last.get("slope_5w")) or 0) > 0:
        struct_score += 1
    return {
        "code": code,
        "name": chart.get("name") or name_hint or code,
        "sub": sub,
        "stage": last.get("stage") or (2 if sub.startswith("S2") else 1),
        "close": round(close, 2),
        "next_pivot": next_pv,
        "pivot_low60": low60,
        "dist_pct": round((close / next_pv - 1) * 100, 2),
        "vol_ma50": vol_ma50,
        "atr20": atr20,
        "hi52": hi52,
        "rs60": _f(last.get("rs60")) or 0.0,
        "base_score": base_score,
        "struct_score": round(struct_score, 1),
        "industry": "",
        "last_date": dates[-1] if dates else None,
        "source": "chart",
    }


def build_watch_pool(by_code: dict[str, dict] | None = None, as_of: str | None = None,
                     min_dist_pct: float = -10.0, max_items: int = 800) -> dict:
    """生成盘中临界突破候选池并落盘 data/snapshot/breakout_watch.json。"""
    if by_code is None:
        by_code = {}
        if os.path.isdir(MEMBERS):
            for fn in sorted(os.listdir(MEMBERS)):
                if not (fn.startswith("pt") and fn.endswith(".json")):
                    continue
                try:
                    with open(os.path.join(MEMBERS, fn), encoding="utf-8") as fh:
                        d = json.load(fh)
                except Exception:
                    continue
                ind = d.get("name") or fn[:-5]
                if d.get("as_of") and (not as_of or d["as_of"] > as_of):
                    as_of = d["as_of"]
                for m in d.get("members") or []:
                    c = m.get("code")
                    if c and c not in by_code:
                        by_code[c] = dict(m, industry=m.get("industry") or ind)

    items: list[dict] = []
    seen: set[str] = set()
    for code, m in by_code.items():
        sub = m.get("sub") or ""
        npv = _f(m.get("next_pivot"))
        cl = _f(m.get("close"))
        vm = _f(m.get("vol_ma50"))
        if sub not in WATCH_SUBS or not npv or not cl or not vm or vm <= 0:
            continue
        dist = round((cl / npv - 1) * 100, 2)
        if dist < min_dist_pct:
            continue
        items.append({
            "code": code,
            "name": m.get("name") or code,
            "sub": sub,
            "stage": m.get("stage") or (2 if sub.startswith("S2") else 1),
            "close": round(cl, 2),
            "next_pivot": round(npv, 2),
            "pivot_low60": round(_pl, 2) if (_pl := _f(m.get("pivot_low60"))) is not None else None,
            "dist_pct": dist,
            "vol_ma50": round(vm, 2),
            "atr20": round(_f(m.get("atr20")) or 0.0, 3),
            "hi52": round(_f(m.get("hi52")) or npv, 2),
            "rs60": round(_f(m.get("rs60")) or 0.0, 2),
            "base_score": round(_bs, 2) if (_bs := _f(m.get("base_score"))) is not None else 10.0,
            "struct_score": round(_ss, 1) if (_ss := _f(m.get("struct_score"))) is not None else 5.0,
            "industry": (m.get("industries") or [m.get("industry") or ""])[0],
            "last_date": m.get("last_date"),
            "source": "members",
        })
        seen.add(code)

    # 补充自选/持仓（即使尚未出现在 members 或旧 members 缺少 next_pivot）
    if os.path.isdir(CHARTS):
        extra_codes: list[tuple[str, str]] = []
        if not items:
            for fn in os.listdir(CHARTS):
                if fn.endswith(".json") and not fn.startswith(("pt", "sh000", "sz399", "bj899")):
                    extra_codes.append((fn[:-5], ""))
        else:
            try:
                from config import universe
                extra_codes.extend(universe.watch_items())
                for hc in universe.hold_codes():
                    extra_codes.append((hc, ""))
            except Exception:
                pass
        for c, nm in extra_codes:
            if c in seen:
                continue
            cp = os.path.join(CHARTS, f"{c}.json")
            if not os.path.isfile(cp):
                continue
            try:
                with open(cp, encoding="utf-8") as fh:
                    ch = json.load(fh)
                row = _row_from_chart(c, ch, nm)
                if row and row["dist_pct"] >= min_dist_pct:
                    items.append(row)
                    seen.add(c)
                    if row.get("last_date") and (not as_of or row["last_date"] > as_of):
                        as_of = row["last_date"]
            except Exception:
                continue

    items = [r for r in items if as_of and r.get("last_date") == as_of]
    # 越接近关键点越靠前
    items.sort(key=lambda x: (-x["dist_pct"], -(x.get("rs60") or 0)))
    items = items[:max_items]
    payload = {
        "as_of": as_of,
        "generated_at": datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "min_dist_pct": min_dist_pct,
        "count": len(items),
        "items": items,
    }
    os.makedirs(SNAP, exist_ok=True)
    tmp = WATCH_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, WATCH_FILE)
    return payload


def _load_watch() -> dict:
    if os.path.isfile(WATCH_FILE):
        try:
            with open(WATCH_FILE, encoding="utf-8") as fh:
                d = json.load(fh)
            if isinstance(d, dict) and isinstance(d.get("items"), list):
                return d
        except Exception:
            pass
    return build_watch_pool()


def _estimate_quality(w: dict, price: float, high: float, low: float,
                      prev: float, proj_vr: float) -> tuple[int, dict]:
    rng = max(high - low, 1e-9)
    close_pos = _clamp((price - low) / rng) * 20
    if proj_vr <= 1.0:
        vol_score = 0.0
    elif proj_vr <= VOL_K:
        vol_score = (proj_vr - 1.0) / (VOL_K - 1.0) * 10
    else:
        vol_score = 10 + _clamp((proj_vr - VOL_K) / 0.7) * 10
    base_score = float(w["base_score"]) if w.get("base_score") is not None else 10.0
    chg = (price / prev - 1) * 100 if prev > 0 else 0.0
    rs60 = float(w.get("rs60") or 0.0)
    heat_score = _clamp(chg / 5.0) * 10 + _clamp(rs60 / 15.0) * 10
    struct_score = float(w["struct_score"]) if w.get("struct_score") is not None else 5.0
    hi52 = max(float(w.get("hi52") or price), price)
    dist52 = (price / hi52 - 1) * 100
    atr = float(w.get("atr20") or 0.0)
    atr_ratio = atr / price if price > 0 else 0.0
    risk = 5 * (1 - min(abs(dist52), 40) / 40) + 5 * (1 - min(atr_ratio, 0.08) / 0.08)
    total = close_pos + vol_score + base_score + heat_score + struct_score + risk
    return round(total), {
        "close_pos": round(close_pos, 1), "vol": round(vol_score, 1),
        "base": round(base_score, 1), "heat": round(heat_score, 1),
        "struct": round(struct_score, 1), "risk": round(risk, 1),
    }


def scan_live(*, include_near: bool = True, enrich_hithink: bool = True,
              max_dist_near: float = -3.0, rebuild: bool = False) -> dict[str, Any]:
    """实时扫描临界候选池与持仓动态止损。"""
    watch = build_watch_pool() if rebuild else _load_watch()
    import integrity
    day = integrity.expected_day()
    today = datetime.now(CN_TZ).date().isoformat()
    w_items = [r for r in (watch.get("items") or []) if r.get("last_date") == day]
    elapsed, phase, phase_label = _session_clock()

    # 收集持仓（顺带检查盘中止损）
    hold_codes: list[str] = []
    stop_items: dict[str, dict] = {}
    hold_names: dict[str, str] = {}
    try:
        import store
        import stops as stops_mod
        holdings = store.load() or []
        for h in holdings:
            c = h.get("code")
            if c:
                hold_codes.append(c)
                hold_names[c] = h.get("name") or c
        stops = stops_mod.load() or {}
        stop_items = dict(stops.get("items", {})) if stops.get("date") == day else {}
        for h in holdings:
            c = h["code"]
            if c not in stop_items or (str(h.get("added_at") or "")[:10] == today and day != today):
                stop_items[c] = stops_mod.entry_stop(h, today) or {}
    except Exception:
        pass

    all_codes = list(dict.fromkeys([w["code"] for w in w_items] + hold_codes))
    quotes: dict[str, dict] = {}
    used_sources: list[str] = []
    if all_codes:
        try:
            from datasource.tencent import TencentSource
            tx = TencentSource().snapshots(all_codes) or {}
            if tx:
                quotes.update(tx)
                used_sources.append("tencent")
        except Exception:
            pass
        missing = [c for c in all_codes if not (quotes.get(c) or {}).get("price")]
        if missing:
            try:
                from datasource import hithink
                if hithink.available():
                    ht = hithink.snapshots(missing) or {}
                    if ht:
                        quotes.update(ht)
                        used_sources.append("hithink")
            except Exception:
                pass

    now = datetime.now(CN_TZ)
    if phase != "closed" and not (_time(11, 30) < now.time() < _time(13, 0)):
        quotes = integrity.fresh_quotes(quotes, now)
    else:
        quotes = {c: q for c, q in quotes.items() if q.get("quote_date") == today}
    return evaluate_quotes(watch.get("as_of"), w_items, quotes, clock=(elapsed, phase, phase_label),
                           hold_names=hold_names, stop_items=stop_items, hold_codes=hold_codes,
                           used_sources=used_sources, include_near=include_near,
                           max_dist_near=max_dist_near, enrich_hithink=enrich_hithink)


def evaluate_quotes(watch_date, w_items, quotes, *, clock, hold_names, stop_items, hold_codes,
                    used_sources, include_near=True, max_dist_near=-3.0, enrich_hithink=False):
    """复用同一套雷达计算，允许手动刷新传入只读快照，跳过建池和重算止损。"""
    import stops as stops_mod
    elapsed, phase, phase_label = clock
    scale = 1.0 if (phase == "closed" or elapsed <= 0 or elapsed >= 240) else 240.0 / max(15.0, float(elapsed))
    results: list[dict] = []
    counts = {"triggered": 0, "breakout_low_vol": 0, "near": 0}
    for w in w_items:
        code = w["code"]
        q = quotes.get(code)
        if not q or not q.get("price"):
            continue
        price = float(q["price"])
        prev = float(q.get("prev") or w.get("close") or price)
        high = float(q.get("high") or price)
        low = float(q.get("low") or price)
        from engines.intraday_alert import _vol_to_lots
        vol = _vol_to_lots(code, float(q.get("volume") or 0), price=price,
                           amount_wan=float(q.get("amount") or 0), source=q.get("source") or "tencent")
        npv = float(w["next_pivot"])
        vm = float(w["vol_ma50"])
        if code.startswith(("sh688", "sh689")) and w.get("source") not in ("hithink", "tushare"):
            vm /= 100
        if npv <= 0 or vm <= 0:
            continue
        dist_pct = round((price / npv - 1) * 100, 2)
        proj_vol = vol * scale
        proj_vr = round(proj_vol / vm, 2)
        if price > npv and proj_vr >= VOL_K:
            kind = "triggered"
        elif price > npv:
            kind = "breakout_low_vol"
        elif include_near and dist_pct >= max_dist_near and proj_vr >= 1.0:
            kind = "near"
        else:
            continue
        counts[kind] += 1
        quality, detail = _estimate_quality(w, price, high, low, prev, proj_vr)
        atr = float(w.get("atr20") or 0.0)
        results.append({
            "code": code,
            "name": w.get("name") or q.get("name") or code,
            "industry": w.get("industry") or "",
            "sub": w.get("sub") or "",
            "stage": w.get("stage"),
            "kind": kind,
            "kind_label": {"triggered": "突破观察", "breakout_low_vol": "缩量突破", "near": "临近突破"}[kind],
            "phase": phase,
            "price": round(price, 2),
            "prev": round(prev, 2),
            "chg": round((price / prev - 1) * 100, 2) if prev else None,
            "pivot": round(npv, 2),
            "dist_pct": dist_pct,
            "stop": round(npv - ATR_STOP_K * atr, 2) if atr else None,
            "vol_ratio": _f(q.get("vol_ratio")),
            "actual_vol_ratio": round(vol / vm, 3),
            "proj_vol_ratio": proj_vr,
            "quality": quality,
            "grade": grade_of(quality),
            "detail": detail,
            "quote_source": q.get("source") or "tencent",
            "quote_date": q.get("quote_date"),
        })

    order = {"triggered": 0, "breakout_low_vol": 1, "near": 2}
    results.sort(key=lambda r: (order[r["kind"]], -(r.get("quality") or 0), -r["dist_pct"]))

    # 同花顺附加：异动解读 + 热股榜排名（仅对命中的前 50 只查一次）
    if enrich_hithink and results:
        try:
            from datasource import hithink
            if hithink.available():
                top_codes = [r["code"] for r in results[:50]]
                amap = hithink.anomaly_analysis(top_codes) or {}
                hmap = {h["code"]: h["rank"] for h in (hithink.hot_stock_list("day", 100) or []) if h.get("code")}
                for r in results:
                    c = r["code"]
                    if c in amap:
                        r["anomaly_tag"] = amap[c].get("tag")
                        r["anomaly_keywords"] = amap[c].get("keywords") or []
                        r["anomaly_text"] = (amap[c].get("content") or "")[:140]
                    if c in hmap:
                        r["hot_rank"] = hmap[c]
        except Exception:
            pass

    # 盘中持仓止损预警
    stop_alerts: list[dict] = []
    for c in hold_codes:
        q = quotes.get(c)
        st = stop_items.get(c) or {}
        sp = _f(st.get("stop"))
        if not q or not q.get("price") or not sp or sp <= 0:
            continue
        p = float(q["price"])
        status, dist = stops_mod.risk(p, sp)
        if status != "hold":
            stop_alerts.append({
                "code": c, "name": hold_names.get(c) or c,
                "price": round(p, 2), "stop": round(sp, 2),
                "dist_pct": dist,
                "status": status,
                "rule": st.get("rule"),
            })
    stop_alerts.sort(key=lambda x: x["dist_pct"])

    return {
        "generated_at": datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "phase": phase,
        "phase_label": phase_label,
        "elapsed_min": elapsed,
        "vol_scale": round(scale, 2),
        "watch_date": watch_date,
        "watch_count": len(w_items),
        "quoted_count": len(quotes),
        "sources": used_sources,
        "counts": counts,
        "items": results,
        "stop_alerts": stop_alerts,
    }


__all__ = ["WATCH_FILE", "build_watch_pool", "scan_live"]
