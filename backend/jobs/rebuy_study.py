"""减半后恢复仓位的独立离线研究。只读历史行情、候选与上阶段结果。"""
from __future__ import annotations

from array import array
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from statistics import fmean, median

from jobs import daily_strength_study as prev
from jobs.filter_history import BASE, DAYS, END, IDX, read, series, write_csv
from strategy_lab.allocation import Control, value
from strategy_lab.portfolio import Position, trim_once
from strategy_lab.robustness import log_path, resample_pair
from strategy_lab.signals import NO_BUY, NO_SELL

pk = prev.pk
OUT = BASE / "rebuy_study"
EARLY, NORMAL = "提前减半", "涨幅减半"
BOOKS = {"sparse":"低频组合","base":"原仓","daily":"每日分级","trim":"每日仅提前减半"}


@dataclass(frozen=True)
class Recipe:
    label: str
    test: str = "recover"
    scope: str = "all"
    days: int = 5
    wait: int = 0
    streak: int = 1
    fraction: float = 1.
    brake: bool = False


# 固定主方案为 recover。所有对照同样保留底仓，均不重置持仓时钟和原止盈止损。
RULES = {
    "off": Recipe("不买回","off"),
    "recover": Recipe("站稳支撑并跑赢指数"),
    "early": Recipe("只买回提前减半",scope=EARLY),
    "normal": Recipe("只买回涨幅减半",scope=NORMAL),
    "floor": Recipe("仅支撑与减仓价","floor"),
    "calm": Recipe("修复且缩量","calm"),
    "sector": Recipe("修复且行业回暖","sector"),
    "high": Recipe("修复且突破此前收盘高点","high"),
    "second": Recipe("连续两个收盘确认",streak=2),
    "wait": Recipe("跳过减仓当日",wait=1),
    "half": Recipe("只恢复卖出份额的一半",fraction=.5),
    "short": Recipe("缩短至3个交易日",days=3),
    "long": Recipe("延长至10个交易日",days=10),
    # 发现延长区间的失效后才加入此项。仅作诊断，不参与主方案选择。
    "brake": Recipe("账户已降档则暂停买回",brake=True),
}
CASES = {**pk.CASES,"仅买回晚一日":dict(extra=1)}


class Inputs(prev.Inputs):
    def __init__(self, data):
        super().__init__(data)
        for code, bars in series(set(self.tapes)):
            q = self.tapes[code]
            # 成交引擎留出 274 根日线预热，不能把这些已有的历史行情当作停牌。
            q.high, q.raw_close, q.bar_open, q.bar_close = (
                array("d",[0.])*len(DAYS) for _ in range(4))
            for r in bars:
                t=IDX[r["date"]]
                q.high[t],q.raw_close[t]=r["high"],r["raw_close"]
                q.bar_open[t],q.bar_close[t]=r["open"],r["close"]

    @lru_cache(maxsize=16384)
    def allowed(self, code, t):
        # 原分歧过滤仅需近3日涨停、当日上影与振幅、此前20日均量。
        q = self.tapes[code]
        bars=[]
        for j in range(t,-1,-1):
            if q.bar_close[j]:
                bars.append(dict(date=DAYS[j], open=q.bar_open[j], high=q.high[j], low=q.low[j],
                                 close=q.bar_close[j],raw_close=q.raw_close[j],volume=q.volume[j]))
                if len(bars)==21:
                    break
        if len(bars)<21:
            return False
        feat=pk.research.extract_features(code,bars[::-1],len(bars)-1)
        return bool(pk.research.classify_risk(prev.BOOK,feat))

    @lru_cache(maxsize=32768)
    def signal(self, code, s, i, cut, t):
        if not s<i<cut<=t:
            raise ValueError("观察日须在减仓成交后")
        q=self.tapes[code]
        x=self.at(code,s,i,t)
        return Recovery(
            price=q.close[t], sold=q.opening[cut], low=q.low[s], ma=q.ma20[t],
            previous=max(q.close[i:t]), rel=x.rs, volume=x.vol,
            sector=x.sector5, slip=x.drop, flags=x.flags(), allowed=self.allowed(code,t))


