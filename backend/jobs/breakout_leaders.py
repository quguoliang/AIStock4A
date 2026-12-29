"""突破前的特征研究。只读研究快照，在新目录独立回放。"""
import argparse
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date
from itertools import groupby
from pathlib import Path
from statistics import fmean, median
from types import SimpleNamespace

from jobs.breakout_features import (ANCHORS,CODES,POOLS,CACHE,END,LONG,REPORTS,START,OUT,
                                    generate,describe,load)
from jobs.entry_position_study import EFF, RET, MAIN
from jobs.exit_study import inputs, read
from jobs.six_entry_study import Case, replay, scenarios, validate
from jobs.strategy_lab import write_csv
from strategy_lab.allocation import Context
from strategy_lab.robustness import log_path,resample_pair
from strategy_lab.signals import NO_BUY,Signal

POST = "2025-11-06"
H = 40
SINGLE = ("均线上行","当日缩量","波动收窄","独苗","市场放量")
NEW = SINGLE+("精选四项","均衡优先","精选补位","历史学习")
KEYS = tuple(POOLS)+NEW
POST_KEY = "模板距离"
EX = "去两股"
ALL = "完整"
ONLY = "去两信号"


def ident(x):
    return x["代码"],x["日期"]


def flags(x):
    return (x["均线斜率"]>=2,x["当日量比"]<.8,x["振幅收缩"]<1,
            5<=x["二十日涨幅"]<=20,0<=x["涨幅"]<=3)


def outcome(tape,t,day_list,gap):
    """结果标签仅供统计，历史学习器只读其训练截止前成熟的样本。"""
    result = dict(状态="窗口未满",次开未破前高=None,突破日="",领先日=None,峰值涨幅=None,期末涨幅=None,
                  最差浮动=None,大涨=None,翻倍=None)
    if t+1>=len(day_list):
        return result
    if not tape.opening[t+1] or tape.flags[t+1] & NO_BUY:
        result["状态"] = "开盘受阻"
        return result
    pivot = tape.close[t]/(1-gap/100)
    op = tape.opening[t+1]
    result["次开未破前高"] = int(op<=pivot*(1+1e-9))
    if t+H>=len(day_list):
        return result
    closes = tape.close[t+1:t+1+H]
    if not all(closes):
        result["状态"] = "缺日线"
        return result
    lag = next((j for j,c in enumerate(closes,1) if c>pivot*(1+1e-9)),None)
    peak = (max(closes)/op-1)*100
    result.update(状态="可比",突破日=day_list[t+lag] if lag else "",领先日=lag,
                  峰值涨幅=round(peak,3),期末涨幅=round(100*(closes[-1]/op-1),3),
                  最差浮动=round(min(0.,100*(min(closes)/op-1)),3),
                  大涨=int(bool(lag) and peak>=50-1e-9),翻倍=int(bool(lag) and peak>=100-1e-9))
    return result


def spaced(rows,idx):
    """各组按时间顺序，同股首个信号占用 40 日窗口，先去重后看结果。"""
    last = {}
    for x in rows:
        code,t = x["代码"],idx[x["日期"]]
        if t-last.get(code,-100)>=H:
            last[code] = t
            yield x


def model(rows,labels,idx,cut):
    counts,success = Counter(),Counter()
    for x in spaced((x for x in rows if x["温和"] and x["代码"] not in CODES),idx):
        if idx[x["日期"]]+H>=cut:
            continue
        y = labels[ident(x)]["大涨"]
        if y is None:
            continue
        for bit in [None,*enumerate(flags(x))]:
            counts[bit]+=1
            success[bit]+=y
    p = success[None]/max(1,counts[None])
    rates = {(j,b):(success[j,b]+100*p)/(counts[j,b]+100) for j in range(5) for b in (False,True)}
    return rates,counts[None],success[None]


def distance(x,pair):
    scales = {"距前高":1,"高于六十日线":10,"均线斜率":2,"二十日涨幅":10,
              "当日量比":.5,"振幅收缩":.3,"前高附近天数":5}
    return fmean(abs(x[k]-a[k])/s for a in pair for k,s in scales.items())


