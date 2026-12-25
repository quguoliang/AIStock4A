"""独立信号研究与五分钟延迟观察。不把事后价格当成可成交承诺。"""
from collections import Counter, defaultdict
import json
from statistics import median

from .portfolio import mean
from .signals import NO_BUY, NO_SELL


def outcomes(tapes, daily, bench, start, hold=5, ledger=None):
    """T+1 开，持有 hold 个开盘间隔。不能买则跳过，不能卖则延后，期末单列。"""
    days = list(bench)
    groups = defaultdict(Counter)
    values = defaultdict(list)
    sessions = defaultdict(lambda: defaultdict(list))
    for t, buckets in enumerate(daily):
        if days[t] < start:
            continue
        for kind, events in buckets.items():
            if hold > 20 and kind not in ("s1", "s2", "up", "down", "flat"):
                continue
            for e in events:
                labels = [kind]
                if kind in ("focus", "A", "B"):
                    bucket = "涨幅≥5%" if e.move >= 5 else "涨幅<5%"
                    labels.extend([kind + "·" + e.sub,
                                   kind + "·" + bucket, kind + "·" + days[t][:4] + "·" + bucket,
                                   kind + ("·止损距离>10%" if e.risk > 10 else "·止损距离≤10%"),
                                   kind + ("·平台<5" if e.base < 5 else "·平台≥5"),
                                   kind + ("·十日涨幅≥50%" if e.hot else "·十日涨幅<50%"),
                                   kind + "·" + days[t][:4]])
                tape = tapes[e.code]
                entry, end = t+1, t+1+hold
                result = None
                if entry >= len(days):
                    state = "incomplete"
                elif not tape.opening[entry] or tape.flags[entry] & NO_BUY:
                    state = "skip"
                else:
                    while end < len(days) and (not tape.opening[end] or tape.flags[end] & NO_SELL):
                        end += 1
                    if end >= len(days):
                        state = "pending" if entry+hold < len(days) else "incomplete"
                    else:
                        state = "delayed" if end > entry+hold else "filled"
                        net = (tape.opening[end]*.9987/(tape.opening[entry]*1.0008)-1)*100
                        base = (bench[days[end]]["open"]/bench[days[entry]]["open"]-1)*100
                        result = (net, net-base)
                if ledger is not None and kind == "focus":
                    filled = state in ("filled", "delayed", "pending") or (
                        state == "incomplete" and entry < len(days))
                    ledger.append(dict(code=e.code, day=days[t], score=e.score, sub=e.sub,
                                       move=e.move, distance=e.distance, risk=e.risk, base=e.base,
                                       hot=e.hot, state=state,
                                       buy=days[entry] if filled else "",
                                       gap=round((tape.opening[entry]/tape.close[t]-1)*100,5) if filled else "",
                                       sell=days[end] if result else "",
                                       net=round(result[0], 5) if result else "",
                                       excess=round(result[1], 5) if result else ""))
                for label in labels:
                    groups[label][state] += 1
                    if result is not None:
                        values[label].append(result)
                        sessions[label][t].append(result[0])
    output = {}
    for label, counts in groups.items():
        v = values[label]
        net = [r for r, _ in v]
        output[label] = dict(n=len(v), counts=dict(counts), avg=mean(net), days=len(sessions[label]),
                             equal_day=mean([sum(a)/len(a) for a in sessions[label].values()]),
                             median=round(median(net), 4) if v else None,
                             win=mean([100*(r > 0) for r in net]),
                             excess=mean([r for _, r in v]),
                             tail=mean([100*(r < -8) for r in net]))
    return output


def matched_days(ledger):
    buckets = defaultdict(lambda: ([], []))
    for row in ledger:
        if row["net"] != "":
            buckets[row["day"]][row["move"] >= 5].append(row["net"])
    diffs = [sum(lo)/len(lo)-sum(hi)/len(hi) for lo, hi in buckets.values() if lo and hi]
    return dict(days=len(diffs), spread=mean(diffs), positive=mean([100*(d>0) for d in diffs]))


def sample_m5(cache, data, tapes, days):
    """匹配事件后延迟到期的第一根五分钟收盘。只统计价格漂移。"""
    def bars(code, day):
        file = cache / "m5" / (code + ".json")
        if not file.is_file() or day not in days or code not in tapes:
            return {}
        d = day.replace("-", "")
        by_time = {str(r[0])[8:]: float(r[2]) for r in json.loads(file.read_text())
                   if str(r[0])[:8] == d}
        # 日线比较需还原当日原始收盘
        i = days.index(day)
        tape = tapes[code]
        if not tape.opening[i] or len(by_time) != 48 or "1500" not in by_time:
            return {}
        close = tape.close[i]*tape.raw_open[i]/tape.opening[i]
        return by_time if abs(close-by_time["1500"]) <= .011 else {}

    result = []
    folder = data / "alerts"
    for path in sorted(folder.glob("intraday-????-??-??.json")):
        day = path.stem[-10:]
        if day not in days:
            continue
        seen = set()
        doc = json.loads(path.read_text())
        if doc.get("date") != day:
            continue
        for e in sorted(doc["items"], key=lambda x: x["time"]):
            code = e["code"]
            if (e.get("kind") != "market_breakout" or not e.get("price") or code in seen
                    or not any(ch.get("ok") for ch in (e.get("delivered") or {}).values())):
                continue
            seen.add(code)
            prices = bars(code, day)
            h, m, s = map(int, e["time"].split(":"))
            minute = h*60+m+s/60
            changes = []
            for lag in (0, 5, 15, 30):
                target = minute+lag
                ts = next((k for k in sorted(prices) if int(k[:2])*60+int(k[2:]) >= target), None)
                changes.append(round((prices[ts]/e["price"]-1)*100, 2) if ts else None)
            result.append(dict(code=code, day=day, time=e["time"], price=e["price"],
                               sized=bool((e.get("sizing") or {}).get("shares")), drift=changes))
    case = {}
    for day in ("2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"):
        prices = bars("sz002685", day)
        if prices:
            case[day] = {k: prices.get(k) for k in ("0935", "0940", "0945", "0950", "1500")}
    return {"alerts": result, "case": case}