@dataclass(frozen=True)
class Recovery:
    price: float
    sold: float
    low: float
    ma: float
    previous: float
    rel: float | None
    volume: float
    sector: float | None
    slip: float | None
    flags: tuple
    allowed: bool

    def judge(self, test):
        if not self.allowed:
            return "涨停分歧拦截"
        if self.price<max(self.low,self.ma,self.sold):
            return "未站稳支撑及减仓价"
        if test=="floor":
            return ""
        if self.rel is None or self.rel<=0:
            return "相对指数未转强"
        if any(self.flags[2:]):
            return "放量下跌或行业退潮"
        if test=="calm" and self.volume>=1:
            return "未缩量"
        if test=="sector" and not (self.sector is not None and self.sector>0
                                    and self.slip is not None and self.slip<=0):
            return "行业未回暖或无代理"
        if test=="high" and self.price<=self.previous:
            return "未突破前高"
        return ""


@dataclass
class Leg:
    kind: str
    cut: int
    sold: int
    original: float
    got: float
    streak: int = 0
    signal: int | None = None
    filled: int | None = None
    qty: int = 0
    debit: float = 0.
    adj: float = 0.
    result: str = "未出现信号"

    def observe(self, p, q, t, inputs, rule, audit):
        if (rule.test=="off" or rule.scope not in ("all",self.kind)
                or self.signal is not None or p.trigger is not None
                or not rule.wait<=t-self.cut<rule.days):
            return
        if not q.close[t]:
            self.streak=0
            return
        x=inputs.signal(p.event.code,p.event.day,p.entry,self.cut,t)
        reason=x.judge(rule.test)
        self.streak=0 if reason else self.streak+1
        if self.streak>=rule.streak:
            self.signal=t
            self.result="待执行"
        if audit is not None:
            audit.append(dict(股票=p.event.code,买入日=DAYS[p.entry],类型=self.kind,减半日=DAYS[self.cut],
                              观察日=DAYS[t],距减仓价=rate(x.price,x.sold),距信号低点=rate(x.price,x.low),
                              距二十日线=rate(x.price,x.ma),相对指数点=prev.old.rnd(x.rel),
                              量比=prev.old.rnd(x.volume),行业涨幅=prev.old.rnd(x.sector),
                              行业排名下降=prev.old.rnd(x.slip),
                              结果=reason or ("安排买回" if self.signal==t else "等待确认")))

    def order(self, p, q, t, *, budget, cash, fee, fraction):
        """按原减仓份额、当期仓位与可用现金的最小上限向下取整。"""
        if (self.signal is None or not self.cut<=self.signal<t
                or self.filled is not None or p.trigger is not None):
            raise ValueError("买回时序无效")
        op,raw=q.opening[t],q.raw_open[t]
        if not (op and raw) or q.flags[t]&NO_BUY:
            self.result="开盘不可买"
            return 0.
        # 按复权价格换算原卖出份额，实际下单按当天未复权开盘和整手计。
        units = self.original/p.price
        ceiling = units*op*fraction
        amount = min(ceiling,budget,cash/(1+fee))
        qty=int((amount+1e-7)/raw/100)*100
        if qty<(200 if p.event.code.startswith("sh68") else 100):
            self.result="额度或整手不足"
            return 0.
        paid=qty*raw
        self.qty,self.adj,self.debit,self.filled=qty,op,paid*(1+fee),t
        assert paid<=ceiling+1e-6 and self.debit<=cash+1e-6 and paid<=budget+1e-6
        # 折算回原持仓价格单位。原始成本、最高收盘和已减半状态不变。
        p.amount+=paid*p.price/op
        p.trim_cash-=self.debit
        self.result="成交"
        return self.debit


def rate(price,base):
    return round(100*(price/base-1.),5)



