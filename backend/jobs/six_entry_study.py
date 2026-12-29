"""六种埋伏买点的配对账户回放。只写独立研究目录，入口见 docs/six-entry-study.md。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import fmean, median
from types import SimpleNamespace

from jobs.exit_study import inputs, read
from jobs.six_entry_signals import CACHE, END, LONG, NAMES, OUT, REPORTS, START, generate
from jobs.strategy_lab import write_csv
from strategy_lab.allocation import Context, RULES, RiskTrace, value
from strategy_lab.combo import MODES, Shared, attribution, workload
from strategy_lab.exit_rules import RULES as EXITS
from strategy_lab.portfolio import Plan, simulate
from strategy_lab.robustness import log_path, resample_pair
from strategy_lab.signals import Signal
from strategy_lab.timing import identity, summary

LABELS = {**NAMES, "core": "仅趋势"}
RULE = RULES["bound75"]


@dataclass(frozen=True)
class Case:
    name: str
    start: str = START
    until: str = "2026-12-19"
    group: str = "区间"
    delay: int = 1
    lag: int = 0
    costs: int = 1
    capital: int = 1_000_000
    week: int = 0
    variant: str = "main"


def scenarios():
    yield Case("主样本")
    yield Case("长样本", LONG)
    yield Case("早期", LONG, START)
    yield Case("前段", START, "2025-01-01")
    yield Case("近期", "2025-01-01")
    for year in range(2020,2027):
        yield Case(str(year),max(LONG,f"{year}-01-01"),f"{year+1}-01-01","单年")
    for name,opts in [
        ("晚买一天",dict(delay=2)), ("晚卖一天",dict(lag=1)),
        ("成本翻倍",dict(costs=2)), ("联合压力",dict(delay=2,lag=1,costs=2)),
        ("长样本联合压力",dict(start=LONG,delay=2,lag=1,costs=2)),
        ("10万本金",dict(capital=100_000)), ("10万联合压力",dict(capital=100_000,delay=2,lag=1,costs=2)),
    ]:
        yield Case(name,group="执行",**opts)
    for week,day in enumerate("二三四五",1):
        yield Case("周"+day+"起算",group="计周",week=week)
    for name,key in [("参数低档","tight"),("参数高档","wide")]:
        yield Case(name,group="邻近",variant=key)
    for year in range(2020,2025):
        for month in range(1,13):
            start = f"{year}-{month:02}-01"
            until = f"{year+2}-{month:02}-01"
            if start>=LONG and until<=END:
                yield Case(start[:7],start,until,"两年")


class Observe(Shared):
    """保留最后收盘的持仓，便于核算未平仓损益。"""
    def mark(self,t,held,equity,peak,closed):
        super().mark(t,held,equity,peak,closed)
        self.held = held


def prepare(out):
    rows = read(out/"candidates.csv")
    top = [r for r in rows if r["rank"]=="1"]
    args = SimpleNamespace(cache=CACHE,reports=REPORTS,end=END)
    bench,tapes,groups,_ = inputs(args,extra_codes={r["code"] for r in top})
    ctx = Context(bench,tapes,{})
    idx = {d:i for i,d in enumerate(bench)}
    picks, details, near = {},{},defaultdict(set)
    for r in rows:
        k, t = r["method"],idx[r["day"]]
        if k=="early" and r["variant"]=="main":
            near[r["code"]].add(t)
        if r["rank"]!="1":
            continue
        # 保留原补充席位标识，各组单独送入同一控制器。
        key = (k,r["variant"])
        if key not in picks:
            picks[key] = [{} for _ in bench]
        if picks[key][t]:
            raise ValueError("当日首选重复")
        picks[key][t]["early"] = Signal(r["code"],t,"early",LABELS[k],float(r["rs"]),float(r["move"]))
        details[k,r["variant"],t] = r
    picks["core","main"] = [{} for _ in bench]
    return SimpleNamespace(bench=bench,ctx=ctx,core=groups["trend"],picks=picks,idx=idx,
                           details=details,near=near)


def replay(data, k, case, omit=()):
    period = {d:v for d,v in data.bench.items() if d<case.until}
    pool = data.picks[k,case.variant if k!="core" else "main"]
    if omit:
        pool = list(pool)
        for t in omit:
            pool[t] = {}
    mode = replace(MODES["one"],week_start=case.week)
    ctrl = Observe(RULE,data.ctx,case.capital,data.core,pool,("early",) if k!="core" else (),
                   mode,case.delay)
    plan = Plan(k,"break",capital=case.capital,slots=RULE.slots,budget=RULE.budget,resize=True,
                delay=case.delay,costs=case.costs)
    trace = RiskTrace()
    ac,curve,tx = simulate(plan,data.ctx.tapes,ctrl.stream,period,case.start,sizing=ctrl,
                          trace=trace,exit_lag=case.lag,exit_policy=EXITS["d20_trim"])
    begin = data.idx[curve[0]["day"]]
    info = summary(plan,ac,curve,tx,trace,ctrl.stream,begin,len(period))
    if ctrl.max_extra>1 or info["n"]+info["opens"]!=len(ctrl.entries):
        raise ValueError("一席限制或成交记录不一致")
    active = [p for p in ctrl.held.values() if p.event.kind=="early"]
    sat = [r for r in tx if ctrl.entries[r["code"],r["entry"]]=="early"]
    pnl = sum(x["pnl"] for x in sat)+sum(value(p)+p.trim_cash-p.debit for p in active)
    signals = [e for i in range(begin,len(period)) for e in ctrl.stream[i]["break"]]
    orders = {(data.ctx.days[e.day],e.code,e.kind):trace.orders.get(identity(e),"incomplete") for e in signals}
    buys = [e for e in signals if e.kind=="early" and trace.orders.get(identity(e))=="bought"]
    if len(buys)!=len(sat)+len(active):
        raise ValueError("埋伏席位流水不符")
    if any(curve[i]["count"]>RULE.slots for i in range(len(curve))):
        raise ValueError("总持仓超限")
    row = dict(情景=case.name,分组=case.group,方案=LABELS[k],开始=info["start"],结束=info["end"],
               本金=case.capital,交易日=info["sessions"],累计收益=info["total"],年化=info["cagr"],
               最大回撤=-info["dd"],谷底=info["trough"],平均仓位=info["exposure"],
               空仓天数=info["idle_days"],每万元百日净收益=info["efficiency"],净收益=info["pnl"],
               埋伏净收益=round(pnl,2),趋势净收益=round(info["pnl"]-pnl,2),
               埋伏成交=len(buys),埋伏平仓=len(sat),趋势成交=len(ctrl.entries)-len(buys),
               静态压力回撤=round(-min(trace.system,trace.double,info["dd"]),4),
               停止开仓=ctrl.locked,触发暂停=sum(reason=="回撤10%暂停" for _,reason,_ in ctrl.events),
               回撤减半日=ctrl.counts["brake_days"],
               停开原因=ctrl.events[-1][1] if ctrl.locked else "")
    return SimpleNamespace(row=row,curve=curve,tx=tx,sat=sat,buys=buys,orders=orders,ctrl=ctrl)


def validate(k,r):
    name = {"core":"core","early":"early_one"}[k]
    ref = REPORTS/"multi_strategy"
    expected = [(x["day"],float(x["equity"]),float(x["exposure"]),int(x["count"]))
                for x in read(ref/"equity.csv") if x["rule"]==name]
    actual = [(x["day"],x["equity"],x["exposure"],x["count"]) for x in r.curve]
    orders = {(x["day"],x["code"],x["source"]):x["decision"] for x in read(ref/"orders.csv")
              if x["rule"]==name}
    if expected!=actual or orders!=r.orders or len(expected)!=1202:
        raise ValueError(f"{name} 每日净值、仓位或买入决策偏离存档")
    print(f"{name} 逐日净值、仓位和 {len(orders)} 个下单决定一致",flush=True)


def pair(r,base,core):
    row,b = r.row,base.row
    dates = [x["day"] for x in r.curve]
    ratio = b["平均仓位"]/row["平均仓位"] if row["平均仓位"] else 1.
    same = attribution(r.curve,base.curve,row["本金"],ratio)["equal"]
    work = workload(r.ctrl.alerts,core.ctrl.alerts,dates)
    row.update(较原版收益差=round(row["累计收益"]-b["累计收益"],3),
               等原版仓位收益=same,新增提醒夜=work["extra_days"],提名=work["picks"])


def run(out):
    data = prepare(out)
    results,full = [],{}
    for case in scenarios():
        group = {k:replay(data,k,case) for k in LABELS}
        for k,r in group.items():
            pair(r,group["early"],group["core"])
            if case.name=="主样本":
                if k in ("core","early"):
                    validate(k,r)
                print(LABELS[k], r.row["累计收益"], r.row["最大回撤"],flush=True)
            results.append(r.row)
        if case.name=="主样本":
            full = group
    write_csv(out/"账户情景.csv",results)
    diagnose(data,full,out)
    print(f"完成 {len(results)} 条账户路径",flush=True)


def future_run(tape,t):
    """仅在回放结束后使用。自次日开盘起共 20 个交易日，含买入日。"""
    from strategy_lab.signals import NO_BUY
    if t+20>=len(tape.close) or not tape.opening[t+1] or tape.flags[t+1] & NO_BUY:
        return None
    prices = tape.close[t+1:t+21]
    if not all(prices):
        return None
    return 100*(max(prices)/tape.opening[t+1]-1)


def measures(data,k,r,variant="main"):
    tx = {(x["code"],x["signal"]):x for x in r.sat}
    days = data.ctx.days
    special, records = [],[]
    filled = {(e.code,e.day) for e in r.buys}
    for t,p in enumerate(data.picks[k,variant]):
        if not p or days[t]<START:
            continue
        e = p["early"]
        tape = data.ctx.tapes[e.code]
        peak = future_run(tape,t)
        bought = (e.code,t) in filled
        decision = r.orders.get((days[t],e.code,"early"),"未提名")
        if peak is not None and peak>=20:
            special.append(dict(方案=NAMES[k],信号日=days[t],代码=e.code,决策=decision,
                                买到=bought,二十日最大涨幅=round(peak,3)))
        if not bought:
            continue
        meta = data.details[k,variant,t]
        if meta["code"]!=e.code:
            raise ValueError("成交与首选不符")
        item = tx.get((e.code,days[t]))
        # 只对主样本内前后各有完整 20 日的成交分类。当日重合优先，此前出现过不算提前。
        match = data.near[e.code]
        status,lead = "观察不全",None
        if t+20<len(days) and days[t-20]>=START:
            if t in match:
                status = "同日"
            elif any(t-i in match for i in range(1,21)):
                status = "此前已出现"
            else:
                lead = next((i for i in range(1,21) if t+i in match),None)
                status = "领先" if lead else "未匹配"
        if item:
            pnl,worst,age = item["pnl"],item["worst_close"],item["sessions"]
        else:
            pos = r.ctrl.held[e.code]
            pnl,worst,age = round(value(pos)+pos.trim_cash-pos.debit,2),pos.worst,None
        records.append(dict(方案=NAMES[k],信号日=days[t],代码=e.code,入场日=days[t+1],
            距六十日线=float(meta["ma_gap"]),较此前高=float(meta["high_gap"]),量比=float(meta["vol"]),
            同股原候选=status,领先交易日=lead,持仓交易日=age,最差收盘浮动=worst,
            退出日=item["exit"] if item else "",原因=item["reason"] if item else "期末持仓",
            净损益=pnl,后续二十日最高涨幅=round(peak,3) if peak is not None else None))
    if len(records)!=len(filled) or abs(sum(x["净损益"] for x in records)-r.row["埋伏净收益"])>.02:
        raise ValueError("埋伏成交未核平")
    leads = [x["领先交易日"] for x in records if x["同股原候选"]=="领先"]
    n = len(special)
    missed = sum(not x["买到"] for x in special)
    total = dict(方案=NAMES[k],成交=len(records),平仓=len(r.sat),
                 距六十日线中位=median(x["距六十日线"] for x in records),
                 较此前高中位=median(x["较此前高"] for x in records),
                 平均持仓交易日=round(fmean(x["sessions"] for x in r.sat),2),
                 平仓胜率=round(100*fmean(x["pnl"]>0 for x in r.sat),2),
                 最坏收盘浮动=min(x["最差收盘浮动"] for x in records),
                 最差浮动中位=median(x["最差收盘浮动"] for x in records),
                 大涨首选数=n,错过数=missed,错过比例=round(100*missed/n,2) if n else None,
                 可比成交=sum(x["同股原候选"]!="观察不全" for x in records),
                 同日=sum(x["同股原候选"]=="同日" for x in records),
                 此前已出现=sum(x["同股原候选"]=="此前已出现" for x in records),
                 领先原候选=len(leads),领先天数中位=median(leads) if leads else None)
    return total,records,special


def tails(data,k,r,case):
    top = sorted([x for x in r.sat if x["pnl"]>0],key=lambda x:-x["pnl"])
    result = []
    for n in (1,3):
        skip = {data.idx[x["signal"]] for x in top[:n]}
        other = replay(data,k,case,skip)
        result.append(dict(方案=LABELS[k],参数=case.variant,删除盈利信号数=n,
                           原收益=r.row["累计收益"],重放收益=other.row["累计收益"],
                           重放回撤=other.row["最大回撤"],重放成交=other.row["埋伏成交"],
                           停开仓=other.row["停止开仓"],删除信号=" ".join(x["signal"]+" "+x["code"] for x in top[:n])))
    return result


def paired_samples(a,b,variant):
    def logs(r):
        return log_path([x["equity"] for x in r.curve],r.row["本金"])
    if [x["day"] for x in a.curve]!=[x["day"] for x in b.curve]:
        raise ValueError("配对日期不同")
    for width in (20,60,120):
        s = resample_pair(logs(a),logs(b),width)
        yield dict(方案=a.row["方案"],参数=variant,区块长度=width,重复次数=s["draws"],
                   较原版收益差=round(a.row["累计收益"]-b.row["累计收益"],3),
                   下界=s["low"],中位=s["median"],上界=s["high"],不领先次数=s["nonpositive"])


def compare_trend(base, other):
    """按信号日、代码拆分趋势平仓差异；单列未平与逐笔舍入尾差。"""
    def trend_pnl(r):
        return {(x["signal"],x["code"]):x["pnl"] for x in r.tx
                if r.ctrl.entries[x["code"],x["entry"]]=="A"}
    a,b = trend_pnl(base),trend_pnl(other)
    shared = a.keys() & b.keys()
    diff = sum(b[x]-a[x] for x in shared)
    lost = sum(a[x] for x in a.keys()-b.keys())
    extra = sum(b[x] for x in b.keys()-a.keys())
    trend = other.row["趋势净收益"]-base.row["趋势净收益"]
    return dict(方案=other.row["方案"],总差额=round(other.row["净收益"]-base.row["净收益"],2),
                埋伏差额=round(other.row["埋伏净收益"]-base.row["埋伏净收益"],2),
                趋势差额=round(trend,2),共同趋势平仓=len(shared),共同损益差=round(diff,2),
                仅原版笔数=len(a)-len(shared),仅原版损益=round(lost,2),
                仅此组笔数=len(b)-len(shared),仅此组损益=round(extra,2),
                未平及舍入差=round(trend-diff+lost-extra,2),
                回撤减半日=other.row["回撤减半日"])


def diagnose(data,full,out):
    diagnostics,records,missed,orders,daily,trades,paired,excluded = [],[],[],[],[],[],[],[]
    base = full["early"]
    for k,r in full.items():
        name = LABELS[k]
        if k in NAMES:
            total,rows,special = measures(data,k,r)
            diagnostics.append(total)
            records.extend(rows)
            missed.extend(special)
            excluded.extend(tails(data,k,r,Case("主样本")))
        if k!="early":
            paired.extend(paired_samples(r,base,"main"))
        for x in r.curve:
            cnt,w = r.ctrl.positions[x["day"]]
            daily.append(dict(方案=name,日期=x["day"],净值=x["equity"],仓位=x["exposure"],
                              持股数=x["count"],埋伏持股数=cnt,埋伏仓位=w,回撤=-x["dd"]))
        for x in r.tx:
            trades.append(dict(方案=name,来源=r.ctrl.entries[x["code"],x["entry"]],**x))
        for (d,c,s),decision in r.orders.items():
            orders.append(dict(方案=name,信号日=d,代码=c,来源=s,决策=decision))
    # 看过主样本后追加的诊断：前高距离从 3% 改为 2% 或 4%，不据此选参。
    bands,positions = [],[]
    for case in scenarios():
        if case.group=="邻近":
            continue
        original = replay(data,"early",case)
        for v in ("tight","wide"):
            alt = replace(case,variant=v)
            r = replay(data,"early",alt)
            row = r.row
            bands.append(dict(情景=case.name,分组=case.group,距离=2 if v=="tight" else 4,
                原收益=original.row["累计收益"],累计收益=row["累计收益"],
                差额=round(row["累计收益"]-original.row["累计收益"],3),
                最大回撤=row["最大回撤"],静态压力回撤=row["静态压力回撤"],
                停止开仓=row["停止开仓"],成交=row["埋伏成交"],平均仓位=row["平均仓位"],
                每万元百日净收益=row["每万元百日净收益"]))
            if case.name=="主样本":
                total,log,_ = measures(data,"early",r,v)
                overlaps = {(e.code,e.day) for e in r.buys} & {(e.code,e.day) for e in base.buys}
                positions.append(dict(距离=2 if v=="tight" else 4,与原版同股同日成交=len(overlaps),
                                      超过原距离成交=sum(x["较此前高"] < -3 for x in log),**total))
                paired.extend(paired_samples(r,base,v))
                excluded.extend(tails(data,"early",r,alt))
    for key,rows in [("埋伏表现",diagnostics),("逐笔埋伏",records),("大涨首选",missed),
                     ("逐日账户",daily),("逐笔平仓",trades),("下单决定",orders),("配对重采样",paired),
                     ("删去大赢家重放",excluded),("追加前高距离对照",bands),
                     ("前高距离成交对照",positions),("趋势损益差异",[compare_trend(base,r) for r in full.values()])]:
        write_csv(out/(key+".csv"),rows)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers",type=int,default=5)
    parser.add_argument("--reuse-signals",action="store_true",help="仅在同一快照与信号代码下复用核对过的候选")
    parser.add_argument("--out",type=Path,default=OUT)
    args = parser.parse_args()
    if not args.reuse_signals:
        generate(args.out,args.workers)
    run(args.out)
