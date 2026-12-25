"""按事件复盘，收益从提醒价起算，同一标的每天仅首条计入汇总。"""
import json
import re
import time
import urllib.request
from collections import defaultdict
from datetime import date, time as clock

import integrity
from scheduler.calendar import next_trading_day


def minutes(code):
    if not re.fullmatch(r"(sh|sz|bj)\d{6}", code):
        return []
    url = f"https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={code},m1,,300"
    with urllib.request.urlopen(url, timeout=5) as res:
        return json.load(res)["data"][code]["m1"]


def minute_review(rows, day, event, close):
    """价格观察，不推断成交。延迟按自然分钟计，午休内到期则顺延至 13:01。"""
    start = int(event["time"][:2])*60 + int(event["time"][3:5])
    prefix = day.replace("-", "")
    expected = [f"{prefix}{m//60:02d}{m%60:02d}" for m in range(start+2, 901)
                if 570 < m <= 690 or 780 < m <= 900]
    if not expected:
        return None, {}
    samples = [r for r in rows if expected[0] <= r[0] <= expected[-1]]
    if [r[0] for r in samples] != expected or float(samples[-1][2]) != close:
        return None, {}
    peak, worst = event["price"], 0.
    tick = clock.fromisoformat(event["time"])
    due = {str(lag): start + lag + int(bool(tick.second or tick.microsecond))
           for lag in (5, 15, 30)}
    drifts = {}
    for r in samples:
        p = float(r[2])
        if not integrity.positive(p):
            return None, {}
        peak = max(peak, p)
        worst = min(worst, p/peak-1)
        minute = int(r[0][-4:-2])*60 + int(r[0][-2:])
        for lag, threshold in due.items():
            if lag not in drifts and minute >= threshold:
                drifts[lag] = dict(time=r[0][-4:-2]+":"+r[0][-2:], close=p,
                                   change_pct=round((p/event["price"]-1)*100, 3))
    return round(worst*100, 2), drifts


def drawdown(rows, day, event, close):
    return minute_review(rows, day, event, close)[0]


def closes(root, day, batch):
    prices = defaultdict(set)
    from jobs.fetch_members import closed_cache
    for path in (root/"members").glob("pt*.json"):
        doc = integrity.read(path, {})
        if not closed_cache(doc, day):
            continue
        for r in doc.get("members", []):
            if r.get("last_date") == day and integrity.positive(r.get("close")):
                prices[r["code"]].add(r["close"])
    for name in ("holdings", "watchlist"):
        for r in integrity.read(root/(name+".json"), []):
            if (r.get("as_of") == day and r.get("batch_id") == batch
                    and integrity.positive(r.get("price"))):
                prices[r["code"]].add(r["price"])
    return {c: next(iter(v)) for c, v in prices.items() if len(v) == 1}


def follow(folder, day, prices, sessions=None):
    # 只有对应交易日才能写入，停牌或缺价留空，不拿下一次可用价替代。
    for path in folder.glob("????-??-??.json"):
        if path.stem >= day:
            continue
        doc = integrity.read(path, {})
        if doc.get("date") != path.stem:
            continue
        if sessions is not None:
            if path.stem not in sessions or sessions[-1] != day:
                continue
            elapsed = len(sessions) - 1 - sessions.index(path.stem)
            if elapsed not in (1, 5, 20):
                continue
        changed = False
        for r in doc.get("items", []):
            if sessions is not None:
                r["targets"][f"T+{elapsed}"] = day
            p = prices.get(r["code"])
            for key, target in r["targets"].items():
                if target == day and p and (sessions is None or key == f"T+{elapsed}"):
                    r["returns"][key] = round((p/r["price"]-1)*100, 2)
                    changed = True
        if changed:
            integrity.publish(path, doc)


