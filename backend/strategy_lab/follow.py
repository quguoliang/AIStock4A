"""只接收已确认推送的一席组合买点。共用冻结的撮合和风控，独立计算现金和整手。"""
from math import isfinite

from .allocation import RULES, RiskTrace, value
from .combo import MODES
from .exit_rules import RULES as EXITS
from .paper import Diary, positions, proposals, restore
from .portfolio import Plan, simulate
from .signals import open_flags
from .timing import identity

START = "2026-12-22"
CAPITAL = 100_000.


def initial():
    return dict(day=START, cash=CAPITAL, equity=CAPITAL, peak=CAPITAL, exposure=0, total=0,
                dd=0, max_dd=0, count=0, closed=0, holdings={}, fills=[], orders=[], candidates=[],
                stale=[], events=[], drawdown_stop=False, pause=0, initial=True)


def book(sessions, selections, next_day, *, opening=False):
    """每日只回放确认的买点。退出由本账户独立触发，避免整手和仓位不同导致的超卖。"""
    bench, ctx, core, picks = restore(sessions)
    if len(sessions) != len(selections) or ctx.days[0] < START:
        raise ValueError("模拟账户起点或推送日期异常")
    for group, extra, selected in zip(core, picks, selections, strict=True):
        pool = {(e.code, e.kind): e for e in [*group["break"], *extra.values()]}
        group["break"] = [pool.pop((x["code"], x["source"])) for x in selected]
    ctrl = Diary(RULES["bound75"], ctx, CAPITAL, core, picks, (), MODES["one"])
    trace = RiskTrace()
    plan = Plan("follow", "break", capital=CAPITAL, resize=True, budget=.75)
    stats, curve, trades = simulate(plan, ctx.tapes, ctrl.stream, bench, ctx.days[0],
                                     trace=trace, sizing=ctrl, exit_policy=EXITS["d20_trim"])
    t = len(sessions) - 1
    day = ctx.days[t]
    held = ctrl.held
    holdings = positions(held, ctx.days)
    fills = []
    for code, p in held.items():
        if p.entry == t:
            fills.append(dict(code=code, action="买入", qty=p.shares, source=p.event.kind))
        if p.trim_day == t:
            fills.append(dict(code=code, action="减仓", qty=p.trim_shares, source=p.event.kind))
        # 开盘只展示已执行及此前未成交的动作，不使用开盘价生成收盘信号。
        if opening and holdings[code]["since"] == day:
            holdings[code].update(action="", qty=0, reason="", since="")
    for tr in trades:
        if tr["exit"] == day:
            fills.append(dict(code=tr["code"], action="退出", qty=tr["shares"]-tr["trim_shares"],
                              source=ctrl.entries[tr["code"], tr["entry"]],
                              pnl=tr["pnl"], reason=tr["reason"]))
    for f in fills:
        f["raw_open"] = ctx.tapes[f["code"]].raw_open[t]
    orders = [dict(code=e.code, source=e.kind, decision=trace.orders[identity(e)])
              for e in ctrl.stream[t-1]["break"]] if t else []
    if abs(sum(r["pnl"] for r in trades+stats["open"])+CAPITAL-ctrl.equity) > .01*(len(trades)+len(held)+1):
        raise ValueError("跟随账户未核平")
    return dict(**curve[-1], cash=round(ctrl.equity-sum(map(value,held.values())),2),
                peak=round(ctrl.peak,2), max_dd=stats["dd"], total=stats["total"],
                closed=len(trades), drawdown_stop=ctrl.locked, pause=max(0,ctrl.pause_until-t),
                holdings=holdings, orders=orders, fills=fills,
                candidates=proposals(ctrl,t,held,ctrl.equity,ctrl.peak,next_day),
                stale=[k for k in held if not ctx.tapes[k].close[t]],
                events=[] if opening else [e[1] for e in ctrl.events if e[0]==day])


def at_open(sessions, selections, day, previous, snapshots):
    """只为有计划的交易日取开盘价。所有相关标的都具备当日有效报价才整体暂记。"""
    if not previous["candidates"] and not any(h["action"] for h in previous["holdings"].values()):
        return None
    codes = set(previous["holdings"]) | {x["code"] for x in previous["candidates"]}
    prices = snapshots(sorted(codes))
    last = sessions[-1]
    quotes = dict.fromkeys(last["quotes"], (0., 0., 0., 0))
    for code in codes:
        q = prices.get(code) or {}
        op, prev = q.get("open"), q.get("prev")
        if (q.get("quote_date") != day or q.get("code") != code
                or not all(v and isfinite(v) and v>0 for v in (op, prev, q.get("volume")))):
            return None
        prior = next((s["quotes"][code][2] for s in reversed(sessions)
                      if code in s["quotes"] and s["quotes"][code][2]), None)
        if not prior:
            return None
        adjusted = prior * op / prev
        quotes[code] = (adjusted, op, adjusted, open_flags(code, op, prev, op, day))
    # 仅在内存中以开盘价估值；不写入收盘切片，指数占位只供计算未展示的相对收益。
    ref = last["bench"]["close"]
    tick = dict(day=day, bench=dict(date=day, open=ref, close=ref), quotes=quotes, events=[])
    result = book([*sessions,tick], [*selections,[]], None, opening=True)
    for key in ("drawdown_stop","pause","max_dd"):
        result[key] = previous[key]
    return result