def ticket(p, q, last, sold_at, leg, fee, names):
    """固定实际退出时点，拆出底仓与买回部分的各自贡献。期末未平仅估值。"""
    code=p.event.code
    val=q.opening[last] if sold_at else p.last
    mult=1-fee if sold_at else 1.
    proceeds=p.amount*val/p.price*mult
    total=proceeds+p.trim_cash-p.debit
    row=dict(股票=code,名称=names.get(code,code),来源=p.event.kind,买入日=DAYS[p.entry],
             退出信号=DAYS[p.trigger] if p.trigger is not None else "",退出日=DAYS[last] if sold_at else "",
             原因=p.reason,原始投入=round(p.debit,2),净盈亏=round(total,2),
             净收益=rate(total+p.debit,p.debit),持有期峰值=p.peak)
    if not leg:
        return row,total
    extra=0.
    if leg.filled is not None:
        assert not sold_at or last>leg.filled
        extra=leg.qty*q.raw_open[leg.filled]*val/leg.adj*mult-leg.debit
    # 若当时没有减仓，保持相同退出时点可得到的盈亏。仅用于事后归因。
    foregone=leg.original*val/p.price*mult-leg.got
    without=total-extra
    uncut=without+foregone
    assert abs(uncut-(q.raw_open[p.entry]*(p.shares+leg.sold)*val/p.price*mult-p.debit))<1e-5
    row.update(减仓类型=leg.kind,减半日=DAYS[leg.cut],减掉股数=leg.sold,
               减半到账=round(leg.got,2),买回信号=DAYS[leg.signal] if leg.signal is not None else "",
               执行=leg.result,买回日=DAYS[leg.filled] if leg.filled is not None else "",
               买回股数=leg.qty,买回投入=round(leg.debit,2),
               买回相对卖价=rate(leg.adj,q.opening[leg.cut]) if leg.filled is not None else None,
               买回净盈亏=round(extra,2),买回部分收益=rate(leg.debit+extra,leg.debit) if leg.debit else None,
               未减仓收益=rate(uncut+p.debit,p.debit),减后不买收益=rate(without+p.debit,p.debit),
               减半少赚元=round(foregone,2),买回后少赚元=round(foregone-extra,2))
    return row,total


def buy_budget(ctrl, held, p, t, signal, cap, equity, price):
    """先给原有开仓机会分配资金，再按剩余预算检验整笔持仓。"""
    code=p.event.code
    others={k:replace(x,last=max(ctrl.ctx.tapes[k].opening[t],x.last))
            for k,x in held.items() if k!=code}
    check=replace(p.event, day=signal)
    # 在同一只股票的目标总市值上应用单股、连续跌停和账户回撤上限。
    target,reason=Control.target(ctrl,check,others,cap/ctrl.rule.slots,cap,equity)
    if reason:
        return 0.
    other_value=sum(value(x) for x in others.values())
    return max(0.,min(target,cap-other_value)-p.amount*price/p.price)


