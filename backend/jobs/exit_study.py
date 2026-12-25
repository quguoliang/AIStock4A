"""第四阶段退出规则研究。离线读取固定的第三阶段突破候选与行情。"""
from collections import Counter
from dataclasses import asdict
import csv
import json
import argparse
from pathlib import Path
from statistics import fmean

from data_paths import DATA_PATH
from jobs.entry_timing import CASES, START, PRIOR
from jobs.strategy_lab import write_csv
from strategy_lab.history import benchmark, read_market
from strategy_lab.signals import Signal
from strategy_lab.exit_rules import RULES, quotes
from strategy_lab.exit_eval import run_account, fixed_comparison, time_review, displaced

SCENARIOS = {**CASES, "sell_late":("只晚一天卖",START,None,dict(exit_lag=1)),
             "prior_stress":("早期买卖晚一天与双倍成本",PRIOR,START,dict(delay=2,costs=2,exit_lag=1)),
             "recent_stress":("近期买卖晚一天与双倍成本","2025-01-01",None,dict(delay=2,costs=2,exit_lag=1)),
             "broad":("市场综合入场",START,None,{}),
             "turnover":("成交活跃入场",START,None,{})}


def read(path):
    with path.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def inputs(args, *, extra_codes=()):
    bench = benchmark(args.cache/"bench.json",args.end)
    days = list(bench)
    index = {d:i for i,d in enumerate(bench)}
    close = [b["close"] for b in bench.values()]
    bull = [i>=59 and c>fmean(close[i-59:i+1]) for i,c in enumerate(close)]
    rows = read(args.reports/"strategy_lab/earlier/focus5.csv")+read(args.reports/"market_effect/signals.csv")
    groups = {m:[{"break":[]} for _ in days] for m in ("trend","broad","turnover")}
    universe = set(extra_codes)
    for row in rows:
        if float(row["move"])>=5:
            continue
        day = row["day"]
        i = index[day]
        code = row["code"]
        e = Signal(code,i,"A",row["sub"],0,float(row["move"]),int(row["score"]),
                   risk=float(row["risk"]))
        for market,daily in groups.items():
            passing = bull[i] if market=="trend" else row.get("pass_"+market)=="True"
            if passing:
                daily[i]["break"].append(e)
                universe.add(code)
    stage3 = args.reports/"entry_timing"
    reference = json.loads((stage3/"study.json").read_text())
    signals = read(stage3/"signals.csv")
    for m,stream in groups.items():
        orig = [(x["day"],x["code"],float(x["move"])) for x in signals
                if x["market"]==m and x["method"]=="break"]
        now = [(d,e.code,e.move) for d,b in zip(days,stream) if d>=START for e in b["break"]]
        if orig!=now:
            raise ValueError(f"{m} 第三阶段候选或顺序不符")
    print(f"核对原始买点完毕，读取 {len(universe)} 只候选股的日线",flush=True)
    audit = Counter()
    tapes = {code:quotes(code,rs,index,bull) for code,rs in read_market(args.cache,bench,audit)
             if code in universe}
    if set(tapes)!=universe or audit["off_calendar"]:
        raise ValueError("行情缺失")
    return bench,tapes,groups,reference


def run(args):
    bench,tapes,groups,ref = inputs(args)
    days = list(bench)
    report = dict(end=days[-1],start=next(d for d in days if d>=START),
                  rules={k:r.label for k,r in RULES.items()},cases={k:x[0] for k,x in SCENARIOS.items()},
                  parameters={k:asdict(r) for k,r in RULES.items()},
                  results={},dates={},equity={},fixed={})
    output, fills, ledger, curves = [], [], [], {d:dict(day=d) for d in days if d>=START}
    indexed = {}
    for case,(_,start,until,_) in SCENARIOS.items():
        market = case if case in groups else "trend"
        period = {d:b for d,b in bench.items() if not until or d<until}
        indexed[case] = (start,period,market)
        report["dates"][case] = [d for d in period if d>=start]
    for key,policy in RULES.items():
        results = report["results"][key] = {}
        charts = report["equity"][key] = {}
        for case,(start,period,market) in indexed.items():
            data = groups[market]
            s,curve,tx,trace = run_account(key,policy,SCENARIOS,data,period,tapes,start,case)
            values = [r["equity"] for r in curve]
            if key=="base" and (case in CASES or case in groups):
                match = "full" if case in groups else case
                if ref["equity"][market+"_break"][match]!=values:
                    raise ValueError(f"基准净值与第三阶段不符 {market} {case}")
            if case=="full":
                if key=="base":
                    baseline,base_trace = tx,trace
                    report["timed"],events = time_review(tx,tapes,days)
                    original = [r for r in read(args.reports/"entry_timing/trades.csv")
                                if r["method"]=="break" and r["market"]=="trend"]
                    fields = ("code","signal","entry","trigger","exit","reason","shares","pnl")
                    if len(original)!=len(tx) or any(a[k]!=str(b[k]) for a,b in zip(original,tx) for k in fields):
                        raise ValueError("与第三阶段的原始成交不符")
                s.update(displaced(base_trace,trace,baseline,days))
                report["fixed"][key],records = fixed_comparison(key,policy,baseline,data,tapes,days)
                ledger.extend(records)
                fills.extend(dict(rule=key,**t) for t in tx)
                for r in curve:
                    curves[r["day"]][key] = r["equity"]
            results[case] = s
            charts[case] = values
            output.append(dict(rule=key,case=case,**{a:v for a,v in s.items() if not isinstance(v,dict)}))
        a = results["full"]
        print(key,a["total"],a["dd"],a["n"],flush=True)
    args.out.mkdir(parents=True,exist_ok=True)
    for name,rows in [("accounts",output),("trades",fills),("equity",list(curves.values())),
                      ("fixed_entries",ledger),("time_exits",events)]:
        write_csv(args.out/(name+".csv"),rows)
    (args.out/"study.json").write_text(json.dumps(report,ensure_ascii=False,allow_nan=False))


def render(out):
    template = Path(__file__).resolve().parents[1]/"strategy_lab"/"exits.html"
    data = (out/"study.json").read_text().replace("<","\\u003c")
    (out/"index.html").write_text(template.read_text().replace("__STUDY__",data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache",type=Path,default=DATA_PATH/"cache"/"strategy_lab")
    parser.add_argument("--reports",type=Path,default=DATA_PATH/"reports")
    parser.add_argument("--out",type=Path,default=DATA_PATH/"reports"/"exit_study")
    parser.add_argument("--end",default="2026-12-18")
    parser.add_argument("--render-only",action="store_true")
    parser.add_argument("--data-only",action="store_true")
    args = parser.parse_args()
    if not args.render_only:
        run(args)
    if not args.data_only:
        render(args.out)


if __name__=="__main__":
    main()
