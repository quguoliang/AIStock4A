"""仅供离线研究。沿用原组合和撮合引擎，三个方案互斥，决策不读未来标签。"""
from dataclasses import dataclass, replace
from datetime import date, timedelta
from types import SimpleNamespace

from jobs.six_entry_study import Observe, RULE
from strategy_lab.allocation import RiskTrace, value
from strategy_lab.combo import MODES
from strategy_lab.exit_rules import RULES
from strategy_lab.portfolio import Plan, simulate
from strategy_lab.timing import identity, summary

NORMAL = RULES["d20_trim"]


@dataclass(frozen=True)
class Change:
    name: str
    kind: str = "base"
    threshold: float = 0.


BASE = Change("一席")
SWAP = Change("弱股替换", "swap", 10)
SPLIT = Change("两个半仓", "split")
HOLD = Change("强势延退", "hold", 12)
MAIN_ARMS = (BASE, SWAP, SPLIT, HOLD)
CHECKS = (Change("替换5点","swap",5), Change("替换15点","swap",15),
          Change("一个半仓","half"), Change("延退10点","hold",10),
          Change("延退14点","hold",14))


def lead(t, incumbent, challenger):
    """同一市场起点，同一截止日。缺行情不以旧报价替代。"""
    if t < 60 or not all(incumbent[t-60:t+1]) or not all(challenger[t-60:t+1]):
        return None
    return 100*(challenger[t]/challenger[t-60] - incumbent[t]/incumbent[t-60])


def strong(t, price, pivot, tape):
    return (t > 0 and price > pivot*(1+1e-9) and price >= tape.ma10[t] > tape.ma20[t]
            and 0 < tape.ma10[t-1] < tape.ma10[t])


class Controller(Observe):
    def __init__(self, data, case, change, omit):
        mode = replace(MODES["one"], week_start=case.week, cap=2 if change.kind=="split" else 1,
                       fraction=.5 if change.kind in ("split","half") else 1.)
        picks = list(data.picks)
        for t in omit:
            picks[t] = {}
        super().__init__(RULE, data.ctx, case.capital, data.core, picks, ("early",), mode, case.delay)
        self.change = change
        self.pivots = data.pivots
        self.relaxed = replace(NORMAL,trail=change.threshold)
        self.swaps = {}
        self.postponed = {}
        self.open_limits = {}
        self.decisions = {}
        self.double_days = 0
        self.normal_exits = ()

    def target(self, e, held, unit, limit, equity):
        target, block = super().target(e,held,unit,limit,equity)
        if block or e.kind=="A":
            return target,block
        used = sum(value(p) for p in held.values() if p.event.kind=="early")
        if self.change.kind=="split":
            target = min(target,unit-used)
            if target<=0:
                return 0., "seat_budget"
        if target>unit*self.mode.fraction+1e-6 or target+used>unit+1e-6:
            raise ValueError("新增埋伏预算超出一份")
        self.open_limits[e.day] = (unit,used,target)
        return target,""

    def exit(self,p,t,price,age,tape):
        reason = NORMAL(p,t,price,age,tape)
        if (self.change.kind!="hold" or p.event.kind!="early" or reason!="峰值回撤"
                or p.event.day in self.normal_exits):
            return reason
        if not strong(t,price,self.pivots[p.event.day],tape):
            return reason
        alt = self.relaxed(p,t,price,age,tape)
        if not alt:
            self.postponed.setdefault(p.event.day,[]).append(t)
        return alt

    def mark(self,t,held,equity,peak,closed):
        super().mark(t,held,equity,peak,closed)
        day = self.ctx.days[t]
        count = self.positions[day][0]
        self.double_days += int(count==2)
        if len(held)>self.rule.slots or count>self.mode.cap:
            raise ValueError("持仓超过上限")
        e = self.picks[t].get("early")
        if not e:
            return
        now = date.fromisoformat(day)
        week = (now-timedelta(days=self.mode.week_start)).isocalendar()[:2]
        group = self.stream[t]["break"]
        if group and group[-1] is e:
            why = "正常提名"
        elif self.locked or t+self.delay<=self.pause_until:
            why = "账户暂停"
        elif len(held)>=self.rule.slots:
            why = "总持股已满"
        elif count>=self.mode.cap and self.change.kind!="swap":
            why = "埋伏已占"
        elif len(held)-count>self.mode.core_limit:
            why = "趋势持股超四只"
        elif week==self.used_week:
            why = "本周已提名"
        elif any(a.code==e.code for a in group):
            why = "趋势优先"
        elif e.code in held:
            why = "已持有"
        elif e.code in self.cooldown and (now-self.cooldown[e.code]).days<30:
            why = "同股冷却"
        elif self.change.kind=="swap" and count==1:
            p = next(p for p in held.values() if p.event.kind=="early")
            why = self.rotate(t,p,e,week)
        else:
            raise ValueError(("无法解释首选决定",day,e.code))
        self.decisions[t] = why

    def rotate(self,t,p,e,week):
        if p.trigger is not None or p.trim_at is not None:
            return "原仓待卖"
        if t-p.entry+1<5:
            return "原仓不足五日"
        code = p.event.code
        old = self.ctx.tapes[code].close
        if not old[t] or old[t]>p.price:
            return "原仓未走弱或缺价"
        gap = lead(t,old,self.ctx.tapes[e.code].close)
        if gap is None or gap<self.change.threshold-1e-9:
            return "强度差不足或缺价"
        p.trigger, p.reason = t,"弱股替换"
        self.stream[t]["break"].append(e)
        self.used_week = week
        day = self.ctx.days[t]
        alert = self.alerts.setdefault(day,dict(main="",extra="",exits=""))
        alert["extra"] = e.code
        alert["exits"] = " / ".join(filter(None,[alert["exits"],code+" 退出"]))
        self.swaps[t] = (p.event.day,code,round(gap,4))
        return "替换提名"


