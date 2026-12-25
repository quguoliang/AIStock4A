"""风险过滤独立历史重放。只读取已有研究文件，不导入推送和模拟任务。"""
import json
import sys
from collections import defaultdict, Counter
from statistics import fmean
from itertools import groupby

import duckdb
from data_paths import DATA_PATH
from jobs.exit_study import read
from jobs.paper_market import atomic
from jobs.strategy_lab import write_csv
from strategy_lab.history import benchmark,adjust
from strategy_lab.exit_rules import quotes, RULES as EXITS
from strategy_lab.signals import Signal
from strategy_lab.allocation import Context, RULES, RiskTrace
from strategy_lab.combo import MODES
from strategy_lab.portfolio import Plan, simulate
from filter_lab.engine import CUTOFF, FilterDiary, assess as judge
from filter_lab.comparison import window
from risk_review.scoring import market_data, assess
from datasource.hithink import ths_to_code,code_to_ths

BASE=DATA_PATH/"reports"
REF=BASE/"multi_strategy"
CACHE=DATA_PATH/"cache/strategy_lab"
OUT=BASE/"filter_history"
OUT.mkdir(parents=True,exist_ok=True)
END=json.loads((REF/"sources.json").read_text())["end"]
BENCH=benchmark(CACHE/"bench.json", END)
DAYS=list(BENCH)
IDX={d:i for i,d in enumerate(DAYS)}
CLOSE=[b["close"] for b in BENCH.values()]
BULL=[i>=59 and p>fmean(CLOSE[i-59:i+1]) for i,p in enumerate(CLOSE)]
HD="sz002685"
START="2022-01-01"
LONG="2020-04-01"


def signals():
    core=[{"break":[]} for _ in DAYS]
    picks=[{} for _ in DAYS]
    codes={HD}
    for r in read(BASE/"strategy_lab/earlier/focus5.csv")+read(BASE/"market_effect/signals.csv"):
        i=IDX[r["day"]]
        if float(r["move"])<5 and BULL[i]:
            codes.add(r["code"])
            core[i]["break"].append(Signal(r["code"],i,"A",r["sub"],0.,float(r["move"]),
                                         int(r["score"]),risk=float(r["risk"])))
    for r in read(REF/"candidates.csv"):
        if r["method"]=="early":
            i=IDX[r["day"]]
            picks[i]["early"]=Signal(r["code"],i,"early","缩量埋伏",0.,float(r["move"]))
            codes.add(r["code"])
    return core,picks,codes


def series(codes):
    root=CACHE/"raw/market_dumps"
    with duckdb.connect(config={"threads":3,"memory_limit":"1500MB"}) as db:
        fmt="strftime(epoch_ms(date_ms::bigint)+interval '8 hour','%Y-%m-%d')"
        acts=defaultdict(list)
        for code,d,*a in db.execute(f"""select thscode,{fmt.replace('date_ms','ex_date_ms')},
          dividend_per_share,per_share_bonus,allotment_ratio,allotment_price
          from read_parquet(?) where ex_date_ms is not null""",[str(root/"adjustment-factors.parquet")]).fetchall():
            acts[code].append((d,*(float(v or 0) for v in a)))
        files=[str(root/(k+".parquet")) for k in ("daily-k","daily-k-10d")]
        sql=" union all ".join(f"""select thscode,{fmt} d,open_price,high_price,low_price,close_price,
            volume,turnover,{i} priority from read_parquet(?)""" for i in range(2))
        cur=db.execute(f"""select * from ({sql}) where thscode in (select unnest(?)) and d between ? and ?
          and least(open_price,low_price,high_price,close_price,volume)>0
          qualify row_number() over(partition by thscode,d order by priority desc)=1
          order by thscode,d""",[*files,[code_to_ths(k) for k in sorted(codes)],DAYS[0],END])
        def rows():
            while part:=cur.fetchmany(12000):
                yield from part
        for ticker,group in groupby(rows(),lambda x:x[0]):
            bars=[dict(date=d,open=o,high=h,low=l,close=c,volume=v/100,amount=a)
                  for _,d,o,h,l,c,v,a,_ in group if d in IDX and l<=min(o,c)<=max(o,c)<=h]
            yield ths_to_code(ticker),adjust(bars,acts[ticker])


