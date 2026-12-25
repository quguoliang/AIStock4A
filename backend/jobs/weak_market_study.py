"""弱市行业放行研究。用冻结的候选和价量，不运行任何线上任务。"""
from collections import defaultdict,Counter
from dataclasses import dataclass
from statistics import fmean,median
from random import Random
import json

from jobs.filter_history import (BASE,BENCH,BULL,CACHE,DAYS,END,EXITS,IDX,MODES,Plan,
    REF,RULES,RiskTrace,START,Signal,quotes,read,series,simulate,write_csv)
from strategy_lab.signals import NO_BUY
from strategy_lab.allocation import Context,correlation,changes
from strategy_lab.combo import Shared
from strategy_lab.robustness import log_path,resample_pair
from filter_lab.comparison import window

OUT=BASE/"weak_market_study"
RECENT="2025-01-01"
FIRST="2022-01-04"


def inputs():
    markets=read(BASE/"market_effect/market.csv")
    assert [m['day'] for m in markets]==DAYS[IDX[FIRST]:]
    active={IDX[m["day"]]:float(m["volume_ratio"])>1 for m in markets}
    assert all(BULL[IDX[m["day"]]]==(m["pass_trend"]=="True") for m in markets)
    # 保留当日原始排序，最多使用一个埋伏候选。绝不读取候选表的事后成交字段。
    by_day=defaultdict(list)
    codes=set()
    for r in read(BASE/"entry_timing/signals.csv"):
        if r["market"]!="all" or r["method"] not in ("early","break"):continue
        t=IDX[r["day"]]
        kind="early" if r["method"]=="early" else "A"
        if kind=="early" and any(e.kind=="early" for e in by_day[t]):continue
        assert r["origin"]==r["day"] and float(r["move"])<5
        codes.add(r["code"])
        by_day[t].append(Signal(r["code"],t,kind,"埋伏" if kind=="early" else "趋势",0.,float(r["move"])))
    assert len([e for t,v in by_day.items() if BULL[t] for e in v if e.kind=="A"])==407
    ref=[(r["day"],r["code"]) for r in read(REF/"candidates.csv") if r["method"]=="early" and r["day"]>=FIRST]
    assert [(DAYS[t],e.code) for t in sorted(by_day) if active[t] for e in by_day[t] if e.kind=="early"]==ref
    return active,by_day,codes


def gate(e,active):
    return BULL[e.day] if e.kind=="A" else active[e.day]


def association(ctx,e):
    t=e.day
    # 昨日以前的联动决定映射，行业强弱可使用当日收盘。
    k=ctx.industry(e.code,t-1)
    if not k:return None
    q=ctx.sectors[k]
    corr=correlation(changes(ctx.tapes[e.code].close,t-1),changes(q,t-1))
    scores=sorted(((v[t]/v[t-5]-1,s) for s,v in ctx.sectors.items() if v[t] and v[t-5]),reverse=True)
    if len(scores)<110 or not q[t] or not q[t-5] or not q[t-20]:return None
    rank=next(i for i,(_,s) in enumerate(scores,1) if s==k)
    return dict(sector=k,corr=corr,rank=rank,r5=100*(q[t]/q[t-5]-1),r20=100*(q[t]/q[t-20]-1))


def strong(info,n=10,min_corr=.4):
    return bool(info and info['corr']>=min_corr and info['rank']<=n and info['r5']>0 and info['r20']>0)


def key(e):return (e.day,e.code,e.kind)


def prepare():
    active,pool,codes=inputs()
    print(len(codes),"只股票")
    catalog=json.loads((CACHE/"sw_close/catalog.json").read_text())
    assert catalog["end"]==END
    tapes={c:quotes(c,rs,IDX,BULL) for c,rs in series(codes)}
    assert set(tapes)==codes
    ctx=Context(BENCH,tapes,catalog["series"])
    info={}
    for t,events in pool.items():
        for e in events:
            if not gate(e,active):
                info[key(e)]=association(ctx,e)
    print(Counter((kind,BULL[t],active[t],bool(v),strong(v)) for (t,c,kind),v in info.items()))
    return ctx,active,pool,info


@dataclass(frozen=True)
class Rule:
    label:str
    mode:str="none"
    share:float=1.
    cap:int=0
    rank:int=10
    corr:float=.4