def choose(day,group,rates,pair):
    """输入只包含当天特征，列表已按原相对强度和代码排好。"""
    pools = {k:[x for x in group if x[k]] for k in POOLS}
    tight,wide = pools["精选"],pools["温和"]
    result = {k:p[0] for k,p in pools.items() if p}
    for x in tight:
        bits = flags(x)
        for k,hit in zip(SINGLE,(*bits[:3],len(tight)==1,x["市场量比"]>=1.10),strict=True):
            if hit:
                result.setdefault(k,x)
        if sum(bits)>=4:
            result.setdefault("精选四项",x)
    if tight:
        result["精选补位"] = tight[0]
    if wide:
        best = max(wide,key=lambda x:sum(flags(x)))
        result["均衡优先"] = best
        if sum(flags(best))>=4:
            result.setdefault("精选补位",best)
        result["历史学习"] = max(wide,key=lambda x:sum(rates.get(z,0) for z in enumerate(flags(x))))
        if day>=POST:
            result[POST_KEY] = min(wide,key=lambda x:distance(x,pair))
    return result


def prepare(out):
    rows = load(out)
    args = SimpleNamespace(cache=CACHE,end=END,reports=REPORTS)
    bench,tapes,groups,_ = inputs(args,extra_codes={r["代码"] for r in rows})
    ctx = Context(bench,tapes,{})
    days = ctx.days
    idx = {d:i for i,d in enumerate(days)}
    labels = {ident(x):outcome(tapes[x["代码"]],idx[x["日期"]],days,x["距前高"]) for x in rows}
    pair = [next(x for x in rows if ident(x)==a) for a in ANCHORS]
    if len(labels)!=len(rows) or any(x["日期"]>=POST for x in pair):
        raise ValueError("日期或候选不一致")
    rates,training = {},[]
    for y in range(2023,2027):
        cut = next(i for i,d in enumerate(days) if d>=str(y))
        weights,n,hits = model(rows,labels,idx,cut)
        rates[y] = weights
        training.append(dict(测试年=y,最晚训练信号=days[cut-H-1],最晚训练收盘=days[cut-1],
                             有效事件=n,大涨数=hits,**{f"条件{i+1}差值":round(100*(weights[i,True]-
                             weights[i,False]),5) for i in range(5)}))
    write_csv(out/"训练边界.csv",training)
    write_csv(out/"事后标签.csv",[dict(代码=c,日期=d,**v) for (c,d),v in labels.items()])
    versions = {}
    for mode in (ALL,EX,ONLY):
        picks = {("early",k):[{} for _ in days] for k in KEYS+(POST_KEY,)}
        for d,g in groupby(rows,key=lambda x:x["日期"]):
            valid = [x for x in g if mode!=EX or x["代码"] not in CODES]
            for k,x in choose(d,valid,rates.get(int(d[:4]),{}),pair).items():
                if mode==ONLY and ident(x) in ANCHORS:
                    continue
                t = idx[d]
                picks["early",k][t]["early"] = Signal(x["代码"],t,"early",k,x["相对强度"],x["涨幅"])
        core = groups["trend"]
        if mode==EX:
            core = [{"break":[e for e in s["break"] if e.code not in CODES]} for s in core]
        versions[mode] = SimpleNamespace(ctx=ctx,idx=idx,bench=bench,core=core,picks=picks)
    return SimpleNamespace(ctx=ctx,rows=rows,labels=labels,sets=versions,idx=idx)


def label_stats(name,pool,labels):
    observed = [labels[ident(x)] for x in pool]
    status = Counter(x["状态"] for x in observed)
    good = [x for x in observed if x["大涨"] is not None]
    early = [x for x in good if x["次开未破前高"]]
    n = len(good)
    def rate(k):
        return round(100*fmean(x[k] for x in good),3) if n else None
    return dict(样本=name,事件=len(pool),完整可买=n,大涨=sum(x["大涨"] for x in good),大涨率=rate("大涨"),
                翻倍=sum(x["翻倍"] for x in good),翻倍率=rate("翻倍"),
                突破数=sum(bool(x["领先日"]) for x in good),
                四十日涨幅中位=round(median(x["期末涨幅"] for x in good),3) if n else None,
                开盘受阻=status["开盘受阻"],缺日线=status["缺日线"],窗口未满=status["窗口未满"],
                次开未破前高=len(early),次开未破且大涨=sum(x["大涨"] for x in early))


