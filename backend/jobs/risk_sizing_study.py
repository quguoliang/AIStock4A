"""第四阶段独立研究，使用冻结的历史候选，不读写官网、推送或模拟账本。"""
from collections import defaultdict
import json
import sys

from jobs.filter_history import (BASE, BENCH, BULL, DAYS, END, HD, IDX, LONG, REF, START,
    Context, EXITS, MODES, Plan, RULES, RiskTrace, assess, atomic, quotes, read, read_data,
    series, signals, simulate, write_csv)
from strategy_lab.combo import Shared
from filter_lab.comparison import window

OUT=BASE/"risk_sizing"
HOT=50
TURN=10
POLICIES={"base":"原组合","skip":"完全放弃","half":"减半买入","third":"三分之一",
          "grade":"风险分级","later":"分级并在持仓升温时减半"}


def prepare():
    core,picks,codes=signals()
    tapes,returns={},{}
    focus={}
    wanted=defaultdict(set)
    for i,g in enumerate(core):
        for e in g["break"]+list(picks[i].values()):
            wanted[e.code].add(DAYS[i])
    wanted[HD].add("2026-12-11")
    for code,rs in series(codes):
        tapes[code]=quotes(code,rs,IDX,BULL)
        for i,r in enumerate(rs):
            if i<20:continue
            day=r['date']
            v=(r['close']/rs[i-20]['close']-1)*100
            key=(IDX[day],code)
            if v>=30 or day in wanted[code]:
                returns[key]=v
            if v>=HOT and day in wanted[code]:
                focus[day+'_'+code]=dict(price=r['raw_close'],chg20=v)
    if any((IDX[d],code) not in returns for code,days in wanted.items() for d in days):
        raise ValueError("信号缺价格")
    return Context(BENCH,tapes,{}),core,picks,returns,focus


def evidence():
    p=OUT/"evidence.json"
    return json.loads(p.read_text()) if p.exists() else read_data("extra")


def collect():
    from jobs.filter_history_sources import exchange,notices
    import time
    focus=json.loads((OUT/"focus.json").read_text())
    cache=evidence()
    keys=set(focus)&set(read_data("inputs"))
    if (OUT/"evaluated.json").exists():
        keys.update(json.loads((OUT/"evaluated.json").read_text()))
    for k in sorted(keys):
        d,c=k.split('_')
        v=cache.setdefault(k,{})
        for r in v.get("listed_details",[]):
            if "连续" not in r["EXPLANATION"] and abs(r["CLOSE_PRICE"]-focus[k]["price"])<.011:
                v["turn"]=r["TURNOVERRATE"]
        if v.get("turn") is None:
            try:v.update(historical_turn(d,c,focus[k]["price"]))
            except Exception as ex:print(k,"float",type(ex).__name__)
        for field,get in [('board' ,lambda:exchange(d,c)),
                          ('notices',lambda:notices(d,c))]:
            if v.get(field) is None:
                time.sleep(.5)
                try:v[field]=get()
                except Exception as e:print(k,field,type(e).__name__)
        print(k,v.get("turn"),v.get("board"),len(v.get("notices",[])))
        atomic(OUT/"evidence.json",cache)


def historical_turn(day,code,price):
    import duckdb
    from jobs.filter_history_sources import query,code_to_ths
    from jobs.filter_history import CACHE
    ticker=code_to_ths(code)
    rows=query(reportName="RPT_F10_EH_EQUITY",columns="SECUCODE,END_DATE,LISTED_A_SHARES",
        filter=f'(SECUCODE="{ticker}")(END_DATE<=\'{day}\')',pageNumber=1,pageSize=100,
        source="HSF10",client="PC")
    seen=max((r for r in rows if r["SECUCODE"]==ticker and r["END_DATE"][:10]<=day),
             key=lambda r:r["END_DATE"])
    with duckdb.connect() as db:
        row=db.execute("""select volume,close_price from read_parquet(?) where thscode=?
            and strftime(epoch_ms(date_ms::bigint)+interval '8 hour','%Y-%m-%d')=?""",
            [str(CACHE/"raw/market_dumps/daily-k.parquet"),ticker,day]).fetchone()
    if not row or abs(row[1]-price)>.011 or not seen["LISTED_A_SHARES"]:
        raise ValueError("价格或流通股本未对齐")
    return dict(turn=100*row[0]/seen["LISTED_A_SHARES"],volume=row[0],float_shares=seen["LISTED_A_SHARES"],
                effective=seen["END_DATE"][:10])


