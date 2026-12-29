"""隔离的动态仓位回放。使用原预算控制器、提名规则、减半及退出条件。"""
from dataclasses import dataclass, replace
from datetime import date
from math import fsum

from jobs.capture_rules import BASE, SPLIT, NORMAL, lead
from jobs.six_entry_study import Observe, RULE
from strategy_lab.allocation import Control, RiskTrace, value
from strategy_lab.combo import MODES
from strategy_lab.portfolio import Position, trim_once
from strategy_lab.signals import NO_BUY, NO_SELL


@dataclass(frozen=True)
class Arm:
    name: str
    kind: str
    weight: float = 2/3
    confirm: int = 1
    margin: float = 0.
    rotate: bool = True


ADD = Arm("试探加仓","add")
PAIR = Arm("强弱分仓","pair")
MOVE = Arm("突破转趋势","move")
PRIMARY = (BASE,ADD,PAIR,MOVE)
CHECKS = (replace(ADD,name="加仓两日",confirm=2),replace(ADD,name="加仓高一",margin=.01),
          replace(MOVE,name="转仓两日",confirm=2),replace(MOVE,name="转仓高一",margin=.01),
          replace(PAIR,name="六四分仓",weight=.60),replace(PAIR,name="三一分仓",weight=.75),
          replace(PAIR,name="旧股优先",rotate=False))


def lot(code):
    return 200 if code.startswith("sh68") else 100


def lots(code,room,raw):
    n = int(max(room,0)/raw/100)*100 if raw>0 else 0
    return n if n>=lot(code) else 0


def merge(p,qty,raw,op,fee):
    """连续价格计算权益。合并前两笔买入的实际投入，峰值对应的价格保持不变。"""
    amount = raw*qty
    adjusted = p.amount/p.price + amount/op
    old = p.price
    p.amount += amount
    p.debit += amount*(1+fee)
    p.price = p.amount/adjusted
    p.shares += qty
    p.last = op
    p.peak = round(100*((1+p.peak/100)*old/p.price-1),2)
    p.worst = round(100*((1+p.worst/100)*old/p.price-1),2)
    return amount*(1+fee)


def reduce_position(p,qty,op,fee):
    if qty<lot(p.event.code) or p.shares-qty<lot(p.event.code) or qty%100:
        raise ValueError("分仓减持不满足交易单位")
    cost = p.amount*qty/p.shares
    proceeds = cost*op/p.price*(1-fee)
    p.trim_cash += proceeds
    p.amount -= cost
    p.shares -= qty
    return proceeds


def normal_trim(p,t,opening,fee):
    received = p.trim_cash
    paid = trim_once(p,t,opening,fee)
    if paid:
        p.trim_cash += received
    p.trim_at = None
    return paid


def confirmed(p,t,tape,pivot,arm):
    start = t-arm.confirm+1
    return start>=p.entry and all(c>pivot*(1+arm.margin+1e-9) for c in tape.close[start:t+1])