def replay(data, inputs, book, key, *, start=pk.START, end=END, capital=1e6,
           costs=1., delay=1, lag=0, extra=0, audit=False, omit=()):
    """逐日共享现金回放，盘前预算、退出、原买点、买回、收盘判断，最后更新账户风控。"""
    ctx,core,picks,feats,names=data
    ctrl=pk.research.GuardController(pk.RULES["bound75"],ctx,capital,core,picks,("early",),pk.MODES["one"],delay)
    ctrl.rule_name, ctrl.feats, ctrl.decisions, ctrl.skip_keys = prev.BOOK, feats, {}, set()
    trace=pk.RiskTrace()
    policy=prev.Policy(inputs,prev.RULES[book],costs)
    rule=RULES[key]
    buy_fee, sell_fee=.0008*costs,.0013*costs
    first=next(i for i,d in enumerate(DAYS) if d>=start)
    last=IDX[end]
    equity=peak=cash=capital
    earned=0.
    watch=[] if audit else None
    held,legs,trades={}, {}, []
    early=set()
    curve=[]
    for t in range(first,last+1):
        cap=ctrl.budget(t,equity,peak)
        closed=[]
        for code,p in list(held.items()):
            q=ctx.tapes[code]
            if not q.opening[t] or q.flags[t]&NO_SELL:
                continue
            if p.trigger is not None:
                if t<=p.trigger+lag:
                    continue
                row,pnl=ticket(p,q,t,True,legs.pop(code,None),sell_fee,names)
                cash+=p.amount*q.opening[t]/p.price*(1-sell_fee)
                earned+=pnl
                trades.append(row)
                closed.append(dict(code=code,pnl=row["净盈亏"]))
                del held[code]
            elif p.trim_at is not None and t>p.trim_at+lag and p.trim_day is None:
                before=p.amount
                got=trim_once(p,t,q.opening[t],sell_fee)
                p.trim_at=None
                if got:
                    cash+=got
                    kind=EARLY if (code,p.entry) in early else NORMAL
                    legs[code]=Leg(kind,t,p.trim_shares,before-p.amount,got)
        if t-delay>=first:
            for e in ctrl.stream[t-delay]["break"]:
                code=e.code
                if code in held or len(held)>=ctrl.rule.slots:
                    continue
                if code in ctrl.cooldown and (pk.DATES[t]-ctrl.cooldown[code]).days<30:
                    continue
                if any(r["code"]==code for r in closed):
                    continue
                q=ctx.tapes[code]
                raw,op=q.raw_open[t],q.opening[t]
                if not raw or q.flags[t]&NO_BUY:
                    continue
                target,block=ctrl.target(e,held,cap/ctrl.rule.slots,cap,equity)
                qty=int(target/raw/100)*100
                if block or qty<(200 if code.startswith("sh68") else 100):
                    continue
                amount=raw*qty
                debit=amount*(1+buy_fee)
                if debit>cash or sum(value(p) for p in held.values())+amount>cap:
                    continue
                cash-=debit
                held[code]=Position(e,t,op,amount,debit,qty,op)
        for code,leg in legs.items():
            p=held[code]
            if leg.result!="待执行" or t!=leg.signal+delay+extra:
                continue
            if rule.brake and 1-equity/peak>=.06-1e-12:
                leg.result="账户已降档"
                continue
            q=ctx.tapes[code]
            room=buy_budget(ctrl,held,p,t,leg.signal,cap,equity,q.opening[t])
            cash-=leg.order(p,q,t,budget=room,cash=cash,fee=buy_fee,fraction=rule.fraction)
        assert cash>=-1e-6
        for code,p in held.items():
            q=ctx.tapes[code]
            price=q.close[t]
            if not price:
                continue
            p.last=price
            change=round(prev.old.pct(price,p.price),2)
            p.worst=min(p.worst,change)
            if p.trigger is None:
                before=len(policy.events)
                reason=policy(p,t,price,(pk.DATES[t]-pk.DATES[p.entry]).days,q)
                if reason:
                    p.trigger,p.reason=t,reason
                if len(policy.events)>before and policy.events[-1][2]==prev.TRIM:
                    early.add((code,p.entry))
            p.peak=max(p.peak,change)
        invested=sum(value(p) for p in held.values())
        equity=cash+invested
        peak=max(peak,equity)
        ctrl.mark(t,held,equity,peak,closed)
        trace.close(DAYS[t],held,invested,equity,peak)
        for code,leg in legs.items():
            p=held[code]
            if p.trigger is not None and leg.result=="待执行":
                leg.result="清仓优先"
            if rule.brake and 1-equity/peak>=.06-1e-12:
                leg.streak=0
            elif (code,p.entry) not in omit:
                leg.observe(p,ctx.tapes[code],t,inputs,rule,watch)
        # 买回扣款进现金并从减半回款中扣除，不改原仓止盈基准。
        floating=sum(value(p)+p.trim_cash-p.debit for p in held.values())
        assert abs(capital+earned+floating-equity)<1e-4
        curve.append(dict(day=DAYS[t],equity=round(equity,2),dd=rate(equity,peak),
                          exposure=round(invested/equity*100,4),cap=ctrl.limits[-1]))
    for code,p in held.items():
        row,pnl=ticket(p,ctx.tapes[code],last,False,legs.get(code),sell_fee,names)
        trades.append(row)
        earned+=pnl
    assert abs(capital+earned-equity)<1e-4
    assert len(ctrl.entries)==len(trades)
    signals={r["买回信号"] for r in trades if r.get("买回信号")}
    return dict(end=round(equity,2),total=rate(equity,capital),dd=-min(x["dd"] for x in curve),
                shock=max(-trace.double,-trace.system),trades=trades,curve=curve,watch=watch,
                alerts=set(ctrl.alerts)|signals, signals=signals, entries=set(ctrl.entries),
                locked=ctrl.locked,brakes=ctrl.counts["brake_days"],events=ctrl.events)



def legs(r):
    return [v for v in r["trades"] if "减仓类型" in v]


def crossing(part, cut=20):
    done=[v for v in part if v["退出日"]]
    big=[v for v in done if v["未减仓收益"]>=cut]
    lost=[v for v in big if v["减后不买收益"]<cut]
    return dict(未减本可达标=len(big),减仓跌出=len(lost),
                其中买回恢复=sum(v["净收益"]>=cut for v in lost),
                全部新跨线=sum(v["减后不买收益"]<cut<=v["净收益"] for v in done),
                全部新跌出=sum(v["净收益"]<cut<=v["减后不买收益"] for v in done),
                强股买回净贡献=round(sum(v["买回净盈亏"] for v in big),2),
                其余买回净贡献=round(sum(v["买回净盈亏"] for v in done if v["未减仓收益"]<cut),2))


