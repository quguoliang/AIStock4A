"""离线回放日线策略。用法和数据要求见 docs/strategy-lab.md。"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import nullcontext
from concurrent.futures import ProcessPoolExecutor
import csv
from itertools import islice
import json
from pathlib import Path
import time

from data_paths import DATA_PATH
from strategy_lab.history import benchmark, read_market
from strategy_lab.signals import candidates, make_tape
from strategy_lab.portfolio import PLANS, simulate
from strategy_lab.research import outcomes, sample_m5, matched_days


def write_csv(path, rows):
    if not rows:
        path.write_text("")
        return
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def compile_batch(inputs, days, closes, enrich=None):
    batch = {}
    for code, rows in inputs:
        tape = make_tape(code, rows, days, closes)
        if enrich:
            enrich(tape, code, rows, days, closes)
        batch[code] = tape
    return batch


def build(cache, bench, workers, audit, *, turnover=None, enrich=None):
    seq = {d: i for i, d in enumerate(bench)}
    closes = {k: v["close"] for k, v in bench.items()}
    tapes = {}
    stream = read_market(cache, bench, audit, turnover=turnover)
    then = time.monotonic()
    with ProcessPoolExecutor(max_workers=workers) if workers > 1 else nullcontext() as pool:
        queue = []
        while True:
            batch = list(islice(stream, 24))
            if not batch:
                break
            if pool:
                queue.append(pool.submit(compile_batch, batch, seq, closes, enrich))
                if len(queue) >= workers*2:
                    tapes.update(queue.pop(0).result())
            else:
                tapes.update(compile_batch(batch, seq, closes, enrich))
            if len(tapes) and len(tapes) % 480 == 0:
                print(f"已处理 {len(tapes)} 只 · {time.monotonic()-then:.1f}s", flush=True)
        for job in queue:
            tapes.update(job.result())
    return tapes


def run(args):
    cache, out = args.cache, args.out
    bench = benchmark(cache/"bench.json", args.end)
    if not min(bench) < args.start < args.split < args.end:
        raise ValueError("需有预热期，且开始日 < 验证起点 < 结束日")
    audit = Counter()
    tapes = build(cache, bench, args.workers, audit)
    days = list(bench)
    if len([d for d in days if d < args.start]) < 275:
        raise ValueError("沪深300预热不足")
    counts = audit.pop("coverage")
    coverage = {d:n for d, n in counts.items() if d >= args.start}
    low = min(coverage, key=coverage.get)
    if coverage[low] < 1000 or any(b < a*.7 for a,b in zip(list(coverage.values()), list(coverage.values())[1:])) or audit["off_calendar"]:
        raise ValueError(f"股票与基准覆盖异常 {low} 仅 {coverage[low]} 只；日历外 {audit['off_calendar']} 行")
    print(dict(audit), low, coverage[low], flush=True)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out/"coverage.csv", [dict(date=d, symbols=v) for d,v in counts.items()])
    buckets = candidates(tapes, len(bench))
    report = dict(start=args.start, split=args.split, end=args.end, audit=dict(audit),
                  last_year=sum(bool(any(tape.close[-200:])) for tape in tapes.values()),
                  sessions=len(coverage), minimum=[low, coverage[low]], latest=coverage[args.end],
                  minutes=sample_m5(cache, DATA_PATH, tapes, days),
                  plans=[vars(plan) for plan in PLANS])
    trades = []
    for key, start in (("full", args.start), ("recent", args.split)):
        subdays = [d for d in days if d >= start]
        base = [round((bench[d]["close"]/bench[subdays[0]]["close"]-1)*100, 4) for d in subdays]
        ledger = []
        result = dict(portfolios=[], sessions=subdays, index=base,
                      signals={h: outcomes(tapes, buckets, bench, start, h, ledger if h == 5 else None)
                               for h in (5, 20, 60, 120, 180, 250)})
        result["matched"] = matched_days(ledger)
        if key == "full":
            write_csv(out/"focus5.csv", ledger)
        report[key] = result
        for plan in PLANS:
            info, curve, fills = simulate(plan, tapes, buckets, bench, start)
            profit = sum(x["pnl"] for x in fills + info["open"])
            if abs(profit - (curve[-1]["equity"] - plan.capital)) > .01*(len(fills)+len(info["open"])+1):
                raise ValueError(f"{plan.name} 交易与账户净值不一致")
            info["line"] = [round((r["equity"]/plan.capital-1)*100, 4) for r in curve]
            result["portfolios"].append(info)
            trades.extend(dict(period=key, name=plan.name, **x) for x in fills)
            if key == "full":
                print(plan.name, info["n"], info["total"], info["dd"], flush=True)
                if plan == PLANS[0]:
                    write_csv(out/"account.csv", curve)
    write_csv(out/"trades.csv", trades)
    (out/"results.json").write_text(json.dumps(report, ensure_ascii=False, allow_nan=False))
    render(out)


def render(out):
    template = Path(__file__).resolve().parents[1] / "strategy_lab" / "report.html"
    raw = (out/"results.json").read_text().replace("<", "\\u003c")
    (out/"index.html").write_text(template.read_text().replace("__RESULTS__", raw))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, default=DATA_PATH/"cache"/"strategy_lab")
    p.add_argument("--out", type=Path, default=DATA_PATH/"reports"/"strategy_lab")
    p.add_argument("--start", default="2022-01-01")
    p.add_argument("--split", default="2025-01-01")
    p.add_argument("--end", required=True, help="最后完整交易日 YYYY-MM-DD")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--render-only", action="store_true")
    args = p.parse_args()
    if args.render_only:
        render(args.out)
    else:
        run(args)


if __name__ == "__main__":
    main()
