"""收盘可见的入场时机。生成过程与事后的收益、命中率统计隔离。"""
from collections import Counter
from dataclasses import dataclass
from itertools import groupby
from random import Random

from .signals import Signal, band

METHODS = {"early":"提前埋伏", "break":"突破后介入", "pull":"缩量回踩", "again":"二次启动"}
MARKETS = {"trend":"指数趋势", "broad":"市场综合", "turnover":"成交活跃", "all":"不加市场条件"}


@dataclass(slots=True)
class Setup(Signal):
    origin: int = -1
    level: float = 0.


def enrich(tape, code, rows, days, bench):
    """只新增实验事件。传给候选池之前先存下源 A 日期，之后核对当天是否真的入池。"""
    anchors = {e.day:e for e in tape.events if e.kind == "A" and e.move < 5}
    prices = [r["close"] for r in rows]
    volumes = [r["volume"] for r in rows]
    seen = -100
    for i in range(274, len(rows)):
        day = rows[i]["date"]
        t = days[day]
        if not tape.active[t]:
            continue
        # 预备组不看未来是否突破，也不使用之后才产生的突破评分。
        if (t-seen >= 10 and days[rows[i-20]["date"]] == t-20
                and sum(volumes[i-4:i+1])*5 < sum(volumes[i-19:i+1])):
            price = prices[i]
            pivot = max(prices[i-60:i])
            ma30 = sum(prices[i-29:i+1])/30
            rs = 100*(price/prices[i-60]-bench[day]/bench[rows[i-60]["date"]])
            move = round(100*(price/prices[i-1]-1),3)
            if (.97*pivot <= price <= pivot and price >= ma30 > sum(prices[i-59:i+1])/60
                    and rs > 0 and move < 5):
                tape.events.append(Setup(code, t, "early", "缩量近前高", round(rs,1), move,
                                         origin=t, level=pivot))
                seen = t
        if t not in anchors:
            continue
        anchor = anchors[t]
        pivot = round(max(prices[i-60:i]), 2)
        peak = prices[i]
        rested = pulled = relaunched = False
        # 每个确认事件仅使用截至确认日的资料。缺交易日或跌破原平台即结束等待。
        for j in range(i+1, min(i+11, len(rows))):
            u = days[rows[j]["date"]]
            price = prices[j]
            if u != t+j-i or price < pivot or not tape.active[u]:
                break
            move = round(100*(price/prices[j-1]-1),3)
            kind = None
            if (not pulled and price < prices[j-1] and rows[j]["low"] <= pivot*1.01
                    and volumes[j] < volumes[i]):
                kind = "pull"
                pulled = True
            elif (not relaunched and rested and price > peak and volumes[j] > volumes[j-1]
                  and move < 5):
                kind = "again"
                relaunched = True
            if kind:
                tape.events.append(Setup(code, u, kind, anchor.sub, anchor.rs, move,
                                         score=anchor.score, origin=t, level=pivot))
            rested |= price <= prices[j-1]
            peak = max(peak, price)
            if pulled and relaunched:
                break


def schedules(daily):
    """三种突破相关方案共用当日新增 A 档且涨幅低于 5% 的源事件。"""
    stream = []
    origins = set()
    for i, g in enumerate(daily):
        original = [e for e in g["focus"] if e.move < 5]
        origins.update((e.code, i) for e in original)
        day = {"early":g.get("early", []), "break":original}
        for name in ("pull", "again"):
            selected = {}
            for e in g.get(name, []):
                if (e.code, e.origin) in origins and (e.code not in selected or e.origin > selected[e.code].origin):
                    selected[e.code] = e
            day[name] = sorted(selected.values(), key=lambda e:(-e.score, -e.rs, e.code))
        stream.append(day)
    return stream


def filtered(stream, days, gate, begin):
    """买点确认当晚判断市场条件。等待时间不占账户仓位。"""
    result = []
    for i, day in enumerate(days):
        row = {}
        for k in METHODS:
            row[k] = [e for e in stream[i][k] if getattr(e, "origin", e.day) >= begin] if gate.get(day) else []
        row["joint"] = row["break"] + row["early"]
        result.append(row)
    return result


