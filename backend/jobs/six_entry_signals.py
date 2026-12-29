"""只读第三阶段的全市场行情快照，为六种埋伏买点独立生成候选。"""
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean

from jobs.exit_study import read
from jobs.strategy_lab import build, write_csv
from strategy_lab.history import benchmark
from strategy_lab.signals import Signal, candidates

ROOT = Path(__file__).resolve().parents[1] / "data"
CACHE = ROOT / "cache/strategy_lab"
REPORTS = ROOT / "reports"
OUT = REPORTS / "six_entry_study"
START, LONG, END = "2022-01-01", "2020-04-01", "2026-12-18"
NAMES = {"early": "现有近前高", "ma20": "20 日线回调", "ma30": "30 日线回调",
         "ma60": "60 日线回调", "turn": "60 日线转升", "box": "平台放量突破"}
# 仅改变一项形态阈值。三档独立去重，按中间一档作主比较。
BANDS = {"tight": (.02, .003, .15), "main": (.03, .005, .20), "wide": (.04, .007, .25)}


@dataclass(slots=True)
class Entry(Signal):
    ma_gap: float = 0.
    high_gap: float = 0.
    vol: float = 0.


def past_mean(values, i, n):
    return sum(values[i+1-n:i+1])/n


def scan(tape, code, rows, index, bench):
    """只读截至 i 的日线。个股形态冷却先于全市场成交额开关，与原埋伏相同。"""
    tape.events[:] = [e for e in tape.events if e.kind in ("A", "B", "cancel")]
    prices = [r["close"] for r in rows]
    vols = [r["volume"] for r in rows]
    days = [r["date"] for r in rows]
    ma = [past_mean(prices, i, 60) if i>=59 else 0. for i in range(len(rows))]
    seen = {}
    last_break = -100
    for i in range(254, len(rows)):
        t = index[days[i]]
        c, prev = prices[i], prices[i-1]
        # 平台首次启动要求此前 20 日没有同样的放量新高，即使当日涨幅超限也计入。
        vburst = vols[i] >= 1.5*past_mean(vols, i-1, 20)
        breakout = vburst and c > max(prices[i-60:i])
        first = breakout and t-last_break>20
        if breakout:
            last_break = t
        if i<274 or not tape.active[t] or index[days[i-20]] != t-20:
            continue
        move = round(100*(c/prev-1), 3)
        rs = 100*(c/prices[i-60]-bench[days[i]]/bench[days[i-60]])
        if move >= 5 or rs <= 0:
            continue
        v5, v20 = sum(vols[i-4:i+1]), sum(vols[i-19:i+1])
        dry = 5*v5 < v20
        m60 = ma[i]
        m30 = past_mean(prices, i, 30)
        pull = dry and m30>m60 and c>=prev and c<=.97*max(prices[i-10:i])
        slope, old = m60/ma[i-5]-1, ma[i-1]/ma[i-6]-1
        if not (first or (c>=m60 and slope>.003) or (dry and m30>m60)):
            continue
        high = max(prices[i-60:i])
        lines = (("ma20",past_mean(prices,i,20)), ("ma30",m30), ("ma60",m60))
        width = high/min(prices[i-60:i])-1 if first else 0.
        for variant,(near,flat,span) in BANDS.items():
            hits = []
            if dry and c>=m30>m60 and (1-near)*high<=c<=high:
                hits.append("early")
            if pull:
                hits.extend(k for k,m in lines if m<=c<=m*(1+near))
            if c>=m60 and -flat<=old<=flat<slope:
                hits.append("turn")
            if first and width<=span:
                hits.append("box")
            for k in hits:
                label = k if variant=="main" else k+"_"+variant
                if t-seen.get(label,-100)<10:
                    continue
                seen[label] = t
                tape.events.append(Entry(code,t,label,NAMES[k],round(rs,1),move,
                    ma_gap=round(100*(c/m60-1),5), high_gap=round(100*(c/high-1),5),
                    vol=round(4*v5/v20,5)))


def generate(out, workers):
    bench = benchmark(CACHE/"bench.json", END)
    audit, turnover = Counter(), Counter()
    tapes = build(CACHE, bench, workers, audit, turnover=turnover, enrich=scan)
    if audit["missing_turnover"] or audit["off_calendar"] or audit["invalid_bars"]:
        raise ValueError("行情质量检查失败")
    groups = candidates(tapes, len(bench))
    amount = [turnover[d] for d in bench]
    rows, core, original = [], [], []
    for t,(day,group) in enumerate(zip(bench,groups,strict=True)):
        if day<LONG:
            continue
        if audit["coverage"][day]<1000 or not amount[t]:
            raise ValueError("全市场日线覆盖不足")
        if day>=START:
            core.extend((day,e.code,e.move) for e in group["focus"] if e.move<5)
        if fmean(amount[t-4:t+1])<=fmean(amount[t-19:t+1]):
            continue
        for variant in BANDS:
            for k in NAMES:
                label = k if variant=="main" else k+"_"+variant
                pool = group.get(label, [])
                if label=="early" and day>=START:
                    original.extend((day,e.code,e.move) for e in pool)
                # 主组保留全排列供事后同股时点核查，邻近参数仅需首选。
                for rank,e in enumerate(pool if variant=="main" else pool[:1],1):
                    rows.append(dict(day=day,method=k,variant=variant,code=e.code,
                                     rank=rank,size=len(pool),move=e.move,rs=e.rs,
                                     ma_gap=e.ma_gap,high_gap=e.high_gap,vol=e.vol))
    expected = [(r["day"],r["code"],float(r["move"])) for r in read(REPORTS/"entry_timing/signals.csv")
                if r["market"]=="turnover" and r["method"]=="early"]
    trend = [(r["day"],r["code"],float(r["move"])) for r in read(REPORTS/"market_effect/signals.csv")
             if float(r["move"])<5]
    if expected!=original or core!=trend:
        raise ValueError(f"第三阶段信号或顺序有差异 {len(original)} / {len(core)}")
    existing = [(r["day"],r["code"],int(r["pool_size"])) for r in read(REPORTS/"multi_strategy/candidates.csv")
                if r["method"]=="early"]
    if existing!=[(r["day"],r["code"],r["size"]) for r in rows if r["rank"]==1 and
                  r["variant"]=="main" and r["method"]=="early"]:
        raise ValueError("与第六阶段每日首选或候选数不同")
    print(f'已核对 {audit["usable"]} 只股票，{len(core)} 条趋势原始信号，'
          f'{len(original)} 条埋伏候选，{len(existing)} 个埋伏候选日', flush=True)
    out.mkdir(parents=True,exist_ok=True)
    write_csv(out/"candidates.csv", rows)


if __name__ == "__main__":
    generate(OUT, 5)
