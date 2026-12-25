"""第二阶段离线研究。复用策略实验室行情，在信号日收盘后评估市场环境。"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import json
from pathlib import Path
from statistics import fmean

from data_paths import DATA_PATH
from jobs.strategy_lab import build, write_csv
from strategy_lab.signals import candidates
from strategy_lab.research import outcomes
from strategy_lab.environment import indicators, flags, RULES
from strategy_lab.market_eval import annotate_paths, contrast, walk_forward, replay, placebo

START = "2022-01-01"
RECENT = "2025-01-01"
WARM = "2020-04-01"


def check_reference(path, ledger):
    """固定第一阶段样本。数据源更新后回放须另设输出，不能冒充原批次。"""
    with path.open(encoding="utf-8-sig", newline="") as f:
        ref = list(csv.DictReader(f))
    current = [r for r in ledger if r["day"] >= START]
    if len(ref) != len(current):
        raise ValueError(f"第一阶段账本不匹配 {len(ref)} / {len(current)}")
    for a, b in zip(ref, current):
        for k in ("code", "day", "state", "buy", "sell", "net", "excess", "move", "score"):
            if a[k] != str(b[k]):
                raise ValueError(f"第一阶段账本不匹配 {a['code']} {a['day']} {k}")
    return len(current)


def alert_load(ledger, gate, start, quiet, days):
    # 收盘可见的全部候选，不能因次日未成交或月底尚未结束而倒删提醒。
    by_day = Counter(r["day"] for r in ledger
                     if r["day"] >= start and gate.get(r["day"]) and (not quiet or r["move"] < 5))
    return dict(n=by_day.total(), days=len(by_day), peak=max(by_day.values(), default=0),
                sessions=sum(d >= start and gate.get(d) is not None for d in days))


def trend_windows(bench, tapes, buckets, pools):
    """观察均线周期改变后，结论是否跟着改变。固定主检验的 60 日，不据此重新选择。"""
    days = list(bench)
    close = [bench[d]["close"] for d in days]
    variants = []
    for window in (40, 60, 80, 120):
        gate = {d:close[i] > fmean(close[i+1-window:i+1])
                for i,d in enumerate(days) if i+1 >= window}
        stats = contrast(pools["quiet"], gate)
        account = replay(tapes, buckets, bench, START, gate, "均线敏感性", quiet=True)[0]
        variants.append(dict(window=window, n=stats["kept"]["n"], avg=stats["kept"]["avg"],
                             tail=stats["kept"]["tail_pct"], total=account["total"], dd=account["dd"]))
    return variants


def run(args):
    from strategy_lab.history import benchmark
    cache, out = args.cache, args.out
    bench = benchmark(cache/"bench.json", args.end)
    if args.end <= RECENT or min(bench) > "2019-02-01":
        raise ValueError("回放需覆盖 2019 年预热至 2025 年及之后")
    sectors = json.loads((cache/"sw_close/catalog.json").read_text())
    if sectors["end"] < args.end or set(sectors["codes"]) != set(sectors["series"]):
        raise ValueError("行业目录不完整或过期")
    audit, amount = Counter(), Counter()
    tapes = build(cache, bench, args.workers, audit, turnover=amount)
    coverage = audit.pop("coverage")
    if (audit["off_calendar"] or min(n for d,n in coverage.items() if d >= WARM) < 1000
            or audit["missing_turnover"]):
        raise ValueError(f"行情覆盖不足 {dict(audit)}")
    buckets = candidates(tapes, len(bench))
    print("计算每日市场状态", flush=True)
    features = indicators(bench, tapes, buckets, amount, sectors["series"])
    days = [d for d in bench if d >= START]
    if not set(days).issubset({r["day"] for r in features}):
        raise ValueError("日历不连续，请检查基准和行情覆盖")
    ledger, longer = [], []
    focus_only = [{"focus": g["focus"]} for g in buckets]
    outcomes(tapes, focus_only, bench, WARM, 5, ledger)
    outcomes(tapes, focus_only, bench, START, 20, longer)
    reference = check_reference(args.reference, ledger) if args.reference else None
    gates = {k:{} for k in RULES}
    gates["all"] = dict.fromkeys(bench, True)
    for row in features:
        for key, value in flags(row).items():
            gates[key][row["day"]] = value
    history = [r for r in ledger if r["net"] != ""]
    selected, gates["walk"] = walk_forward(history, gates, days)
    annotate_paths(ledger, tapes, bench)
    annotate_paths(longer, tapes, bench)
    main = [r for r in history if r["day"] >= START]
    pre_bench = {d:b for d,b in bench.items() if d < START}
    pre = [r for r in history if r["sell"] < START and r["move"] < 5]
    pools = dict(full=main, recent=[r for r in main if r["day"] >= RECENT],
                 early=[r for r in main if r["sell"] < RECENT],
                 quiet=[r for r in main if r["move"] < 5],
                 hot=[r for r in main if r["move"] >= 5],
                 hold20=[r for r in longer if r["net"] != ""])
    pools["quiet_recent"] = [r for r in pools["quiet"] if r["day"] >= RECENT]
    pools["quiet_early"] = [r for r in pools["quiet"] if r["sell"] < RECENT]
    periods = {"full": START, "recent": RECENT, "quiet_recent": RECENT}
    years = sorted({d[:4] for d in days})
    report = dict(start=days[0], end=args.end, recent=RECENT, sessions=len(days), audit=dict(audit),
                  sectors=len(sectors["codes"]), reference=reference, selected=selected,
                  counts=dict(Counter(r["state"] for r in ledger if r["day"] >= START)),
                  results={}, rules=RULES, years=years, days=days, prior_start=WARM,
                  prior_end=max(pre_bench))
    print("滚动选择", selected, flush=True)
    accounts, fills, summary, curves = [], [], [], {d:dict(day=d) for d in days}
    for k in ("all", *RULES):
        gate = gates[k]
        signal_groups = {name:contrast(rows, gate, bootstrap=name in ("full", "recent", "quiet", "quiet_recent") and k!="all")
                         for name, rows in pools.items()}
        yearly = {y:contrast([r for r in main if r["day"].startswith(y)], gate) for y in years}
        quiet_years = {y:contrast([r for r in pools["quiet"] if r["day"].startswith(y)], gate) for y in years}
        target = dict(samples=signal_groups, years=yearly, quiet_years=quiet_years, accounts={})
        report["results"][k] = target
        target["alerts"] = {name:alert_load(ledger, gate, periods.get(name, START),
                                           name.startswith("quiet"), days)
                            for name in ("full", "recent", "quiet", "quiet_recent")}
        if k not in ("walk", "rotation", "combined"):
            # 前期仅作补充核对。逐年选择已用到这段资料，行业历史也不充分。
            base = {d:gate.get(d) is not None for d in pre_bench}
            a = replay(tapes, buckets, pre_bench, WARM, gate, k, quiet=True)[0]
            ref = replay(tapes, buckets, pre_bench, WARM, base, "available", quiet=True)[0]
            target["prior"] = dict(account=a, base=ref, signal=contrast(pre, gate))
        label = RULES[k][0] if k != "all" else "不做市场过滤"
        for segment, q in {**signal_groups, **yearly, **{"quiet_"+y:v for y,v in quiet_years.items()}}.items():
            yes, no = q["kept"], q["rejected"]
            summary.append(dict(rule=k, label=label, period=segment, available=q["base"]["n"],
                                missing=q["missing"], kept=yes["n"], skipped=no["n"],
                                avg=yes["avg"], skipped_avg=no["avg"], gain=q["gain"], day_gain=q["day_gain"],
                                loss_rate=yes["loss_pct"], tail_rate=yes["tail_pct"], tail_delta=q["tail_delta"],
                                path_rate=yes["path_pct"], delayed=yes["delayed"], worst=yes["worst"],
                                avoided_losses=no["loss"], avoided_tail=no["tail"], missed_wins=no["wins"],
                                missed_pct=q["missed"], saved_pct=q["loss_avoided"]))
        print(k, [(s,signal_groups[s]["gain"],signal_groups[s]["tail_delta"])
                  for s in ("full","recent")], flush=True)
        scenarios = dict(full={}, recent={}, fixed=dict(resize=False), quiet=dict(quiet=True),
                         double=dict(costs=2), delay=dict(delay=2), quiet_recent=dict(quiet=True),
                         quiet_double=dict(quiet=True, costs=2), quiet_delay=dict(quiet=True, delay=2),
                         stress=dict(costs=2, delay=2), quiet_stress=dict(quiet=True, costs=2, delay=2))
        # 行业有缺口时，为行业规则单独构建相同日历的基准账户。
        for name, opts in scenarios.items():
            start = periods.get(name, START)
            amounts, curve, trades = replay(tapes, buckets, bench, start, gate, k, **opts)
            if name in ("full", "quiet"):
                fills.extend(dict(rule=k, scenario=name, **tx) for tx in trades)
                for r in curve:
                    curves[r["day"]][name+"_"+k] = r["equity"]
            if k != "all" and any(gate.get(d) is None for d in days if d>=start):
                base, _, _ = replay(tapes, buckets, bench, start,
                                    {d:v is not None for d,v in gate.items()}, "available", **opts)
            else:
                base = amounts if k == "all" else report["results"]["all"]["accounts"][name]
            amounts.update(ref_total=base["total"], ref_dd=base["dd"])
            report["results"][k]["accounts"][name] = amounts
            accounts.append(dict(rule=k,label=label,scenario=name,**{a:v for a,v in amounts.items() if a!="years"}))
        if k in ("broad", "turnover", "trend", "breadth"):
            print("相同候选数随机对照", k, flush=True)
            target["placebo"] = placebo(tapes, buckets, bench, START, gate, target["accounts"]["quiet"])
    report["windows"] = trend_windows(bench, tapes, buckets, pools)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out/"market.csv", [dict(**r, **{"pass_"+k:gates[k].get(r["day"]) for k in RULES})
                                for r in features if r["day"]>=START])
    write_csv(out/"signals.csv", [dict(**r, **{"pass_"+k:gates[k].get(r["day"]) for k in RULES})
                                 for r in ledger if r["day"]>=START])
    write_csv(out/"groups.csv", summary)
    write_csv(out/"accounts.csv", accounts)
    write_csv(out/"equity.csv", list(curves.values()))
    write_csv(out/"trades.csv", fills)
    (out/"study.json").write_text(json.dumps(report,ensure_ascii=False,allow_nan=False))
    return report


def render(out):
    source = Path(__file__).resolve().parents[1]/"strategy_lab"/"market.html"
    data = (out/"study.json").read_text().replace("<","\\u003c")
    (out/"index.html").write_text(source.read_text().replace("__STUDY__",data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=DATA_PATH/"cache"/"strategy_lab")
    parser.add_argument("--out", type=Path, default=DATA_PATH/"reports"/"market_effect")
    parser.add_argument("--reference", type=Path, help="校验第一阶段 focus5.csv 全部记录")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--end", default="2026-12-18")
    parser.add_argument("--render-only", action="store_true")
    parser.add_argument("--data-only", action="store_true")
    args = parser.parse_args()
    if not args.render_only:
        run(args)
    if not args.data_only:
        render(args.out)


if __name__ == "__main__":
    main()
