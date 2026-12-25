"""信号分组、历史滚动选取与账户重放。全程按信号日做决策。"""
from collections import defaultdict
import random
from statistics import fmean, median

from .environment import SINGLES
from .portfolio import Plan, simulate


def delta(a, b):
    return None if a is None or b is None else round(a-b, 5)


def pct(a, b):
    return round(100*a/b, 5) if b else None


def annotate_paths(rows, tapes, bench):
    """仅供事后检验。买入日到实际卖出前一日的有效收盘，加上卖出开盘。"""
    index = {d:i for i,d in enumerate(bench)}
    for r in rows:
        r["worst_net"] = ""
        if r["net"] == "":
            continue
        t = tapes[r["code"]]
        first, end = index[r["buy"]], index[r["sell"]]
        low = min((v for v in t.close[first:end] if v), default=t.opening[end])
        value = 100*(low*.9987/(t.opening[first]*1.0008)-1)
        r["worst_net"] = min(0., round(value, 5), r["net"])


def metrics(rows):
    by_day = defaultdict(list)
    for r in rows:
        by_day[r["day"]].append(r["net"])
    n = len(rows)
    rets = [r["net"] for r in rows]
    loss = sum(v < 0 for v in rets)
    tail = sum(v < -8 for v in rets)
    wins = sum(v > 0 for v in rets)
    path = sum(r["worst_net"] < -8 for r in rows) if not rows or "worst_net" in rows[0] else None
    return dict(n=n, days=len(by_day), loss=loss, tail=tail, wins=wins,
                path=path, path_pct=pct(path,n) if path is not None else None,
                delayed=sum(r.get("state") == "delayed" for r in rows),
                worst=min(rets, default=None),
                avg=round(fmean(rets), 5) if n else None,
                median=round(median(rets), 5) if n else None,
                day_avg=round(fmean(fmean(v) for v in by_day.values()), 5) if n else None,
                excess=round(fmean(r["excess"] for r in rows), 5) if n else None,
                loss_pct=pct(loss, n), tail_pct=pct(tail, n), win_pct=pct(wins, n))


def interval(rows, keep, draws=1500):
    """按自然月成组、有放回地抽取同一批月份，保留同日及月内相关性。"""
    months = defaultdict(lambda: [0]*6)
    for r in rows:
        a = months[r["day"][:7]]
        for j in ((0, 3) if keep[r["day"]] else (0,)):
            a[j] += 1
            a[j+1] += r["net"]
            a[j+2] += r["net"] < -8
    blocks = list(months.values())
    if len(blocks) < 12:
        return {}
    rng = random.Random(2642)
    returns, tails = [], []
    for _ in range(draws):
        n, net, bad, k, kept, rare = map(sum, zip(*rng.choices(blocks, k=len(blocks))))
        if k and k < n:
            returns.append(kept/k-net/n)
            tails.append(100*(rare/k-bad/n))

    def limits(sample):
        if len(sample) < .95*draws:
            return None
        sample.sort()
        return [round(sample[int(len(sample)*q)], 4) for q in (.025, .975)]
    return dict(gain=limits(returns), tail=limits(tails))


def contrast(rows, keep, *, bootstrap=False):
    """缺失市场状态既不算被过滤，也不进入可比较基线。"""
    valid = [r for r in rows if keep.get(r["day"]) is not None]
    baseline = metrics(valid)
    yes = metrics([r for r in valid if keep[r["day"]]])
    no = metrics([r for r in valid if not keep[r["day"]]])
    return dict(base=baseline, kept=yes, rejected=no, missing=len(rows)-len(valid),
                keep_pct=pct(yes["n"], baseline["n"]),
                gain=delta(yes["avg"], baseline["avg"]),
                day_gain=delta(yes["day_avg"], baseline["day_avg"]),
                tail_delta=delta(yes["tail_pct"], baseline["tail_pct"]),
                loss_avoided=pct(no["loss"], baseline["loss"]),
                tail_avoided=pct(no["tail"], baseline["tail"]),
                missed=pct(no["wins"], baseline["wins"]),
                ci=interval(valid, keep) if bootstrap else {})


def choose(history, gates, cutoff):
    """每年一次。只看年初之前已平仓的五日事件。无合格项时不做过滤。"""
    train = [r for r in history if r["day"] < cutoff and r["sell"] and r["sell"] < cutoff]
    choices = []
    for k in SINGLES:
        c = contrast(train, gates[k])
        if (c["kept"]["days"] < 60 or c["rejected"]["days"] < 60 or
                not 25 <= c["keep_pct"] <= 75 or c["day_gain"] <= 0 or c["tail_delta"] >= 0):
            continue
        choices.append((c["day_gain"], k))
    return max(choices)[1] if choices else "all"


def walk_forward(history, gates, dates):
    selected, keep = {}, {}
    for day in dates:
        year = day[:4]
        if year not in selected:
            selected[year] = choose(history, gates, year+"-01-01")
        keep[day] = gates[selected[year]].get(day)
    return selected, keep


def replay(tapes, daily, bench, start, gate, name, *, resize=True, quiet=False, costs=1, delay=1):
    # 唯一改动是过滤信号日的候选。即使环境未通过，持仓仍需估值与退出。
    stream = [{"focus": g["focus"] if gate.get(day) else []} for day, g in zip(bench, daily)]
    plan = Plan(name, "focus", resize=resize, quiet=quiet, costs=costs, delay=delay)
    result, curve, trades = simulate(plan, tapes, stream, bench, start)
    end = sum(x["pnl"] for x in trades+result["open"]) + plan.capital
    if abs(end-curve[-1]["equity"]) > .01*(1+len(trades)+len(result["open"])):
        raise ValueError("账户净值不符")
    summary = {k: result[k] for k in ("n", "total", "dd", "exposure", "first_breach",
                                     "min_principal", "top3_pnl", "capital", "trough",
                                     "years", "avg", "worst", "below_stop", "blocked_exits")}
    return summary, curve, trades


def shuffle_days(daily, dates, start, gate, draws):
    """在同年、同等候选数量的日期间置换，保持每年入选的天数和候选数。"""
    groups = defaultdict(list)
    for day, group in zip(dates, daily):
        n = sum(e.move < 5 for e in group["focus"])
        if day >= start and n and gate.get(day) is not None:
            groups[day[:4], n].append(day)
    rng = random.Random(2642)
    for _ in range(draws):
        shuffled = {}
        for cohort in groups.values():
            outcomes = [gate[d] for d in cohort]
            rng.shuffle(outcomes)
            shuffled.update(zip(cohort, outcomes))
        yield shuffled


def placebo(tapes, daily, bench, start, gate, actual, draws=399):
    """仅用于事后诊断。置换不使用收益，不保留原信号日间的自相关。"""
    runs = [replay(tapes, daily, bench, start, random_gate, "对照", quiet=True)[0]
            for random_gate in shuffle_days(daily, bench, start, gate, draws)]
    return dict(draws=draws, medians={k:median(r[k] for r in runs)
                                    for k in ("total", "dd", "n", "exposure")},
                better=sum(r["total"] >= actual["total"] for r in runs),
                safer=sum(r["dd"] >= actual["dd"] for r in runs))
