"""逐日账户回放。成交模型与线上记账隔离，所有百分比以百分点表示。"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from statistics import fmean, median

from .signals import NO_BUY, NO_SELL, Signal


@dataclass(frozen=True)
class Plan:
    name: str
    source: str
    exit: str = "auto"
    delay: int = 1
    costs: float = 1.
    screen: bool = False
    capital: float = 1_000_000.
    slots: int = 12
    budget: float = .60
    daily: int | None = None
    resize: bool = False
    quiet: bool = False
    guard: bool = False
    extra_fee: float = 0.


# 固定对照组。只改变指定变量，不按测试期收益重选参数。
PLANS = (
    Plan("关注池 A", "focus"),
    Plan("关注池 A · 随净值调整", "focus", resize=True),
    Plan("关注池 A · 涨幅低于 5%", "focus", resize=True, quiet=True),
    Plan("温和突破 · 风险预算", "focus", resize=True, quiet=True, screen=True, guard=True, daily=2),
    Plan("温和突破 · 费用翻倍", "focus", resize=True, quiet=True, screen=True, guard=True, daily=2, costs=2),
    Plan("关注池 A · 费用翻倍", "focus", costs=2),
    Plan("关注池 A · 晚一天入场", "focus", delay=2),
    Plan("关注池 A · 风险筛选", "focus", screen=True),
    Plan("关注池 A · 每天前 2", "focus", daily=2),
    Plan("关注池 A · 5万账户", "focus", capital=50_000, slots=3),
    Plan("关注池 A · 无时间退出", "focus", "no_time"),
    Plan("关注池 A · 动态止损", "focus", "trail"),
    Plan("全部 A 突破", "A"),
    Plan("全部 B 突破", "B"),
    Plan("A 后回踩 MA5", "ma5"),
    Plan("A 后回踩 MA10", "ma10"),
    Plan("A 后回踩 MA20", "ma20"),
    Plan("A 后缩量守位", "retest"),
    Plan("S1 三日确认", "s1"),
    Plan("S2 三日确认", "s2"),
    Plan("S1 放量上攻", "up"),
    Plan("S1 放量下跌", "down"),
    Plan("S1 高位放量滞涨", "flat"),
    Plan("S1 滞涨 · 费用翻倍", "flat", costs=2),
    Plan("S1 滞涨 · 晚一天入场", "flat", delay=2),
    Plan("六档反转", "key", "key"),
    Plan("首板断板回踩近似", "board", "hold5"),
)


@dataclass
class Position:
    event: Signal
    entry: int
    price: float
    amount: float
    debit: float
    shares: int
    last: float
    peak: float = 0.
    worst: float = 0.
    trigger: int | None = None
    reason: str = ""
    trim_at: int | None = None
    trim_day: int | None = None
    trim_cash: float = 0.
    trim_shares: int = 0


def trim_once(p, t, opening, sell_fee, extra_fee=0.):
    """按买入时股数折算半仓。两笔均满足整手及最低数量才执行。"""
    if p.trim_day is not None:
        return 0.
    qty = p.shares//200*100
    if qty < (200 if p.event.code.startswith("sh68") else 100):
        return 0.
    cost = p.amount*qty/p.shares
    p.trim_cash = cost*opening/p.price*(1-sell_fee)-extra_fee
    p.trim_shares = qty
    p.trim_day = t
    p.amount -= cost
    p.shares -= qty
    return p.trim_cash


def exit_reason(mode, p, today, price, age, tape):
    rate = round((price/p.price-1)*100, 2)
    if mode == "key":
        if price <= p.price*.90:
            return "六档止损"
        return "反转" if today in tape.key_sales else ""
    if mode == "hold5":
        return "满五日" if today-p.entry >= 4 else ""
    if mode == "trail":
        if price <= p.price * (1+max(p.peak, 0)/100) * .92:
            return "滚动止损"
        return ""
    if price <= p.price*.92:
        return "成本止损"
    if p.peak > 8 and rate <= p.peak-8:
        return "峰值回撤"
    if mode == "auto" and age >= 10 and rate < 3:
        return "时间退出"
    return ""


def mean(values):
    return round(fmean(values), 4) if values else None


def trade_stats(trades):
    rets = [x["pct"] for x in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r < 0]
    streak = longest = 0
    for r in rets:
        streak = streak + 1 if r < 0 else 0
        longest = max(longest, streak)
    return dict(n=len(rets), avg=mean(rets), median=round(median(rets), 4) if rets else None,
                win=mean([100*(r > 0) for r in rets]), worst=min(rets, default=None),
                profit_factor=round(sum(wins)/abs(sum(losses)), 3) if losses else None,
                avg_win=mean(wins), avg_loss=mean(losses),
                streak=longest, pnl=round(sum(x["pnl"] for x in trades), 2),
                days=mean([x["sessions"] for x in trades]),
                excess=mean([x["excess"] for x in trades]))


def simulate(plan, tapes, candidates, bench, start, *, trace=None, exit_lag=0, exit_policy=None,
             sizing=None, missed_exits=()):
    days = list(bench)
    dates = [date.fromisoformat(d) for d in days]
    begin = next(i for i, d in enumerate(days) if d >= start)
    cash = peak = equity = plan.capital
    limit = cash * plan.budget
    unit = limit / plan.slots
    buy_fee, sell_fee = .0008*plan.costs, .0013*plan.costs
    held, cooldown, last_pivot = {}, {}, {}
    stats = Counter()
    trades, curve = [], []
    for t in range(begin, len(days)):
        day = days[t]
        # 用上一交易日净值确定当日预算。三次 -10% 为情景假设，不保证本金或回撤。
        if plan.resize:
            limit = equity * plan.budget
            if plan.guard:
                reserve = max(peak * .85, min(plan.capital, peak - plan.capital*.10))
                limit = min(limit, max(0., equity-reserve) / (1-.9**3))
            unit = limit / plan.slots
        if sizing is not None:
            # 本次预算仅读取上一日净值和已完成的历史记录。
            limit = sizing.budget(t, equity, peak)
            unit = limit / plan.slots
        previous_trades = len(trades)
        # 已触发的退出优先；停牌或开盘封跌停继续挂起、仍占仓位。
        for code, p in list(held.items()):
            # 同一收盘日触发的退出、减仓共用提醒，遗漏则多等一个交易日。
            if (p.trigger is None and p.trim_at is not None and p.trim_day is None
                    and t > p.trim_at + exit_lag + (p.trim_at in missed_exits)):
                tape = tapes[code]
                if not tape.opening[t] or tape.flags[t] & NO_SELL:
                    stats["blocked_trim_days"] += 1
                else:
                    received = trim_once(p,t,tape.opening[t],sell_fee,plan.extra_fee)
                    cash += received
                    stats["trimmed" if received else "trim_too_small"] += 1
                    p.trim_at = None
            if p.trigger is None or t <= p.trigger + exit_lag + (p.trigger in missed_exits):
                continue
            tape = tapes[code]
            op = tape.opening[t]
            if not op or tape.flags[t] & NO_SELL:
                stats["blocked_exit_days"] += 1
                continue
            proceeds = p.amount * op/p.price * (1-sell_fee)-plan.extra_fee
            cash += proceeds
            pct = ((proceeds+p.trim_cash)/p.debit-1)*100
            relative = pct - (bench[day]["open"]/bench[days[p.entry]]["open"]-1)*100
            e = p.event
            trades.append(dict(code=code, signal=days[e.day], entry=days[p.entry],
                               trigger=days[p.trigger], exit=day, reason=p.reason,
                               buy_open=tape.raw_open[p.entry], sell_open=tape.raw_open[t],
                               adjustment=round((op/tape.raw_open[t]) / (p.price/tape.raw_open[p.entry]), 7),
                               sessions=t-p.entry, waited=t-p.trigger-1,
                               shares=p.shares+p.trim_shares, amount=round(p.amount+p.trim_shares*tape.raw_open[p.entry], 2),
                               pnl=round(proceeds+p.trim_cash-p.debit, 2), pct=round(pct, 4),
                               excess=round(relative, 4), peak=p.peak, worst_close=p.worst,
                               sub=e.sub, score=e.score, move=e.move, risk=e.risk))
            if exit_policy is not None:
                trades[-1].update(trim_day=days[p.trim_day] if p.trim_day is not None else "",
                                  trim_cash=round(p.trim_cash,2), trim_shares=p.trim_shares)
            cooldown[code] = dates[t]
            del held[code]

        if t-plan.delay >= begin:
            group = candidates[t-plan.delay].get(plan.source, [])
            accepted = 0
            for e in group:
                stats["signals"] += 1
                code = e.code
                if ((plan.screen and (e.hot or e.risk > 10 or e.base < 5))
                        or (plan.quiet and e.move >= 5)):
                    stats["filter"] += 1
                    continue
                if plan.daily is not None and accepted >= plan.daily:
                    stats["daily_cap"] += 1
                    continue
                accepted += 1
                if code in held or code in cooldown and (dates[t]-cooldown[code]).days < 30:
                    stats["repeat"] += 1
                    if trace is not None:
                        trace.order(e, "held" if code in held else "cooldown")
                    continue
                if len(held) >= plan.slots:
                    stats["full"] += 1
                    if trace is not None:
                        trace.order(e, "full")
                    continue
                tape = tapes[code]
                raw = tape.raw_open[t]
                if not raw or tape.flags[t] & NO_BUY:
                    stats["blocked_buy"] += 1
                    if trace is not None:
                        trace.order(e, "blocked")
                    continue
                target = unit
                if sizing is not None:
                    target, block = sizing.target(e, held, unit, limit, equity)
                    if block:
                        stats[block] += 1
                        if trace is not None:
                            trace.order(e,block)
                        continue
                shares = int(target/raw/100)*100
                if shares < (200 if code.startswith("sh68") else 100):
                    stats["lot"] += 1
                    if trace is not None:
                        trace.order(e, "lot")
                    continue
                amount = raw*shares
                debit = amount*(1+buy_fee)+plan.extra_fee
                used = sum(p.amount*p.last/p.price if plan.resize else p.amount for p in held.values())
                if debit > cash or amount + used > limit:
                    stats["capital"] += 1
                    if trace is not None:
                        trace.order(e, "capital")
                    continue
                cash -= debit
                op = tape.opening[t]
                held[code] = Position(e, t, op, amount, debit, shares, op)
                if trace is not None:
                    trace.order(e, "bought")
                if plan.exit == "trail":
                    pivots = tape.pivots
                    last_pivot[code] = next((pivots[i] for i in reversed(pivots) if i <= t), 0)

        for code, p in held.items():
            tape = tapes[code]
            price = tape.close[t]
            if not price:
                stats["stale_days"] += 1
                continue
            p.last = price
            change = round((price/p.price-1)*100, 2)
            p.worst = min(p.worst, change)
            if p.trigger is None:
                age = (dates[t]-dates[p.entry]).days
                reason = (exit_policy(p,t,price,age,tape) if exit_policy is not None
                          else exit_reason(plan.exit,p,t,price,age,tape))
                if plan.exit == "trail":
                    last_pivot[code] = tape.pivots.get(t, last_pivot[code])
                    if not reason and price <= last_pivot[code]:
                        reason = "关键位"
                if reason:
                    p.trigger, p.reason = t, reason
            p.peak = max(p.peak, change)
        invested = sum(p.amount*p.last/p.price for p in held.values())
        equity = cash + invested
        peak = max(peak, equity)
        if sizing is not None:
            sizing.mark(t, held, equity, peak, trades[previous_trades:])
        if trace is not None:
            trace.close(day, held, invested, equity, peak)
        curve.append(dict(day=day, equity=round(equity, 2), exposure=round(100*invested/equity, 3),
                          count=len(held), dd=round((equity/peak-1)*100, 4)))

    open_items = [dict(code=c, entry=days[p.entry], pending=p.reason,
                       stale=not tapes[c].close[len(days)-1],
                       pnl=round(p.amount*p.last/p.price+p.trim_cash-p.debit, 2))
                  for c, p in held.items()]
    years = {}
    previous = plan.capital
    for row in curve:
        y = row["day"][:4]
        if y not in years:
            base = previous
        previous = row["equity"]
        years[y] = round((previous/base-1)*100, 3)
    drawdown = min(curve, key=lambda r: r["dd"])
    groups = defaultdict(list)
    for r in trades:
        groups[r["reason"]].append(r)
    info = dict(name=plan.name, capital=plan.capital, start=days[begin], end=days[-1],
                first_breach=next((r["day"] for r in curve if r["dd"] <= -15), None),
                years=years, total=round((previous/plan.capital-1)*100, 3),
                cagr=round(((previous/plan.capital)**(365.25/((dates[-1]-dates[begin]).days+1))-1)*100, 3),
                dd=drawdown["dd"], trough=drawdown["day"],
                min_principal=round((min(r["equity"] for r in curve)/plan.capital-1)*100, 3),
                exposure=mean([r["exposure"] for r in curve]),
                blocked_exits=sum(x["waited"] > 0 for x in trades),
                below_stop=sum(x["pct"] < -8 for x in trades),
                top3_pnl=round(sum(sorted([x["pnl"] for x in trades if x["pnl"]>0])[-3:]),2),
                exits={k: trade_stats(v) for k, v in groups.items()}, counts=dict(stats),
                open=open_items, **trade_stats(trades))
    return info, curve, trades
