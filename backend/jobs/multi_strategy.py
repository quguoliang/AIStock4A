"""第六阶段。补充策略共享趋势账户的资金、退出与风险控制。"""
from dataclasses import replace
import json
from pathlib import Path
from random import Random
from statistics import median

from jobs.combo_signals import arguments, generate
from jobs.exit_study import inputs, read
from jobs.position_study import CASES, replay
from jobs.strategy_lab import write_csv
from strategy_lab.allocation import Context, RULES
from strategy_lab.combo import FAMILIES, MODES, Shared, attribution, standalone, workload
from strategy_lab.combo_signals import NAMES
from strategy_lab.exit_rules import RULES as EXITS
from strategy_lab.portfolio import Plan, simulate
from strategy_lab.signals import Signal
from strategy_lab.timing import identity


def play(ctx,period,core,picks,methods,mode,case,rule="bound75"):
    _,start,_,opts = CASES[case]
    capital = opts.get("capital",1_000_000.)
    ctrl = Shared(RULES[rule],ctx,capital,core,picks,methods,mode,opts.get("delay",1),opts.get("daily"))
    a,curve,tx,trace = replay(rule,case,ctx,period,ctrl.stream,start,controller=ctrl)
    pnl = 0.
    for r in tx:
        r["source"] = ctrl.entries[r["code"],r["entry"]]
        if r["source"]!="A":
            pnl += r["pnl"]
    closed = {(r["code"],r["entry"]) for r in tx}
    a.update(max_extra=ctrl.max_extra,sat_count=sum(k!="A" for k in ctrl.entries.values()),
             sat_closed=round(pnl,2),sat_float=round(ctrl.floating,2),
             sat_open=sum(kind!="A" and k not in closed for k,kind in ctrl.entries.items()))
    if ctrl.max_extra>mode.cap or len(ctrl.entries)!=a["n"]+a["opens"]:
        raise ValueError("成交流水不符")
    return a,curve,tx,trace,ctrl


def risk(results):
    def worst(field):
        val,case = min((v[field],s) for s,v in results.items())
        return dict(value=val,case=case)
    checks = {field:worst(field) for field in ("dd","double","system","min_principal")}
    checks["shock"] = min(checks[k]["value"] for k in ("dd","double","system"))
    checks["p95"] = max(v["quarters"]["p95"] for v in results.values() if "quarters" in v)
    checks["checks"] = len(results)
    return checks


def occasional(ctx,bench,core,picks,draws=200):
    """同一组随机的忙碌日用于三个账户。只推迟退出与减仓，不改变信号。"""
    rng = Random(60421)
    start = CASES["full"][1]
    rule = RULES["bound75"]
    plan = Plan("missed","break",budget=rule.budget,slots=rule.slots,resize=True)
    rows = []
    for j in range(draws):
        missed = {i for i,d in enumerate(ctx.days) if d>=start and rng.random()<.2}
        for key,methods,m in (("core",(),"weekly"),("early_one",("early",),"one"),
                              ("early_weekly",("early",),"weekly")):
            ctrl = Shared(rule,ctx,plan.capital,core,picks,methods,MODES[m])
            a,_,_ = simulate(plan,ctx.tapes,ctrl.stream,bench,start,sizing=ctrl,missed_exits=missed,
                             exit_policy=EXITS["d20_trim"])
            if key=="core":
                base = a["total"]
            rows.append(dict(draw=j,rule=key,total=a["total"],delta=round(a["total"]-base,3),
                             dd=a["dd"],locked=ctrl.locked))
    result = {}
    for key in ("core","early_one","early_weekly"):
        subset = [r for r in rows if r["rule"]==key]
        result[key] = dict(draws=draws,median=median(r["total"] for r in subset),
                           median_delta=median(r["delta"] for r in subset),
                           better=sum(r["delta"]>0 for r in subset),
                           worst=min(r["dd"] for r in subset),
                           locked=sum(r["locked"] for r in subset),
                           negative=sum(r["total"]<0 for r in subset))
    return result,rows


def sensitivity(ctx,bench,core,picks,base):
    """仅移动计周起点或取消每周上限，保留趋势持仓数和席位限制。"""
    rows = []
    for mode in ("one","weekly"):
        for offset,label in enumerate(("周一","周二","周三","周四","周五","不限频")):
            m = replace(MODES[mode],week_start=offset,weekly=offset<5)
            a,_,_,_,ctrl = play(ctx,bench,core,picks,("early",),m,"full")
            work = workload(ctrl.alerts,base[2],[r["day"] for r in base[1]])
            rows.append(dict(mode=mode,start=label,total=a["total"],dd=a["dd"],
                             picks=work["picks"],extra_week=work["extra_week"],exposure=a["exposure"]))
    return rows


