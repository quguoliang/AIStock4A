"""前瞻模拟只读取冻结的收盘切片，不访问持仓、交易账户或消息通道。"""
from copy import copy
from datetime import date
from math import isfinite
from types import SimpleNamespace

from .allocation import Context, RULES, RiskTrace, value
from .combo import MODES, Shared
from .exit_rules import RULES as EXITS
from .portfolio import Plan, simulate
from .signals import Signal
from .timing import identity

CAPITAL = 1_000_000.
BOOKS = {"core":"趋势基准","early_one":"一席组合"}


def restore(sessions):
    days = [x["day"] for x in sessions]
    if not days or days!=sorted(set(days)):
        raise ValueError("收盘切片需要按日递增且不可重复")
    bench,tapes,core,picks = {},{},{},{}
    for t,x in enumerate(sessions):
        day = days[t]
        if x["bench"]["date"]!=day or not all(isfinite(x["bench"][k]) and x["bench"][k]>0 for k in ("open","close")):
            raise ValueError("指数日期或价格异常")
        bench[day] = x["bench"]
        if not tapes.keys()<=x["quotes"].keys():
            raise ValueError("曾入选标的缺少报价状态")
        for k,(op,raw,cl,flag) in x["quotes"].items():
            if not all(isfinite(z) and z>=0 for z in (op,raw,cl)) or len({bool(op),bool(raw),bool(cl)})!=1:
                raise ValueError("日线无效")
            if k not in tapes:
                tapes[k] = SimpleNamespace(opening=[0.]*len(days),raw_open=[0.]*len(days),
                                           close=[0.]*len(days),flags=bytearray(len(days)))
            q = tapes[k]
            q.opening[t],q.raw_open[t],q.close[t],q.flags[t] = op,raw,cl,flag
        core[t],picks[t] = {"break":[]},{}
        seen = set()
        for row in x["events"]:
            e = Signal(day=t,**row)
            if (e.kind,e.code) in seen or e.code not in tapes or not tapes[e.code].close[t]:
                raise ValueError("重复信号或信号缺价")
            seen.add((e.kind,e.code))
            if e.kind=="A":
                core[t]["break"].append(e)
            elif e.kind=="early" and not picks[t]:
                picks[t]["early"] = e
            else:
                raise ValueError("意外的补充策略或多只候选")
    return bench,Context(bench,tapes,{}),list(core.values()),list(picks.values())


def positions(held,days):
    rows = {}
    for k,p in held.items():
        trim = p.shares//200*100
        pending = p.trigger is not None
        reduce = (not pending and p.trim_at is not None and p.trim_day is None
                  and trim>=(200 if k.startswith("sh68") else 100))
        rows[k] = dict(source=p.event.kind,entry=days[p.entry],signal=days[p.event.day],
                       shares=p.shares,amount=round(value(p),2),pnl=round(value(p)+p.trim_cash-p.debit,2),
                       change=round(100*(p.last/p.price-1),3),peak=p.peak,
                       action="退出" if pending else "减仓" if reduce else "",
                       qty=p.shares if pending else trim if reduce else 0,
                       reason=p.reason if pending else "浮盈达10%" if reduce else "",
                       since=days[p.trigger] if pending else days[p.trim_at] if reduce else "")
    return rows


def proposals(ctrl,t,held,equity,peak,next_day=None):
    # 仅给出单笔预算上界，未假设明早卖出能成交，也不提前使用明日开盘价。
    probe = copy(ctrl)
    probe.limits,probe.counts = [],ctrl.counts.copy()
    limit = probe.budget(t+1,equity,peak)
    proposals = []
    for e in ctrl.stream[t]["break"]:
        amount,why = probe.target(e,held,limit/probe.rule.slots,limit,equity)
        if e.code in held:
            amount,why = 0.,"held"
        elif (e.code in ctrl.cooldown and next_day and
              (date.fromisoformat(next_day)-ctrl.cooldown[e.code]).days<30):
            amount,why = 0.,"cooldown"
        proposals.append(dict(code=e.code,source=e.kind,ceiling=round(amount,2),block=why))
    return proposals


class Diary(Shared):
    def mark(self,t,held,equity,peak,closed):
        super().mark(t,held,equity,peak,closed)
        self.held = held
        self.peak = peak
        self.equity = equity