def review(ds,out):
    tests,top,examples = [],[],[]
    for tag,start,end in ((MAIN,START,"2027"),("早期",LONG,START),("两例后",POST,"2027"),
                          ("长样本",LONG,"2027")):
        subset = [x for x in ds.rows if start<=x["日期"]<end and x["代码"] not in CODES
                  and (end!="2022-01-01" or ds.idx[x["日期"]]+H<ds.idx["2022-01-04"])]
        for k in POOLS:
            pool = [x for x in subset if x[k]]
            # 独苗按当日移除两案例股后剩余的精选数量统计。
            sizes = Counter(x["日期"] for x in pool)
            tests.append(dict(区间=tag,**label_stats(k,list(spaced(pool,ds.idx)),ds.labels)))
            if k not in ("精选","温和"):
                continue
            names = ["均线上行","当日缩量","波动收窄","二十日温涨","温和收涨","四项","市场放量","独苗"]
            for j,key in enumerate(names):
                def passes(x):
                    b = flags(x)
                    return (*b,sum(b)>=4,x["市场量比"]>=1.10,sizes[x["日期"]]==1)[j]
                for v in (True,False):
                    compare = [x for x in spaced(pool,ds.idx) if passes(x)==v]
                    tests.append(dict(区间=tag,**label_stats(k+"·"+key+("是" if v else "否"),compare,ds.labels)))
        for k in KEYS+((POST_KEY,) if start==POST else ()):
            picks = ds.sets[EX].picks["early",k]
            chosen = list(spaced([x for x in subset if (e:=picks[ds.idx[x["日期"]]].get("early"))
                                  and e.code==x["代码"]],ds.idx))
            top.append(dict(区间=tag,**label_stats(k,chosen,ds.labels)))
            if tag==MAIN:
                for x in chosen:
                    y = ds.labels[ident(x)]
                    if y["大涨"]:
                        examples.append(dict(方案=k,代码=x["代码"],日期=x["日期"],**y))
    write_csv(out/"其他股票事件.csv",tests)
    write_csv(out/"其他股票首选.csv",top)
    write_csv(out/"大涨首选清单.csv",examples)


def cases():
    for c in scenarios():
        if c.group not in ("邻近","计周"):
            yield c
    yield Case("两例后",POST)
    yield Case("前推", "2023-01-01")
    yield Case("前推联合压力","2023-01-01",delay=2,lag=1,costs=2)


def simulate(ds,mode,k,c,omit=()):
    r = replay(ds.sets[mode],"early",replace(c,variant=k),omit)
    r.row["方案"] = k
    if mode==EX and any(code in CODES for code,day in r.ctrl.entries):
        raise ValueError("案例未完全剔除")
    return r


def concentration(sat):
    positive = sorted((x["pnl"] for x in sat if x["pnl"]>0),reverse=True)
    gross = sum(positive)
    return dict(盈利笔数=len(positive),正利润总额=round(gross,2),前二盈利=round(sum(positive[:2]),2),
                前二占比=round(100*sum(positive[:2])/gross,3) if gross else None,
                去前二平仓净利=round(sum(x["pnl"] for x in sat)-sum(positive[:2]),2))


def summarize(ds,mode,k,r,c,buys):
    row = r.row
    days = ds.ctx.days
    n = ds.idx[row["结束"]]
    trades = {(x["code"],x["signal"]):x for x in r.sat}
    hits,big,seen,early_hits = set(),set(),set(),set()
    good = 0
    for e in r.buys:
        code,day = key = e.code,days[e.day]
        lab = ds.labels[key]
        item = trades.get(key)
        if code not in CODES:
            seen.add(code)
            if e.day+H<=n and lab["大涨"] is not None:
                good += 1
                if lab["大涨"]:
                    hits.add(code)
                    if lab["次开未破前高"]:
                        early_hits.add(code)
            if item and item["pct"]>=50:
                big.add(code)
        if c.name in (MAIN,"两例后","联合压力"):
            buys.append(dict(范围=mode,情景=c.name,方案=k,代码=code,信号日=day,买入日=days[e.day+c.delay],
                      是否案例=int(code in CODES),窗口=lab["状态"],次开未破前高=lab["次开未破前高"],
                      信号后大涨=lab["大涨"],信号后翻倍=lab["翻倍"],
                      净收益率=item["pct"] if item else None,权益贡献=item["pnl"] if item else None,
                      退出=item["reason"] if item else "持仓",卖出日=item["exit"] if item else "",
                      持仓交易日=item["sessions"] if item else None))
    return dict(范围=mode,**row,**concentration(r.sat),组合前二占比=concentration(r.tx)["前二占比"],
                其他成交股数=len(seen),其他可比成交=good,
                其他大涨股数=len(hits),其中次开未破股数=len(early_hits),其他兑现五成股数=len(big),
                其他大涨代码=" ".join(sorted(hits)),其他兑现代码=" ".join(sorted(big)))