def metrics(bars,i):
    # 将当日以前的价格折算到信号日。成交金额、数量保持当日原始口径。
    factor=bars[i]["raw_close"]/bars[i]["close"]
    part=[{**x,**{k:x[k]*factor for k in ("open","high","low","close")}} for x in bars[max(0,i-259):i+1]]
    return market_data(bars[i]["date"],part,{})


def simulate_one(ctx,core,picks,start,veto=()):
    ctrl=FilterDiary(RULES["bound75"],ctx,1e6,core,picks,("early",),MODES["one"])
    ctrl.vetoes=set(veto)
    tr=RiskTrace()
    stats,curve,closed=simulate(Plan("early_one","break",capital=1e6,resize=True,budget=.75),
        ctx.tapes,ctrl.stream,BENCH,start,trace=tr,sizing=ctrl,exit_policy=EXITS["d20_trim"])
    entries={(i,code,src) for (code,entry),src in ctrl.entries.items() for i in [IDX[entry]-1]}
    assert len(entries)==len(closed)+len(stats["open"])
    return stats,curve,closed,entries,tr


def prepare():
    core,picks,codes=signals()
    tapes={}
    wanted=defaultdict(set)
    for i,g in enumerate(core):
        for e in g["break"]+list(picks[i].values()):
            wanted[e.code].add(DAYS[i])
    candidates={}
    for code,rs in series(codes):
        tapes[code]=quotes(code,rs,IDX,BULL)
        if code==HD:
            atomic(OUT/"example.json",rs)
            wanted[HD].update(("2026-12-11","2026-12-14"))
        for i,r in enumerate(rs):
            if r["date"] in wanted[code]:
                k=r["date"]+"_"+code
                candidates[k]=metrics(rs,i)
    ctx=Context(BENCH,tapes,{})
    ref=json.loads((REF/"study.json").read_text())
    targets={}
    for start in (START,LONG):
        s,cu,tx,entries,tr=simulate_one(ctx,core,picks,start)
        print(start,{k:s[k] for k in ("total","dd","n")},len(entries))
        if start==START:
            assert [r["equity"] for r in cu]==ref["equity"]["early_one"]["full"]
            assert {(r['day'],r['code'],r['source']) for r in read(REF/'orders.csv') if r['rule']=='early_one'
                  and r['decision']=='bought'}=={(DAYS[i],code,src) for i,code,src in entries}
        else:
            assert s["total"]==52.510 and s["dd"]==-10.5299
        for i,code,src in sorted(entries):
            k=DAYS[i]+"_"+code
            targets[k]=candidates[k]
    for k,m in candidates.items():
        if k.endswith(HD):
            targets[k]=m
    atomic(OUT/"inputs.json",targets)
    print("买入和案例",len(targets),"行情分上限含换手，不含筹码分布",Counter(
        assess(k[:10],dict(m,turnover=10))["score"] for k,m in targets.items()))
    return ctx,core,picks,candidates




def read_data(name):
    return json.loads((OUT/(name+'.json')).read_text())


