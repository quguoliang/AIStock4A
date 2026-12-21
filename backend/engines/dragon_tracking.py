"""断板后 3 个交易日的只读观察与第 3 日形态的前瞻检验。

以「最后封板日、代码」区分同一股票的多次断板。按真实验证日取样，
不会因为后续未再涨停而丢失记录。所有量价均来自同一批日 K。
"""
from __future__ import annotations

import math
from datetime import datetime

from engines import dragon, regwatch
from scheduler.calendar import CN_TZ, prev_trading_day

WINDOW = 20
TOLERANCE = 0.01
COST_PCT = 0.20


def _dates(day: str, count: int) -> list[str]:
    result = [day]
    while len(result) < count:
        result.append(prev_trading_day(result[-1]).isoformat())
    return result[::-1]


def _bars(node: dict, days: list[str]) -> list[dict]:
    """只接受连续有效的日线。历史截止日在 days 中固定，不能拿最新 K 补缺。"""
    if not days or regwatch.partial_bar(node, days[-1]):
        return []
    try:
        idx = {d: i for i, d in enumerate(node["d"])}
        rows = []
        for d in days:
            bar = {k: float(node[k][idx[d]]) for k in "ohlcv"}
            if not all(math.isfinite(v) and v > 0 for v in bar.values()):
                return []
            # 监管缓存的收盘价保留三位，前复权价可能有半个末位的舍入误差。
            if not (bar["l"] <= bar["o"] <= bar["h"] and
                    bar["l"] - 0.0005 <= bar["c"] <= bar["h"] + 0.0005):
                return []
            rows.append(dict(date=d, **bar))
        return rows
    except (KeyError, TypeError, IndexError, ValueError):
        return []


def observe(item: dict, node: dict, dates: list[str], age: int, sentiment: dict) -> dict:
    height = int(item["prev_lbc"])
    first = height == 1
    record = {
        "code": item["code"], "name": item.get("name"), "industry": item.get("industry"),
        "pool_date": dates[-age-1], "break_date": dates[-age], "day": age,
        "boards": height, "group": "first" if first else "multi",
        "score": item.get("score"), "status": item.get("status"),
        "regime": sentiment.get("regime"), "ice": sentiment.get("ice"),
        "phase": "数据不足", "sample": None,
    }
    need = age + height + (WINDOW if first else 0)
    if need > len(dates):
        return record
    rows = _bars(node, dates[-need:])
    if len(rows) != need:
        return record
    run, after = rows[-age-height:-age], rows[-age:]
    peak = max(b["h"] for b in run)
    last = after[-1]["c"]
    ratio = sum(b["v"] for b in after) / age / (sum(b["v"] for b in run) / height)
    record.update(peak=peak, close=last, vs_peak=round((last / peak - 1) * 100, 2),
                  volume_ratio=round(ratio, 3), pullback_low=min(b["l"] for b in after),
                  phase="断板" if age == 1 else "前高下方",
                  bars=rows)
    # 高位连板只记录相对连板峰值的位置，不套首板平台或试验条件。
    if first:
        platform = max(b["h"] for b in rows[:WINDOW])
        breakout = run[0]["c"] > platform
        held = all(b["c"] >= platform for b in after)
        touched = abs(record["pullback_low"] / platform - 1) <= TOLERANCE + 1e-10
        record.update(platform=platform, breakout=breakout, held=held, touched=touched,
                      reclaimed=breakout and held and record["pullback_low"] < platform)
        if not breakout:
            record["phase"] = "首板未突破"
        elif last < platform:
            record["phase"] = "收盘失守"
        elif not held:
            record["phase"] = "收复平台"
        elif age == 1:
            record["phase"] = "断板守住平台"
        elif touched and last < peak:
            record["phase"] = "缩量回踩" if ratio < 1 else "回踩未缩量"
        else:
            record["phase"] = "平台上方"
        # True / False / None 分别是试验组、同口径对照、非样本。只用于盘后验证。
        if age == 3 and breakout:
            record["sample"] = held and touched and last < peak and ratio < 1
    if last > peak:
        record["phase"] = "收盘过前高"
    elif after[-1]["h"] >= peak:
        record["tested_peak"] = True
        if not first:
            record["phase"] = "触及前高"
    return record


