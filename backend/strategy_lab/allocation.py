"""持仓分配与账户层保护，仅供离线逐日回放。金额统一使用前一日收盘净值。"""
from collections import Counter
from dataclasses import dataclass
from math import sqrt
from statistics import fmean, pstdev

from .signals import band
from .timing import Trace


@dataclass(frozen=True)
class Allocation:
    name: str
    budget: float = .90
    slots: int = 12
    market: bool = False
    volatility: bool = False
    cluster: bool = False
    drawdown: bool = False
    streak: bool = False
    reserve: bool = False
    fill: bool = False
    earn: bool = False
    shock: float = 0.
    headroom: bool = False


RULES = {
    "base": Allocation("原预算 60% · 12 份",.60),
    "small": Allocation("低预算 30% · 12 份",.30),
    "eight": Allocation("预算 60% · 8 份",.60,8),
    "six": Allocation("预算 60% · 6 份",.60,6),
    "three": Allocation("预算 60% · 3 份",.60,3),
    "fixed75": Allocation("固定 75% · 12 份",.75),
    "fixed90": Allocation("固定 90% · 12 份"),
    "nine": Allocation("固定 90% · 9 份",.90,9),
    "fill": Allocation("用足剩余开仓额度",fill=True),
    "market": Allocation("随指数趋势和波动调整",market=True),
    "atr": Allocation("按个股波动调整",volatility=True),
    "cluster": Allocation("限制同涨同跌的持仓",cluster=True),
    "brake": Allocation("回撤分级保护",drawdown=True),
    "streak": Allocation("连亏后减慢开仓",streak=True),
    "reserve": Allocation("盈利后收紧风险预算",reserve=True),
    "protected": Allocation("90% 加账户保护",drawdown=True,streak=True,reserve=True),
    "protected75": Allocation("75% 加账户保护",.75,drawdown=True,streak=True,reserve=True),
    "adaptive": Allocation("市场调整加账户保护",market=True,drawdown=True,streak=True,reserve=True),
    "guarded": Allocation("波动与集中度加保护",volatility=True,cluster=True,drawdown=True,
                          streak=True,reserve=True),
    "combined": Allocation("市场、波动、集中度加保护",market=True,volatility=True,cluster=True,
                           drawdown=True,streak=True,reserve=True),
    # 第二轮诊断，针对高预算在两股冲击下的风险。保留初轮规则作为对照。
    "earned": Allocation("盈利后逐步加仓",earn=True),
    "band": Allocation("单股冲击限 2%",shock=.02),
    "room": Allocation("按回撤剩余额度开仓",headroom=True),
    "bounded": Allocation("单股限额加回撤保护",shock=.02,headroom=True,drawdown=True),
    "earn_bound": Allocation("盈利加仓与冲击限额",earn=True,shock=.02,headroom=True,drawdown=True),
    "bound75": Allocation("75% 加单股与回撤保护",.75,shock=.02,headroom=True,drawdown=True),
    "bound_cluster": Allocation("冲击限额与集中度保护",cluster=True,shock=.02,headroom=True,drawdown=True),
    # 同一组邻近参数作敏感性检查，包含不使用账户保护的直接对照。
    "band75": Allocation("75% · 单股冲击限 2%",.75,shock=.02),
    "band75lo": Allocation("75% · 单股冲击限 1.5%",.75,shock=.015),
    "band75hi": Allocation("75% · 单股冲击限 2.5%",.75,shock=.025),
    "bandlo": Allocation("90% · 单股冲击限 1.5%",shock=.015),
    "bandhi": Allocation("90% · 单股冲击限 2.5%",shock=.025),
    "bound75lo": Allocation("75% 加保护 · 限 1.5%",.75,shock=.015,headroom=True,drawdown=True),
    "bound75hi": Allocation("75% 加保护 · 限 2.5%",.75,shock=.025,headroom=True,drawdown=True),
    "bound75plain": Allocation("75% 仅回撤分级",.75,drawdown=True),
    "bound75room": Allocation("75% 仅回撤余量约束",.75,headroom=True),
}


def changes(close, i):
    if i < 60:
        return ()
    return tuple(close[j]/close[j-1]-1 if close[j] and close[j-1] else None
                 for j in range(i-59,i+1))


def correlation(a,b):
    n = sx = sy = xx = yy = xy = 0.
    for x,y in zip(a,b):
        if x is None or y is None:
            continue
        n += 1
        sx += x
        sy += y
        xx += x*x
        yy += y*y
        xy += x*y
    var = (n*xx-sx*sx)*(n*yy-sy*sy)
    return (n*xy-sx*sy)/sqrt(var) if n>=50 and var>1e-18 else None


class Context:
    def __init__(self,bench,tapes,industries):
        self.tapes = tapes
        self.days = list(bench)
        close = [r["close"] for r in bench.values()]
        self.regime = []
        for i in range(len(close)):
            if i<60:
                self.regime.append(.5)
                continue
            up = fmean(close[i-19:i+1])>fmean(close[i-59:i+1])
            calm = pstdev(changes(close,i)[-20:]) <= .015
            self.regime.append(1. if up and calm else 2/3 if up or calm else 1/3)
        self.sectors = {k:[q.get(d,0) for d in self.days] for k,q in sorted(industries.items())}
        self.proxies = {}
        self.pairs = {}

    def industry(self,code,t):
        # 同日可见的 60 日收益联动代理；没有历史成分数据，绝不使用现有成员倒推。
        key = (code,t)
        if key not in self.proxies:
            a = changes(self.tapes[code].close,t)
            scores = []
            for k,prices in self.sectors.items():
                r = correlation(a,changes(prices,t))
                if r is not None:
                    scores.append((r,k))
            best = max(scores) if len(scores)>=110 else None
            self.proxies[key] = best[1] if best and best[0]>=.4 else None
        return self.proxies[key]

    def linked(self,x,y,t):
        key = (min(x,y),max(x,y),t)
        if key not in self.pairs:
            r = correlation(changes(self.tapes[x].close,t),changes(self.tapes[y].close,t))
            self.pairs[key] = r is not None and r>=.60
        return self.pairs[key]


