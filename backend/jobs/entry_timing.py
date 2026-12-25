"""第三阶段离线实验。相同开仓预算，对比买入时机和资金占用。"""
from bisect import bisect_left
from collections import Counter
import argparse
import csv
import json
from pathlib import Path
from statistics import fmean

from data_paths import DATA_PATH
from jobs.strategy_lab import build, write_csv
from strategy_lab.environment import indicators, flags
from strategy_lab.history import benchmark
from strategy_lab.portfolio import Plan, simulate
from strategy_lab.signals import candidates, NO_BUY, NO_SELL
from strategy_lab.timing import METHODS, MARKETS, Trace, enrich, filtered, identity, schedules, summary, resample

START = "2022-01-01"
RECENT = "2025-01-01"
PRIOR = "2020-04-01"
CASES = {
    "full": ("全期", START, None, {}),
    "first": ("2022 至 2024", START, RECENT, {}),
    "recent": ("2025 年起", RECENT, None, {}),
    "prior": ("2020 年 4 月至 2021 年底", PRIOR, START, {}),
    "delay": ("晚一天买", START, None, dict(delay=2)),
    "cost": ("成本翻倍", START, None, dict(costs=2)),
    "stress": ("晚买与成本翻倍", START, None, dict(delay=2, costs=2)),
    "both": ("买卖各晚一天与成本翻倍", START, None, dict(delay=2, costs=2, exit_lag=1)),
    "two": ("每天最多前两条", START, None, dict(daily=2)),
    "two_stress": ("前两条加晚买和双倍成本", START, None, dict(daily=2, delay=2, costs=2)),
    "half": ("开仓预算减半", START, None, dict(budget=.30)),
    "half_prior": ("预算减半 · 早期", PRIOR, START, dict(budget=.30)),
    "half_recent": ("预算减半 · 近期", RECENT, None, dict(budget=.30)),
    "half_stress": ("预算减半加晚买和双倍成本", START, None, dict(budget=.30, delay=2, costs=2)),
    "small": ("5 万本金与 12 个仓位", START, None, dict(capital=50000)),
    "small_stress": ("5 万加晚买和双倍成本", START, None, dict(capital=50000, delay=2, costs=2)),
    "medium": ("10 万本金与 12 个仓位", START, None, dict(capital=100000)),
    "mid_stress": ("10 万加晚买和双倍成本", START, None, dict(capital=100000, delay=2, costs=2)),
    "small3": ("5 万本金与 3 个仓位", START, None, dict(capital=50000, slots=3)),
}