def _outcome(sample: dict, node: dict, days: list[str]) -> dict:
    """在第 5 个后续交易日记录模拟值。停牌、封死等单列，不臆测成交。"""
    result = {k: sample[k] for k in ("code", "pool_date", "sample", "score", "regime")}
    result.update(signal_date=days[0], net_pct=None, state="missing",
                  score_version=sample.get("score_version"), backfilled=sample.get("backfilled", True))
    lim = regwatch.spec_of(sample["code"], sample.get("name") or "")["limit"]
    result["limit"] = lim
    rows = _bars(node, days)
    if not rows:
        return result
    opening = rows[1]["o"]
    if abs(opening / rows[0]["c"] - 1) >= lim - .0025:
        return dict(result, state="open_limit")
    result.update(entry=opening, low_pct=round((min(b["l"] for b in rows[1:]) / opening - 1) * 100, 3))
    if rows[-1]["c"] / rows[-2]["c"] - 1 <= -lim + .0025:
        return dict(result, state="exit_limit")
    return dict(result, state="priced", exit=rows[-1]["c"],
                net_pct=round((rows[-1]["c"] / opening - 1) * 100 - COST_PCT, 3))


def build(day: str, *, allow_fetch: bool = True) -> dict:
    """盘后任务调用。允许重试补齐缺失，同日已完整的观察和计价保持冻结。"""
    dates = _dates(day, regwatch.BARS_KEEP)
    now = datetime.now(CN_TZ)
    path = dragon._path("tracking", day)
    old = dragon._load(path) or {}

    def key(r):
        return r["pool_date"], r["code"]

    def after_close(stamp, date):
        stamp = str(stamp or "")
        return stamp[:10] == date and stamp[11:16] >= "15:00"

    records = {key(r): r for r in old.get("items", [])}
    outcomes = {key(r): r for r in old.get("outcomes", [])}
    todo = []
    for age in (1, 2, 3):
        pool_day = dates[-age-1]
        v = dragon.load_verdict(pool_day) or {}
        if v.get("pool_date") != pool_day or v.get("verified_on") != dates[-age]:
            continue
        for it in v.get("items") or []:
            code = it.get("code")
            if (not code or (dragon._num(it.get("prev_lbc")) or 0) < 1 or it.get("advanced") or
                    it.get("on_limit") is not False or it.get("now_lbc") != 0):
                continue
            if not records.get((pool_day, code), {}).get("bars"):
                todo.append((it, age, v))
    past = dragon._load(dragon._path("tracking", dates[-6])) or {}
    due = [r for r in past.get("items", []) if r.get("sample") is not None
           and outcomes.get(key(r), {}).get("state", "missing") == "missing"]
    codes = {it["code"] for it, _, _ in todo} | {r["code"] for r in due}
    cache = regwatch.ensure_bars(sorted(codes), upto=day, allow_fetch=allow_fetch,
                                 require_ohlcv=True)
    for it, age, verdict in todo:
        row = observe(it, cache.get(it["code"]) or {}, dates, age, verdict.get("sentiment") or {})
        # 补跑与按时采集分开，回看历史时不能把事后补齐的样本当成前瞻信号。
        row.update(score_version=verdict.get("score_version", 1),
                   captured_at=now.isoformat(timespec="seconds"),
                   backfilled=(now.date().isoformat() != day or now.hour < 15 or
                               not after_close(verdict.get("pool_built_at"), row["pool_date"]) or
                               not after_close(verdict.get("built_at"), row["break_date"])))
        records[key(row)] = row
    for r in due:
        outcomes[key(r)] = _outcome(r, cache.get(r["code"]) or {}, dates[-6:])
    result = dict(date=day, built_at=now.isoformat(timespec="seconds"),
                  version=1, cost_pct=COST_PCT, items=list(records.values()),
                  outcomes=list(outcomes.values()))
    dragon._dump(path, result)
    return result


def summary(day: str) -> dict | None:
    """API 不传整段原始日线，也不读取观察日之后产生的模拟结果。"""
    data = dragon._load(dragon._path("tracking", day))
    if not data or data.get("date") != day:
        return None
    rows = []
    for r in data.get("items", []):
        row = {k: v for k, v in r.items() if k not in ("bars", "sample")}
        bars = r.get("bars") or []
        if bars:
            run = bars[-r["day"]-r["boards"]:-r["day"]]
            avg = sum(b["v"] for b in run) / len(run)
            row["trail"] = [dict(date=b["date"], close=b["c"], low=b["l"],
                                 volume_ratio=round(b["v"] / avg, 3))
                            for b in bars[-r["day"]:]]
        rows.append(row)
    return {"date": day, "items": sorted(rows, key=lambda r: (r["day"], -r["boards"], r["code"]))}