def run(args):
    src = json.loads((args.out/"sources.json").read_text())
    rows = read(args.out/"candidates.csv")
    if args.end!=src["end"] or not src.get("verified") or len(rows)!=sum(src["signals"].values()):
        raise ValueError("候选缓存不匹配，请重新生成")
    bench,tapes,groups,_ = inputs(args,extra_codes={r["code"] for r in rows})
    ctx = Context(bench,tapes,{})
    index = {d:i for i,d in enumerate(bench)}
    picks = [{} for _ in bench]
    for r in rows:
        k,t = r["method"],index[r["day"]]
        if k in picks[t]:
            raise ValueError("同日重复候选")
        picks[t][k] = Signal(r["code"],t,k,NAMES[k],0.,float(r["move"]))
    ref = json.loads((args.reports/"position_study/study.json").read_text())
    report = dict(sources=src,cases={k:v[0] for k,v in CASES.items()},dates={},results={},checks={},
                  equity={},exposure={},notices={},solo={},rules={},verified=0)
    periods = {k:{d:q for d,q in bench.items() if not end or d<end} for k,(_,_,end,_) in CASES.items()}
    base,ledger = {},{k:[] for k in ("accounts","trades","equity","orders","alerts")}
    variants = [("core","趋势基准",(),"weekly"),("band","只限单股的趋势对照",(),"weekly")]
    variants.extend((key+"_"+m,label+" · "+mode.label,methods,m)
                    for key,(label,methods) in FAMILIES.items() for m,mode in MODES.items())
    for key,label,methods,m in variants:
        report["rules"][key] = label
        rule = "band75" if key=="band" else "bound75"
        result = report["results"][key] = {}
        eq = report["equity"][key] = {}
        exposures = report["exposure"][key] = {}
        notices = report["notices"][key] = {}
        for case,period in periods.items():
            if case.startswith("prior") and "sector" in methods:
                continue
            core = groups.get(case,groups["trend"])
            a,curve,tx,trace,ctrl = play(ctx,period,core,picks,methods,MODES[m],case,rule)
            result[case] = a
            dates = [r["day"] for r in curve]
            eq[case] = [r["equity"] for r in curve]
            exposures[case] = [r["exposure"] for r in curve]
            buys = {k for k,action in trace.orders.items() if action=="bought" and k[2]=="break"}
            if not methods:
                if eq[case]!=ref["equity"][rule][case] or dates!=ref["dates"][case]:
                    raise ValueError(f"第五阶段账户逐日核对失败 {rule} {case}")
                report["verified"] += 1
            if key=="core":
                report["dates"][case] = dates
                base[case] = (a,curve,ctrl.alerts,buys)
            b,bc,alerts,opened = base[case]
            notices[case] = "".join(
                "0" if d not in ctrl.alerts else "1" if d in alerts else "2" for d in dates)
            a.update(workload(ctrl.alerts,alerts,dates))
            a.update(attribution(curve,bc,a["capital"],b["exposure"]/a["exposure"] if a["exposure"] else 1.))
            a.update(lost=len(opened-buys),gained=len(buys-opened),delta=round(a["total"]-b["total"],3))
            top = sorted((r["pnl"] for r in tx if r["source"]!="A" and r["pnl"]>0),reverse=True)
            a["sat_top3"] = round(sum(top[:3]),2)
            ledger["accounts"].append(dict(rule=key,scenario=case,**{k:v for k,v in a.items()
                                                if not isinstance(v,(dict,list))}))
            if case!="full":
                continue
            ledger["trades"].extend(dict(rule=key,**r) for r in tx)
            for r in curve:
                d = r["day"]
                cnt,weight = ctrl.positions[d]
                ledger["equity"].append(dict(rule=key,**r,sat_positions=cnt,sat_exposure=weight))
                if d in ctrl.alerts:
                    ledger["alerts"].append(dict(rule=key,day=d,**ctrl.alerts[d],added=d not in alerts))
                for e in ctrl.stream[index[d]]["break"]:
                    ledger["orders"].append(dict(rule=key,day=d,code=e.code,source=e.kind,
                                                 decision=trace.orders.get(identity(e),"incomplete")))
        report["checks"][key] = risk(result)
        a = result["full"]
        print(key,a["total"],a["dd"],a["extra_week"],report["checks"][key]["shock"],flush=True)
    for k,(name,methods) in FAMILIES.items():
        a,curve,*_ = play(ctx,bench,[{"break":[]} for _ in bench],picks,methods,MODES["daily"],"full")
        report["solo"][k] = dict(name=name,total=a["total"],dd=a["dd"],n=a["n"],
                                  **standalone(curve,base["full"][1],a["capital"]))
    report["occasional"],ledger["missed"] = occasional(ctx,bench,groups["trend"],picks)
    report["windows"] = ledger["windows"] = sensitivity(ctx,bench,groups["trend"],picks,base["full"])
    for name,values in ledger.items():
        write_csv(args.out/(name+".csv"),values)
    (args.out/"study.json").write_text(json.dumps(report,ensure_ascii=False,allow_nan=False))


def render(out):
    template = Path(__file__).resolve().parents[1]/"strategy_lab"/"combos.html"
    data = (out/"study.json").read_text().replace("<","\\u003c")
    (out/"index.html").write_text(template.read_text().replace("__STUDY__",data))


if __name__=="__main__":
    parser = arguments()
    parser.description = __doc__
    parser.add_argument("--reuse-signals",action="store_true")
    parser.add_argument("--data-only",action="store_true")
    parser.add_argument("--render-only",action="store_true")
    args = parser.parse_args()
    if not args.render_only:
        if not args.reuse_signals:
            generate(args)
        run(args)
    if not args.data_only:
        render(args.out)
