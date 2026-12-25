"""第七阶段历史稳健性。冻结信号、账户控制和退出，追加检验不参与选参。"""
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

from data_paths import DATA_PATH
from jobs.exit_study import inputs, read
from jobs.paper_market import atomic
from jobs.strategy_lab import write_csv
from strategy_lab.allocation import Context, RULES, RiskTrace
from strategy_lab.combo import MODES, Shared, workload
from strategy_lab.exit_rules import RULES as EXITS
from strategy_lab.portfolio import Plan, simulate
from strategy_lab.robustness import diagnostics
from strategy_lab.signals import Signal


def run(root):
    ref = root/"reports/multi_strategy"
    out = root/"reports/robustness"
    out.mkdir(parents=True,exist_ok=True)
    report = json.loads((ref/"study.json").read_text())
    info,splits = diagnostics(report)
    picks = [r for r in read(ref/"candidates.csv") if r["method"]=="early"]
    args = SimpleNamespace(cache=root/"cache/strategy_lab",reports=root/"reports",end=report["sources"]["end"])
    bench,tapes,groups,_ = inputs(args,extra_codes={r["code"] for r in picks})
    dates = {d:i for i,d in enumerate(bench)}
    ctx = Context(bench,tapes,{})
    signals = [{} for _ in dates]
    for p in picks:
        t = dates[p["day"]]
        signals[t]["early"] = Signal(p["code"],t,"early","缩量埋伏",0.,float(p["move"]))
    core = groups["trend"]
    sat = [r for r in read(ref/"trades.csv") if r["rule"]=="early_one" and r["source"]=="early"]
    top = sorted(sat,key=lambda r:-float(r["pnl"]))[:3]
    mode = MODES["one"]
    results = []
    def check(label,start="2022-01-01",end=args.end,variant=mode,exclude=(),**options):
        period = {d:b for d,b in bench.items() if d<=end}
        plan = Plan("forward","break",resize=True,budget=.75,**options)
        stream = [g if not g or (g["early"].code,t) not in exclude else {} for t,g in enumerate(signals)]
        record = dict(test=label)
        for name,methods in (("core",()),("early_one",("early",))):
            c = Shared(RULES["bound75"],ctx,plan.capital,core,stream,methods,variant,plan.delay,plan.daily)
            trace = RiskTrace()
            a,curve,tx = simulate(plan,tapes,c.stream,period,start,trace=trace,sizing=c,exit_policy=EXITS["d20_trim"])
            if label=="full" and [r["equity"] for r in curve]!=report["equity"][name]["full"]:
                raise ValueError("与第六阶段账本不符")
            if name=="core":
                base,alerts = a,c.alerts
            else:
                work = workload(c.alerts,alerts,[r["day"] for r in curve])
                record.update(start=a["start"],end=a["end"],base=base["total"],combo=a["total"],
                              delta=round(a["total"]-base["total"],3),base_dd=base["dd"],dd=a["dd"],
                              shock=round(min(trace.double,trace.system),4),locked=c.locked,
                              picks=work["picks"],extra_week=work["extra_week"],
                              sat_buys=sum(v=="early" for v in c.entries.values()))
        results.append(record)
    check("full")
    check("continuous","2020-04-01")
    for year in range(2020,2027):
        check(str(year),max("2020-04-01",f"{year}-01-01"),f"{year}-12-31")
    for n in (3,5):
        check(f"limit{n}",variant=replace(mode,core_limit=n))
    for n in (1,2,3):
        check(f"omit{n}",exclude={(x["code"],dates[x["signal"]]) for x in top[:n]})
    for n in (1,2,3):
        check(f"daily{n}",daily=n)
    check("extra_cost",costs=3.)
    check("late2",delay=3,costs=2.)
    check("small_late",capital=50000,delay=2,costs=2.,extra_fee=5.)
    info.update(replays=results,omitted=[(r["signal"],r["code"]) for r in top],end=args.end)
    write_csv(out/"splits.csv",splits)
    write_csv(out/"replays.csv",results)
    atomic(out/"study.json",info)
    print(json.dumps({k:v for k,v in info.items() if k!="replays"},ensure_ascii=False))


if __name__=="__main__":
    run(DATA_PATH)
