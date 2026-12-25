"""流式读取研究目录下的同花顺全市场 Parquet 和沪深300日历。"""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from datetime import date
from itertools import groupby
import json
import math
import re

from datasource.hithink import ths_to_code


def benchmark(path, end):
    bars = json.loads(path.read_text(encoding="utf-8"))
    out = {}
    for b in bars:
        day = date.fromisoformat(b["date"]).isoformat()
        if day > end:
            continue
        if day in out or not all(math.isfinite(b[k]) and b[k] > 0 for k in ("open", "close")):
            raise ValueError(f"基准重复或缺价 {day}")
        out[day] = b
    if not out or max(out) != end or list(out) != sorted(out):
        raise ValueError("基准需按日期递增并覆盖截至交易日")
    return out


def adjust(bars, actions):
    """以首日为基期的连续价格。除权日才改变换算率，整手股数仍按原价计算。"""
    dates = [b["date"] for b in bars]
    grouped = defaultdict(lambda: [0., 0., 0.])
    for day, div, bonus, rights, strike in actions:
        j = bisect_left(dates, day)
        if 0 < j < len(bars):
            g = grouped[j]
            g[0] += div
            g[1] += bonus + rights
            g[2] += rights * strike
    multiplier = 1.
    for j, b in enumerate(bars):
        if j in grouped:
            div, extra, cost = grouped[j]
            previous = bars[j-1]["raw_close"]
            ref = (previous - div + cost) / (1 + extra)
            if not math.isfinite(ref) or ref <= 0:
                raise ValueError(f"除权参考价异常 {dates[j]}")
            multiplier *= previous / ref
        b["raw_close"] = b["close"]
        b["raw_open"] = b["open"]
        for key in ("open", "high", "low", "close"):
            b[key] *= multiplier
    return bars


def read_market(root, bench, audit, *, turnover=None):
    import duckdb
    folder = root / "raw" / "market_dumps"
    daily, inc, factors = (folder / f"{name}.parquet"
                           for name in ("daily-k", "daily-k-10d", "adjustment-factors"))
    con = duckdb.connect(config={"threads": 3, "memory_limit": "1500MB"})
    try:
        # 数据源时间戳均为毫秒，先转为上海自然日。增量文件覆盖同日全量。
        day = "strftime(epoch_ms(date_ms::bigint) + interval '8 hour', '%Y-%m-%d')"
        ex = day.replace("date_ms", "ex_date_ms")
        actions = defaultdict(list)
        for ticker, d, *values in con.execute(f"""
            SELECT thscode, {ex}, dividend_per_share, per_share_bonus,
                   allotment_ratio, allotment_price FROM read_parquet(?)
            WHERE ex_date_ms IS NOT NULL
        """, [str(factors)]).fetchall():
            actions[ticker].append((d, *(float(v or 0) for v in values)))
        audit["action_rows"] = sum(map(len, actions.values()))
        sources = [daily] + ([inc] if inc.is_file() else [])
        amount_column = "turnover," if turnover is not None else ""
        sql = " UNION ALL ".join(f"""
            SELECT thscode, {day} AS d, open_price, high_price, low_price, close_price,
                   volume, {amount_column} {priority} AS priority FROM read_parquet(?)
        """ for priority in range(len(sources)))
        cur = con.execute(f"""SELECT * FROM ({sql}) WHERE d BETWEEN ? AND ?
                             ORDER BY thscode, d, priority""",
                          [*map(str, sources), min(bench), max(bench)])

        def stream():
            while part := cur.fetchmany(25000):
                yield from part

        coverage = dict.fromkeys(bench, 0)
        for ticker, group in groupby(stream(), key=lambda x: x[0]):
            code = ths_to_code(ticker)
            if not re.fullmatch(r"(?:sh6|sz[03]|bj[489])\d{5}", code):
                audit["other_symbols"] += 1
                continue
            audit["symbols"] += 1
            bars = []
            for d, daily_group in groupby(group, key=lambda x: x[1]):
                records = list(daily_group)
                if len({r[-1] for r in records}) != len(records):
                    raise ValueError(f"{ticker} {d} 同一来源日线重复")
                if d not in bench:
                    audit["off_calendar"] += 1
                    continue
                values = records[-1][2:7]
                if not all(v is not None and math.isfinite(v) and v > 0 for v in values):
                    audit["empty_bars"] += 1
                    continue
                o, h, l, c, v = map(float, values)
                if not l <= min(o, c) <= max(o, c) <= h:
                    audit["invalid_bars"] += 1
                    continue
                bars.append(dict(date=d, open=o, high=h, low=l, close=c, volume=v/100))
                if turnover is not None and (not code.startswith("bj") or d >= "2021-11-15"):
                    value = records[-1][7]
                    if value is not None and math.isfinite(value) and value > 0:
                        turnover[d] += float(value)
                    else:
                        audit["missing_turnover"] += 1
                coverage[d] += 1
            if len(bars) < 275:
                audit["short"] += 1
                continue
            audit["usable"] += 1
            yield code, adjust(bars, actions[ticker])
        audit["coverage"] = coverage
    finally:
        con.close()