def flags(day,item):
    # 只使用收盘日及此前已标日期的公告，不能用后续交易结果决定仓位。
    notices=[r for r in item.get("notices",[]) if r["date"]<=day]
    report=assess(day,{},events=dict(notices=notices,notice_day=day))
    warn=report["categories"][3]["score"] if notices else None
    return dict(turn=item.get("turn"),warn=bool(warn) if notices else None,
                board=(item.get("board") or {}).get("listed"))


def fraction(policy,change,event,cut=HOT):
    if policy=="base" or change<cut:return 1.
    if policy=="skip":return 0.
    if policy=="half":return .5
    if policy=="third":return 1/3
    if policy not in ("grade","later"):raise ValueError(policy)
    if event.get("warn") and event.get("board"):return 0.
    if event.get("warn") or event.get("board") or (event.get("turn") or 0)>=TURN:return 1/3
    return .5


class Sizing(Shared):
    def target(self,e,held,unit,limit,equity):
        amount,reason=super().target(e,held,unit,limit,equity)
        if reason:return amount,reason
        key=(e.day,e.code)
        if key in self.exclude:return 0.,"stress"
        change=self.changes[key]
        if change>=HOT:self.used.add(key)
        part=fraction(self.policy,change,self.evidence.get(key,{}),self.cut)
        self.decisions[key]=(amount,part)
        return (amount*part,"") if part else (0.,"risk")


def replay(data,policy,start=START,capital=1e6,cut=HOT,costs=1.,delay=1,lag=0,exclude=(),end=END):
    ctx,core,picks,changes,facts=data
    plan=Plan("early_one","break",capital=capital,resize=True,budget=.75,costs=costs,delay=delay)
    ctrl=Sizing(RULES["bound75"],ctx,capital,core,picks,("early",),MODES["one"],delay)
    ctrl.decisions,ctrl.used,ctrl.exclude={},set(),set(exclude)
    ctrl.changes,ctrl.evidence,ctrl.policy,ctrl.cut=changes,facts,policy,cut
    requested=set()
    def exit_rule(p,t,price,age,tape):
        reason=EXITS["d20_trim"](p,t,price,age,tape)
        if policy=="later" and not reason and p.trim_day is None and p.trim_at is None:
            if changes[p.event.day,p.event.code]<cut and changes.get((t,p.event.code),0)>=cut:
                p.trim_at=t
                requested.add((p.event.day,p.event.code))
        return reason
    trace=RiskTrace()
    period={d:v for d,v in BENCH.items() if d<=end}
    a,curve,tx=simulate(plan,ctx.tapes,ctrl.stream,period,start,trace=trace,sizing=ctrl,
                        exit_policy=exit_rule,exit_lag=lag)
    trades={(IDX[r["signal"]],r["code"]):r for r in tx}
    entries={(IDX[day]-delay,c) for c,day in ctrl.entries}
    assert len(entries)==len(tx)+len(a["open"]) and set(trades)<=entries
    assert abs(curve[-1]["equity"]-capital-sum(r["pnl"] for r in tx+a["open"]))<.01*(len(entries)+1)
    for key in entries:
        assert ctrl.decisions[key][1]>0
    return dict(stats=a,curve=curve,entries=entries,trades=trades,orders=ctrl.decisions,
                used=ctrl.used,requested=requested,shock=min(trace.double,trace.system),
                extra=sum(bool(trades[k]["trim_day"]) for k in requested if k in trades))


def setup():
    ctx,core,picks,changes,focus=prepare()
    atomic(OUT/"focus.json",focus)
    facts={(IDX[k[:10]],k[11:]):flags(k[:10],v) for k,v in evidence().items() if k in focus}
    return ctx,core,picks,changes,facts


def observe(ctx,k):
    i,code=k
    tape=ctx.tapes[code]
    rows=[dict(quotes={code:[tape.opening[j],tape.raw_open[j],tape.close[j],tape.flags[j]]})
          for j in range(i+1,min(i+21,len(DAYS)))]
    return window(rows,0,code)


def test_grid():
    OUT.mkdir(exist_ok=True)
    data=setup()
    used=set()
    for start in (START,LONG):
        for cfg in ({},dict(capital=100000),dict(costs=2.),dict(delay=2,lag=1),dict(exclude=[(IDX["2026-05-06"],"sz000609")])):
            for policy in POLICIES:
                r=replay(data,policy,start,**cfg)
                if policy in ("grade","later"):used.update(r["used"])
                if not cfg:
                    print(start,policy,r["stats"]["total"],r['stats']['dd'],len(r['entries']),len(r["requested"]),r['extra'])
    keys=sorted(DAYS[i]+'_'+c for i,c in used)
    print("补资料",set(keys)-set(evidence()))
    atomic(OUT/"evaluated.json",keys)


