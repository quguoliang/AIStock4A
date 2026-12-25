"""收盘市场环境。只用截至信号日的报价，独立于交易盈亏标签。"""
from __future__ import annotations

from collections import Counter
from statistics import fmean
from .signals import band


# 规则顺序在看结果前固定。None 表示缺测，不得作为有效回避。
RULES = {
    "feedback": ("赚钱效应组合", "昨日涨停和突破的后续表现、高位股抗跌三项至少两项通过"),
    "broad": ("市场综合", "赚钱效应三项加指数趋势、上涨广度，五项至少三项通过"),
    "limit": ("昨日涨停延续", "近三日，昨日近涨停股从昨收到今收平均上涨"),
    "breakout": ("昨日突破承接", "近三日，昨日 A/B 突破股今日开盘至收盘平均上涨"),
    "leaders": ("高位股抗跌", "近三日，前期强势股单日跌幅达到 5% 的比例低于 10%"),
    "trend": ("指数趋势", "沪深 300 收盘高于 60 日均线"),
    "breadth": ("上涨广度", "近五日平均上涨家数占比超过 50%"),
    "improving": ("广度改善", "近五日平均上涨占比高于此前五日"),
    "turnover": ("成交活跃", "近五日市场平均成交额超过 20 日均值"),
    "pressure": ("抛压较轻", "当日跌幅达到 5% 的股票占比低于 2%"),
    "rotation": ("行业持续", "连续两段五日涨幅前十行业至少两个重复"),
    "combined": ("赚钱效应与行业持续", "赚钱效应组合和行业持续均通过"),
    "walk": ("逐年滚动选择", "只用往年已结束的信号，在前八项非行业单指标中每年选择一项"),
}
SINGLES = ("limit", "breakout", "leaders", "trend", "breadth", "improving", "turnover", "pressure")


def rotation(series, days, t, minimum=110):
    """两段不重叠的 5 日收益排序，共同有效行业不足时不填数。"""
    if t < 10:
        return None, 0
    d0, d1, d2 = days[t-10], days[t-5], days[t]
    shared = {k: (v[d1]/v[d0], v[d2]/v[d1]) for k, v in series.items()
              if v.get(d0, 0) > 0 and v.get(d1, 0) > 0 and v.get(d2, 0) > 0}
    if len(shared) < minimum:
        return None, len(shared)
    first, second = (set(sorted(shared, key=lambda k: (-shared[k][i], k))[:10]) for i in (0, 1))
    return len(first & second), len(shared)


def stock_counts(tapes, days):
    """广度使用有足够日线且两日均有效的股票。停牌日不当作平盘。"""
    totals = [Counter() for _ in days]
    for code, tape in tapes.items():
        closes = tape.close
        prior_board = False
        for i in range(1, len(days)):
            prev, price = closes[i-1], closes[i]
            if not (price and prev) or (code.startswith("bj") and days[i-1] < "2021-11-15"):
                prior_board = False
                continue
            count = totals[i]
            change = price/prev-1
            count["n"] += 1
            count["up"] += change > 1e-8
            count["drop"] += change <= -.05 + 1e-8
            if prior_board:
                count["boards"] += 1
                count["board_pnl"] += 100*change
            if i >= 21 and closes[i-21] and prev/closes[i-21] >= 1.20:
                count["leaders"] += 1
                count["hit"] += change <= -.05 + 1e-8
            # 还原当日计价单位的前收，容许半个价格最小变动单位的取整。
            ref = prev*tape.raw_open[i]/tape.opening[i]
            prior_board = abs(change-band(code, days[i])) <= .0051/ref
    return totals


def ratio(num, den, minimum=1):
    return num/den if den >= minimum else None


def indicators(bench, tapes, buckets, turnover, sectors):
    days = list(bench)
    totals = stock_counts(tapes, days)
    out = []
    for t, day in enumerate(days):
        if t:
            for k in ("A", "B"):
                for e in buckets[t-1].get(k, []):
                    tape = tapes[e.code]
                    if tape.opening[t] and tape.close[t]:
                        totals[t]["breaks"] += 1
                        totals[t]["break_pnl"] += 100*(tape.close[t]/tape.opening[t]-1)
        if t < 59:
            continue
        last = totals[t-9:t+1]
        if min(x["n"] for x in last) < 1000:
            continue
        up = [100*x["up"]/x["n"] for x in last]
        short = sum(last[-3:], Counter())  # 只用于非负计数
        amount = [turnover[d] for d in days[t-19:t+1]]
        repeated, shared = rotation(sectors, days, t)
        out.append(dict(day=day, stocks=last[-1]["n"], up_pct=up[-1],
                        up5=fmean(up[-5:]), up_change=fmean(up[-5:])-fmean(up[:5]),
                        down5_pct=100*last[-1]["drop"]/last[-1]["n"],
                        amount=amount[-1], volume_ratio=fmean(amount[-5:])/fmean(amount) if min(amount)>0 else None,
                        index60=100*(bench[day]["close"]/fmean(bench[d]["close"] for d in days[t-59:t+1])-1),
                        boards=short["boards"], board_return=ratio(sum(x["board_pnl"] for x in last[-3:]), short["boards"], 10),
                        breaks=short["breaks"], break_return=ratio(sum(x["break_pnl"] for x in last[-3:]), short["breaks"], 10),
                        leaders=short["leaders"], leader_hit=ratio(100*short["hit"], short["leaders"], 30),
                        industry_count=shared, repeated=repeated))
    return out


def votes(values, threshold):
    return None if None in values else sum(values) >= threshold


def flags(x):
    rules = dict(limit=None if x["board_return"] is None else x["board_return"] > 0,
                 breakout=None if x["break_return"] is None else x["break_return"] > 0,
                 leaders=None if x["leader_hit"] is None else x["leader_hit"] < 10,
                 trend=x["index60"] > 0, breadth=x["up5"] > 50,
                 improving=x["up_change"] > 0,
                 turnover=None if x["volume_ratio"] is None else x["volume_ratio"] > 1,
                 pressure=x["down5_pct"] < 2,
                 rotation=None if x["repeated"] is None else x["repeated"] >= 2)
    three = [rules[k] for k in ("limit", "breakout", "leaders")]
    rules["feedback"] = votes(three, 2)
    rules["broad"] = votes(three + [rules["trend"], rules["breadth"]], 3)
    rules["combined"] = votes([rules["feedback"], rules["rotation"]], 2)
    return rules