def attribution(part):
    orders=[v for v in part if v["买回信号"]]
    added=[v for v in orders if v["买回日"]]
    closed=[v for v in added if v["退出日"]]
    pnl=sorted([v["买回净盈亏"] for v in closed],reverse=True)
    profit=[v["买回部分收益"] for v in closed]
    return dict(减半笔数=len(part),信号=len(orders),成交=len(added),未成交=len(orders)-len(added),
                买回已平=len(pnl),买回盈利=sum(x>0 for x in pnl),买回亏损=sum(x<0 for x in pnl),
                买回盈利合计=round(sum(x for x in pnl if x>0),2),买回亏损合计=round(sum(x for x in pnl if x<0),2),
                买回已实现=round(sum(pnl),2),买回未实现=round(sum(x["买回净盈亏"] for x in added if not x["退出日"]),2),
                买回收益中位=prev.old.rnd(median(profit)) if profit else None,
                最差买回收益=min(profit,default=None),直接剔除前三=round(sum(pnl[3:]),2),
                **crossing(part))


def account_row(book, key, case, ref, result):
    done=[v for v in result["trades"] if v["退出日"]]
    part=legs(result)
    detail=decompose(result["trades"],ref["trades"])
    assert abs(sum(detail.values())-result["end"]+ref["end"])<1.
    return dict(底仓=book,方案=key,情景=case,原卖法=BOOKS[book],买回方式=RULES[key].label,
                对照收益=ref["total"],累计收益=result["total"],收益差点=round(result["total"]-ref["total"],5),
                对照回撤=ref["dd"],最大回撤=result["dd"],压力回撤=round(result["shock"],5),
                触发停开仓=result["locked"],期末权益=result["end"],多赚元=round(result["end"]-ref["end"],2),
                仓位均值=round(fmean(v["exposure"] for v in result["curve"]),4),
                开仓=len(result["trades"]),新增开仓=len(result["entries"]-ref["entries"]),
                缺席开仓=len(ref["entries"]-result["entries"]),已平=len(done),
                整笔赚二十=sum(v["净收益"]>=20 for v in done),整笔亏八=sum(v["净收益"]<=-8 for v in done),
                最差单笔=min((v["净收益"] for v in done),default=None),提醒日=len(result["alerts"]),
                买回信号日=len(result["signals"]),新增提醒日=len(result["alerts"]-ref["alerts"]),
                减少提醒日=len(ref["alerts"]-result["alerts"]),降档日=result["brakes"],
                强制清仓次数=len(result["events"]),**detail,**attribution(part))


def decompose(trades,ref):
    def net(items):
        return {(x["股票"],x["买入日"]):x["净盈亏"]-x.get("买回净盈亏",0.) for x in items}
    a,b=net(trades),net(ref)
    return dict(买回直接贡献=round(sum(v.get("买回净盈亏",0.) for v in trades),2),
                同买点其他变化=round(sum(a[i]-b[i] for i in a.keys()&b.keys()),2),
                新开仓原持股收益=round(sum(a[i] for i in a.keys()-b.keys()),2),
                缺席原交易影响=round(-sum(b[i] for i in b.keys()-a.keys()),2))


def validate(ref, known, path, book):
    assert abs(ref["end"]-float(known["期末资产"]))<.01
    assert abs(ref["dd"]-float(known["最大回撤"]))<.0001
    assert abs(ref["shock"]-float(known["最差压力回撤"]))<.0001
    assert len(ref["trades"])==int(known["买入"])
    assert len(ref["alerts"])==int(known["提示日期数"])
    assert len(legs(ref))==int(known["减半总成交"])
    if path:
        for x,y in zip(ref["curve"],path,strict=True):
            assert x["day"]==y["日期"] and x["equity"]==float(y[book])