def bound(k,m,finance,x):
    d,code=k.split('_')
    turn=x.get("turn")
    for row in x.get("listed_details",[]):
        if '连续' not in row['EXPLANATION'] and abs(row['CLOSE_PRICE']-m['price'])<.011:
            turn=row.get('TURNOVERRATE')
    # 财务资料缺失按整类满分计算上限。其他不确定项只作上限，不视为有效评分。
    market=dict(m,turnover=turn)
    maxmarket=dict(m,turnover=10 if turn is None else turn)
    partial=assess(d,maxmarket,finance)
    ceiling=partial['score']+(0 if finance else 20)
    notices=x.get('notices') or []
    board=x.get('board',{})
    evt=dict(notice_day=d,notices=notices,board_day=d,
             hot=x.get("all",{}).get("member"),org=x.get("org",{}).get("member"))
    raw=assess(d,market,finance,evt)
    restored=assess(d,market,finance,dict(evt,hot=x.get("all",{}).get("seen"),
                                         org=x.get("org",{}).get("seen")))
    if board.get("listed") is False:
        event_max=10 if not notices else assess(d,market,finance,dict(evt,hot=False,org=False))["categories"][3]['score']
    else:
        event_max=20
    upper=ceiling+event_max
    cand=dict(code=code,source='A')
    check=judge(cand,raw,"supplement",d)
    # 未复原的日期只允许利用可证明的上限，不能把缺字段算成低风险。
    incomplete=any(x.get(kind,{}).get('valid') is False for kind in ('all','org'))
    reason=('上限低于60' if upper<CUTOFF else '榜单校验未通过' if incomplete else
            '达到过滤条件' if check['veto'] else '无法确定')
    return dict(upper=upper,reason=reason,turn=turn,observed=raw["score"],coverage=raw["coverage"],
                components=[g['score'] for g in raw['categories']],repaired=restored["score"],
                veto=check["veto"],finance=bool(finance),chg20=m['chg20'])