def run_account(data, case, change, omit=(), normal_exits=()):
    period = {k:v for k,v in data.bench.items() if k<case.until}
    ctrl = Controller(data,case,change,omit)
    ctrl.normal_exits = normal_exits
    plan = Plan("early_one","break",capital=case.capital,slots=RULE.slots,budget=RULE.budget,
                resize=True,delay=case.delay,costs=case.costs)
    trace = RiskTrace()
    ac,curve,tx = simulate(plan,data.ctx.tapes,ctrl.stream,period,case.start,sizing=ctrl,
                           exit_policy=ctrl.exit,trace=trace,exit_lag=case.lag)
    begin = data.idx[curve[0]["day"]]
    info = summary(plan,ac,curve,tx,trace,ctrl.stream,begin,len(period))
    days = data.ctx.days
    events = [e for g in ctrl.stream[begin:len(period)] for e in g["break"]]
    orders = {(days[e.day],e.code,e.kind):trace.orders.get(identity(e),"incomplete") for e in events}
    bought = {e.day:e for e in events if e.kind=="early" and trace.orders.get(identity(e))=="bought"}
    sat = [x for x in tx if ctrl.entries[x["code"],x["entry"]]=="early"]
    active = {p.event.day:p for p in ctrl.held.values() if p.event.kind=="early"}
    closed = {data.idx[x["signal"]]:x for x in sat}
    if (set(bought)!=set(closed)|set(active) or len(bought)!=len(active)+len(sat)
            or len(ctrl.entries)!=len(tx)+len(ac["open"])):
        raise ValueError("成交和持仓不一致")
    for t in bought:
        unit,used,target = ctrl.open_limits[t]
        amount = active[t].debit/(1+.0008*case.costs) if t in active else closed[t]["amount"]
        if amount>target+.01 or amount+used>unit+.01:
            raise ValueError("实付开仓市值超限")
    sat_pnl = sum(x["pnl"] for x in sat)+sum(value(p)+p.trim_cash-p.debit for p in active.values())
    return SimpleNamespace(info=info,curve=curve,tx=tx,ctrl=ctrl,trace=trace,orders=orders,
                           sat=sat,active=active,closed=closed,bought=bought,sat_pnl=round(sat_pnl,2),
                           case=case,change=change,begin=begin,end=len(period))