def verify_source(path, gates, stream, days):
    with (path/"signals.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    ref = [(r["day"],r["code"],float(r["move"])) for r in rows if float(r["move"])<5]
    now = [(d,e.code,e.move) for d,g in zip(days,stream) if d>=START for e in g["break"]]
    if ref != now:
        raise ValueError("与第二阶段低涨幅突破样本不一致")
    with (path/"market.csv").open(encoding="utf-8-sig") as f:
        market = list(csv.DictReader(f))
    if [r["day"] for r in market] != [d for d in days if d>=START]:
        raise ValueError("第二阶段交易日不一致")
    for row in market:
        for k in MARKETS:
            if k != "all" and str(gates[k][row["day"]]) != row["pass_"+k]:
                raise ValueError(f"市场条件不一致 {row['day']} {k}")
    with (path/"equity.csv").open(encoding="utf-8-sig") as f:
        return {r["day"]:r for r in csv.DictReader(f)}


def account(method, scenario, data, dates, tapes, begin):
    _, start, _, opts = CASES[scenario]
    args = opts.copy()
    lag = args.pop("exit_lag", 0)
    plan = Plan(method, method, resize=True, **args)
    trace = Trace()
    result, curve, trades = simulate(plan, tapes, data, dates, start, trace=trace, exit_lag=lag)
    s = summary(plan, result, curve, trades, trace, data, begin, len(dates))
    s["blocked_exits"] = sum(r["waited"]>lag for r in trades)
    s["waited"] = sum(r["waited"]-lag for r in trades)
    return s, curve, trades, trace


def equal_horizon(anchors, follow, tapes, days):
    """同批突破、同一退出日。未等到确认、不可买均留现金。只做事后归因。"""
    pairs = []
    for code,t in sorted(anchors):
        tape = tapes[code]
        end = t+21
        while end < len(days) and (not tape.opening[end] or tape.flags[end] & NO_SELL):
            end += 1
        if end >= len(days):
            continue

        def net(entry):
            if entry is None or not tape.opening[entry] or tape.flags[entry] & NO_BUY:
                return 0., False
            return 100*(tape.opening[end]*.9987/(tape.opening[entry]*1.0008)-1), True

        event = follow.get((code,t))
        immediate, x = net(t+1)
        wait, y = net(event.day+1 if event else None)
        pairs.append((immediate,wait,x and y))
    both = [b-a for a,b,ok in pairs if ok]
    return dict(n=len(pairs), matched=len(both), excluded=len(anchors)-len(pairs),
                direct=round(fmean(a for a,b,_ in pairs),4) if pairs else None,
                wait=round(fmean(b for a,b,_ in pairs),4) if pairs else None,
                diff=round(fmean(both),4) if both else None)


def compare_entries(data, stream, traces, baseline, tapes, days, begin):
    """用当时可见条件分别下单。最后按源突破配对，不用后续确认做回溯筛选。"""
    by_date = {day:i for i,day in enumerate(days)}
    anchors = {(e.code,e.day) for g in data for e in g["break"]}
    sold = {(x["code"],by_date[x["signal"]]):x["pnl"] for x in baseline}
    result = {}
    for method in ("pull","again"):
        follow = {(e.code,e.origin):e for g in data for e in g[method]}
        matched = anchors & follow.keys()
        # 最后十个交易日的源信号没有完整确认窗口，勿算作错过。
        eligible = {k for k in anchors if k[1]+10 < len(days)}
        waits = [follow[k].day-k[1] for k in matched & eligible]
        profits = {k for k,p in sold.items() if p>0} & eligible
        losses = {k for k,p in sold.items() if p<0} & eligible
        result[method] = dict(eligible=len(eligible), confirmed=len(matched & eligible),
            wait=round(fmean(waits),2) if waits else None,
            profitable=len(profits), missed=len(profits-matched),
            losing=len(losses), avoided=len(losses-matched),
            from_other_gate=len(follow.keys()-anchors),
            horizon=equal_horizon(anchors,follow,tapes,days))
    early = [e for g in data for e in g["early"] if e.day+10<len(days)]
    original = {(e.code,e.day) for g in stream[begin:] for e in g["break"]}
    def soon(e):
        return any((e.code,e.day+j) in original for j in range(1,11))
    def new_high(e):
        return any(p > e.level for p in tapes[e.code].close[e.day+1:e.day+11])
    bought = [e for e in early if traces["early"].orders.get(identity(e))=="bought"]
    result["early"] = dict(eligible=len(early), new_high=sum(map(new_high,early)),
                           focus=sum(map(soon,early)), bought=len(bought),
                           new_high_bought=sum(map(new_high,bought)), focus_bought=sum(map(soon,bought)))
    pure, shared = traces["break"].orders, traces["joint"].orders
    won = {k for k,v in pure.items() if v=="bought"}
    displaced = {k for k in won if shared[k] in ("capital","full")}
    result["joint"] = dict(direct=len(won), held=sum(shared[k]=="held" for k in won),
        cooldown=sum(shared[k]=="cooldown" for k in won), displaced=len(displaced),
        other=sum(shared[k] in ("lot","blocked") for k in won),
        profitable=sum(sold.get(k[:2],0)>0 for k in displaced),
        losing=sum(sold.get(k[:2],0)<0 for k in displaced))
    return result


def run(args):
    bench = benchmark(args.cache/"bench.json",args.end)
    days = list(bench)
    audit, cash = Counter(),Counter()
    tapes = build(args.cache,bench,args.workers,audit,turnover=cash,enrich=enrich)
    coverage = audit.pop("coverage")
    if audit["off_calendar"] or audit["missing_turnover"] or min(coverage[d] for d in days if d>=PRIOR)<1000:
        raise ValueError("市场日线或成交额缺失")
    buckets = candidates(tapes, len(days))
    stream = schedules(buckets)
    print("计算当日市场条件并与第二阶段逐日核对", flush=True)
    gates = {k:{} for k in MARKETS}
    gates["all"] = dict.fromkeys(days,True)
    for r in indicators(bench,tapes,buckets,cash,{}):
        for k,v in flags(r).items():
            if k in gates:
                gates[k][r["day"]] = v
    ref = verify_source(args.reference,gates,stream,days)
    begin = bisect_left(days,START)
    report = dict(start=days[begin], end=days[-1], sessions=len(days)-begin, audit=dict(audit),
                  methods=METHODS, markets=MARKETS, cases={k:s[0] for k,s in CASES.items()},
                  results={}, paired={}, equity={}, dates={})
    ledgers, fills, setups, curves = [], [], [], {d:dict(day=d) for d in days[begin:]}
    for market, gate in gates.items():
        print(market,flush=True)
        res = report["results"][market] = {k:{} for k in (*METHODS, "joint")}
        traces = {}
        for case, (_, start, until, _) in CASES.items():
            idx = bisect_left(days,start)
            period = {d:b for d,b in bench.items() if not until or d<until}
            if any(gate.get(d) is None for d in list(period)[idx:]):
                raise ValueError(f"市场日不全 {market} {case}")
            data = filtered(stream,list(period),gate,idx)
            report["dates"][case] = list(period)[idx:]
            for method in res:
                s, curve, tx, trace = account(method,case,data,period,tapes,idx)
                res[method][case] = s
                label = market+"_"+method
                report["equity"].setdefault(label,{})[case] = [r["equity"] for r in curve]
                if case in ("full", "stress", "half", "half_stress", "two"):
                    s["quarters"] = resample(report["dates"][case],report["equity"][label][case],s["capital"])
                if case=="full":
                    traces[method] = trace
                    if method == "break":
                        for r in curve:
                            if float(ref[r["day"]]["quiet_"+market]) != r["equity"]:
                                raise ValueError(f"突破基准净值不一致 {market} {r['day']}")
                        baseline = tx
                    for r in curve:
                        curves[r["day"]][label] = r["equity"]
                    for x in tx:
                        fills.append(dict(market=market, method=method, **x))
                    if method!="joint":
                        for day,g in zip(days,data):
                            for e in g[method]:
                                setups.append(dict(market=market,method=method,code=e.code,day=day,
                                    origin=days[getattr(e,"origin",e.day)], move=e.move,
                                    action=trace.orders.get(identity(e),"incomplete")))
                ledgers.append(dict(market=market,method=method,case=case,
                                    **{k:v for k,v in s.items() if not isinstance(v,dict)}))
            if case=="full":
                report["paired"][market] = compare_entries(data,stream,traces,baseline,tapes,days,idx)
    args.out.mkdir(parents=True, exist_ok=True)
    for filename, rows in [("accounts",ledgers), ("signals",setups), ("trades",fills), ("equity",list(curves.values()))]:
        write_csv(args.out/(filename+".csv"),rows)
    (args.out/"study.json").write_text(json.dumps(report,ensure_ascii=False,allow_nan=False))


def render(out):
    template = Path(__file__).resolve().parents[1]/"strategy_lab"/"timing.html"
    data = (out/"study.json").read_text().replace("<","\\u003c")
    (out/"index.html").write_text(template.read_text().replace("__STUDY__",data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=DATA_PATH/"cache"/"strategy_lab")
    parser.add_argument("--out", type=Path, default=DATA_PATH/"reports"/"entry_timing")
    parser.add_argument("--reference", type=Path, default=DATA_PATH/"reports"/"market_effect")
    parser.add_argument("--end", default="2026-12-18")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--render-only", action="store_true")
    parser.add_argument("--data-only", action="store_true")
    args = parser.parse_args()
    if not args.render_only:
        run(args)
    if not args.data_only:
        render(args.out)


if __name__ == "__main__":
    main()