def ablations(data, inputs, book, key, ref, r):
    # 仅用于事后集中度诊断。去掉这些买回资格再完整重跑，包含换股效应。
    filled=sorted([v for v in legs(r) if v["买回日"] and v["退出日"]],
                  key=lambda v:v["买回净盈亏"],reverse=True)
    rows=[]
    for tag,sub in [("最大一笔",filled[:1]),("最大两笔",filled[:2]),
                    ("最大三笔",filled[:3]),("最差一笔",filled[-1:])]:
        keys={(v["股票"],IDX[v["买入日"]]) for v in sub}
        trial=replay(data,inputs,book,key,omit=keys)
        assert not keys.intersection((v["股票"],IDX[v["买入日"]]) for v in legs(trial) if v["买回日"])
        rows.append(dict(底仓=book,方案=key,取消=tag,股票="、".join(v["名称"] for v in sub),
                         取消后累计=trial["total"],相比不买回点=round(trial["total"]-ref["total"],5),
                         取消后回撤=trial["dd"],相比不买回元=round(trial["end"]-ref["end"],2)))
    return rows


def sampling(book,key,r,ref):
    changes=log_path([x["equity"] for x in r["curve"]],1e6)
    other=log_path([x["equity"] for x in ref["curve"]],1e6)
    rows=[]
    for width in (20,60):
        ci=resample_pair(changes,other,width,3000)
        dd=prev.resampled_drawdowns(changes,width,3000)
        rows.append(dict(底仓=book,方案=key,区块天数=width,次数=3000,收益差下限=ci["low"],
                         中值=ci["median"],上限=ci["high"],未跑赢=ci["nonpositive"],
                         回撤超十五=sum(x>15 for x in dd),回撤九十五分位=round(dd[2849],4)))
    return rows


def annual(book,key,r,ref):
    left=right=1e6
    for year in sorted({x["day"][:4] for x in r["curve"]}):
        a,b=[next(x["equity"] for x in z["curve"][::-1] if x["day"][:4]==year) for z in (r,ref)]
        sub=[x for x in legs(r) if x["买回日"][:4]==year]
        yield dict(底仓=book,方案=key,年份=year,收益=rate(a,left),同年对照=rate(b,right),
                   收益差点=round(rate(a,left)-rate(b,right),5),买回数=len(sub),
                   本年买回至退出贡献=round(sum(v["买回净盈亏"] for v in sub),2))
        left,right=a,b



def windows(data,inputs):
    """固定两年期限，每个季度从空仓起步。日期重叠，不作独立样本。"""
    rows=[]
    for y in range(int(pk.LONG[:4]),int(END[:4])):
        for m in (1,4,7,10):
            start,bound=f"{y}-{m:02d}-01",f"{y+2}-{m:02d}-01"
            if start<pk.LONG or bound>END:
                continue
            end=max(d for d in DAYS if d<bound)
            for k in ("off","recover","early","normal","brake"):
                r=replay(data,inputs,"sparse",k,start=start,end=end)
                if k=="off":
                    ref=r
                a=account_row("sparse",k,start,ref,r)
                rows.append(dict(起始交易日=r["curve"][0]["day"],结束交易日=end,**a))
    return rows


def earnings(inputs, trades):
    """保持股数与离场日期不变，分别计算三种持股方式的收盘市值与末日净收益。"""
    rows=[]
    for x in trades:
        if x["底仓"]!="sparse" or x["方案"]!="recover":
            continue
        q=inputs.tapes[x["股票"]]
        i,cut=IDX[x["买入日"]],IDX[x["减半日"]]
        final=IDX[x["退出日"] or END]
        added=IDX[x["买回日"]] if x["买回日"] else None
        qty=round(x["原始投入"]/1.0008/q.raw_open[i])
        debit=qty*q.raw_open[i]*1.0008
        net=0.
        price=q.opening[i]
        for t in range(i,final+1):
            sold=t==final and bool(x["退出日"])
            price=q.opening[t] if sold else (q.close[t] or price)
            mark=price*(.9987 if sold else 1.)
            uncut=qty*q.raw_open[i]*mark/q.opening[i]
            kept=uncut
            if t>=cut:
                kept+=x["减掉股数"]*q.raw_open[i]*(q.opening[cut]*.9987-mark)/q.opening[i]
            if added is not None and t>=added:
                net=x["买回股数"]*q.raw_open[added]*(mark/q.opening[added]-1.0008)
            rows.append(dict(股票=x["股票"],名称=x["名称"],买入日=DAYS[i],日期=DAYS[t],
                             假定未减=rate(uncut,debit),减后不买=rate(kept,debit),
                             按规则买回=rate(kept+net,debit),减半日=x["减半日"],
                             买回日=x["买回日"],退出日=x["退出日"]))
        for f,g in (("假定未减","未减仓收益"),("减后不买","减后不买收益"),("按规则买回","净收益")):
            assert abs(rows[-1][f]-x[g])<.0001
    return rows


