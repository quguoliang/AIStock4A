"""Adapted from imdodd/AIStock4A 683542a, risk_analysis.py (AGPL-3.0).
各维封顶 20。已触发分数是下限，未观测不视为未触发，不按覆盖率放大。
"""
from datetime import date, timedelta
import math
import re

import integrity


def num(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def iso(value):
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except (ValueError, TypeError):
        return ""


def vwap(rows):
    # 同花顺规范化后量为手、额为元。除权调整或单位异常时不用失真的成本。
    if len(rows) != 20:
        return None
    for r in rows:
        if not integrity.positive(r.get("amount")) or not integrity.positive(r.get("volume")):
            return None
        avg = r["amount"] / (r["volume"] * 100)
        if not r["low"] - .02 <= avg <= r["high"] + .02:
            return None
    return sum(r["amount"] for r in rows) / (100 * sum(r["volume"] for r in rows))


def market_data(day, rows, quote):
    bars = [r for r in rows if isinstance(r, dict) and (r.get("date") or "") <= day]
    if not integrity.valid_bars(bars) or bars[-1]["date"] != day:
        bars = []
    q = quote if quote.get("quote_date") == day and integrity.positive(quote.get("price")) else {}
    price = bars[-1]["close"] if bars else q.get("price")
    if bars and q and abs(q["price"] - price) > max(.02, price * .001):
        # 两个来源价格不一致。保留已确认的收盘报价，隔离冲突日线。
        bars, price = [], q["price"]
    data = {"price": price, "bars": len(bars)}
    if not price:
        return data
    for n in (5, 20, 60):
        if len(bars) > n:
            data[f"chg{n}"] = 100 * (price / bars[-n-1]["close"] - 1)
    top = max(r["high"] for r in bars[-250:]) if len(bars) >= 250 else num(q.get("high52"))
    if top and top >= price:
        data["dist"] = 100 * (top-price) / top
    before = vwap(bars[-40:-20])
    recent = vwap(bars[-20:])
    if recent:
        data["premium"] = price / recent
        if before:
            data["step"] = recent / before
    turn = num(q.get("turnover"))
    if turn is not None and turn >= 0:
        data["turnover"] = turn
    return data


def _limit_band(code, day):
    if code.startswith("sz30") and day < "2020-08-24":
        return .10
    if code.startswith(("sh68", "sz30")):
        return .20
    return .30 if code.startswith("bj") else .10


def post_zt_divergence(code, day, rows):
    """独立极端尾部风险观察（近3日涨停后放量分歧或当日炸板）。严格仅使用 <= day 收盘日线。"""
    bars = [r for r in rows if isinstance(r, dict) and (r.get("date") or "") <= day]
    if not code or not integrity.valid_bars(bars) or bars[-1]["date"] != day or len(bars) < 21:
        return None
    if any(not integrity.positive(b.get("volume")) for b in bars[-21:]):
        return None
    idx = len(bars) - 1

    def is_zt(k):
        prev = bars[k - 1]["close"]
        tol = 0.0051 / prev
        return bars[k]["close"] / prev - 1.0 >= _limit_band(code, bars[k]["date"]) - tol

    cur, prev = bars[idx], bars[idx - 1]
    pc = prev["close"]
    lim = _limit_band(code, day)
    tol = 0.0051 / pc
    zha = cur["high"] / pc - 1.0 >= lim - tol and cur["close"] / pc - 1.0 < lim - tol
    zt_today = is_zt(idx)
    zt3 = sum(is_zt(k) for k in range(idx - 2, idx + 1))
    v20 = sum(b["volume"] for b in bars[idx - 20:idx]) / 20.0
    vr20 = cur["volume"] / v20 if v20 > 0 else 0.0
    amp = (cur["high"] - cur["low"]) / pc * 100.0
    upper_sh = (cur["high"] - max(cur["open"], cur["close"])) / pc * 100.0
    hit = bool(zha or (zt3 >= 1 and not zt_today and (vr20 >= 2.0 or amp >= 8.0 or upper_sh >= 3.0)))
    tags = []
    if hit:
        if zha:
            tags.append("当日炸板")
        if zt3 >= 1 and not zt_today:
            tags.append("近3日涨停")
            if vr20 >= 2.0:
                tags.append(f"放量 {vr20:.1f} 倍")
            if amp >= 8.0:
                tags.append(f"振幅 {amp:.1f}%")
            if upper_sh >= 3.0:
                tags.append(f"上影 {upper_sh:.1f}%")
    return dict(hit=hit, zha=zha, zt3=zt3, vr20=round(vr20, 2), amp=round(amp, 1),
                upper_sh=round(upper_sh, 1), tags=tags)


def assess(day, market, finance=None, events=None, chip=None, tail_risk=None):
    finance, events, chip = finance or {}, events or {}, chip or {}
    if chip.get("date") != day:
        chip = {}
    if not (iso(finance.get("published")) and iso(finance.get("period"))
            and finance["period"] <= finance["published"] <= day
            and (date.fromisoformat(day) - date.fromisoformat(finance["period"])).days <= 185):
        finance = {}
    groups = []
    reasons = []

    def group(label, source):
        groups.append(dict(label=label, score=0, source=source, observations=[], missing=[]))

    def metric(label, value, threshold, points, suffix="%", digits=1):
        g = groups[-1]
        n = num(value)
        if n is None:
            g["missing"].append(label)
            return
        disp = f"{n:.{digits}f}{suffix}"
        g["observations"].append(f"{label} {disp}")
        if points:
            g["score"] = min(20, g["score"] + points)
            reasons.append(dict(category=g["label"], name=label, value=disp, rule=threshold))

    def check(label, value, limit, points=10, unit="%"):
        hit = num(value) is not None and value >= limit
        metric(label, value, f"≥ {limit}{unit}", points if hit else 0, unit, 2 if unit == "倍" else 1)

    group("筹码", "日线成交额与成交量估算成本，不能替代实际持仓分布")
    check("收盘价 / 近20日成交均价", market.get("premium"), 1.2, 10, "倍")
    check("前后两段20日均价比（后 / 前）", market.get("step"), 1.3, 5, "倍")
    pr, conc = num(chip.get("profit_rate")), num(chip.get("concentration90"))
    check("获利盘", pr if pr is not None and 0 <= pr <= 100 else None, 80)
    conc = conc if conc is not None and 0 <= conc <= 100 else None
    metric("90%筹码集中度", conc, "< 15%", 5 if conc is not None and conc < 15 else 0)

    group("情绪", "收盘换手与前复权日线")
    check("换手率", market.get("turnover"), 10)
    for n, threshold in ((5, 30), (20, 50), (60, 60)):
        check(f"{n}日涨幅", market.get(f"chg{n}"), threshold, 5 if n == 60 else 10)

    group("基本面", (f"报告期 {finance['period']} · 披露 {finance['published']}" if finance
                  else "缺少可核实披露日的近期财报"))
    rev, profit = num(finance.get("revenue_yoy")), num(finance.get("profit_yoy"))
    metric("营收同比", rev, "", 0)
    down = rev is not None and rev < 0 and profit is not None
    metric("归母净利同比", profit, "营收同比下降，净利同比低于 -20% 或高于 50%",
           10 if down and (profit < -20 or profit > 50) else 0)
    margin = num(finance.get("margin"))
    metric("归母净利 / 营收", margin, "> 100%", 10 if margin is not None and margin > 100 else 0)
    if profit is not None and profit > 0 and (num(finance.get("ttm")) or 0) < 0:
        metric("近四季归母净利", finance["ttm"]/1e8, "同比改善但近四季合计仍亏损", 5, "亿元", 2)

    group("事件", "近14个自然日公告与评测日龙虎榜，新闻仅作背景")
    g = groups[-1]
    since = (date.fromisoformat(day) - timedelta(days=13)).isoformat()
    dated = [r for r in events.get("notices") or [] if iso(r.get("date")) and
             iso(r.get("date")) <= day and r.get("title")]
    if dated and events.get("notice_day") == day:
        pool = [r for r in dated if iso(r["date"]) >= since]
        g["observations"].append(f"近14日公告 {len(pool)} 条")
        for r in sorted(pool, key=lambda r: r["date"], reverse=True):
            if re.search("异常波动|严重异动|退市风险|立案调查|风险提示|行政处罚", r["title"]):
                g["score"] += 10
                reasons.append(dict(category="事件", name="公告需复核", value=r["title"][:85],
                                    rule=iso(r["date"]) + " · 近14日命中风险关键词"))
                break
    else:
        g["missing"].append("公告")
    for key, label in (("hot","游资"), ("org","机构")):
        flag = events.get(key) if events.get("board_day") == day else None
        if type(flag) is not bool:
            g["missing"].append(label+"榜")
        else:
            g["observations"].append(label+"榜"+("有记录" if flag else "未见记录"))
    if events.get("board_day") == day and events.get("hot") is True:
        both = events.get("org") is True
        g["score"] = min(20, g["score"] + (15 if both else 10))
        reasons.append(dict(category="事件", name="龙虎榜", value="游资与机构同榜" if both else "游资榜出现",
                            rule="当日有游资席位记录"))
    group("位置", "近250个交易日最高价或行情源52周最高价")
    dist = num(market.get("dist"))
    metric("距阶段高点", dist, "< 5%" if dist is not None and dist < 5 else "< 20%",
           0 if dist is None or dist >= 20 else (10 if dist < 5 else 5))

    for g in groups:
        count = len(g["observations"])
        g["coverage"] = round(100 * count / (count + len(g["missing"])))
        if not count:
            g["score"] = None
    score = sum(g["score"] or 0 for g in groups)
    coverage = round(sum(g["coverage"] for g in groups)/5)
    enough = (coverage >= 80 and all(g["coverage"] >= 50 for g in groups)
              and not groups[3]["missing"] and integrity.positive(market.get("price"))
              and rev is not None and profit is not None)
    level = "high" if score >= 60 else "mid" if score >= 30 else ("normal" if enough else "unknown")
    out = dict(score=score if coverage else None, level=level, coverage=coverage, enough=enough,
               categories=groups, reasons=reasons, close=market.get("price"))
    if tail_risk is not None:
        out["tail_risk"] = tail_risk
    return out

