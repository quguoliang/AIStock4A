"""第五阶段。固定买入与卖出，比较仓位分配和账户风险控制。"""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
from statistics import fmean

from data_paths import DATA_PATH
from jobs.entry_timing import START
from jobs.exit_study import SCENARIOS, inputs
from jobs.strategy_lab import write_csv
from strategy_lab.allocation import Context, Control, RiskTrace, RULES
from strategy_lab.exit_rules import RULES as EXITS
from strategy_lab.portfolio import Plan, simulate
from strategy_lab.timing import summary, resample, identity

CASES = {k:v for k,v in SCENARIOS.items() if k not in (
    "small3","half","half_prior","half_recent","half_stress")}
CASES.update({
    "cap30":("30 万本金",START,None,dict(capital=300000)),
    "cap50":("50 万本金",START,None,dict(capital=500000))})
CASES["small"] = ("5 万本金",START,None,dict(capital=50000))
CASES["medium"] = ("10 万本金",START,None,dict(capital=100000))
CASES["small_fee"] = ("5 万另加每笔 5 元",START,None,dict(capital=50000,extra_fee=5.))
CASES["medium_fee"] = ("10 万另加每笔 5 元",START,None,dict(capital=100000,extra_fee=5.))


def replay(key,case,ctx,period,stream,start,*,controller=None):
    rule = RULES[key]
    opts = CASES[case][3].copy()
    lag = opts.pop("exit_lag",0)
    plan = Plan(key,"break",budget=rule.budget,slots=rule.slots,resize=True,**opts)
    control = controller if controller is not None else Control(rule,ctx,plan.capital)
    trace = RiskTrace()
    ac,curve,tx = simulate(plan,ctx.tapes,stream,period,start,trace=trace,exit_lag=lag,
                           exit_policy=EXITS["d20_trim"],sizing=control)
    dates = list(period)
    begin = dates.index(curve[0]["day"])
    a = summary(plan,ac,curve,tx,trace,stream,begin,len(dates))
    exposure = [p["exposure"] for p in curve if p["count"]]
    a.update(active_exposure=round(fmean(exposure),4) if exposure else None,
             below_cash=sum(p["equity"]<plan.capital for p in curve),
             active_days=len(exposure),days_above60=sum(v>60 for v in exposure),
             peak_exposure=max(exposure,default=0),peak_stock=round(trace.max_one,4),
             double=round(trace.double,4),system=round(trace.system,4),
             max_count=max(p["count"] for p in curve),slots=plan.slots,
             budget=round(fmean(control.limits),3),locked=control.locked,
             cuts=control.counts["forced"],brake_days=control.counts["brake_days"],
             pause_days=control.counts["pause_days"],slow_days=control.counts["slow_days"],
             reserve_days=control.counts["reserve_days"],blocked_cluster=ac["counts"].get("cluster",0),
             downsized=control.counts["downsized"],blocked_room=ac["counts"].get("headroom",0),
             classified=control.counts["classified"],unclassified=control.counts["unclassified"],
             blocked_exits=sum(r["waited"]>lag for r in tx),
             waited=sum(r["waited"]-lag for r in tx),
             events=control.events,trimmed=ac["counts"].get("trimmed",0))
    if case in ("full","both","stress","small","medium"):
        a["quarters"] = resample(dates[begin:],[p["equity"] for p in curve],plan.capital)
    for p,limit,(w,two,system) in zip(curve,control.limits,trace.risk,strict=True):
        p.update(budget=limit,stock=w,double=two,system=system)
    return a,curve,tx,trace


def run(args):
    bench,tapes,groups,_ = inputs(args)
    ref = json.loads((args.reports/"exit_study/study.json").read_text())
    industries = json.loads((args.cache/"sw_close/catalog.json").read_text())
    if industries["end"]<args.end or len(industries["series"])<110:
        raise ValueError("行业指数历史覆盖不足")
    ctx = Context(bench,tapes,industries["series"])
    report = dict(start=ref["start"],end=args.end,dates={},equity={},exposure={},results={},checks={},
                  rules={k:asdict(v) for k,v in RULES.items()},cases={k:v[0] for k,v in CASES.items()})
    accounts,fills,curves,orders,events = [],[],[],[],[]
    checked = 0
    for key,rule in RULES.items():
        results = report["results"][key] = {}
        equity = report["equity"][key] = {}
        exposure = report["exposure"][key] = {}
        for case,(_,start,until,opts) in CASES.items():
            market = case if case in groups else "trend"
            stream = groups[market]
            period = {d:v for d,v in bench.items() if not until or d<until}
            a,curve,trades,trace = replay(key,case,ctx,period,stream,start)
            results[case] = a
            report["dates"][case] = [r["day"] for r in curve]
            equity[case] = [r["equity"] for r in curve]
            exposure[case] = [r["exposure"] for r in curve]
            ref_case = case
            if key=="small":
                ref_case = {"full":"half","stress":"half_stress","prior":"half_prior","recent":"half_recent"}.get(case)
            if key=="three":
                ref_case = "small3" if case=="small" else None
            if key in ("base","small","three") and ref_case in ref["cases"]:
                if equity[case]!=ref["equity"]["d20_trim"][ref_case]:
                    raise ValueError(f"与第四阶段逐日净值不一致 {key} {case}")
                checked += 1
            accounts.append(dict(rule=key,scenario=case,**{k:v for k,v in a.items() if not isinstance(v,(list,dict))}))
            events.extend(dict(rule=key,scenario=case,day=day,reason=why,drawdown=dd) for day,why,dd in a["events"])
            if case=="full":
                curves.extend(dict(rule=key,**r) for r in curve)
                fills.extend(dict(rule=key,**r) for r in trades)
                for i,day in enumerate(ctx.days):
                    if day<start:
                        continue
                    for e in stream[i]["break"]:
                        orders.append(dict(rule=key,day=day,code=e.code,
                            decision=trace.orders.get(identity(e),"incomplete"),
                            proxy=ctx.industry(e.code,e.day) if rule.cluster else ""))
        a = results["full"]
        def worst(column):
            value,name = min((values[column],scenario) for scenario,values in results.items())
            return dict(value=value,case=name)
        report["checks"][key] = {z:worst(z) for z in ("dd","system","double","shock_dd","min_principal")}
        report["checks"][key]["p95"] = max(v["quarters"]["p95"] for v in results.values() if "quarters" in v)
        print(key,a["total"],a["dd"],a["exposure"],a["double"],flush=True)
    report["verified"] = checked
    args.out.mkdir(exist_ok=True,parents=True)
    for name,rows in [("accounts",accounts),("trades",fills),("equity",curves),("orders",orders),("events",events)]:
        write_csv(args.out/(name+".csv"),rows)
    (args.out/"study.json").write_text(json.dumps(report,ensure_ascii=False,allow_nan=False))


def render(out):
    template = Path(__file__).resolve().parents[1]/"strategy_lab"/"positions.html"
    data = (out/"study.json").read_text().replace("<","\\u003c")
    (out/"index.html").write_text(template.read_text().replace("__STUDY__",data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache",type=Path,default=DATA_PATH/"cache"/"strategy_lab")
    parser.add_argument("--reports",type=Path,default=DATA_PATH/"reports")
    parser.add_argument("--out",type=Path,default=DATA_PATH/"reports"/"position_study")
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