RULES_TEST={
    "base":Rule("现行组合"),
    "trend":Rule("取消指数条件","trend"),
    "amount":Rule("取消成交额条件","amount"),
    "all":Rule("两项全部取消","all"),
    "weak_any":Rule("弱市不筛行业·半份一席","any",.5,1),
    "main":Rule("弱市强行业·半份一席","both",.5,1),
    "onlyA":Rule("只放行趋势","onlyA",.5,1),
    "onlyE":Rule("只放行埋伏","onlyE",.5,1),
    "full":Rule("弱市强行业·整份一席","both",1.,1),
    "uncapped":Rule("弱市强行业·正常仓位","both"),
    "liquid":Rule("弱市强行业·仅放量日","liquid",.5,1),
    "idle":Rule("仅空仓且无原计划时","idle",.5,1),
    "priority":Rule("原计划优先·仅补趋势","priority",.5,1),
    "top5":Rule("行业前五","both",.5,1,5),
    "top20":Rule("行业前二十","both",.5,1,20),
    "corr50":Rule("联动至少0.5","both",.5,1,10,.5),
    "dry":Rule("弱市强行业·仅缩量日","dry",.5,1),
}


def choose(data,rule,selected=None):
    ctx,active,pool,info=data
    if selected is not None:return selected
    out=set()
    for k,v in info.items():
        t,c,kind=k
        if rule.mode=="none":continue
        if rule.mode in ("all","trend","amount"):
            if rule.mode=="all" or (rule.mode=="trend")== (kind=="A"):out.add(k)
            continue
        if BULL[t]:continue
        if rule.mode in ("onlyA","priority","idle") and kind!="A":continue
        if rule.mode=="onlyE" and kind!="early":continue
        if rule.mode=="liquid" and not active[t]:continue
        if rule.mode=="dry" and active[t]:continue
        if rule.mode=="any" or strong(v,rule.rank,rule.corr):out.add(k)
    return out


class Controller(Shared):
    def mark(self,t,held,equity,peak,closed):
        # 次级试验把新增突破排在原组合计划之后，不提前占用原埋伏选择。
        if self.test.mode not in ("priority","idle") or BULL[t]:
            return super().mark(t,held,equity,peak,closed)
        group=self.stream[t]["break"]
        more=group[:]
        group.clear()
        super().mark(t,held,equity,peak,closed)
        if self.locked or t+self.delay<=self.pause_until:return
        if self.test.mode=="idle" and (held or group):return
        if any(key(p.event) in self.extra for p in held.values()):return
        additions=[e for e in more if e.code not in {x.code for x in group} and e.code not in held]
        if additions:
            group.extend(additions)
            self.alerts.setdefault(DAYS[t],{"main":"","extra":"","exits":""})["main"]=" ".join(e.code for e in additions)

    def target(self,e,held,unit,limit,equity):
        budget,reason=super().target(e,held,unit,limit,equity)
        if reason or key(e) not in self.extra:return budget,reason
        if self.test.cap and sum(key(p.event) in self.extra for p in held.values())>=self.test.cap:
            return 0.,"extra_full"
        return budget*self.test.share,""


def replay(data,rule,start=START,end=END,capital=1e6,costs=1.,delay=1,lag=0,selected=None):
    ctx,active,pool,info=data
    extra=choose(data,rule,selected)
    core=[{"break":[]} for _ in DAYS]
    picks=[{} for _ in DAYS]
    for t,events in pool.items():
        for e in events:
            if not gate(e,active) and key(e) not in extra:continue
            if e.kind=='early':picks[t]['early']=e
            else:core[t]["break"].append(e)
    ctrl=Controller(RULES["bound75"],ctx,capital,core,picks,("early",),MODES["one"],delay)
    ctrl.test,ctrl.extra=rule,extra
    period={k:v for k,v in BENCH.items() if k<=end}
    plan=Plan("early_one","break",capital=capital,resize=True,budget=.75,costs=costs,delay=delay)
    trace=RiskTrace()
    a,curve,tx=simulate(plan,ctx.tapes,ctrl.stream,period,start,trace=trace,sizing=ctrl,
                       exit_policy=EXITS["d20_trim"],exit_lag=lag)
    entries={(IDX[d]-delay,c,m) for (c,d),m in ctrl.entries.items()}
    closed={(IDX[r['signal']],r['code'],ctrl.entries[r['code'],r['entry']]):r for r in tx}
    assert len(entries)==len(closed)+len(a["open"]) and closed.keys()<=entries
    assert abs(curve[-1]['equity']-capital-sum(x['pnl'] for x in tx+a['open']))<.01*(1+len(entries))
    return dict(a=a,curve=curve,closed=closed,entries=entries,extra=extra,alerts=set(ctrl.alerts),
                stress=max(-trace.double,-trace.system),locked=ctrl.locked,orders=trace.orders)


