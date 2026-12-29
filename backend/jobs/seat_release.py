"""只读冻结日线。三个方案保持足额、原卖出及资金规则，单独改变名额释放时点。"""
from dataclasses import dataclass, replace

from jobs.dynamic_entry import Allocation, Book, confirmed


@dataclass(frozen=True)
class Policy:
    name: str
    phase: str = ""
    gain: float = 8.
    confirm: int = 1
    margin: float = 0.
    wait: int = 0
    fraction: float = 1.
    # 沿用一席足额的下单规则。名额改变只在 Seats.mark 中完成。
    kind: str = "base"


BASE = Policy("一席")
BREAK = Policy("足额突破","price")
GAIN = Policy("盈利释放","gain")
TRIM = Policy("减仓补位","trim")
ARMS = (BASE,BREAK,GAIN,TRIM)
CHECKS = (replace(BREAK,name="连续两日",confirm=2),replace(BREAK,name="高出一点",margin=.01),
          replace(GAIN,name="浮盈六点",gain=6.),replace(GAIN,name="浮盈十点",gain=10.),
          replace(TRIM,name="减后再等一日",wait=1),replace(TRIM,name="补位半份",fraction=.5))


def unlock(policy,p,t,tape,pivot):
    if p.trigger is not None or not tape.close[t]:
        return False
    if policy.phase=="price":
        return confirmed(p,t,tape,pivot,policy)
    if policy.phase=="gain":
        return round(100*(tape.close[t]/p.price-1),2)>policy.gain
    if policy.phase=="trim":
        return (p.trim_day is not None and t>=p.trim_day+policy.wait
                and p.trim_shares>0 and p.shares>0)
    return False


class Seats(Allocation):
    def __init__(self,*args):
        super().__init__(*args)
        self.released = {}
        self.overlap = {}

    def mark(self,t,held,equity,peak,closed):
        for code,p in held.items():
            if not self.early(p) or p.event.day in self.skip:
                continue
            key = p.event.day
            tape = self.ctx.tapes[code]
            if unlock(self.arm,p,t,tape,self.pivots[key]):
                self.promoted[key] = t
                self.released[key] = (round(100*(p.last/p.price-1),2),p.trim_day,p.trim_shares)
        # 旧股仍计入总数量、趋势数量、账户预算和压力余量。
        super().mark(t,held,equity,peak,closed)
        if t not in self.nomination:
            return
        carried = tuple(p.event.day for p in held.values()
                        if p.event.kind=="early" and p.event.day in self.promoted)
        if carried:
            self.overlap[t] = carried
            self.fraction[t] = self.arm.fraction
        if len(held)>4 or any(self.early(p) for p in held.values()):
            raise ValueError("提名超过原持股约束")


class Replay(Book):
    def __init__(self,data,case,arm,skip=()):
        super().__init__(data,case,arm)
        self.ctrl = Seats(data,case,arm,(),skip)

    def run(self):
        super().run()
        if self.adds or self.shift or self.ctrl.max_extra>1:
            raise ValueError("出现计划外的调仓或超额席位")
        for key,t in self.ctrl.promoted.items():
            if t<key+self.case.delay or key not in self.bought:
                raise ValueError("未成交先释放")
            if self.change.phase=="trim" and (self.ctrl.released[key][1] is None
                                              or self.ctrl.released[key][1]>t):
                raise ValueError("缺少减半成交")
        return self