def accounts(sessions,next_day=None,*,paths=None):
    bench,ctx,core,picks = restore(sessions)
    t = len(bench)-1
    day = ctx.days[t]
    results = {}
    for key in BOOKS:
        methods = ("early",) if key=="early_one" else ()
        ctrl = Diary(RULES["bound75"],ctx,CAPITAL,core,picks,methods,MODES["one"])
        plan = Plan(key,"break",capital=CAPITAL,resize=True,budget=.75)
        trace = RiskTrace()
        a,curve,trades = simulate(plan,ctx.tapes,ctrl.stream,bench,ctx.days[0],trace=trace,
                                  sizing=ctrl,exit_policy=EXITS["d20_trim"])
        held = ctrl.held
        if paths is not None:
            paths[key] = [r["equity"] for r in curve]
        fills = []
        for k,p in held.items():
            if p.entry==t:
                fills.append(dict(code=k,action="买入",qty=p.shares,source=p.event.kind))
            if p.trim_day==t:
                fills.append(dict(code=k,action="减仓",qty=p.trim_shares,source=p.event.kind))
        for tr in trades:
            if tr["exit"]==day:
                fills.append(dict(code=tr["code"],action="退出",qty=tr["shares"]-tr["trim_shares"],
                                  source=ctrl.entries[tr["code"],tr["entry"]],pnl=tr["pnl"],reason=tr["reason"]))
        for f in fills:
            f["raw_open"] = ctx.tapes[f["code"]].raw_open[t]
        orders = [dict(code=e.code,source=e.kind,decision=trace.orders[identity(e)])
                  for e in ctrl.stream[t-1]["break"]] if t else []
        if abs(sum(r["pnl"] for r in trades+a["open"])+CAPITAL-ctrl.equity)>.01*(len(trades)+len(held)+1):
            raise ValueError("模拟账户未核平")
        results[key] = dict(**curve[-1],cash=round(ctrl.equity-sum(map(value,held.values())),2),
                            peak=round(ctrl.peak,2),max_dd=a["dd"],total=a["total"],closed=len(trades),
                            drawdown_stop=ctrl.locked,pause=max(0,ctrl.pause_until-t),
                            holdings=positions(held,ctx.days),orders=orders,fills=fills,
                            candidates=proposals(ctrl,t,held,ctrl.equity,ctrl.peak,next_day),
                            stale=[k for k in held if not ctx.tapes[k].close[t]],
                            events=[e[1] for e in ctrl.events if e[0]==day])
    return results


def preview(session,books,next_day,names=None,previous=None):
    """本地 outbox。只构建 notify.send 的参数，不查密钥，不发请求。"""
    names = names or {}
    labels = {"core":"基准","early_one":"组合"}
    def describe(code):
        return (names.get(code,"")+" "+code).strip()
    risks,exits,buys = [],[],[]
    equity = []
    for key,b in books.items():
        label = labels[key]
        equity.append(f"{label} {b['total']:+.2f}% / 回撤 {-b['dd']:.2f}% / {b['count']}只")
        if b["events"]:
            risks.append(label+" "+"、".join(b["events"]))
        if b["stale"]:
            risks.append(label+" 行情缺失，按上次收盘估值 "+" ".join(b["stale"]))
        old = (previous or {}).get(key,{})
        if (b["drawdown_stop"] or b["pause"]) and not (old.get("drawdown_stop") or old.get("pause")):
            risks.append(label+" 暂停新开仓")
        elif b["dd"]<=-6 and old.get("dd",0)>-6 and not (b["drawdown_stop"] or b["pause"]):
            risks.append(label+" 新仓预算减半")
        for k,r in b["holdings"].items():
            if r["action"]:
                pending = "仍待成交 " if r["since"]<session["day"] else ""
                exits.append((r["action"]!="退出",f"{label} {pending}{r['action']} {describe(k)} {r['qty']}股 · {r['reason']}"))
        for r in b["candidates"]:
            if r["block"]:
                continue
            style = "趋势" if r["source"]=="A" else "埋伏"
            buys.append(f"{label} {style} {describe(r['code'])} 单笔上限 {r['ceiling']:,.0f}元")
    urgent = bool(risks or exits)
    actionable = bool(urgent or buys)
    lines = risks+[v for _,v in sorted(exits)]+buys[:3]
    if len(buys)>3:
        lines.append(f"另 {len(buys)-3} 条模拟候选见本地双账户明细。")
    if not lines:
        lines.append("无待处理动作，今晚静默。")
    lines.extend(equity)
    lines.append("模拟记录，次日开盘复核资金和可成交性。无法卖出继续排队，买入未成交不追。")
    day = session["day"]
    return dict(id="paper7-"+day,as_of=day,valid_for=next_day,would_notify=actionable,
                delivery="preview_only",payload=dict(title=f"【模拟】{day} 收盘 · {next_day} 计划",
                markdown="\n\n".join(lines),level="warn" if urgent else "info"))
