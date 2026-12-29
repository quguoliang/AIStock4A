"""离线比较强势股减仓节奏、底仓与账户利润保护，不加载任何在线调度入口。"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from statistics import fmean, median

from jobs import daily_strength_study as prev
from jobs.filter_history import BASE, DAYS, END, IDX, read, write_csv
from strategy_lab.allocation import value
from strategy_lab.portfolio import Position
from strategy_lab.robustness import log_path, resample_pair
from strategy_lab.signals import NO_BUY, NO_SELL

pk=prev.pk
OUT=BASE/"harvest_study"
BOOKS={"base":"现有动态止盈","sparse":"低频组合"}


@dataclass(frozen=True)
class Rule:
    label: str
    first: float = .5
    delay: float = 10.
    second: float = 0.
    core: bool = False
    runner: bool = False
    account: str = ""
    guard: float = .03
    threshold: float = 20.
    late_second: bool = False


RULES={
    "ref": Rule("10%减半"),
    "later": Rule("强势延至15%减半",delay=15.),
    "later12": Rule("强势延至12%减半",delay=12.),
    "later18": Rule("强势延至18%减半",delay=18.),
    "third": Rule("只卖三分之一",1/3),
    "quarter": Rule("只卖四分之一",.25),
    "two3": Rule("10%和20%各卖三分之一",1/3,second=2/3),
    "two4": Rule("10%和20%各卖四分之一",.25,second=.5),
    "core": Rule("按强弱保留底仓",core=True),
    "runner": Rule("峰值退出时强势留四分之一",runner=True),
    "guard": Rule("账户盈利后收紧止盈",account="exit"),
    "budget": Rule("账户盈利后降低开仓预算",account="size"),
    "delay4": Rule("强势延至15%卖四分之一",.25,15.),
    "mix": Rule("强势延迟＋动态底仓",delay=15.,core=True),
    "main": Rule("强势延迟＋动态底仓＋盈利保护",delay=15.,core=True,account="exit"),
    "main2": Rule("组合保护线2%",delay=15.,core=True,account="exit",guard=.02),
    "main4": Rule("组合保护线4%",delay=15.,core=True,account="exit",guard=.04),
    "hold": Rule("保留至原退出信号",first=0.),
    # 首轮结果出来后追加相邻阈值与账户保护的敏感性测试。
    "step15": Rule("10%和15%各卖三分之一",1/3,second=2/3,threshold=15.),
    "step25": Rule("10%和25%各卖三分之一",1/3,second=2/3,threshold=25.),
    "step_guard": Rule("两次三分之一＋账户盈利保护",1/3,second=2/3,account="exit"),
    # 观察到极强股第二次卖出过早和长周期降档问题后提出，仅作探索。
    "late_second": Rule("强势时只延后第二档",1/3,second=2/3,late_second=True),
    "brake_half": Rule("降档时改回原减半",1/3,second=2/3,account="brake",guard=.06),
}
CASES={**pk.CASES, "仅减仓晚一日":{"extra":1}}
RISK="盈利保护收紧退出"
TAIL="底仓保护退出"
FORCED=("回撤10%暂停","触及15%回撤线","盈利后触及本金线")


def sellable(p,fraction):
    """目标是累计卖出的原始股数比例，保留最低可卖底仓，不足最小手数不下单。"""
    original=p.shares+p.trim_shares
    minimum=200 if p.event.code.startswith("sh68") else 100
    size=int(original*fraction/100+1e-9)*100-p.trim_shares
    return size if size>=minimum and p.shares-size>=minimum else 0


def partial(p,t,qty,price,fee):
    if not (0<qty<p.shares and p.entry<t and p.trim_at is not None and t>p.trim_at):
        raise ValueError("非法减仓数量或时点")
    cost=p.amount*qty/p.shares
    cash=cost*price/p.price*(1-fee)
    p.amount-=cost
    p.shares-=qty
    p.trim_shares+=qty
    p.trim_cash+=cash
    if p.trim_day is None:
        p.trim_day=t
    p.trim_at=None
    return cash


@dataclass
class Track:
    requested: int=0
    reason: str=""
    waiting: bool=False
    activated: bool=False
    early: bool=False
    deferred: bool=False
    runner: bool=False
    defer_second: bool=False
    use_original: bool=False
    fading: int=0
    acted: float=0.
    crest: float=0.
    fills: list=field(default_factory=list)

    def order(self,p,t,target,reason):
        if target<=self.acted or p.trim_at is not None:
            return
        self.acted=target
        qty=sellable(p,target)
        if qty:
            self.requested,self.reason=qty,reason
            p.trim_at=t

    def open(self,p,t,q,fee):
        if not q.opening[t] or q.flags[t]&NO_SELL or p.trigger is not None:
            return 0.
        before=p.trim_at
        cash=partial(p,t,self.requested,q.opening[t],fee)
        self.fills.append((before,t,self.requested,self.reason,p.shares,cash))
        return cash


def protecting(rule,capital,equity,peak):
    if rule.account=="brake":
        return 1-equity/peak>=rule.guard-1e-12
    return bool(rule.account) and peak>=1.10*capital-1e-8 and 1-equity/peak>=rule.guard-1.e-12


def act(state,p,t,q,policy,rule,protect,*,top_up=False,first_only=False):
    """仅消费已知收盘。盘中高点不参与，减仓和退出指令均在未来开盘执行。"""
    price=q.close[t]
    code=p.event.code
    pct=round(prev.old.pct(price,p.price),2)
    x=policy.inputs.at(code,p.event.day,p.entry,t)
    flags=x.flags()
    strong=x.strong(flags)
    state.fading=0 if strong else state.fading+1
    n=len(policy.events)
    reason=policy(p,t,price,(pk.DATES[t]-pk.DATES[p.entry]).days,q)
    early=len(policy.events)>n and policy.events[-1][2]==prev.TRIM
    # 原策略设置的当日意向统一在本层确定数量。前一日挂单不可被重复设置。
    due=p.trim_at==t
    if due:
        p.trim_at=None
    braking=protect and rule.account=="brake"
    protect=protect and rule.account=="exit"
    tail_ok=(strong and p.peak>=20 and pct>max(p.peak-12,p.peak*.5))
    if state.runner:
        if reason and reason!="峰值回撤":
            return reason
        return "" if tail_ok else TAIL
    if reason:
        if (rule.runner and reason=="峰值回撤" and tail_ok and p.trim_at is None
                and not state.early and sellable(p,.75)):
            state.runner=True
            state.order(p,t,.75,"保留趋势底仓")
            return ""
        return reason
    if protect and p.peak>=5 and pct<=p.peak*2/3:
        return RISK
    if early:
        state.early=True
        state.order(p,t,.5,"原风险减半")
        return ""
    if state.early or p.trim_at is not None:
        return ""
    if not state.activated and (due or state.waiting):
        if not protect and strong and pct<rule.delay:
            state.waiting=state.deferred=True
            return ""
        state.activated=True
        state.use_original=braking and not top_up
        state.waiting=False
    if state.activated:
        if state.use_original:
            state.order(p,t,.5,"账户降档减半")
        elif rule.core:
            # 启动时强势卖 1/4，首次即不强卖 1/2。此后持续转弱扩大减仓，不回补。
            target=.25 if strong or (state.acted>0 and state.fading<2) else .5
            if sum(flags)>=2:
                target=.75
            if protect:
                target=max(target,.5)
            state.order(p,t,target,"动态底仓")
        else:
            second=rule.second and (pct>=rule.threshold or state.defer_second)
            if second and rule.late_second and strong:
                state.defer_second=state.deferred=True
                second=False
            target=rule.second if second else rule.first
            if top_up and braking and target<.5 and (not first_only or not state.acted):
                state.order(p,t,.5,"账户降档减半")
            else:
                state.order(p,t,target,"第二档止盈" if target>rule.first else "首次止盈")
    return ""


def finish(p,st,t,closed,q,fee,names):
    sold=q.opening[t] if closed else p.last
    factor=1-fee if closed else 1.
    final=p.trim_cash+p.amount*sold/p.price*factor
    original=p.shares+p.trim_shares
    all_in=original*q.raw_open[p.entry]*sold/p.price*factor
    assert sum(f[2] for f in st.fills)==p.trim_shares
    assert abs(sum(f[5] for f in st.fills)-p.trim_cash)<.001
    assert abs(p.shares*q.raw_open[p.entry]-p.amount)<1e-5
    stock=p.event.code
    return dict(股票=stock,名称=names.get(stock,stock),买入日=DAYS[p.entry],原股数=original,
        投入=round(p.debit,2),减仓次数=len(st.fills),首次减仓=DAYS[st.fills[0][1]] if st.fills else "",
        累计减仓比例=round(100*p.trim_shares/original,3),提前风控=st.early,强势延迟=st.deferred,
        退出留底=st.runner,退出日=DAYS[t] if closed else "",退出原因=p.reason,最高收盘涨幅=p.peak,
        净收益=rate(final,p.debit),净盈亏=round(final-p.debit,2),未减仓收益=rate(all_in,p.debit),
        减仓少赚元=round(all_in-final,2),净峰值=rate(max(st.crest,p.debit),p.debit),
        收盘峰后回吐点=round(100*max(0.,st.crest-final)/p.debit,4),
        减仓记录=" / ".join(f"{DAYS[f[1]]} {f[2]}股" for f in st.fills)),final-p.debit


def rate(x,y):
    return round((x/y-1)*100,5)



def replay(data,inputs,book,key,*,start=pk.START,end=END,capital=1e6,costs=1.,delay=1,
           lag=0,extra=0,omit=(),audit=False,brake_test=None,state_rule=None,top_up=False,
           first_only=False,controller=None,missed_sell_opens=()):
    ctx,core,picks,feats,names=data
    ctrl=controller
    if ctrl is None:
        ctrl=pk.research.GuardController(pk.RULES["bound75"],ctx,capital,core,picks,("early",),pk.MODES["one"],delay)
    ctrl.rule_name,ctrl.feats,ctrl.decisions,ctrl.skip_keys=prev.BOOK,feats,{},set()
    policy=prev.Policy(inputs,prev.RULES[book],costs)
    trace=pk.RiskTrace()
    rule=RULES[key]
    if first_only and not top_up:
        raise ValueError("保留第二档的试验才能单独关闭中途补卖")
    if (state_rule is not None or top_up) and (rule.account!="brake" or brake_test is not None):
        raise ValueError("账户联动仅适用于独立的降档试验")
    if brake_test is not None:
        assert rule.account=="brake"
        rule=replace(rule,guard=brake_test)
    fee=.0013*costs
    begin=next(i for i,d in enumerate(DAYS) if d>=start)
    stop=IDX[end]
    equity=peak=cash=capital
    net=0.
    held,tracks={},{}
    daily,orders,trades,notes=[],[],[],[]
    sale_days=set()
    events={}
    forced={}
    active=0
    for t in range(begin,stop+1):
        cap=ctrl.budget(t,equity,peak)
        if rule.account=="size" and protecting(rule,capital,equity,peak):
            cap=min(cap,equity*.375)
        closed=[]
        for code,p in list(held.items()):
            q=ctx.tapes[code]
            if t in missed_sell_opens or not q.opening[t] or q.flags[t]&NO_SELL:
                continue
            st=tracks[code]
            if p.trigger is not None:
                if t<=p.trigger+lag:
                    continue
                row,pnl=finish(p,st,t,True,q,fee,names)
                trades.append(row)
                cash+=p.amount*q.opening[t]/p.price*(1-fee)
                net+=pnl
                closed.append(dict(code=code,pnl=row["净盈亏"]))
                del held[code],tracks[code]
            elif p.trim_at is not None and t>p.trim_at+lag+extra:
                cash+=st.open(p,t,q,fee)
                signal,filled,qty,reason,left,received=st.fills[-1]
                orders.append(dict(股票=code,名称=names.get(code,code),买入日=DAYS[p.entry],
                    决定日=DAYS[signal],减仓日=DAYS[filled],卖出股数=qty,剩余股数=left,
                    剩余比例=round(100*left/(p.shares+p.trim_shares),2),到账=round(received,2),原因=reason))
        if t-delay>=begin:
            for e in ctrl.stream[t-delay]["break"]:
                code=e.code
                if code in held or len(held)>=ctrl.rule.slots or any(x["code"]==code for x in closed):
                    continue
                if code in ctrl.cooldown and (pk.DATES[t]-ctrl.cooldown[code]).days<30:
                    continue
                q=ctx.tapes[code]
                raw,op=q.raw_open[t],q.opening[t]
                if not raw or q.flags[t]&NO_BUY:
                    continue
                target,blocked=ctrl.target(e,held,cap/ctrl.rule.slots,cap,equity)
                qty=int(target/raw/100)*100
                if blocked or qty<(200 if code.startswith("sh68") else 100):
                    continue
                amount=raw*qty
                debit=amount*(1+.0008*costs)
                if debit>cash or sum(value(p) for p in held.values())+amount>cap:
                    continue
                cash-=debit
                held[code]=Position(e,t,op,amount,debit,qty,op)
                events[code,t]=e
                tracks[code]=Track()
        assert cash>=-1e-6
        # 以全组合当日收盘权益判断保护状态。指令只作用于未来开盘。
        for code,p in held.items():
            p.last=ctx.tapes[code].close[t] or p.last
        invested=sum(value(p) for p in held.values())
        equity=cash+invested
        peak=max(peak,equity)
        guard=(state_rule(t,capital,equity,peak) if state_rule is not None
               else protecting(rule,capital,equity,peak))
        active+=guard
        for code,p in held.items():
            q,st=ctx.tapes[code],tracks[code]
            st.crest=max(st.crest,p.trim_cash+value(p)*(1-fee))
            if q.close[t]:
                change=round(prev.old.pct(p.last,p.price),2)
                p.worst=min(p.worst,change)
                if p.trigger is None:
                    variant=RULES["ref"] if (code,p.entry) in omit else rule
                    reason=act(st,p,t,q,policy,variant,guard and variant.account in ("exit","brake"),
                               top_up=top_up,first_only=first_only)
                    if reason:
                        p.trigger,p.reason=t,reason
                p.peak=max(p.peak,change)
        ctrl.mark(t,held,equity,peak,closed)
        trace.close(DAYS[t],held,invested,equity,peak)
        for stock,p in held.items():
            st=tracks[stock]
            if p.trigger==t and p.reason in FORCED:
                forced[t]=p.reason
            if p.trigger==t or p.trim_at==t:
                sale_days.add(DAYS[t])
            if audit:
                action=("退出" if p.trigger==t else "等退出" if p.trigger is not None
                        else "减仓" if p.trim_at==t else "等减仓" if p.trim_at is not None
                        else "延迟" if st.waiting else "持有")
                notes.append(dict(日期=DAYS[t],股票=stock,名称=names.get(stock,stock),买入日=DAYS[p.entry],
                    股数=p.shares,股价涨幅=rate(p.last,p.price),最高收盘涨幅=p.peak,
                    含减仓净收益=rate(p.trim_cash+value(p)*(1-fee),p.debit),
                    有报价=bool(ctx.tapes[stock].close[t]),收盘决定=action,
                    原因=p.reason if p.trigger is not None else st.reason if p.trim_at is not None else "",
                    账户保护=guard,账户回撤=rate(equity,peak)))
        pnl=sum(value(p)+p.trim_cash-p.debit for p in held.values())
        assert abs(capital+net+pnl-equity)<1e-4
        daily.append(dict(day=DAYS[t],equity=round(equity,2),dd=rate(equity,peak),cap=round(cap,2),
                          room=round(ctrl.room,2),peak=round(peak,2),paused=cap==0,
                          exposure=round(100*invested/equity,4),guard=guard))
    for code,p in held.items():
        row,pnl=finish(p,tracks[code],stop,False,ctx.tapes[code],fee,names)
        net+=pnl
        trades.append(row)
    assert len(ctrl.entries)==len(trades) and abs(capital+net-equity)<1e-4
    return dict(curve=daily,end=round(equity,2),total=rate(equity,capital),dd=-min(x["dd"] for x in daily),
                floor=rate(min(x["equity"] for x in daily),capital),shock=round(max(-trace.double,-trace.system),5),
                entries=set(ctrl.entries),trades=trades,orders=orders,active=active,decisions=notes,
                sales=sale_days,alerts=set(ctrl.alerts)|sale_days,brake=ctrl.counts["brake_days"],
                events=events,forced=forced,blocked=ctrl.locked,risk_log=ctrl.events)



def fixed_trade(inps,policy,rule,x,reference,names):
    """固定起始股数、入场日及基准账户保护路径，不再投资减仓款。"""
    code=x["股票"]
    q=inps.tapes[code]
    day=IDX[x["买入日"]]
    original=reference["events"][code,day]
    qty=x["原股数"]
    amt=qty*q.raw_open[day]
    p=Position(original,day,q.opening[day],amt,amt*1.0008,qty,q.opening[day])
    st=Track()
    fee=.0013
    for t in range(day,IDX[END]+1):
        if p.trigger is not None and q.opening[t] and not q.flags[t]&NO_SELL:
            return finish(p,st,t,True,q,fee,names)[0]
        if p.trim_at is not None and p.trigger is None:
            st.open(p,t,q,fee)
        p.last=q.close[t] or p.last
        st.crest=max(st.crest,p.trim_cash+value(p)*(1-fee))
        if q.close[t]:
            if p.trigger is None:
                equity,peak=reference["nav"][t]
                reason=act(st,p,t,q,policy,rule,protecting(rule,1e6,equity,peak))
                if reason:
                    p.trigger,p.reason=t,reason
            p.peak=max(p.peak,round(prev.old.pct(p.last,p.price),2))
        if t in reference["forced"] and p.trigger is None:
            p.trigger,p.reason=t,reference["forced"][t]
    return finish(p,st,t,False,q,fee,names)[0]


def fixed(data,inputs,book,ref):
    nav={}
    high=1e6
    for x in ref["curve"]:
        high=max(x["equity"],high)
        nav[IDX[x["day"]]]=x["equity"],high
    reference=dict(nav=nav,events=ref["events"],forced=ref["forced"])
    output=[]
    for key in RULES:
        policy=prev.Policy(inputs,prev.RULES[book])
        for x in ref["trades"]:
            if not x["退出日"]:
                continue
            y=fixed_trade(inputs,policy,RULES[key],x,reference,data[4])
            if key=="ref":
                assert x==y,(book,x,y)
            output.append(dict(底仓=book,方案=key,股票=x["股票"],名称=x["名称"],买入日=x["买入日"],
                股数=x["原股数"],原峰值=x["最高收盘涨幅"],原净收益=x["净收益"],新净收益=y["净收益"],
                不减仓参照=x["未减仓收益"],原卖出=x["退出日"],新卖出=y["退出日"],
                原减仓=x["减仓记录"],新减仓=y["减仓记录"],对照风控提前减半=x["提前风控"],
                调整盈亏=round(y["净盈亏"]-x["净盈亏"],2),
                对照回吐=x["收盘峰后回吐点"],新回吐=y["收盘峰后回吐点"],
                改变成交=x["减仓记录"]!=y["减仓记录"] or x["退出日"]!=y["退出日"]))
    return output


def sensitivity(part,cut):
    active=[x for x in part if x["改变成交"]]
    big=[x for x in part if x["不减仓参照"]>=cut]
    missed=[x for x in big if x["原净收益"]<cut]
    return dict(门槛=cut,已平=len(part),改变成交=len(active),未减可达=len(big),减仓错失=len(missed),
                追回=sum(x["新净收益"]>=cut for x in missed),
                全部升档=sum(x["新净收益"]>=cut>x["原净收益"] for x in part),
                全部降档=sum(x["新净收益"]<cut<=x["原净收益"] for x in part),
                改善=sum(x["调整盈亏"]>0 for x in active),变差=sum(x["调整盈亏"]<0 for x in active),
                强股变化元=round(sum(x["调整盈亏"] for x in big),2),
                其余变化元=round(sum(x["调整盈亏"] for x in part if x["不减仓参照"]<cut),2),
                合计变化元=round(sum(x["调整盈亏"] for x in part),2),
                改动原平均回吐=round(fmean(x["对照回吐"] for x in active),4) if active else None,
                改动新平均回吐=round(fmean(x["新回吐"] for x in active),4) if active else None)


def stats(book,key,case,ref,r):
    done=[x for x in r["trades"] if x["退出日"]]
    def lookup(z):
        return {(x["股票"],x["买入日"]):x["净盈亏"] for x in z["trades"]}
    a,b=lookup(ref),lookup(r)
    common=sum(b[k]-a[k] for k in b.keys()&a.keys())
    new=sum(b[k] for k in b.keys()-a.keys())
    missed=sum(a[k] for k in a.keys()-b.keys())
    diff=r["end"]-ref["end"]
    assert abs(diff-common-new+missed)<1.
    return dict(底仓=book,方案=key,原卖法=BOOKS[book],试验=RULES[key].label,情景=case,
        累计收益=r["total"],相较对照点=round(r["total"]-ref["total"],5),最大回撤=r["dd"],
        压力回撤=r["shock"],最低相对本金=r["floor"],回撤合规=r["dd"]<=15,期末权益=r["end"],
        账户变化元=round(diff,2),共同买点变化=round(common,2),新增买点贡献=round(new,2),缺席买点影响=round(-missed,2),
        开仓=len(r["trades"]),已平仓=len(done),新增=len(b.keys()-a.keys()),缺席=len(a.keys()-b.keys()),
        赚二十=sum(x["净收益"]>=20 for x in done),亏八=sum(x["净收益"]<=-8 for x in done),
        最差单笔=min((x["净收益"] for x in done),default=None),
        平均仓位=round(fmean(x["exposure"] for x in r["curve"]),4),
        卖出决定日=len(r["sales"]),新增卖出决定日=len(r["sales"]-ref["sales"]),
        提醒日=len(r["alerts"]),新增提醒日=len(r["alerts"]-ref["alerts"]),减仓成交=len(r["orders"]),
        多次减仓=sum(x["减仓次数"]>=2 for x in r["trades"]),
        延迟持仓=sum(x["强势延迟"] for x in r["trades"]),保留底仓=sum(x["退出留底"] for x in r["trades"]),
        保护状态日=r["active"],收紧退出=sum(x["退出原因"]==RISK for x in r["trades"]),
        降档天数=r["brake"],停开仓天数=sum(x["paused"] for x in r["curve"]),
        触发永久停开仓=r["blocked"],触发记录=" / ".join(f"{d} {v}" for d,v,p in r["risk_log"]),
        账户低点日=min(r["curve"],key=lambda x:x["dd"])["day"])



def robust(book,key,ref,r):
    changes=log_path([x["equity"] for x in r["curve"]],1e6)
    old=log_path([x["equity"] for x in ref["curve"]],1e6)
    for width in (20,60):
        summary=resample_pair(changes,old,width,3000)
        dd=prev.resampled_drawdowns(changes,width,3000)
        yield dict(底仓=book,方案=key,区块长度=width,次数=3000,差值下限=summary["low"],
                   差值中位=summary["median"],差值上限=summary["high"],未跑赢=summary["nonpositive"],
                   最大回撤九十五分位=round(dd[2849],4),回撤超十五=sum(x>15 for x in dd))


def annual(book,key,ref,r):
    left=right=1e6
    for year in sorted({x["day"][:4] for x in ref["curve"]}):
        a,b=[next(x["equity"] for x in reversed(z["curve"]) if x["day"][:4]==year)
             for z in (r,ref)]
        yield dict(底仓=book,方案=key,年份=year,收益=rate(a,left),对照收益=rate(b,right),
                   相差点=round(rate(a,left)-rate(b,right),5),
                   卖出决定日=sum(day[:4]==year for day in r["sales"]))
        left,right=a,b


def influence(data,inputs,book,key,ref,part):
    by_gain=sorted(part,key=lambda x:x["调整盈亏"],reverse=True)
    for label,sub in (("最有利1笔",by_gain[:1]),("最有利3笔",by_gain[:3]),
                      ("最有利5笔",by_gain[:5]),("最不利1笔",by_gain[-1:])):
        dropped={(x["股票"],IDX[x["买入日"]]) for x in sub}
        trial=replay(data,inputs,book,key,omit=dropped)
        yield dict(底仓=book,方案=key,恢复原卖法=label,股票="、".join(x["名称"] for x in sub),
                   重新回放累计=trial["total"],最大回撤=trial["dd"],
                   相较对照点=round(trial["total"]-ref["total"],5),
                   较对照变化元=round(trial["end"]-ref["end"],2))


def rolling(data,inputs):
    # 同上轮使用固定24个月期限，每季开始，不将窗口当作独立样本。
    for y in range(int(pk.LONG[:4]),int(END[:4])):
        for m in (1,4,7,10):
            start,bound=f"{y}-{m:02d}-01",f"{y+2}-{m:02d}-01"
            if start<pk.LONG or bound>END:
                continue
            end=max(d for d in DAYS if d<bound)
            for book in BOOKS:
                for key in ("ref","two3","two4","later","core","guard","main","step15","step25",
                            "late_second","brake_half"):
                    r=replay(data,inputs,book,key,start=start,end=end)
                    if key=="ref":
                        ref=r
                    yield dict(开始=r["curve"][0]["day"],结束=end,**stats(book,key,start,ref,r))


def common_end(data,inputs):
    """同一批季度起点一直运行到样本末。相邻阈值只改变卖出模式切换，不改变账户风控。"""
    for y in range(int(pk.LONG[:4]),int(END[:4])):
        for m in (1,4,7,10):
            start=f"{y}-{m:02d}-01"
            if start<pk.LONG or f"{y+2}-{m:02d}-01">END:
                continue
            for book in BOOKS:
                for key,guard in (("ref",None),("two3",None),("step25",None),
                                  ("brake_half",.05),("brake_half",.06),("brake_half",.07)):
                    r=replay(data,inputs,book,key,start=start,brake_test=guard)
                    if key=="ref":
                        ref=r
                    yield dict(开始=r["curve"][0]["day"],结束=END,
                               切换回撤百分比=round(guard*100) if guard else None,
                               **stats(book,key,start,ref,r))


def verify(r,expected):
    assert abs(r["end"]-float(expected["期末资产"]))<.01
    assert abs(r["dd"]-float(expected["最大回撤"]))<.0001
    assert abs(r["shock"]-float(expected["最差压力回撤"]))<.0001
    assert len(r["entries"])==int(expected["买入"])
    assert len(r["orders"])==int(expected["减半总成交"])


def main():
    data=pk.research.prepare_strategy_data()
    inputs=prev.Inputs(data)
    historical={(x["情景"],x["规则"]):x for x in read(prev.OUT/"账户回放.csv")}
    old=read(prev.OUT/"逐日净值.csv")
    paths=[dict(日期=x["日期"]) for x in old]
    summary,trades,orders,fixed_rows,grade,yearly,checks=[],[],[],[],[],[],[]
    concentration,notes,diagnostic=[],[],[]
    for case,params in CASES.items():
        for book in BOOKS:
            for key in RULES:
                r=replay(data,inputs,book,key,**params,
                         audit=case=="全期" and key in ("ref","main","two3","two4","core","later"))
                if key=="ref":
                    ref=r
                    if case in pk.CASES:
                        verify(r,historical[case,book])
                if key=="later" and book=="base" and case in pk.CASES:
                    verify(r,historical[case,"strong"])
                summary.append(stats(book,key,case,ref,r))
                if case in ("2020起","卖出晚一日","全期") and key in (
                        "ref","two3","two4","step25","main","late_second","brake_half"):
                    for x in r["curve"]:
                        diagnostic.append(dict(底仓=book,方案=key,情景=case,日期=x["day"],
                            净值元=x["equity"],历史高点=x["peak"],收盘回撤=x["dd"],
                            当日开仓总预算=x["cap"],当日风险余量=x["room"],
                            收盘仓位=x["exposure"],保护开启=x["guard"]))
                if case!="全期":
                    continue
                for target,point,before in zip(paths,r["curve"],old,strict=True):
                    assert target["日期"]==point["day"]==before["日期"]
                    target[book+"_"+key]=point["equity"]
                    if key=="ref":
                        assert point["equity"]==float(before[book])
                    if key=="later" and book=="base":
                        assert point["equity"]==float(before["strong"])
                if key=="ref":
                    group=fixed(data,inputs,book,ref)
                    fixed_rows.extend(group)
                sub=[x for x in group if x["方案"]==key]
                for cut in (15,20,25,30):
                    grade.append(dict(底仓=book,方案=key,**sensitivity(sub,cut)))
                trades.extend(dict(底仓=book,方案=key,**x) for x in r["trades"])
                orders.extend(dict(底仓=book,方案=key,**x) for x in r["orders"])
                notes.extend(dict(底仓=book,方案=key,**x) for x in r["decisions"])
                yearly.extend(annual(book,key,ref,r))
                if key in ("ref","two3","two4","main","later","guard","core","late_second","step25"):
                    checks.extend(robust(book,key,ref,r))
                if key in ("two3","two4","main"):
                    concentration.extend(influence(data,inputs,book,key,ref,sub))
        print("核验完成",case,len(summary),flush=True)
    windows=list(rolling(data,inputs))
    anchored=list(common_end(data,inputs))
    OUT.mkdir(parents=True,exist_ok=True)
    for name,rows in dict(账户回放=summary,两年滚动=windows,变更起点=anchored,每笔持仓=trades,减仓流水=orders,
                          固定买点=fixed_rows,错过大涨股=grade,年度收益=yearly,配对抽样=checks,
                          关键交易影响=concentration,每日判断=notes,逐日净值=paths,仓位保护路径=diagnostic).items():
        write_csv(OUT/(name+".csv"),rows)
    print(OUT)


if __name__=="__main__":
    main()
