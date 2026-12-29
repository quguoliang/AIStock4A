"""原账户的四个候选集。只读到信号日收盘，输出不含任何事后标签。"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from statistics import fmean, median

from jobs.entry_position_signals import scan as zone_scan
from jobs.exit_study import read
from jobs.six_entry_signals import CACHE, END, LONG, REPORTS, START
from jobs.strategy_lab import build, write_csv
from strategy_lab.history import benchmark
from strategy_lab.signals import Signal, candidates

OUT = REPORTS/"breakout_leaders"
ANCHORS = (("sh603887","2024-09-03"),("sh603301","2025-09-03"))
CODES = {c for c,_ in ANCHORS}
POOLS = {"原版":(3,None),"近高":(1,None),"精选":(1,20),"温和":(3,20)}


@dataclass(slots=True)
class Snapshot(Signal):
    features: dict | None = None


def pct(a,b):
    return 100*(a/b-1)


def features(rows,i):
    """价格按研究引擎的当日除权系数连续化，样本窗口用个股有效交易日。"""
    prior = rows[i-250:i+1]
    p = [x["close"] for x in prior]
    v = [x["volume"] for x in prior]
    high = max(p[-61:-1])
    c = p[-1]
    h,l = rows[i]["high"],rows[i]["low"]
    tr = [max(x["high"],y["close"])-min(x["low"],y["close"])
          for x,y in zip(prior[-20:],prior[-21:-1])]
    v20 = fmean(v[-20:])
    return dict(收盘原价=rows[i]["raw_close"],前高折算价=high*rows[i]["raw_close"]/c,
        前高距今=p[-2:-62:-1].index(high)+1,距年高=pct(c,max(p[-250:])),
        高于短线=pct(c,fmean(p[-20:])),高于年线=pct(c,fmean(p[-250:])),
        均线斜率=pct(fmean(p[-60:]),fmean(p[-70:-10])),
        五日涨幅=pct(c,p[-6]),二十日涨幅=pct(c,p[-21]),六十日涨幅=pct(c,p[-61]),
        五日量比=fmean(v[-5:])/v20,当日量比=v[-1]/v20,长短量比=v20/fmean(v[-60:]),
        五日宽度=pct(max(p[-5:]),min(p[-5:])),二十日宽度=pct(max(p[-20:]),min(p[-20:])),
        振幅收缩=fmean(tr[-5:])/fmean(tr) if sum(tr) else 1.,
        波动百分比=100*fmean(tr)/c,收盘位置=100*(c-l)/(h-l) if h>l else 50.,
        上影百分比=100*(h-max(c,rows[i]["open"]))/c,
        五日低点抬升=pct(min(p[-5:]),min(p[-10:-5])),
        前高附近天数=sum(x>=.97*high for x in p[-20:]),
        近二十日突破数=sum(p[j]>max(p[j-60:j]) for j in range(len(p)-21,len(p)-1)),
        前期最大涨幅=max(pct(p[j],p[j-1]) for j in range(len(p)-21,len(p)-1)))


def scan(tape,code,rows,index,bench):
    zone_scan(tape,code,rows,index,bench)
    loc = {index[x["date"]]:i for i,x in enumerate(rows)}
    snapshots = []
    last = {}
    for e in tape.events:
        if e.bucket>3 or not e.dry:
            continue
        active = []
        for key,(d,m) in POOLS.items():
            if e.bucket<=d and (m is None or e.offset<=m) and e.day-last.get(key,-100)>=10:
                active.append(key)
                last[key] = e.day
        if active:
            info = dict(距前高=e.gap,高于六十日线=e.offset,涨幅=e.move,相对强度=e.rs,
                        **features(rows,loc[e.day]))
            info.update({k:int(k in active) for k in POOLS})
            snapshots.append(Snapshot(code,e.day,"prep","缩量近前高",e.rs,e.move,features=info))
    tape.events[:] = snapshots


def generate(out,workers):
    bench = benchmark(CACHE/"bench.json",END)
    audit,cash = Counter(),Counter()
    tapes = build(CACHE,bench,workers,audit,turnover=cash,enrich=scan)
    if any(audit[k] for k in ("missing_turnover","off_calendar","invalid_bars")):
        raise ValueError("原始行情异常")
    groups = candidates(tapes,len(bench))
    amounts = [cash[d] for d in bench]
    prices = [q["close"] for q in bench.values()]
    rows,check = [],defaultdict(list)
    for t,day in enumerate(bench):
        if day<LONG:
            continue
        if audit["coverage"][day]<1000 or amounts[t]<=0:
            raise ValueError("日线覆盖不足")
        ratio = fmean(amounts[t-4:t+1])/fmean(amounts[t-19:t+1])
        if ratio<=1:
            continue
        events = groups[t].get("prep",[])
        n = {}
        for k in POOLS:
            pool = [e for e in events if e.features[k]]
            n[k] = len(pool)
            if pool:
                check[k].append((day,pool[0].code,len(pool)))
        for e in events:
            values = dict(**e.features,市场量比=ratio,指数偏离=pct(prices[t],fmean(prices[t-59:t+1])),
                          精选数量=n["精选"],原版数量=n["原版"])
            rows.append(dict(日期=day,代码=e.code,**{k:round(v,7) for k,v in values.items()}))
    source = read(REPORTS/"entry_position_study/picks.csv")
    for k,(d,m) in POOLS.items():
        expected = [(x["day"],x["code"],int(x["size"])) for x in source if x["rule"]==f"D{d}M{m or '无'}"]
        if check[k]!=expected:
            raise ValueError("历史首选或数量不符 "+k)
        print(k,len(expected),sum(z[2] for z in expected),flush=True)
    print("日线股票、候选记录数",len(tapes),len(rows),flush=True)
    out.mkdir(exist_ok=True,parents=True)
    write_csv(out/"收盘特征.csv",rows)


def load(out):
    return [{k:v if k in ("代码","日期") else float(v) for k,v in r.items()}
            for r in read(out/"收盘特征.csv")]


def describe(rows,out):
    anchors = [next(x for x in rows if (x["代码"],x["日期"])==ident) for ident in ANCHORS]
    records = []
    for k in ("精选","原版","温和"):
        pool = [x for x in rows if x[k] and x["日期"]>=START and x["代码"] not in CODES]
        for name in anchors[0]:
            if name in ("代码","日期",*POOLS):
                continue
            values = [x[name] for x in pool]
            a,b = (r[name] for r in anchors)
            def rank(v):
                return round(100*fmean((x<v)+.5*(x==v) for x in values),1)
            records.append(dict(对照=k,指标=name,样本603887=a,样本603301=b,对照样本数=len(pool),
                                对照中位=round(median(values),5),分位一=rank(a),分位二=rank(b)))
    write_csv(out/"特征对比.csv",records)


if __name__=="__main__":
    generate(OUT,5)
    describe(load(OUT),OUT)