def run():
    ctx,core,picks,prices=prepare()
    inputs,f,x=map(read_data,('inputs','finance','extra'))
    bounds={k:bound(k,m,f.get(k),x.get(k,{})) for k,m in inputs.items()}
    atomic(OUT/'bounds.json',bounds)
    print('HD',bounds['2026-12-11_'+HD])
    names={r['code']:r['name'] for r in json.loads((DATA_PATH/'snapshot/stock_names.json').read_text())["items"]}
    out={}
    for start in (START,LONG):
        base=simulate_one(ctx,core,picks,start)
        stats,curve,tx,entries,orders=base
        settled={(r["signal"],r["code"]):r for r in tx}
        cases=[]
        for i,code,kind in sorted(entries):
            t=i+1
            d=DAYS[i]
            tape=ctx.tapes[code]
            series=[dict(quotes={code:[tape.opening[j],tape.raw_open[j],tape.close[j],tape.flags[j]]})
                    for j in range(t,min(t+20,len(DAYS)))]
            move=window(series,0,code)
            tr=settled.get((d,code),{})
            b=bounds[d+'_'+code]
            cases.append(dict(signal=d,entry=DAYS[t],code=code,name=names.get(code,code),source=kind,
                exit=tr.get('exit'),pnl=tr.get('pnl'),pct=tr.get('pct'),why=tr.get('reason'),
                **move,reason=b['reason'],upper=b['upper'],has_fin=b['finance'],
                chg20=round(b['chg20'],3),hot=b['chg20']>=50))
        key=start[:4]
        by_reason=dict(Counter(c['reason'] for c in cases))
        print(key,by_reason)
        print("需核对",[(r['signal'],r['code'],r['pct'],r['winner'],r['severe']) for r in cases if r['upper']>=60])

        summary=dict(n=len(cases),closed=len(tx),coverage=by_reason,fin=sum(c['has_fin'] for c in cases),
            ready=sum(c['ready'] for c in cases),missing=sum(bool(c['missing']) for c in cases),
            severe=sum(c['severe'] for c in cases),winners=sum(c['winner'] for c in cases),
            locks=sum(c['ready'] and c['locked']>=2 for c in cases),both=sum(c['severe'] and c['winner'] for c in cases),
            worst=min(c['pct'] for c in cases if c['pct'] is not None),
            real_loss15=sum(c['pct'] is not None and c['pct']<=-15 for c in cases),
            total=stats['total'],dd=stats['dd'],cash=curve[-1]['equity'])
        print(summary)
        out[key]=dict(base=summary,scenarios={})
        # 只有确实会改变买入的过滤才会改变后续交易。未识别的临界交易另做压力情景。
        vetoes=defaultdict(set)
        for k,m in prices.items():
            d,code=k.split('_')
            i=IDX[d]
            if d<start:continue
            for src in ('early','A'):
                if m['chg20']>=50:
                    vetoes['hot'].add((i,code,src))
                b=bounds.get(k)
                if b and b['veto']:vetoes['strict'].add((i,code,src))
                if b and b['upper']>=CUTOFF:vetoes['possible'].add((i,code,src))
        for name in ('strict','possible','hot'):
            a,cu,closed,bought,tape=simulate_one(ctx,core,picks,start,vetoes[name])
            if not vetoes[name]:
                assert cu==curve and bought==entries
            omitted=[r for r in cases if (IDX[r['signal']],r['code'],r['source']) in vetoes[name] and
                 tape.orders.get((r['code'],IDX[r['signal']],'break' if r['source']=='A' else 'early'))=='risk']
            for r in omitted.copy():
                sig=(IDX[r["signal"]],r["code"],r["source"])
                alt=simulate_one(ctx,core,picks,start,vetoes[name]-{sig})
                if sig not in alt[3]:
                    omitted.remove(r)
            assert all((IDX[r['signal']],r['code'],r['source']) not in bought for r in omitted)
            excluded=[r for r in cases if (IDX[r['signal']],r['code'],r['source']) not in bought]
            for r in cases:
                r[name+'_action']='直接拦截' if r in omitted else '其他原因未买' if r in excluded else '买入'
            scenario=dict(lost_all=sum(r['winner'] for r in excluded),saved_all=sum(r['severe'] for r in excluded),
                direct_pnl=round(sum(r['pnl'] or 0 for r in omitted),2),total=a['total'],dd=a['dd'],cash=cu[-1]['equity'],difference=round(cu[-1]['equity']-curve[-1]['equity'],2),
                missed=sum(r['winner'] for r in omitted),saved=sum(r['severe'] for r in omitted),trades=len(omitted),
                plus=len(bought-entries),minus=len(entries-bought),skips=omitted)
            print(name,{k:v for k,v in scenario.items() if k!='skips'})
            out[key]['scenarios'][name]=scenario
        # 旧引擎缺少逐日 ST 状态。单独检验临界一笔若开盘买不到的影响。
        special={(IDX["2026-05-06"],"sz000609","A")}
        sensitivity=[]
        for excluded in [special,special|vetoes["hot"]]:
            a,cu,*_=simulate_one(ctx,core,picks,start,excluded)
            sensitivity.append(dict(total=a["total"],dd=a["dd"]))
        out[key]["without_one"]=sensitivity
        print("剔除中迪",sensitivity)
        write_csv(OUT/('buys'+key+'.csv'),cases)
        labels="信号日 买入日 代码 名称 信号来源 退出日 交易净盈亏_元 交易净收益率_% 退出原因 观察天数 行情缺口天数 完整20天 最高收盘涨幅_% 最低收盘跌幅_% 最长开盘受限天数 重挫 大涨 评分核查 复原分数上限 有披露日财报 信号前20日涨幅_% 涨幅达到50% 线上规则复原 临界全拦情景 20日涨幅过滤".split()
        def cn(r):
            row=dict(r,source='趋势' if r['source']=='A' else '埋伏')
            if not r['ready']:
                row.update(severe=None,winner=None)
            return dict(zip(labels,('是' if v is True else '否' if v is False else v for v in row.values()),strict=True))
        write_csv(OUT/(key+'起逐笔复盘.csv'),[cn(r) for r in cases])
    atomic(OUT/'summary.json',out)


if __name__=='__main__':
    if sys.argv[1:]==["--prepare"]:
        prepare()
    else:
        run()