def check(data):
    baseline=replay(data,RULES_TEST['base'])
    expected=json.loads((REF/"study.json").read_text())
    assert [r['equity'] for r in baseline["curve"]]==expected["equity"]["early_one"]["full"]
    assert {(IDX[r['day']],r['code'],r['source']) for r in read(REF/'orders.csv')
        if r['rule']=='early_one' and r['decision']=='bought'}==baseline['entries']
    return baseline


def outcome(ctx,k,end=END,delay=1):
    t,c,_=k
    q=ctx.tapes[c]
    part=[dict(quotes={c:[q.opening[j],q.raw_open[j],q.close[j],q.flags[j]]})
          for j in range(t+delay,min(t+delay+20,IDX[end]+1))]
    return window(part,0,c)


def stats(b,r,case,name):
    s=r['a']
    both=b['entries']&r['entries']
    more=r['entries']-both
    less=b['entries']-both
    ex=r['entries']&r['extra']
    assert ex<=more
    def pnl(run,keys):
        return round(sum(run['closed'][k]['pnl'] for k in sorted(keys) if k in run['closed']),2)
    tx=[r['closed'][k] for k in sorted(ex) if k in r['closed']]
    change=round(r['curve'][-1]['equity']-b['curve'][-1]['equity'],2)
    common=round(pnl(r,both)-pnl(b,both),2)
    floating=round(sum(x["pnl"] for x in s['open'])-sum(x["pnl"] for x in b['a']['open']),2)
    assert abs(change-(pnl(r,more)-pnl(b,less)+common+floating))<.01*(len(b['entries'])+len(r['entries'])+2)
    return dict(场景=case,规则=name,方案=RULES_TEST[name].label,收益=s['total'],最大回撤=-s['dd'],
                收益差=round(s['total']-b['a']['total'],3),期末资产差=change,最差压力回撤=round(r['stress'],4),
                初始本金最低收益=s["min_principal"],停开仓=r["locked"],平均仓位=round(s["exposure"],3),
                买入=len(r["entries"]),净增买入=len(more)-len(less),直接放行=len(ex),
                趋势放行=sum(k[2]=="A" for k in ex),埋伏放行=sum(k[2]=="early" for k in ex),
                放行已平=len(tx),放行胜笔=sum(v['pnl']>0 for v in tx),放行盈亏=pnl(r,ex),
                放行最差单笔收益=min((v['pct'] for v in tx),default=None),
                其他新增=len(more-ex),其他新增盈亏=pnl(r,more-ex),缺席原买点=len(less),缺席原盈亏=pnl(b,less),
                共同交易盈亏差=common,未平仓盈亏差=floating,新增计划日=len(r['alerts']-b['alerts']))


def trial(data):
    OUT.mkdir(exist_ok=True)
    ctx,active,pool,info=data
    ref=check(data)
    cases={'全期':{},'前段':dict(end="2024-12-31"),'近期':dict(start=RECENT),
        '十万元':dict(capital=1e5),'双倍费用':dict(costs=2.),
        '买卖晚一日':dict(delay=2,lag=1),'晚一日且双倍费用':dict(delay=2,lag=1,costs=2.)}
    results,ledger,blocks,paths=[],[],[],{}
    names={r['code']:r['name'] for r in json.loads((BASE.parent/'snapshot/stock_names.json').read_text())['items']}
    for case,cfg in cases.items():
        print(case,flush=True)
        b=ref if not cfg else replay(data,RULES_TEST["base"],**cfg)
        for name,rule in RULES_TEST.items():
            r=replay(data,rule,**cfg) if name!='base' else b
            row=stats(b,r,case,name)
            results.append(row)
            if case!='全期':continue
            paths[name]=[x["equity"] for x in r['curve']]
            if name in ('main','onlyE','onlyA','liquid','dry','idle','priority','full','top5','corr50'):
                ci=resample_pair(log_path(paths[name],1e6),log_path(paths['base'],1e6),20,draws=3000)
                blocks.append(dict(规则=name,方案=rule.label,**ci))
            extra=r["extra"]&r['entries']
            omitted=b['entries']-r['entries']
            for k in sorted(omitted|(r['entries']-b['entries'])):
                t,c,kind=k
                old=k in omitted
                detail=(b if old else r)['closed'].get(k,{})
                m=info.get(k) or {}
                w=outcome(ctx,k)
                ledger.append(dict(规则=name,方案=rule.label,类型='缺席原买点' if old else '直接放行' if k in extra else '其他新增',
                    信号日=DAYS[t],买入日=DAYS[t+1],股票=c,名称=names.get(c,c),来源='趋势' if kind=="A" else '埋伏',
                    对方未成交原因=(r if old else b)['orders'].get((c,t,'break' if kind=='A' else kind),'未进计划'),
                    指数站上均线=BULL[t],成交额活跃=active[t],关联行业=m.get('sector'),相关系数=m.get('corr'),
                    行业排名=m.get('rank'),行业5日涨幅=m.get('r5'),行业20日涨幅=m.get('r20'),
                    平仓日=detail.get('exit'),股数=detail.get("shares"),交易盈亏=detail.get('pnl'),
                    交易收益率=detail.get("pct"),退出原因=detail.get("reason"),完整20日=w['ready'],
                    重挫=w['severe'] if w['ready'] else None,大涨=w['winner'] if w['ready'] else None))
            for what,subset in [('放行',extra),('缺席',omitted)]:
                items=[outcome(ctx,k) for k in subset]
                row[what+'满期']=sum(x['ready'] for x in items)
                row[what+'大涨']=sum(x['winner'] for x in items)
                row[what+'重挫']=sum(x['severe'] for x in items)
            print(name,row["收益"],row["最大回撤"],len(extra),len(omitted),row["放行盈亏"],row["缺席原盈亏"],flush=True)
    write_csv(OUT/"情景.csv",results)
    write_csv(OUT/"逐笔.csv",ledger)
    write_csv(OUT/"区块抽样.csv",blocks)
    write_csv(OUT/"逐日净值.csv",[dict(日期=r["day"],**{k:v[i] for k,v in paths.items()})
              for i,r in enumerate(ref['curve'])])
    return results


