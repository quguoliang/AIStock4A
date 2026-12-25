"""收盘候选生成与旧账本核对，不读取成交结果。"""
import argparse
from bisect import bisect_left
from collections import Counter
from functools import partial
import json
from pathlib import Path
from statistics import fmean

from data_paths import DATA_PATH
from jobs.entry_timing import PRIOR, START
from jobs.exit_study import read
from jobs.strategy_lab import build, write_csv
from strategy_lab.allocation import Context
from strategy_lab.combo_signals import FROM_TAPE, regimes, rotation, scan
from strategy_lab.history import benchmark
from strategy_lab.signals import candidates
from strategy_lab.timing import enrich, schedules


def extend(tape,code,rows,index,closes,*,market):
    enrich(tape,code,rows,index,closes)
    tape.events.extend(scan(code,rows,index,market))


def generate(args):
    bench = benchmark(args.cache/"bench.json",args.end)
    days = list(bench)
    prior,start = bisect_left(days,PRIOR),bisect_left(days,START)
    info = json.loads((args.cache/"sw_close/catalog.json").read_text())
    if info["end"]<args.end or len(info["series"])<110:
        raise ValueError("申万指数历史不完整")
    audit,cash = Counter(),Counter()
    tapes = build(args.cache,bench,args.workers,audit,turnover=cash,
                  enrich=partial(extend,market=regimes(bench)))
    if audit["off_calendar"] or audit["missing_turnover"] or min(audit["coverage"][d] for d in days[prior:])<1000:
        raise ValueError("日线或成交额数据缺失")
    groups = candidates(tapes,len(bench))
    stream = schedules(groups)
    ctx = Context(bench,tapes,info["series"])
    amount = [cash[d] for d in days]
    rows = []
    original = {"early":[],"pull":[]}
    for t in range(prior,len(days)):
        day = days[t]
        active = fmean(amount[t-4:t+1])>fmean(amount[t-19:t+1])
        pool = {k:groups[t].get(k,[]) for k in FROM_TAPE}
        pool["early"] = stream[t]["early"] if active else []
        pool["pull"] = [e for e in stream[t]["pull"] if e.origin>=(prior if t<start else start)]
        if t>=start:
            for k in original:
                original[k].extend((day,e.code,e.move) for e in pool[k])
            picked = rotation(ctx,t,stream[t]["early"])
            if picked:
                pool["sector"] = [picked]
        for k,options in pool.items():
            if options:
                e = options[0]
                rows.append(dict(day=day,method=k,code=e.code,move=e.move,rank_value=e.rs if k in FROM_TAPE else "",
                                 proxy=e.sub if k=="sector" else "",pool_size=len(options) if k!="sector" else ""))
    ref = read(args.reports/"entry_timing/signals.csv")
    for k,gate in (("early","turnover"),("pull","all")):
        expected = [(r["day"],r["code"],float(r["move"])) for r in ref if r["market"]==gate and r["method"]==k]
        if original[k]!=expected:
            raise ValueError(f"第三阶段 {k} 买点或排序不符")
    args.out.mkdir(exist_ok=True,parents=True)
    write_csv(args.out/"candidates.csv",rows)
    meta = dict(end=args.end,symbols=audit["symbols"],usable=audit["usable"],
                signals=Counter(r["method"] for r in rows),proxies=len(ctx.proxies),
                verified={k:len(v) for k,v in original.items()})
    (args.out/"sources.json").write_text(json.dumps(meta,ensure_ascii=False))
    print(meta)


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache",type=Path,default=DATA_PATH/"cache"/"strategy_lab")
    parser.add_argument("--reports",type=Path,default=DATA_PATH/"reports")
    parser.add_argument("--out",type=Path,default=DATA_PATH/"reports"/"multi_strategy")
    parser.add_argument("--end",default="2026-12-18")
    parser.add_argument("--workers",type=int,default=4)
    return parser


if __name__=="__main__":
    generate(arguments().parse_args())
