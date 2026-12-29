"""前高距离、MA60 偏离的候选重建。仅使用原研究快照，当日只看到收盘及以前。"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from statistics import fmean

from jobs.exit_study import read
from jobs.six_entry_signals import CACHE, END, LONG, REPORTS, START
from jobs.strategy_lab import build, write_csv
from strategy_lab.history import benchmark
from strategy_lab.signals import Signal, candidates

OUT = REPORTS/"entry_position_study"
CAPS = (5, 10, 15, 20, 25, 30, 40, None)
GRID = tuple((d,m) for d in range(1,11) for m in CAPS)
# 主比较完成后补做边界敏感性。绝不加入选参或多重比较的主网格。
FINE = tuple((d,m) for d in (.5,.75,1.25,1.5) for m in (15,20,25,None))
BASE = (3,None)
WIDE = (4,None)
EXTRA = ("量3", "量10", "避反复", "波动")
# 辅助对照只动原版的一项，不再与 80 组交叉搜索。
M_BINS = (10,20,30,40,None)


def label(key):
    if isinstance(key,str):
        return key
    d,m = key
    return f"D{d}M{m or '无'}"


def distance_bucket(price,high):
    if price>high:
        return None
    return next((d for d in range(1,11) if price >= (1-d/100)*high),None)


@dataclass(slots=True)
class Zone(Signal):
    bucket: int = 0
    gap: float = 0.
    offset: float = 0.
    dry: bool = False
    short: bool = False
    long: bool = False
    repeated: bool = False
    dynamic: bool = False


def scan(tape,code,rows,index,bench):
    tape.events.clear()
    prices = [x["close"] for x in rows]
    volumes = [x["volume"] for x in rows]
    for i in range(274,len(rows)):
        day = rows[i]["date"]
        t = index[day]
        if not tape.active[t] or index[rows[i-20]["date"]]!=t-20:
            continue
        c = prices[i]
        v20 = sum(volumes[i-19:i+1])
        dry = 5*sum(volumes[i-4:i+1])<v20
        short = 20*sum(volumes[i-2:i+1])<2.4*v20
        long = 20*sum(volumes[i-9:i+1])<8*v20
        if not (dry or short or long):
            continue
        ma = sum(prices[i-59:i+1])/60
        if not c >= sum(prices[i-29:i+1])/30 > ma:
            continue
        high = max(prices[i-60:i])
        bucket = distance_bucket(c,high)
        if bucket is None or (bucket>3 and not dry):
            continue
        move = round(100*(c/prices[i-1]-1),3)
        rs = 100*(c/prices[i-60]-bench[day]/bench[rows[i-60]["date"]])
        if rs<=0 or move>=5:
            continue
        # 既往 20 根中，收盘从区外进入前高下方 1% 区域的独立次数。
        repeated = bucket<=3 and sum(prices[j-1]<.99*high<=prices[j] for j in range(i-20,i))>=2
        atr = 0.
        if dry:
            atr = sum(max(rows[j]["high"],prices[j-1])-min(rows[j]["low"],prices[j-1])
                      for j in range(i-19,i+1))/20
        tape.events.append(Zone(code,t,"zone","缩量近前高",round(rs,1),move,
            bucket=bucket,gap=100*(high-c)/high,offset=100*(c-ma)/ma,dry=dry,short=short,
            long=long,repeated=repeated,dynamic=c>=high-min(.10*high,max(.01*high,atr))))


def eligible(e):
    if e.bucket<=3:
        if e.short:
            yield "量3"
        if e.long:
            yield "量10"
    if not e.dry:
        return
    if e.dynamic:
        yield "波动"
    if e.bucket<=3 and not e.repeated:
        yield "避反复"
    yield f"距离段{e.bucket}"
    if e.bucket<=2:
        for d,m in FINE:
            if e.gap<=d and (m is None or e.offset<=m):
                yield (d,m)
    bin_id = next(m for m in M_BINS if m is None or e.offset<=m)
    for d in range(e.bucket,11):
        if d in (3,4):
            yield f"D{d}偏离段{bin_id or '以上'}"
        for m in CAPS:
            if m is None or e.offset<=m:
                yield (d,m)


def select(pool,seen,t,active):
    """个股间隔按每种规则独立记录；即使市场关闭、当日落选，也消耗对应形态冷却。"""
    picks,counts = {},Counter()
    for e in pool:
        history = seen[e.code]
        for key in eligible(e):
            if t-history.get(key,-100)<10:
                continue
            history[key] = t
            if active:
                picks.setdefault(key,e)
                counts[key] += 1
    return picks,counts


def generate(out,workers):
    bench = benchmark(CACHE/"bench.json",END)
    audit,turnover = Counter(),Counter()
    tapes = build(CACHE,bench,workers,audit,turnover=turnover,enrich=scan)
    if any(audit[k] for k in ("missing_turnover","off_calendar","invalid_bars")):
        raise ValueError("行情覆盖检查失败")
    groups = candidates(tapes,len(bench))
    amounts = [turnover[d] for d in bench]
    seen,rows = defaultdict(dict),[]
    for t,day in enumerate(bench):
        if day>=LONG and (audit["coverage"][day]<1000 or amounts[t]<=0):
            raise ValueError("股票覆盖或成交额缺失")
        active = day>=LONG and fmean(amounts[t-4:t+1])>fmean(amounts[t-19:t+1])
        best,sizes = select(groups[t].get("zone",()),seen,t,active)
        for key,e in best.items():
            rows.append(dict(rule=label(key),day=day,code=e.code,size=sizes[key],rs=e.rs,
                             move=e.move,gap=round(e.gap,6),offset=round(e.offset,6)))
    for d,v in ((2,"tight"),(3,"main"),(4,"wide")):
        ref = [(r["day"],r["code"],int(r["size"])) for r in read(REPORTS/"six_entry_study/candidates.csv")
               if r["variant"]==v and r["method"]=="early" and r["rank"]=="1"]
        result = [(r["day"],r["code"],r["size"]) for r in rows if r["rule"]==label((d,None))]
        if result!=ref:
            raise ValueError(f"前高 {d}% 候选与上轮不一致")
        print(f"{d}% · {len(ref)} 天首选和候选数核对通过",flush=True)
    if sum(x["size"] for x in rows if x["rule"]==label(BASE) and x["day"]>=START)!=8001:
        raise ValueError("原始埋伏候选缺失")
    out.mkdir(exist_ok=True,parents=True)
    write_csv(out/"picks.csv",rows)
    print(f"共 {len(tapes)} 只，{len(rows)} 个首选，{len(set(x['rule'] for x in rows))} 组",flush=True)


if __name__=="__main__":
    generate(OUT,5)