def placebo(data,n=250):
    # 按年度、信号类型、成交额状态，等量抽取可识别行业的弱市候选。仅检验，不能用于实盘选股。
    ctx,active,pool,info=data
    rng=Random(23122026)
    strata=defaultdict(list)
    observed=choose(data,RULES_TEST['main'])
    for k,v in sorted(info.items()):
        if v and not BULL[k[0]]:
            strata[DAYS[k[0]][:4],k[2],active[k[0]]].append(k)
    sizes={s:sum(k in observed for k in items) for s,items in strata.items()}
    rows=[]
    for _ in range(n):
        take={k for s,items in strata.items() for k in rng.sample(items,sizes[s])}
        assert len(take)==len(observed)
        run=replay(data,RULES_TEST["main"],selected=take)
        ex=run['entries']&take
        rows.append(dict(累计收益=run['a']['total'],最大回撤=-run['a']['dd'],放行买入=len(ex),
                         放行盈亏=round(sum(r['pnl'] for k,r in run['closed'].items() if k in ex),2)))
    write_csv(OUT/"随机对照.csv",rows)
    print("对照中位数",median(x['累计收益'] for x in rows),median(x['放行盈亏'] for x in rows))


def diagnostic(data):
    """只在账户回放结束后，逐日对比被拦截的同类信号。"""
    ctx,active,_,info=data
    groups=defaultdict(list)
    rows=[]
    for k,v in sorted(info.items()):
        t,c,kind=k
        if BULL[t] or not v or t+20>=len(DAYS):
            continue
        q=ctx.tapes[c]
        if not q.raw_open[t+1] or not q.opening[t+1] or q.flags[t+1]&NO_BUY:
            continue
        w=outcome(ctx,k)
        if not w['ready']:
            continue
        gain=100*(q.close[t+20]/q.opening[t+1]-1)
        groups[t,kind,strong(v)].append(gain)
        rows.append(dict(信号日=DAYS[t],股票=c,类型=kind,成交额活跃=active[t],强行业=strong(v),
                         关联行业=v['sector'],行业排名=v['rank'],毛收益20日=round(gain,4),
                         大涨=w['winner'],重挫=w['severe']))
    write_csv(OUT/"弱市候选.csv",rows)
    pairs=[]
    for (t,kind,is_strong),x in sorted(groups.items()):
        y=groups.get((t,kind,False))
        if is_strong and y:
            pairs.append(dict(信号日=DAYS[t],类型=kind,成交额活跃=active[t],
                              强行业数=len(x),其他数=len(y),强行业均值=round(fmean(x),4),
                              其他均值=round(fmean(y),4),差值=round(fmean(x)-fmean(y),4)))
    write_csv(OUT/"同日对照.csv",pairs)


if __name__=="__main__":
    data=prepare()
    trial(data)
    placebo(data)
    diagnostic(data)