def record(data, day, fetch=minutes):
    root = data/"snapshot"
    market = integrity.read(root/"market.json", {})
    batch = market.get("batch_id")
    if not batch or day != market.get("date") or day != integrity.expected_day():
        raise RuntimeError("复盘与收盘批次不一致")
    folder = data/"portfolio"/"radar_reviews"
    path = folder/(day+".json")
    prices = closes(root, day, batch)
    bars = integrity.read(data/"raw"/"klines.json", {}).get("sh000300", {}).get("nodes", [])
    if integrity.valid_bars(bars):
        follow(folder, day, prices, [bar["date"] for bar in bars])
    history = integrity.read(data/"alerts"/f"intraday-{day}.json", {})
    if not history or history.get("date") != day:
        return []
    signals = {s["code"]: s for s in integrity.read(root/"signals.json", [])
               if s.get("date") == s.get("last_date") == day and s.get("batch_id") == batch
               and s.get("type") == "buy" and not s.get("price_conflict")}
    targets, d = {}, date.fromisoformat(day)
    for i in range(1, 21):
        d = next_trading_day(d)
        if i in (1, 5, 20):
            targets[f"T+{i}"] = d.isoformat()
    previous = {r["key"]: r for r in integrity.read(path, {}).get("items", [])}
    deadline = time.monotonic()+45
    cache, items, first = {}, [], {}
    for e in sorted(history["items"], key=lambda e: e["time"]):
        if e.get("side") != "buy" or not integrity.positive(e.get("price")):
            continue
        code, price = e["code"], e["price"]
        key = e.get("key") or code+"-"+e["time"]
        close = prices.get(code)
        s = signals.get(code, {})
        if not close or s.get("close") != close:
            s = {}
        old = previous.get(key, {})
        same = (old.get("close") == close and old.get("price") == price
                and old.get("time") == e["time"] and old.get("code") == code)
        dd = old.get("drawdown_pct") if same else None
        drifts = old.get("delay_quotes", {}) if same else {}
        if close and dd is None:
            try:
                if code not in cache and time.monotonic() < deadline:
                    cache[code] = []
                    cache[code] = fetch(code)
                dd, drifts = minute_review(cache.get(code, []), day, e, close)
            except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
                print("[雷达复盘] 分钟数据不可用", code, type(exc).__name__)
        returns = {k: v for k, v in old.get("returns", {}).items()
                   if k in targets and old["price"] == price and old.get("targets", {}).get(k) == targets[k]}
        if close:
            returns["T"] = round((close/price-1)*100, 2)
        pivot = e.get("ref_price")
        row = dict(code=code, key=key, time=e["time"], name=e.get("name"), price=price,
                   observe_only=not (e.get("sizing") or {}).get("shares"), pivot=pivot,
                   above_pivot=close > pivot if close and integrity.positive(pivot) else None,
                   grade=e.get("grade"), quality=e.get("quality"), reference_stop=e.get("stop"),
                   close=close, eod_grade=s.get("grade"), eod_quality=s.get("quality"),
                   technical_stop=s.get("stop"), drawdown_pct=dd, delay_quotes=drifts,
                   targets=targets, returns=returns)
        items.append(row)
        first.setdefault(code, row)
    observed = [r["returns"]["T"] for r in first.values() if "T" in r["returns"]]
    delay_summary = {}
    for group, observe in (("sized", False), ("observe_only", True)):
        delay_summary[group] = {}
        group_rows = [r for r in first.values() if r["observe_only"] == observe]
        for lag in ("5", "15", "30"):
            prices_at_lag = [r["delay_quotes"][lag]["change_pct"] for r in group_rows
                             if lag in r["delay_quotes"]]
            n = len(prices_at_lag)
            delay_summary[group][lag] = dict(total=len(group_rows), covered=n,
                mean_change_pct=round(sum(prices_at_lag)/n, 3) if n else None)
    integrity.publish(path, dict(date=day, batch_id=batch, items=items, unique=len(first),
                                 delay_summary=delay_summary,
                                 covered=len(observed), positive=sum(x>0 for x in observed),
                                 mean_pct=round(sum(observed)/len(observed), 2) if observed else None))
    return items


if __name__ == "__main__":
    import env_loader
    env_loader.load_env()
    from data_paths import DATA_PATH
    print("已复盘突破事件", len(record(DATA_PATH, integrity.today())))
