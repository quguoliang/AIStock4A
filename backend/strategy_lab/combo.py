"""多策略共用一笔现金，收盘汇总候选与未执行退出。"""
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from math import prod

from .allocation import Control, correlation, value
from .combo_signals import NAMES


@dataclass(frozen=True)
class Mode:
    label: str
    cap: int = 2
    core_limit: int = 4
    weekly: bool = True
    fraction: float = 1.
    digest: bool = False
    week_start: int = 0


MODES = {
    "weekly":Mode("轻仓时每周一只"),
    "one":Mode("每周一只 · 仅一席",cap=1),
    "half":Mode("每周一只 · 半份",fraction=.5),
    "idle":Mode("趋势空仓时每周一只",core_limit=0),
    "digest":Mode("仅随已有提醒",core_limit=12,weekly=False,digest=True),
    "daily":Mode("每日可选一只",core_limit=12,weekly=False),
}
FAMILIES = {k:(v,(k,)) for k,v in NAMES.items()}
FAMILIES.update({
    "blend":("低波优先，趋势回踩补位",("defense","reclaim")),
    "turn":("超跌优先，低波补位",("reversal","defense")),
})


def week(day):
    return date.fromisoformat(day).isocalendar()[:2]


class Shared(Control):
    """主策略在前，补充策略至多新增一行。每个情景都使用独立的信号队列。"""
    def __init__(self,rule,ctx,capital,core,picks,methods,mode,delay=1,daily=None):
        super().__init__(rule,ctx,capital)
        self.stream = [{"break":list(g["break"])} for g in core]
        self.methods,self.picks,self.mode = methods,picks,mode
        self.delay,self.daily = delay,daily
        self.alerts = {}
        self.used_week = None
        self.cooldown = {}
        self.positions = {}
        self.entries = {}
        self.max_extra = 0
        self.floating = 0.

    def target(self,e,held,unit,limit,equity):
        if e.kind!="A":
            if sum(p.event.kind!="A" for p in held.values())>=self.mode.cap:
                return 0.,"sat_full"
            unit *= self.mode.fraction
        return super().target(e,held,unit,limit,equity)

    def mark(self,t,held,equity,peak,closed):
        super().mark(t,held,equity,peak,closed)
        day = self.ctx.days[t]
        now = date.fromisoformat(day)
        window = (now-timedelta(days=self.mode.week_start)).isocalendar()[:2]
        for trade in closed:
            self.cooldown[trade["code"]] = now
        extra = [p for p in held.values() if p.event.kind!="A"]
        self.max_extra = max(self.max_extra,len(extra))
        self.floating = sum(value(p)+p.trim_cash-p.debit for p in extra)
        exits = []
        for k,p in held.items():
            if p.entry==t:
                self.entries[k,day] = p.event.kind
            if p.trigger is not None:
                exits.append(k+" 退出")
            elif p.trim_at is not None and p.trim_day is None and p.shares>=(400 if k.startswith("sh68") else 200):
                exits.append(k+" 减仓")
        self.positions[day] = (len(extra),round(100*sum(map(value,extra))/equity,4))
        group = self.stream[t]["break"]
        main = [e.code for e in group[:self.daily]]
        sat = ""
        m = self.mode
        if (self.methods and not self.locked and t+self.delay>self.pause_until
                and (self.daily is None or len(group)<self.daily)
                and len(held)<self.rule.slots and len(extra)<m.cap
                and len(held)-len(extra)<=m.core_limit
                and (m.core_limit or not main)
                and (not m.weekly or self.used_week!=window)
                and (not m.digest or main or exits)):
            for key in self.methods:
                e = self.picks[t].get(key)
                if not e or e.code in main or e.code in held:
                    continue
                if e.code in self.cooldown and (now-self.cooldown[e.code]).days<30:
                    continue
                group.append(e)
                sat = e.code
                self.used_week = window
                break
        if main or exits or sat:
            self.alerts[day] = dict(main=" ".join(main),extra=sat,exits=" / ".join(exits))


def workload(alerts,base,dates):
    extra = set(alerts)-set(base)
    weeks = Counter(week(d) for d in extra)
    n = len({week(d) for d in dates})
    return dict(notices=len(alerts),extra_days=len(extra),saved_days=len(set(base)-set(alerts)),
                extra_week=round(len(extra)/n,4),weeks=n,max_week=max(weeks.values(),default=0),
                busy_weeks=sum(k>1 for k in weeks.values()),
                extra_exit=sum(not alerts[d]["extra"] for d in extra),
                picks=sum(bool(a["extra"]) for a in alerts.values()))


def returns(curve,capital):
    prev = capital
    for c in curve:
        yield c["equity"]/prev-1
        prev = c["equity"]


def standalone(curve,base,capital):
    x,y = list(returns(curve,capital)),list(returns(base,capital))
    if [r["day"] for r in curve]!=[r["day"] for r in base]:
        raise ValueError("账户交易日未配齐")
    common = [(a,b) for a,b in zip(x,y) if a and b]
    overlap = correlation([p[0] for p in common],[p[1] for p in common])
    return dict(corr=correlation(x,y),overlap=overlap,shared=len(common))


def attribution(curve,base,capital,ratio):
    """按基准前收盘是否空仓、当日盈亏，分别累加净值变化之差。"""
    x = y = capital
    flat = True
    parts = Counter()
    for c,b in zip(curve,base,strict=True):
        if b["day"]!=c["day"]:
            raise ValueError("账户交易日未对齐")
        dx,dy = c["equity"]-x,b["equity"]-y
        parts["idle" if flat else "loss" if dy<0 else "other"] += dx-dy
        x,y,flat = c["equity"],b["equity"],not b["count"]
    equal = (prod(1+r*ratio for r in returns(curve,capital))-1)*100
    return dict(equal=round(equal,3),**{"gain_"+k:round(100*parts[k]/capital,4)
                                       for k in ("idle","loss","other")})