class Allocation(Observe):
    def __init__(self,data,case,arm,omit=(),skip=()):
        mode = replace(MODES["one"],week_start=case.week,cap=2 if arm.kind in ("pair","split") else 1)
        picks = list(data.picks)
        for t in omit:
            picks[t] = {}
        super().__init__(RULE,data.ctx,case.capital,data.core,picks,("early",),mode,case.delay)
        self.arm,self.pivots,self.skip = arm,data.pivots,skip
        self.promoted,self.pending,self.pairs,self.decisions = {},{},{},{}
        self.fraction,self.actions = {},set()
        self.double_days = 0
        self.swaps,self.postponed = {},{}  # 供上轮账户统计接口复用
        self.nomination = {}
        self.role_count = {}

    def early(self,p):
        return p.event.kind=="early" and p.event.day not in self.promoted

    def mark(self,t,held,equity,peak,closed):
        kind = self.arm.kind
        if kind in ("move","add"):
            for code,p in held.items():
                key = p.event.day
                if (not self.early(p) or p.trigger is not None or key in self.actions
                        or not confirmed(p,t,self.ctx.tapes[code],self.pivots[key],self.arm)):
                    continue
                self.actions.add(key)
                if key in self.skip:
                    continue
                if kind=="move":
                    self.promoted[key] = t
                elif p.trim_at is None and p.trim_day is None:
                    self.pending[t] = (code,key)
        # 提名控制器按当前角色计数。入账来源、成本、首日和退出均保持原样。
        view = held
        if self.promoted:
            view = {k:replace(p,event=replace(p.event,kind="A"))
                    if p.event.kind=="early" and p.event.day in self.promoted else p
                    for k,p in held.items()}
        super().mark(t,view,equity,peak,closed)
        day = self.ctx.days[t]
        if view is not held:
            for k,p in held.items():
                if view[k] is not p:
                    p.trigger,p.reason = view[k].trigger,view[k].reason
                    if p.entry==t:
                        self.entries[k,day] = "early"
        self.held = held
        active = [p for p in held.values() if self.early(p)]
        n = len(active)
        if n>self.mode.cap or len(held)>self.rule.slots or self.positions[day][0]!=n:
            raise ValueError("持仓名额不符")
        self.double_days += int(n==2)
        self.role_count[t] = sum(p.event.kind=="early" for p in held.values())-n
        e = self.picks[t].get("early")
        if not e:
            return
        if self.stream[t]["break"] and self.stream[t]["break"][-1] is e:
            self.decisions[t] = "正常提名"
            self.nomination[t] = e.code
            weight = 1. if kind=="base" else .5
            if kind=="pair":
                weight = self.arm.weight
                if active:
                    old = active[0]
                    old_code = old.event.code
                    gap = lead(t,self.ctx.tapes[old_code].close,self.ctx.tapes[e.code].close)
                    swap = (self.arm.rotate and gap is not None and gap>1e-9 and
                            old.trigger is None and old.trim_at is None and t not in self.skip)
                    self.pairs[t] = (old_code,old.event.day,gap,swap)
                    if not swap:
                        weight = 1-self.arm.weight
            self.fraction[t] = weight
        elif self.locked or t+self.delay<=self.pause_until:
            self.decisions[t] = "账户暂停"
        elif len(held)>=self.rule.slots:
            self.decisions[t] = "总持股已满"
        elif n>=self.mode.cap:
            self.decisions[t] = "埋伏已占"
        elif len(held)-n>self.mode.core_limit:
            self.decisions[t] = "趋势持股超四只"
        elif e.code in held:
            self.decisions[t] = "已持有"
        elif any(x.code==e.code for x in self.stream[t]["break"]):
            self.decisions[t] = "趋势优先"
        elif e.code in self.cooldown and (date.fromisoformat(day)-self.cooldown[e.code]).days<30:
            self.decisions[t] = "同股冷却"
        else:
            self.decisions[t] = "本周已提名"