def single(ctx,k,trade,amount,part):
    """冻结原买卖时点和原预算，重新计算整手、分批卖出和费用。"""
    i,c=k
    tape=ctx.tapes[c]
    entry=IDX[trade["entry"]]
    price=tape.raw_open[entry]
    shares=int(amount*part/price/100)*100
    minimum=200 if c.startswith("sh68") else 100
    if shares<minimum:return 0,0.
    trim=shares//200*100 if trade["trim_day"] else 0
    if trim<minimum:trim=0
    proceeds=(shares-trim)*tape.opening[IDX[trade['exit']]]
    if trim:proceeds+=trim*tape.opening[IDX[trade['trim_day']]]
    pnl=price*(proceeds/tape.opening[entry]*(1-.0013)-shares*(1+.0008))
    return shares,round(pnl,2)


def paired(data,b,policy,names):
    ctx,_,_,changes,facts=data
    rows=[]
    for k in sorted(b['entries']):
        if changes[k]<HOT:continue
        i,c=k
        trade=b["trades"][k]
        amount=b["orders"][k][0]
        event=facts[k]
        part=fraction(policy,changes[k],event)
        qty,pnl=single(ctx,k,trade,amount,part)
        assert single(ctx,k,trade,amount,1.)==(trade["shares"],trade["pnl"])
        obs=observe(ctx,k)
        assert obs["ready"]
        rows.append(dict(方案=POLICIES[policy],信号日=DAYS[i],代码=c,名称=names.get(c,c),
            涨幅20日=round(changes[k],3),换手率=round(event["turn"],3),风险公告=event["warn"],
            上榜=event['board'],目标比例=round(part,4),原股数=trade['shares'],新股数=qty,
            重挫=obs["severe"],大涨=obs["winner"],最高涨幅=obs["peak"],最低跌幅=obs["low"],
            原模拟净盈亏=trade["pnl"],同买卖日净盈亏=pnl,差额=round(pnl-trade["pnl"],2)))
    return rows


def example(data,capital):
    """单独强制给出一笔候选，让原引擎处理成交、止损和开盘封跌停。"""
    from strategy_lab.signals import Signal
    ctx,_,_,changes,facts=data
    i=IDX["2026-12-11"]
    core=[{"break":[]} for _ in DAYS]
    core[i]["break"]=[Signal(HD,i,"A","情景",0,4.28)]
    test=ctx,core,[{} for _ in DAYS],changes,facts
    rows=[]
    for p in list(POLICIES)[:-1]:
        r=replay(test,p,DAYS[i],capital=capital)
        t=r["trades"].get((i,HD),{})
        assert not r["stats"]["open"]
        if t:
            assert t["trigger"]=="2026-12-15" and t["exit"]=="2026-12-17" and t["waited"]==1
        rows.append(dict(模拟本金=int(capital),方式=POLICIES[p],股数=t.get('shares',0),
                 买入金额=t.get('amount',0),含费亏损=-t.get('pnl',0),账户损失百分比=round(-100*t.get("pnl",0)/capital,4)))
    return rows