def main():
    data=pk.research.prepare_strategy_data()
    inputs=Inputs(data)
    prev_rows={(r["情景"],r["规则"]):r for r in read(prev.OUT/"账户回放.csv")}
    old_path=read(prev.OUT/"逐日净值.csv")
    for (t,code),feat in data[3].items():
        if inputs.tapes[code].close[t] and t>=IDX[old_path[0]["日期"]]:
            assert inputs.allowed(code,t)==bool(pk.research.classify_risk(prev.BOOK,feat))
    accounts,detail,parts,years,remove,samples,audit,levels=[],[],[],[],[],[],[],[]
    paths_long,changes=[],[]
    paths=[dict(日期=x["日期"]) for x in old_path]
    # 原仓没有提前减半，两类重复对照只保留一行。
    for case,params in CASES.items():
        for book in BOOKS:
            for key in RULES:
                if book=="base" and key in ("early","normal"):
                    continue
                full=case=="全期"
                r=replay(data,inputs,book,key,audit=full and key=="recover",**params)
                if key=="off":
                    ref=r
                    validate(r,prev_rows[case if case in pk.CASES else "全期",book],
                             old_path if full else [],book)
                accounts.append(account_row(book,key,case,ref,r))
                if book=="sparse" and case in ("2020起","卖出晚一日","全期") and key in ("recover","brake","early"):
                    for a,b in zip(r["curve"],ref["curve"],strict=True):
                        paths_long.append(dict(情景=case,方案=key,日期=a["day"],对照权益=b["equity"],
                            买回权益=a["equity"],对照回撤=b["dd"],买回回撤=a["dd"],
                            对照预算=b["cap"],买回预算=a["cap"],对照仓位=b["exposure"],买回仓位=a["exposure"]))
                    for tag,trial,other in (("新增",r,ref),("缺席",ref,r)):
                        for v in trial["trades"]:
                            if (v["股票"],v["买入日"]) not in other["entries"]:
                                changes.append(dict(情景=case,方案=key,差异=tag,股票=v["股票"],名称=v["名称"],
                                                    买入日=v["买入日"],退出日=v["退出日"],净盈亏=v["净盈亏"]))
                if not full:
                    continue
                for row,x in zip(paths,r["curve"],strict=True):
                    assert row["日期"]==x["day"]
                    row[book+"_"+key]=x["equity"]
                years.extend(annual(book,key,r,ref))
                detail.extend(dict(底仓=book,方案=key,**v) for v in legs(r))
                for tag in (EARLY,NORMAL):
                    sub=[v for v in legs(r) if v["减仓类型"]==tag]
                    parts.append(dict(底仓=book,方案=key,类型=tag,**attribution(sub)))
                for threshold in (15,20,25,30):
                    levels.append(dict(底仓=book,方案=key,阈值=threshold,**crossing(legs(r),threshold)))
                if key=="recover":
                    audit.extend(dict(底仓=book,**v) for v in r["watch"])
                if (key=="recover" or (book=="sparse" and key in ("early","normal","long"))):
                    remove.extend(ablations(data,inputs,book,key,ref,r))
                if key in ("off","recover") or (book=="sparse" and key in ("early","normal","long")):
                    samples.extend(sampling(book,key,r,ref))
        print("已核验",case,len(accounts),flush=True)
    rolling=windows(data,inputs)
    tracks=earnings(inputs,detail)
    OUT.mkdir(exist_ok=True)
    for title,rows in dict(账户对照=accounts,减仓与买回逐笔=detail,按减仓类型=parts,分年结果=years,
                           逐笔剔除=remove,配对抽样=samples,逐日判断=audit,收益门槛=levels,
                           逐日净值=paths,情景预算=paths_long,错开买点=changes,
                           两年滚动回放=rolling,个股收益路径=tracks).items():
        write_csv(OUT/(title+".csv"),rows)
    print(OUT)


if __name__=="__main__":
    main()
