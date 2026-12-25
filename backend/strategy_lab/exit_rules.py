"""第四阶段。收盘决定退出，次日开盘成交。只改离场条件，固定突破入场。"""
from array import array
from dataclasses import dataclass
from types import SimpleNamespace

from .portfolio import exit_reason
from .signals import open_flags


@dataclass(frozen=True)
class Rule:
    label: str
    days: int = 10
    threshold: float = 3.
    trail: float = 8.
    mode: str = "plain"
    take: float | None = None

    def __call__(self,p,t,price,age,tape):
        if self.mode == "base":
            return exit_reason("auto",p,t,price,age,tape)
        rate = round((price/p.price-1)*100,2)
        if price <= p.price*.92:
            return "成本止损"
        if self.mode == "stop":
            return ""
        if p.peak > 8:
            # 波动率与均线替代原有的峰值回撤规则，始终保留成本止损。
            if self.mode == "atr":
                if price <= p.price*(1+p.peak/100)-3*tape.atr[t]:
                    return "三倍ATR"
            elif self.mode == "ma20":
                if price < tape.ma20[t]:
                    return "跌破20日线"
            elif rate <= p.peak-self.trail:
                return "峰值回撤"
        if self.mode == "floor" and p.peak >= 5 and rate <= 0:
            return "回落至成本"
        elapsed = t-p.entry if self.mode=="sessions" else age
        if self.days and elapsed >= self.days and rate < self.threshold:
            if not (self.mode=="grace" and age<20 and price>=tape.ma10[t]):
                return "时间退出"
        if p.trim_at is None and p.trim_day is None:
            if (self.take is not None and rate>=self.take) or (self.mode=="market" and not tape.bull[t]):
                p.trim_at = t
        return ""


RULES = {
    "base":Rule("原规则 · 10 天低于 3%",mode="base"),
    "off":Rule("取消时间退出",days=0),
    "d5":Rule("5 天低于 3%",days=5),
    "d15":Rule("15 天低于 3%",days=15),
    "d20":Rule("20 天低于 3%",days=20),
    "sessions":Rule("10 个交易日低于 3%",mode="sessions"),
    "loss":Rule("10 天仅浮亏退出",threshold=0),
    "hurdle":Rule("10 天低于 5%",threshold=5),
    "grace":Rule("守住 10 日线则宽限",mode="grace"),
    "stop":Rule("仅保留 8% 成本止损",mode="stop"),
    "floor":Rule("曾涨 5% 后回到成本",mode="floor"),
    "tight":Rule("峰值回落 5 个百分点",trail=5),
    "loose":Rule("峰值回落 12 个百分点",trail=12),
    "atr":Rule("三倍 ATR 跟踪",mode="atr"),
    "ma20":Rule("跌破 20 日线止盈",mode="ma20"),
    "trim":Rule("浮盈 10% 卖一半",take=10),
    "market":Rule("指数转弱减半",mode="market"),
    # 固定拆分试验之后的探索组合。全量披露，不根据结果调整入场。
    "off_trim":Rule("取消时间退出 + 减半",days=0,take=10),
    "d20_trim":Rule("20 天 + 减半",days=20,take=10),
    "loss_trim":Rule("仅浮亏退出 + 减半",threshold=0,take=10),
    "grace_trim":Rule("均线宽限 + 减半",mode="grace",take=10),
    "off_tight":Rule("取消时间退出 + 回落 5 点",days=0,trail=5),
    "d20_tight":Rule("20 天 + 回落 5 点",days=20,trail=5),
    "loss_tight":Rule("仅浮亏退出 + 回落 5 点",threshold=0,trail=5),
    "d15_trim":Rule("15 天 + 减半",days=15,take=10),
    "d25_trim":Rule("25 天 + 减半",days=25,take=10),
    "d20_eight":Rule("20 天 + 涨 8% 减半",days=20,take=8),
    "d20_twelve":Rule("20 天 + 涨 12% 减半",days=20,take=12),
    "off_eight":Rule("不计时 + 涨 8% 减半",days=0,take=8),
    "off_twelve":Rule("不计时 + 涨 12% 减半",days=0,take=12),
}


def quotes(code, rows, index, bull):
    """在相同的复权口径下计算只截至当日的均线和 20 根日线平均真实波幅。"""
    n = len(index)
    op,raw,cl,ma10,ma20,atr = [array("d",[0.])*n for _ in range(6)]
    flags = bytearray(n)
    closes = [r["close"] for r in rows]
    tr = [0.]
    for i,r in enumerate(rows):
        day = r["date"]
        t = index[day]
        if i:
            prev = closes[i-1]
            tr.append(max(r["high"],prev)-min(r["low"],prev))
        if i < 274:
            continue
        op[t],raw[t],cl[t] = r["open"],r["raw_open"],closes[i]
        flags[t] = open_flags(code,op[t],closes[i-1],raw[t],day)
        ma10[t] = sum(closes[i-9:i+1])/10
        ma20[t] = sum(closes[i-19:i+1])/20
        atr[t] = sum(tr[i-19:i+1])/20
    return SimpleNamespace(opening=op,raw_open=raw,close=cl,flags=flags,ma10=ma10,
                           ma20=ma20,atr=atr,bull=bull)