def run():
    OUT.mkdir(exist_ok=True)
    data=setup()
    ctx,_,_,changes,facts=data
    names={r['code']:r['name'] for r in json.loads((BASE.parent/'snapshot/stock_names.json').read_text())['items']}
    ref=json.loads((REF/"study.json").read_text())
    prior=read_data('summary')
    metrics,isolated,changeset,sim,extra=[],[],[],[],[]
    priorfacts={}
    for k,v in evidence().items():
        day=k[:10]
        if (IDX.get(day),k[11:]) not in facts:continue
        priorfacts[IDX[day],k[11:]]=flags(day,dict(v,notices=[r for r in v.get("notices",[]) if r["date"]<day]))
    past=(*data[:-1],priorfacts)
    used={(IDX["2026-12-11"],HD)}
    for start in (START,LONG):
        label=start[:4]
        checks={'标准':{},'十万元':dict(capital=1e5),'排除当日公告':{},'双倍费用':dict(costs=2),
            '买卖晚一日':dict(delay=2,lag=1),'晚一日且费用加倍':dict(delay=2,lag=1,costs=2),
            '剔除中迪':dict(exclude=[(IDX["2026-05-06"],"sz000609")]),
            '涨幅40%':dict(cut=40),'涨幅60%':dict(cut=60)}
        for case,cfg in checks.items():
            b=replay(data,"base",start,**cfg)
            refobs={k:observe(ctx,k) for k in b["entries"]} if case in ("标准","十万元") else {}
            winners={k for k,v in refobs.items() if v['winner']}
            drops={k for k,v in refobs.items() if v['severe']}
            if case=="标准":
                assert len(winners)==prior[label]['base']['winners'] and len(drops)==prior[label]['base']['severe']
                if start==START:
                    assert [v["equity"] for v in b["curve"]]==ref["equity"]["early_one"]["full"]
                assert {(DAYS[i],c) for i,c in b["entries"]}=={(r['signal'],r['code']) for r in read(BASE/f"filter_history/buys{label}.csv")}
            for policy,name in POLICIES.items():
                if case=="排除当日公告" and policy not in ('grade','base','later'):continue
                if "涨幅" in case and policy in ('grade','later'):continue
                r=b if policy=="base" else replay(past if case=="排除当日公告" else data,policy,start,**cfg)
                a=r["stats"]
                if policy in ('grade','later'):used.update(r['used'])
                lost=b['entries']-r['entries']
                added=r['entries']-b['entries']
                cash_delta=round(r['curve'][-1]['equity']-b['curve'][-1]['equity'],2)
                row=dict(起点=label,情景=case,方案=name,累计收益率=a["total"],最大回撤=abs(a["dd"]),
                    期末资产差=cash_delta,最坏压力回撤=round(abs(r["shock"]),4),买入笔数=len(r["entries"]),
                    新增买点=len(added),原买点缺席=len(lost),额外减仓=r["extra"],
                    原大涨数=len(winners) if refobs else None,错过大涨=len(winners&lost) if refobs else None,
                    原重挫数=len(drops) if refobs else None,未买原重挫=len(drops&lost) if refobs else None,
                    最低本金收益率=a["min_principal"],平均仓位=round(a["exposure"],3))
                if case=="标准":
                    if policy=="skip":assert a["total"]==prior[label]["scenarios"]["hot"]["total"]
                    fixed=paired(data,b,policy,names)
                    isolated.extend([dict(起点=label,**v) for v in fixed])
                    row.update(同买卖日少亏=round(sum(v['差额'] for v in fixed if v['原模拟净盈亏']<0),2),
                        同买卖日少赚=round(-sum(v['差额'] for v in fixed if v['原模拟净盈亏']>0),2),
                        同买卖日净差=round(sum(v['差额'] for v in fixed),2))
                    for k in sorted(lost|added|r['requested']|{q for q in b['entries'] if changes[q]>=HOT}):
                        t=r['trades'].get(k,{})
                        orig=b['trades'].get(k,{})
                        i,c=k
                        changeset.append(dict(起点=label,方案=name,信号日=DAYS[i],代码=c,名称=names.get(c,c),
                            类型="新增" if k in added else "未再买入" if k in lost else "持仓升温" if k in r['requested'] else "过热买点",
                            原股数=orig.get("shares"),新股数=t.get("shares"),原净盈亏=orig.get("pnl"),新净盈亏=t.get("pnl"),
                            大涨=observe(ctx,k)['winner'],重挫=observe(ctx,k)['severe'],减仓日=t.get("trim_day")))
                if case=="十万元":
                    for k in sorted(b["entries"]):
                        if changes[k]<HOT:continue
                        i,c=k
                        old=b["trades"][k]
                        qty=r["trades"].get(k,{}).get("shares",0)
                        received=r["orders"].get(k)
                        if qty:
                            cause="买入"
                        elif received and not received[1]:
                            cause="主动跳过"
                        elif received and int(received[0]*received[1]/old["buy_open"]/100)*100<(200 if c.startswith("sh68") else 100):
                            cause="不足最低股数"
                        else:
                            cause="账户路径不同"
                        extra.append(dict(起点=label,方案=name,信号日=DAYS[i],代码=c,名称=names.get(c,c),
                                原股数=old["shares"],新股数=qty,原因=cause,大涨=k in winners,重挫=k in drops))
                metrics.append(row)
        sim.extend(example(data,1e6 if start==START else 1e5))
    keys=sorted(DAYS[i]+'_'+c for i,c in used)
    atomic(OUT/"evaluated.json",keys)
    missing=[(DAYS[i],c) for i,c in used if (i,c) not in facts or None in facts[i,c].values()]
    if missing:raise ValueError(f"分级数据待补 {missing}")
    write_csv(OUT/"十万元对照.csv",extra)
    write_csv(OUT/"情景对比.csv",metrics)
    write_csv(OUT/"固定买点.csv",isolated)
    write_csv(OUT/"买点变化.csv",changeset)
    write_csv(OUT/"华东重机.csv",sim)
    atomic(OUT/"results.json",dict(end=END,metrics=metrics,fixed=isolated,example=sim))
    for row in metrics:
        if row['情景']=='标准':print(*row.values())
    print(sim)


if __name__=="__main__":
    if sys.argv[1:]==["--gather"]:collect()
    elif sys.argv[1:]==["--prepare"]:test_grid()
    else:run()