def validate_ref(ds,k,r):
    if k=="原版":
        validate("early",r)
    reference = {"原版":"D3M无","近高":"D1M无","精选":"D1M20","温和":"D3M20"}[k]
    old = [x for x in read(REPORTS/"entry_position_study/主样本逐日净值.csv") if x["方案"]==reference]
    if [(x["日期"],float(x["净值"]),int(x["持股数"])) for x in old]!=[
            (x["day"],x["equity"],x["count"]) for x in r.curve]:
        raise ValueError("与前一轮净值或仓位不符 "+k)
    if k=="精选":
        archive = [x for x in read(REPORTS/"entry_position_study/重点组埋伏平仓.csv")
                   if x["情景"]==MAIN and x["方案"]==reference]
        a = [(x["code"],x["signal"],x["exit"],float(x["pnl"])) for x in archive]
        if a!=[(x["code"],x["signal"],x["exit"],x["pnl"]) for x in r.sat]:
            raise ValueError("精选平仓不一致")


def matched_windows(table):
    result = []
    for k in KEYS:
        subset = [r for r in table if r["范围"]==EX and r["方案"]==k and r["分组"]=="两年"]
        for ref in ("原版","精选"):
            base = {r["情景"]:r for r in table if r["范围"]==EX and r["方案"]==ref and r["分组"]=="两年"}
            diffs = [r[RET]-base[r["情景"]][RET] for r in subset]
            both = sum(diff>0 and r[EFF]>base[r["情景"]][EFF] for r,diff in zip(subset,diffs,strict=True))
            result.append(dict(方案=k,对照=ref,窗口数=len(diffs),收益领先=sum(x>0 for x in diffs),
                双领先=both,收益差中位=round(median(diffs),3),最差回撤=max(r["最大回撤"] for r in subset),
                停开次数=sum(r["停止开仓"] for r in subset)))
    return result


def explain(ds,k,c,r):
    """全部符合事后大涨定义的每日首选，按执行顺序核查提名与成交。"""
    picks = ds.sets[EX].picks["early",k]
    wanted = [x for x in ds.rows if x["日期"]>=c.start and x["代码"] not in CODES
              and (e:=picks[ds.idx[x["日期"]]].get("early")) and e.code==x["代码"]]
    weekly = {date.fromisoformat(d).isocalendar()[:2]:d for d,a in r.ctrl.alerts.items() if a["extra"]}
    daily = {x["day"]:x for x in r.curve}
    tx = {(x["code"],x["signal"]):x for x in r.sat}
    for x in spaced(wanted,ds.idx):
        code,day = ident(x)
        lab = ds.labels[code,day]
        if not lab["大涨"]:
            continue
        current = daily[day]
        used = r.ctrl.positions[day][0]
        start = date.fromisoformat(day)
        first = weekly.get(start.isocalendar()[:2])
        order = r.orders.get((day,code,"early"))
        if order:
            why = "埋伏买入" if order=="bought" else "提名未成交·"+order
        elif current["count"]>=12:
            why = "总持股已满"
        elif used:
            why = "埋伏已占"
        elif current["count"]>4:
            why = "趋势持股超四只"
        elif first and first<day:
            why = "本周已提名"
        elif (day,code,"A") in r.orders:
            why = "当天趋势优先"
        elif any(q["code"]==code and q["entry"]<=day<q["exit"] for q in r.tx):
            why = "已有持仓"
        elif any(q["code"]==code and 0<=(start-date.fromisoformat(q["exit"])).days<30 for q in r.tx):
            why = "冷却中"
        else:
            why = "其他账户约束"
        tr = tx.get((code,day),{})
        yield dict(区间=c.name,方案=k,代码=code,信号日=day,埋伏决策=why,
                   当天趋势决定=r.orders.get((day,code,"A"),""),次开未破前高=lab["次开未破前高"],
                   突破日=lab["突破日"],四十日峰值=lab["峰值涨幅"],
                   交易净收益率=tr.get("pct"),卖出日期=tr.get("exit"),退出原因=tr.get("reason"))


