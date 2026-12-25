"""手动同步的时段选择和只读盘中报价。无落盘、推送或交易入口。"""
from datetime import datetime
import os
import time

import integrity
from config.universe import INDEX_META
from scheduler.calendar import CN_TZ, session_state


def window(now=None):
    now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
    phase = session_state(now)
    if phase == "盘中" and now.hour >= 15:
        phase = "盘后"
    if phase == "盘中":
        mode, hint = "live", "只刷新指数、持仓、自选和雷达。日线与阶段沿用收盘数据，全量同步和完整 EOD 收盘后开放。"
    elif phase in ("午休", "盘前"):
        restart = "13:00" if phase == "午休" else "09:30"
        mode, hint = "pause", f"{phase}暂无连续交易报价，{restart} 起可刷新盘中行情。盘后任务收盘后开放。"
    else:
        mode, hint = "eod", "快速同步更新基础收盘快照。全量同步还会更新成分股和关注池，完整 EOD 另含 AI 研报。"
    return dict(phase=phase, kind=mode, hint=hint, expected=integrity.expected_day(now),
                today=now.date().isoformat())


def _snapshots(codes):
    # 先取首页和持仓，再分批查雷达。避免单源故障时大量重试或挤占其他接口额度。
    from datasource.tencent import TencentSource, _wait_turn
    source = TencentSource()
    quotes = {}
    deadline = time.monotonic() + 18
    try:
        for offset in range(0, len(codes), 60):
            if offset:
                _wait_turn()
            if time.monotonic() >= deadline:
                break
            part = source.snapshots(codes[offset:offset+60]) or {}
            if not part and not offset:
                break
            quotes.update(part)
    finally:
        source.close()
    return quotes


def _read_inputs(expected, today):
    import storage_runtime
    import store
    import watchstore
    import stops
    from engines import intraday_pivot

    # 文件模式下 load() 在空安装时会自动播种，stops.load() 会重算并写回。
    db = storage_runtime.state()["mode"] == "db"
    holdings = store.load() if db else integrity.read(store.PATH, [])
    watch = watchstore.load() if db else integrity.read(watchstore.PATH, [])
    pool = integrity.read(intraday_pivot.WATCH_FILE, {})
    stop_data = integrity.read(stops.OUT_PATH, {}) if not db else {}
    cached = stop_data.get("items", {}) if stop_data.get("date") == expected else {}
    limits = {}
    for h in holdings:
        c = h["code"]
        if c in cached and str(h.get("added_at", ""))[:10] != today:
            limits[c] = cached[c]
        else:
            limits[c] = stops.entry_stop(h, today) or {}
    return holdings, watch, pool, limits


def refresh(start, *, clock=None):
    from engines import intraday_pivot
    import stops

    if os.environ.get("ASTOCK_LIVE_OVERLAY", "1").strip().lower() in ("0","false","no","off"):
        return "failed", "服务端已关闭盘中报价，未更新页面或收盘快照。", None
    expected, today = start["expected"], start["today"]
    holdings, watch, pool, limits = _read_inputs(expected, today)
    held = {h["code"]: h.get("name") or h["code"] for h in holdings}
    watched = {h["code"] for h in watch}
    items = [w for w in pool.get("items", []) if w.get("last_date") == expected]
    pool_ok = pool.get("as_of") == expected and len(items) == len(pool.get("items", []))
    if not pool_ok:
        items = []
    candidates = {w["code"] for w in items}
    primary = list(dict.fromkeys([*INDEX_META, *held, *sorted(watched)]))
    codes = list(dict.fromkeys([*primary, *sorted(candidates)]))
    raw = _snapshots(codes)
    now = clock() if clock else datetime.now(CN_TZ)
    end = window(now)
    if end["kind"] != "live" or end["today"] != today:
        return "failed", "交易时段已切换，本轮报价已丢弃，请重新打开同步面板。", None
    quotes = integrity.fresh_quotes(raw, now)
    if not quotes:
        return "failed", "没有有效的当日实时报价，可能缺失或已过期。保留原页面和收盘快照。", None

    prices = {}
    for c in primary:
        q = quotes.get(c)
        if not q:
            continue
        price = q["price"]
        prev = q.get("prev")
        prev = prev if integrity.positive(prev) else None
        tick = integrity.fresh_tick(q, now)
        patch = dict(price=price, prev_close=prev, as_of=today, is_live=True,
                     quote_at=tick.strftime("%H:%M:%S"),
                     chg=round((price/prev-1)*100,2) if prev else None)
        stop = limits.get(c, {}).get("stop")
        if integrity.positive(stop):
            status, dist = stops.risk(price, stop)
            patch["risk"] = dict(stop=stop, close=price, status=status, distance_pct=dist)
        prices[c] = patch

    radar = None
    if pool_ok and (not candidates or candidates.intersection(quotes)):
        radar = intraday_pivot.evaluate_quotes(
            expected, items, {c:q for c,q in quotes.items() if c in candidates or c in held},
            clock=intraday_pivot._session_clock(now), hold_names=held, stop_items=limits,
            hold_codes=list(held), used_sources=["tencent"])
    groups = [("指数", set(INDEX_META)), ("持仓", set(held)), ("自选", watched), ("雷达", candidates)]
    parts = [f"{label} {len(group.intersection(quotes))}/{len(group)}" for label, group in groups]
    if not pool_ok:
        parts[-1] = f"雷达池未对齐 {expected}，已跳过"
    elif radar:
        parts.append(f"突破观察 {radar['counts']['triggered']} 只")
    partial = not pool_ok or any(c not in quotes for c in codes)
    info = " · ".join(parts) + "。"
    if partial:
        info += "未取得有效报价的部分保留原显示。"
    return ("partial" if partial else "ok"), info, dict(prices=prices, radar=radar)