def identity(e):
    return (e.code, e.day, "break" if e.kind == "A" else e.kind)


def quarters(dates, equity, initial):
    """保留季内最高、最低、期末净值相对季初的倍数，以及按先后顺序计算的回撤。"""
    blocks = []
    previous = initial
    pairs = zip(dates, equity, strict=True)
    for _, group in groupby(pairs, lambda x:(x[0][:4], (int(x[0][5:7])-1)//3)):
        start = peak = low = previous
        worst = 1.
        for _, previous in group:
            peak, low = max(peak,previous),min(low,previous)
            worst = min(worst,previous/peak)
        blocks.append((previous/start,peak/start,low/start,worst))
    return blocks


def join_blocks(blocks):
    # 上季之前的峰值与本季最低点，以及本季内部实际回撤，两者取差的一种。
    balance = peak = bottom = 1.
    for end, high, low, worst in blocks:
        bottom = min(bottom,balance*low/peak,worst)
        peak = max(peak,balance*high)
        balance *= end
    return 100*(balance-1), 100*(1-bottom)


def resample(dates, equity, initial, draws=2000):
    """复用历史账户收益路径，仅诊断季度顺序与重复的影响，不作概率预测。"""
    blocks = quarters(dates,equity,initial)
    rng = Random(12640)
    outcomes = [join_blocks(rng.choices(blocks,k=len(blocks))) for _ in range(draws)]
    risk = sorted(r[1] for r in outcomes)
    return dict(n=len(blocks),draws=draws,over=sum(dd>15 for dd in risk),
                negative=sum(r[0]<0 for r in outcomes),p95=round(risk[int(.95*draws)-1],3))


class Trace:
    """仅观察成交决定和持仓，不改变账户交易。"""
    def __init__(self):
        self.orders = {}
        self.invested = 0.
        self.shock = 0.
        self.shock_day = None
        self.shock_code = None

    def order(self, e, action):
        self.orders[identity(e)] = action

    def close(self, day, held, invested, equity, peak):
        self.invested += invested
        # 各日独立施加一次单股连续三次跌停的市值冲击。其余股票保持不变。
        for code, p in held.items():
            drop = p.amount*p.last/p.price*(1-(1-band(code, day))**3)
            hit = 100*((equity-drop)/peak-1)
            if hit < self.shock:
                self.shock, self.shock_day, self.shock_code = hit, day, code


def summary(plan, account, curve, trades, trace, daily, begin, end):
    net = curve[-1]["equity"]-plan.capital
    if abs(net-sum(x["pnl"] for x in trades+account["open"])) > .01*(1+len(trades)+len(account["open"])):
        raise ValueError("持仓和交易未能核平")
    active = [len(d[plan.source]) for d in daily[begin:end]]
    orders = Counter(trace.orders.values())
    if orders["bought"] != len(trades)+len(account["open"]):
        raise ValueError("成交记录不一致")
    info = {k:account[k] for k in ("start", "end", "total", "dd", "min_principal", "cagr", "win",
            "n", "avg", "worst", "exposure", "days", "years", "blocked_exits", "below_stop",
            "first_breach", "top3_pnl", "trough", "counts", "streak")}
    messages = [min(n,plan.daily) for n in active] if plan.daily else active
    info.update(orders=dict(orders), alerts=sum(active), alert_days=sum(bool(n) for n in active),
                sent=sum(messages), max_sent=max(messages), capital=plan.capital,
                peak_alerts=max(active), sessions=len(active), opens=len(account["open"]),
                efficiency=round(1e6*net/trace.invested,2) if trace.invested else None,
                invested_days=round(trace.invested/plan.capital,2),
                idle_days=sum(r["count"] == 0 for r in curve),
                shock_dd=round(min(trace.shock,account["dd"]),4), shock_day=trace.shock_day,
                shock_code=trace.shock_code,
                pnl=round(net,2), net_ex_top3=round(100*(net-account["top3_pnl"])/plan.capital,3),
                waited=sum(r["waited"] for r in trades), cap_missed=orders["full"]+orders["capital"],
                time_exits=sum(r["reason"]=="时间退出" for r in trades))
    return info
