"""只保留当时可以观察的字段。禁止使用事后 false_break 标签。"""
from __future__ import annotations

from array import array
from dataclasses import dataclass
from statistics import fmean

from engines import livermore_key, pivot, stage


@dataclass(slots=True)
class Signal:
    code: str
    day: int
    kind: str
    sub: str
    rs: float
    move: float
    score: int = 0
    distance: float | None = None
    risk: float | None = None
    base: float | None = None
    hot: bool = False


@dataclass(slots=True)
class Tape:
    opening: array
    close: array
    raw_open: array
    flags: bytearray
    events: list[Signal]
    key_sales: set[int]
    pivots: dict[int, float]
    active: bytearray


NO_BUY = 1
NO_SELL = 2


def band(code, day=None):
    if code.startswith("sz30") and day and day < "2020-08-24":
        return .10
    if code.startswith(("sh68", "sz30")):
        return .20
    return .30 if code.startswith("bj") else .10


def open_flags(code, opening, prev, raw_open, day=None):
    # 判定开盘是否接近涨跌停，绝不使用当天收盘或最高最低价来选择开盘成交。
    # 缺少逐日 ST、特殊上市事件及盘口，仅为保守近似。
    move = opening / prev - 1
    tolerance = .0051 / raw_open * (1 + move)
    if abs(move) >= band(code, day) - tolerance:
        return NO_BUY | (NO_SELL if move < 0 else 0)
    return 0


def make_tape(code, rows, days, benchmark):
    n = len(days)
    tape = Tape(*(array("d", [0.]) * n for _ in range(3)), bytearray(n),
                [], set(), {}, bytearray(n))
    series = stage.compute_series(rows, benchmark, keep=len(rows))
    if not series:
        return tape
    levels, signals = pivot.scan(rows, series)
    by_date = {s["date"]: s for s in signals}
    tape.pivots = {days[p["date"]]: p["price"] for p in levels}
    # 两种六档法只在回升/回撤分类上不同，交易动作基于确认的趋势反转。
    key = livermore_key.analyze(rows, "pos")
    keys = {s["idx"]: s["type"] for s in livermore_key.trade_signals(key["records"], rows)}
    off = len(rows)-len(series)
    closes = [b["close"] for b in rows]
    volumes = [b["volume"] for b in rows]
    pending = []
    boards = set()
    for j, s in enumerate(series):
        i = j+off
        b = rows[i]
        t = days[b["date"]]
        c = closes[i]
        tape.opening[t], tape.close[t], tape.raw_open[t] = b["open"], c, b["raw_open"]
        tape.flags[t] = open_flags(code, b["open"], closes[i-1], b["raw_open"], b["date"])
        if code.startswith("bj") and b["date"] < "2021-11-15":
            tape.flags[t] |= NO_BUY
            continue
        tape.active[t] = s["stage"] in (1, 2)
        move = 100 * (c/closes[i-1]-1)

        def emit(kind, src=None):
            event = Signal(code, t, kind, s["sub"], s["rs60"], round(move, 3),
                           hot=c/closes[i-10] >= 1.50)
            if src:
                event.score = src["quality"]
                event.distance = round((c/src["pivot"] - 1)*100, 3)
                event.risk = round((1 - src["stop"]/c)*100, 3)
                event.base = src["detail"]["base"]
            tape.events.append(event)

        if keys.get(i) == "B":
            emit("key")
        elif keys.get(i) == "S":
            tape.key_sales.add(t)
        if j >= 3 and s["stage"] in (1, 2) and series[j-3]["stage"] != s["stage"] and (
                series[j-2]["stage"] == series[j-1]["stage"] == s["stage"]):
            emit("s1" if s["stage"] == 1 else "s2")
        if s["stage"] == 1 and volumes[i] >= 2*fmean(volumes[i-5:i]):
            if move >= 3:
                emit("up")
            elif move <= -3:
                emit("down")
            elif abs(move) < 1.5 and s["dist52"] >= -10:
                emit("flat")

        # 断板回踩的日线近似，仅用价格与成交量，不复造当时的擒龙打分或题材。
        if move/100 >= band(code, b["date"]) - .0051/rows[i-1]["raw_close"]:
            boards.add(t)
        if (t-3 in boards and t-4 not in boards and t-2 not in boards
                and days[rows[i-24]["date"]] == t-24):
            platform = max(r["high"] for r in rows[i-23:i-3])
            if (closes[i-3] > platform and min(closes[i-2:i+1]) >= platform
                    and min(r["low"] for r in rows[i-2:i+1]) <= platform * 1.01
                    and c < rows[i-3]["high"] and fmean(volumes[i-2:i+1]) < volumes[i-3]):
                emit("board")

        for start, src, seen in pending:
            if t-start > 5:
                continue
            for w in (5, 10, 20):
                if w not in seen and c <= fmean(closes[i-w+1:i+1]):
                    emit("ma"+str(w), src)
                    seen.add(w)
            if "retest" not in seen:
                if c < src["pivot"]:
                    seen.add("retest")
                elif b["low"] <= src["pivot"]*1.01 and volumes[i] < volumes[i-1]:
                    emit("retest", src)
                    seen.add("retest")
        pending = [x for x in pending if t-x[0] < 5]
        sig = by_date.get(b["date"])
        if sig:
            if sig["type"] == "buy" and sig["grade"] in ("A", "B"):
                emit(sig["grade"], sig)
                if sig["grade"] == "A":
                    pending.append((t, sig, set()))
            else:
                emit("cancel")
    return tape


def candidates(tapes, n):
    """复建当日关注池。近十个交易日只取各股最后动作，旧事件占位但不能重复开仓。"""
    schedule = [[] for _ in range(n)]
    for tape in tapes.values():
        for event in tape.events:
            schedule[event.day].append(event)
    latest = {}
    daily = []
    for t, events in enumerate(schedule):
        groups = {}
        for e in events:
            if e.kind in ("A", "B", "cancel"):
                latest[e.code] = e
            if e.kind != "cancel":
                groups.setdefault(e.kind, []).append(e)
        latest = {c: e for c, e in latest.items() if e.day > t-10 and e.kind != "cancel"}
        valid = [e for e in latest.values() if tapes[e.code].active[t]]
        pool = sorted(valid, key=lambda e: (-e.score, -e.day, -e.rs, e.code))[:60]
        groups["focus"] = [e for e in pool if e.day == t and e.kind == "A"
                           and e.distance > 0 and 0 < e.risk < 100]
        for k, group in groups.items():
            group.sort(key=lambda e: (-e.score, -e.rs, e.code))
        daily.append(groups)
    return daily