class Book:
    """撮合仅在本研究内运行，原引擎没有加仓接口。"""
    def __init__(self,data,case,arm,omit=(),skip=()):
        self.data,self.case,self.change = data,case,arm
        self.ctrl = Allocation(data,case,arm,omit,skip)
        self.trace = RiskTrace()
        self.days,self.tapes = data.ctx.days,data.ctx.tapes
        self.dates = [date.fromisoformat(d) for d in self.days]
        self.begin = next(t for t,d in enumerate(self.days) if d>=case.start)
        self.end = next((t for t,d in enumerate(self.days) if d>=case.until),len(self.days))
        self.cash = self.peak = self.equity = case.capital
        self.buy_fee,self.sell_fee = .0008*case.costs,.0013*case.costs
        self.held,self.orders,self.bought,self.closed = {},{},{},{}
        self.tx,self.curve,self.sat = [],[],[]
        self.adds,self.shift,self.open_log = {},{},{}
        self.audit = []

    def exits(self,t):
        before = len(self.tx)
        for code,p in list(self.held.items()):
            tape = self.tapes[code]
            op = tape.opening[t]
            if not op or tape.flags[t]&NO_SELL:
                continue
            if p.trigger is None:
                if p.trim_at is not None and p.trim_day is None and t>p.trim_at+self.case.lag:
                    self.cash += normal_trim(p,t,op,self.sell_fee)
                continue
            if t<=p.trigger+self.case.lag:
                continue
            net = p.amount*op/p.price*(1-self.sell_fee)
            self.cash += net
            pnl = net+p.trim_cash-p.debit
            row = dict(code=code,signal=self.days[p.event.day],entry=self.days[p.entry],
                       exit=self.days[t],trigger=self.days[p.trigger],reason=p.reason,
                       sessions=t-p.entry,pct=round(100*pnl/p.debit,4),pnl=round(pnl,2),
                       amount=round(p.debit/(1+self.buy_fee),2),trim_cash=round(p.trim_cash,2))
            self.tx.append(row)
            if p.event.kind=="early":
                self.sat.append(row)
                self.closed[p.event.day] = row
            del self.held[code]
        return self.tx[before:]

    def reduce(self,t,signal):
        code,key,gap,swap = self.ctrl.pairs[signal]
        p = self.held.get(code)
        if not swap or p is None or p.event.day!=key or p.trigger is not None or p.trim_at is not None:
            return
        tape = self.tapes[code]
        op = tape.opening[t]
        if not op or tape.flags[t]&NO_SELL or self.limit<=0:
            self.shift[signal] = (t,0,0.)
            return
        # 仅用昨收和已知预算决定股数。卖单延期不使用未来新股成交结果。
        keep = max(lot(code),int(self.unit*(1-self.change.weight)/value(p)*p.shares/100)*100)
        qty = p.shares-keep
        if qty<lot(code):
            self.shift[signal] = (t,0,0.)
            return
        earned = reduce_position(p,qty,op,self.sell_fee)
        self.cash += earned
        self.shift[signal] = (t,qty,round(earned,2))

    def purchase(self,t,e,add=False):
        code = e.code
        p = self.held.get(code)
        if add:
            if (not p or p.event.day!=e.day or p.event.kind!="early" or p.trigger is not None
                    or p.trim_day is not None or p.trim_at is not None):
                return "已有卖出或离场"
        else:
            if p:
                return "held"
            if code in self.ctrl.cooldown and (self.dates[t]-self.ctrl.cooldown[code]).days<30:
                return "cooldown"
            if len(self.held)>=RULE.slots:
                return "full"
        tape = self.tapes[code]
        op,raw = tape.opening[t],tape.raw_open[t]
        if not raw or tape.flags[t]&NO_BUY:
            return "blocked"
        active = [v for v in self.held.values() if self.ctrl.early(v)]
        if e.kind=="early" and not add and len(active)>=self.ctrl.mode.cap:
            return "sat_full"
        others = self.held if not add else {k:v for k,v in self.held.items() if k!=code}
        cutoff = replace(e,day=t-self.case.delay) if add else e
        cap,block = Control.target(self.ctrl,cutoff,others,self.unit,self.limit,self.equity)
        if block:
            return block
        used = sum(value(v) for v in others.values())
        existing = p.amount*op/p.price if add else 0.
        if add:
            cap = min(cap,self.limit-used)-existing
        elif e.kind=="early":
            occupied = sum(value(v) for v in active)
            cap = min(cap,self.unit*self.ctrl.fraction[e.day],self.unit-occupied)
        if cap<=0:
            return "无剩余额度"
        qty = lots(code,cap,raw)
        if not qty:
            return "lot"
        amount = qty*raw
        debit = amount*(1+self.buy_fee)
        if debit>self.cash or used+existing+amount>self.limit:
            return "capital"
        charge = 0.
        if e.kind=="early":
            charge = existing if add else occupied
            if charge+amount>self.unit+.001:
                raise ValueError("单份开仓预算超限")
        if add:
            self.cash -= merge(p,qty,raw,op,self.buy_fee)
        else:
            self.cash -= debit
            self.held[code] = Position(e,t,op,amount,debit,qty,op)
            if e.kind=="early":
                self.bought[e.day] = e
        self.audit.append(dict(日期=self.days[t],代码=code,动作="加仓" if add else e.kind,
            信号日=self.days[e.day],前收净值=round(self.equity,2),总预算=round(self.limit,2),
            总占用含新增=round(used+existing+amount,2),单份=round(self.unit,2),同席已用=round(charge,2),
            新增上限=round(cap,2),新增市值=round(amount,2),股数=qty,剩余现金=round(self.cash,2)))
        if e.kind=="early":
            self.open_log[e.day,add] = self.audit[-1]
        return "bought"

    def open(self,t):
        self.limit = self.ctrl.budget(t,self.equity,self.peak)
        self.unit = self.limit/RULE.slots
        if self.limit>self.equity*.75+.00001:
            raise ValueError("预算超限")
        sold = self.exits(t)
        # 原引擎在当天卖出后即对同股执行冷却。
        for x in sold:
            self.ctrl.cooldown[x["code"]] = self.dates[t]
        signal = t-self.case.delay
        shift_day = t-1-self.case.lag
        if shift_day in self.ctrl.pairs:
            self.reduce(t,shift_day)
        if signal>=self.begin:
            for e in self.ctrl.stream[signal]["break"]:
                result = self.purchase(t,e)
                self.orders[self.days[signal],e.code,e.kind] = result
            if signal in self.ctrl.pending:
                code,key = self.ctrl.pending[signal]
                result = self.purchase(t,self.bought[key],True)
                self.adds[key] = (signal,t,result)
        return sold

    def close(self,t,sold):
        for code,p in self.held.items():
            tape = self.tapes[code]
            price = tape.close[t]
            if not price:
                continue
            p.last = price
            change = round(100*(price/p.price-1),2)
            p.worst = min(p.worst,change)
            if p.trigger is None:
                reason = NORMAL(p,t,price,(self.dates[t]-self.dates[p.entry]).days,tape)
                if reason:
                    p.trigger,p.reason = t,reason
            p.peak = max(p.peak,change)
        invested = sum(map(value,self.held.values()))
        self.equity = self.cash+invested
        self.peak = max(self.peak,self.equity)
        self.ctrl.mark(t,self.held,self.equity,self.peak,sold)
        self.trace.close(self.days[t],self.held,invested,self.equity,self.peak)
        self.curve.append(dict(day=self.days[t],equity=round(self.equity,2),
            exposure=round(100*invested/self.equity,3),count=len(self.held),
            dd=round(100*(self.equity/self.peak-1),4)))

    def run(self):
        for t in range(self.begin,self.end):
            self.close(t,self.open(t))
        for t in range(max(self.begin,self.end-self.case.delay),self.end):
            for e in self.ctrl.stream[t]["break"]:
                self.orders[self.days[t],e.code,e.kind] = "incomplete"
        self.active = {p.event.day:p for p in self.held.values() if p.event.kind=="early"}
        def pnl(p):
            return value(p)+p.trim_cash-p.debit
        self.sat_pnl = round(sum(x["pnl"] for x in self.sat)+sum(map(pnl,self.active.values())),2)
        self.ledger = {(x["code"],x["entry"]):x["pnl"] for x in self.tx}
        self.ledger.update({(code,self.days[p.entry]):round(pnl(p),2) for code,p in self.held.items()})
        net = self.curve[-1]["equity"]-self.case.capital
        if (abs(sum(self.ledger.values())-net)>.01*(1+len(self.ledger)) or
                self.ledger.keys()!=self.ctrl.entries.keys() or
                set(self.bought)!=(set(self.active)|set(self.closed)) or
                len(self.ledger)!=len(self.tx)+len(self.held)):
            raise ValueError("逐笔资金核对失败")
        bottom = min(self.curve,key=lambda x:x["dd"])
        span = (self.dates[self.end-1]-self.dates[self.begin]).days+1
        self.info = dict(start=self.days[self.begin],end=self.days[self.end-1],sessions=len(self.curve),
            total=round(100*net/self.case.capital,3),pnl=round(net,2),dd=bottom["dd"],trough=bottom["day"],
            cagr=round(100*((1+net/self.case.capital)**(365.25/span)-1),3),
            exposure=round(fsum(x["exposure"] for x in self.curve)/len(self.curve),4),
            efficiency=round(1e6*net/self.trace.invested,2) if self.trace.invested else None,
            top3_pnl=round(sum(sorted(x["pnl"] for x in self.tx if x["pnl"]>0)[-3:]),2))
        return self