def accounts(ds,out):
    rows,buys,deleted,paths,daily = [],[],[],{},[]
    reasons = []
    for c in cases():
        modes = (EX,) if c.group=="两年" else (ALL,EX,ONLY) if c.name==MAIN else (ALL,EX)
        for mode in modes:
            for k in KEYS+((POST_KEY,) if c.name=="两例后" else ()):
                r = simulate(ds,mode,k,c)
                rows.append(summarize(ds,mode,k,r,c,buys))
                if mode==EX and c.name in (MAIN,"两例后"):
                    reasons.extend(explain(ds,k,c,r))
                if c.name!=MAIN or mode==ONLY:
                    continue
                if mode==ALL and k in POOLS:
                    validate_ref(ds,k,r)
                if mode==EX:
                    paths[k] = log_path([x["equity"] for x in r.curve],c.capital)
                daily.extend(dict(范围=mode,方案=k,日期=x["day"],净值=x["equity"],仓位=x["exposure"],
                             持股数=x["count"],埋伏数=r.ctrl.positions[x["day"]][0],回撤=-x["dd"])
                             for x in r.curve)
                winners = sorted([x for x in r.sat if x["pnl"]>0],key=lambda x:-x["pnl"])
                for size in (1,2,3):
                    omit = [ds.idx[x["signal"]] for x in winners[:size]]
                    changed = simulate(ds,mode,k,c,omit)
                    deleted.append(dict(范围=mode,方案=k,剔除数=len(omit),原收益=r.row[RET],
                        重放收益=changed.row[RET],重放回撤=changed.row["最大回撤"],重放效率=changed.row[EFF],
                        停止开仓=changed.row["停止开仓"],剔除信号=" ".join(x["code"]+"@"+x["signal"]
                            for x in winners[:size])))
        if c.group!="两年":
            print(c.name,len(rows),flush=True)
    write_csv(out/"账户回放.csv",rows)
    write_csv(out/"埋伏成交.csv",buys)
    write_csv(out/"大涨首选去向.csv",reasons)
    write_csv(out/"去赢家重放.csv",deleted)
    write_csv(out/"逐日净值.csv",daily)
    write_csv(out/"两年窗口汇总.csv",matched_windows(rows))
    ranges = []
    for ref in ("原版","精选"):
        for k in KEYS:
            if k==ref:
                continue
            for width in (20,60,120):
                b = resample_pair(paths[k],paths[ref],width,draws=2000)
                ranges.append(dict(对照=ref,方案=k,区块长度=width,次数=b["draws"],
                                   下界=b["low"],中位=b["median"],上界=b["high"]))
    write_csv(out/"去两股配对区间.csv",ranges)
    return paths


def multiplicity(paths,ref,width,draws=5000):
    from math import fsum,expm1
    from random import Random
    n = len(paths[ref])
    q,z = divmod(n,width)
    observed,blocks = [],[]
    for k in NEW:
        a = [x-y for x,y in zip(paths[k],paths[ref],strict=True)]
        observed.append(fsum(a))
        cs = [0.]
        mean = observed[-1]/n
        for x in a*2:
            cs.append(cs[-1]+x-mean)
        blocks.append(([cs[i+width]-cs[i] for i in range(n)],[cs[i+z]-cs[i] for i in range(n)]))
    rng = Random(3790+width)
    high = max(observed)
    count = 0
    for _ in range(draws):
        ids = [rng.randrange(n) for _ in range(q)]
        j = rng.randrange(n)
        v = max(sum(full[i] for i in ids)+tail[j] for full,tail in blocks)
        count += v>=high
    return dict(对照=ref,区块长度=width,次数=draws,同时比较=len(NEW),最高组=NEW[observed.index(high)],
                相对净值增幅=round(100*expm1(high),4),单侧校正值=round((count+1)/(draws+1),5))


def sensitivity(ds,out):
    """事后验证，不用邻近参数替换预先设定的 2% 规则。"""
    records = []
    for mode in (ALL,EX):
        data = ds.sets[mode]
        for limit in (1.,1.5,2.,2.5,3.):
            picks = [{} for _ in ds.ctx.days]
            for row in ds.rows:
                if (not row["精选"] or row["均线斜率"]<limit or
                        (mode==EX and row["代码"] in CODES)):
                    continue
                t = ds.idx[row["日期"]]
                if not picks[t]:
                    picks[t]["early"] = Signal(row["代码"],t,"early","斜率对照",row["相对强度"],row["涨幅"])
            data.picks["early","斜率对照"] = picks
            for c in cases():
                if c.name in (MAIN,"早期","前段","近期","长样本","联合压力","两例后","10万本金"):
                    r = simulate(ds,mode,"斜率对照",c)
                    records.append(dict(斜率下限=limit,**summarize(ds,mode,"斜率对照",r,c,[])))
    write_csv(out/"追加斜率检查.csv",records)


def run(out):
    describe(load(out),out)
    ds = prepare(out)
    review(ds,out)
    paths = accounts(ds,out)
    sensitivity(ds,out)
    write_csv(out/"去两股多重比较.csv",[multiplicity(paths,ref,w)
              for ref in ("原版","精选") for w in (20,60,120)])


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers",type=int,default=5)
    parser.add_argument("--out",type=Path,default=OUT)
    parser.add_argument("--reuse-features",action="store_true",help="限同一版本、相同行情的特征缓存")
    args = parser.parse_args()
    if not args.reuse_features:
        generate(args.out,args.workers)
    run(args.out)