def value(p):
    return p.amount*p.last/p.price


class Control:
    def __init__(self,rule,ctx,capital):
        self.rule = rule
        self.ctx = ctx
        self.capital = capital
        self.slow_until = self.pause_until = -1
        self.losses = 0
        self.locked = False
        self.armed = True
        self.counts = Counter()
        self.events = []
        self.limits = []
        self.room = 0.

    def budget(self,t,equity,peak):
        r = self.rule
        target = r.budget
        dd = 1-equity/peak
        if r.earn:
            target = min(r.budget,.60+2*max(0.,equity/self.capital-1))
        if r.market:
            target *= self.ctx.regime[max(0,t-1)]
        if r.drawdown and dd>=.06-1e-12:
            target *= .5
            self.counts["brake_days"] += 1
        if r.streak and t<=self.slow_until:
            target *= .5
            self.counts["slow_days"] += 1
        if r.reserve:
            # 峰值盈利达到 10% 后，按本金与净值高点 85% 的较高者预留。
            floor = max(.85*peak,self.capital if peak/self.capital>=1.1 else 0.)
            cap = max(0.,equity-floor)/(.15*equity)
            if cap<target:
                self.counts["reserve_days"] += 1
                target = cap
        if self.locked or t<=self.pause_until:
            target = 0.
            self.counts["pause_days"] += 1
        if r.headroom:
            # 从 15% 回撤目标中预留 2 个百分点给跳空和执行误差。
            floor = max(.87*peak,self.capital if peak/self.capital>=1.1 else 0.)
            self.room = max(0.,equity-floor)
        self.limits.append(round(100*target,4))
        return equity*target

    def target(self,e,held,unit,limit,equity):
        if limit<=0:
            return 0.,"paused"
        r = self.rule
        target = unit
        if r.volatility:
            q = self.ctx.tapes[e.code]
            fraction = q.atr[e.day]/q.close[e.day]
            target *= min(1.25,max(.5,.03/max(fraction,1e-9)))
        if r.shock or r.headroom:
            day = self.ctx.days[e.day]
            loss = 1-(1-band(e.code,day))**3
            if r.shock:
                target = min(target,equity*r.shock/loss)
            if r.headroom:
                worst = sorted((value(p)*(1-(1-band(k,day))**3)
                                for k,p in held.items()),reverse=True)
                if sum(worst[:2]) >= self.room:
                    return 0.,"headroom"
                target = min(target,(self.room-max(worst,default=0.))/loss,
                             self.room/.08-sum(value(p) for p in held.values()))
                if target<=0:
                    return 0.,"headroom"
            if target<unit:
                self.counts["downsized"] += 1
        if r.cluster:
            proxy = self.ctx.industry(e.code,e.day)
            self.counts["classified" if proxy else "unclassified"] += 1
            related = 0.
            for code,p in held.items():
                if ((proxy and proxy==self.ctx.industry(code,p.event.day))
                        or self.ctx.linked(e.code,code,e.day)):
                    related += value(p)
            if related+target > equity*.15+1e-6:
                return 0.,"cluster"
        if r.fill:
            target = min(target,limit-sum(value(p) for p in held.values()))
            if target<=0:
                return 0.,"capital"
        return target,""

    def mark(self,t,held,equity,peak,closed):
        r = self.rule
        dd = 1-equity/peak
        day = self.ctx.days[t]
        if r.streak:
            for trade in closed:
                self.losses = self.losses+1 if trade["pnl"]<0 else 0
                if self.losses>=3:
                    self.slow_until = t+5
                    self.losses = 0
                    self.counts["streak_events"] += 1
                    self.events.append((day,"三笔连亏",round(dd*100,3)))
        if self.locked:
            return
        reason = ""
        if (r.reserve or r.headroom) and peak/self.capital>=1.1 and equity<=self.capital:
            reason = "盈利后触及本金线"
            self.locked = True
        elif r.drawdown and dd>=.15-1e-12:
            reason = "触及15%回撤线"
            self.locked = True
        elif r.drawdown and dd>=.10-1e-12 and self.armed:
            reason = "回撤10%暂停"
            self.pause_until = t+10
            self.armed = False
        if dd<.06:
            self.armed = True
        if reason:
            self.events.append((day,reason,round(dd*100,3)))
            self.counts["liquidations"] += 1
            for p in held.values():
                if p.trigger is None:
                    p.trigger,p.reason = t,reason
                    self.counts["forced"] += 1


class RiskTrace(Trace):
    def __init__(self):
        super().__init__()
        self.double = self.system = self.max_one = 0.
        self.risk = []

    def close(self,day,held,invested,equity,peak):
        super().close(day,held,invested,equity,peak)
        losses = sorted((value(p)*(1-(1-band(k,day))**3) for k,p in held.items()),reverse=True)
        double = 100*((equity-sum(losses[:2]))/peak-1)
        system = 100*((equity-invested*.08)/peak-1)
        weight = 100*max((value(p) for p in held.values()),default=0.)/equity
        self.max_one = max(self.max_one,weight)
        self.double = min(self.double,double)
        self.system = min(self.system,system)
        self.risk.append((round(weight,3),round(double,3),round(system,3)))
