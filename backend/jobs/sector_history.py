"""申万二级行业收盘序列。日线缺口用同一发布方的按日分析报表补收盘价，不拟合 OHLC。"""
import math
import re
import ssl
import time
from datetime import date
from pathlib import Path

import integrity
from datasource import shenwan
from engines.stage import compute_series, confirmed_sub, extract_transitions

CODE = re.compile(r"pt01[0-9]{6}")


def report(ctx, day):
    rows = shenwan.request(ctx, "index_analysis_report", page=1, page_size=200,
                           index_type="二级行业", start_date=day, end_date=day, type="DAY")
    out = {}
    if len(rows["results"]) != int(rows["count"]):
        raise ValueError("申万分析报表不完整")
    for item in rows["results"]:
        pt = "pt01" + str(item["swindexcode"])
        price = float(item["closeindex"])
        if (not CODE.fullmatch(pt) or pt in out or item["bargaindate"][:10] != day
                or not integrity.positive(price)):
            raise ValueError("申万报表代码、日期或价格异常")
        out[pt] = price
    return out


def implied_close(bar):
    """用下一交易日的涨跌点数反算前收。涨幅仅作交叉验证，不反推价格。"""
    change, pct = bar.get("change"), bar.get("change_pct")
    if not all(type(v) in (float, int) and math.isfinite(v) for v in (change, pct)):
        return None
    prev = round(bar["close"] - change, 2)
    if not integrity.positive(prev) or abs(change/prev*100 - pct) > .006:
        return None
    return prev


def collect_changes(ctx, folder, series, days, missing, log):
    """老版缓存无涨跌点数。限速读取同一指数，核对两端价格后单独留存证据。"""
    from concurrent.futures import ThreadPoolExecutor
    def one(code):
        bars = series[code]
        path = folder/"evidence"/(code+".json")
        cached = integrity.read(path, {})
        data = cached.get("bars", {}) if cached.get("code") == code else {}
        needed = {days[i+1] for i, d in enumerate(days[:-1]) if d in missing
                  and d not in {b["date"] for b in bars}}
        if not needed:
            return True
        by_date = {b["date"]: b for b in bars}
        if not needed <= by_date.keys():
            return False
        if all(implied_close(by_date[d]) is not None for d in needed):
            return True
        if not needed <= data.keys():
            remote = shenwan.parse(shenwan.request(ctx, "trend", swindexcode=code[-6:], period="DAY"), code[-6:])
            dates = {b["date"]: b for b in remote}
            if not integrity.valid_bars(remote) or not needed <= dates.keys():
                return False
            if any(d not in dates or dates[d]["close"] != by_date[d]["close"] for d in needed | {days[-1]}):
                return False
            data = {d: dates[d] for d in needed}
            integrity.publish(path, dict(code=code, bars=data))
        for d in needed:
            if data[d]["date"] != d or data[d]["close"] != by_date[d]["close"]:
                return False
            by_date[d].update(change=data[d].get("change"), change_pct=data[d].get("change_pct"))
        return True

    def safe(code):
        try:
            return one(code)
        except (OSError, ValueError, KeyError, TypeError):
            return False
        finally:
            time.sleep(.6)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(safe, series))
    log(f"[收盘] 前收证据 {sum(results)}/{len(series)}")


def make(code, name, bars, benchmark, reports, absent=()):
    """只取连续交易日，所有均线和 RS 都基于真实收盘。"""
    if not CODE.fullmatch(code) or not integrity.valid_bars(bars):
        return None
    closes = {r["date"]: r["close"] for r in bars}
    dates = list(benchmark)
    if not shenwan.current(bars, dates):
        return None
    filled, implied = [], []
    original = {b["date"]: b for b in bars}
    rows = []
    for day in reversed(dates):
        value = closes.get(day)
        official = reports.get(day, {}).get(code)
        if value is not None and official is not None and abs(value - official) > .011:
            return None
        if value is None:
            if official is None and day in absent and rows and not implied:
                official = implied_close(original.get(rows[-1]["date"], {}))
                if official is not None:
                    implied.append(day)
            if not integrity.positive(official):
                break
            value = official
            filled.append(day)
        rows.append(dict(date=day, close=value, volume=None))
    if len(rows) < 277 or not filled:
        return None
    series = compute_series(rows[::-1], benchmark, keep=250)
    if len(series) < 3:
        return None
    last = series[-1]
    if implied:
        # 只允许一个推导日。检验舍入上下界，阶段与确认状态必须一致。
        for delta in (-.01, .01):
            perturbed = [dict(b, close=b["close"]+delta) if b["date"] in implied else b for b in rows[::-1]]
            test = compute_series(perturbed, benchmark, keep=250)
            if ([s["sub"] for s in test] != [s["sub"] for s in series]
                    or test[-1]["rs60"] != last["rs60"]):
                return None
    transitions = [dict(t, code=code, name=name, kind="sector")
                   for t in extract_transitions(series) if t["frm"]]
    change = transitions[-1] if transitions else {}
    sector = dict(code=code, name=name, source="swsresearch", as_of=dates[-1],
                  chart_type="close", data_status="ok", has_chart=True,
                  implied_dates=implied, confirmed_days=len(rows), filled_dates=filled[::-1],
                  sub_confirmed=confirmed_sub(series, 3), price=last["close"],
                  chg=round((last["close"]/series[-2]["close"]-1)*100, 2),
                  changed=change.get("date"), changed_from=change.get("frm"))
    sector.update({k: last[k] for k in ("stage", "sub", "rs60", "dev30", "dev250", "slope_5w", "dist52")})
    chart = dict(code=code, name=name, chart_type="close", last=last, implied_dates=implied,
                 dates=[s["date"] for s in series], bars=[], volumes=[], bands=[], signals=[], pivots=[])
    chart.update({key: [s[key] for s in series] for key in ("close", "ma30", "ma60", "ma120", "ma250")})
    return sector, chart, transitions[-4:]


def prepare(root, benchmark, targets, log=print):
    """每个缺失日查一次全行业，限制请求总数。未校验的结果不进入阶段计算。"""
    root = Path(root)
    if not integrity.valid_bars(benchmark) or benchmark[-1]["date"] != integrity.expected_day():
        raise ValueError("基准未收盘")
    bench = {b["date"]: b["close"] for b in benchmark[-480:]}
    days = list(bench)
    day = days[-1]
    series = {}
    gaps = set()
    for code in targets:
        if not CODE.fullmatch(code):
            continue
        doc = integrity.read(root/"raw"/"shenwan"/(code+".json"), {})
        bars = doc.get("nodes") or []
        if (doc.get("code") != code or doc.get("source") != "swsresearch"
                or len(bars) < 277 or not shenwan.current(bars, days) or shenwan.aligned(bars, days)):
            continue
        series[code] = bars
        gaps.update(set(days) - {b["date"] for b in bars})
    if not series:
        return 0
    folder = root/"sector_history"
    reports = {}
    absent = set()
    ctx = None
    failed = 0
    for d in [day] + sorted(gaps, reverse=True)[:16]:
        path = folder/"reports"/(d+".json")
        doc = integrity.read(path, {})
        data = doc.get("prices") if doc.get("date") == d else None
        if not data:
            try:
                if ctx is None:
                    ctx = ssl.create_default_context()
                    shenwan.catalog(ctx)
                data = report(ctx, d)
                if not data and d != day:
                    absent.add(d)
                    continue
                if not data:
                    raise ValueError("空报表")
                time.sleep(.3)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                log(f"[收盘] {d} {type(exc).__name__}")
                failed += 1
                if d == day or failed >= 3:
                    break
                continue
        overlap = [(r["close"], data[code]) for code, bars in series.items()
                   if code in data for r in bars if r["date"] == d]
        if any(abs(a-b) > .011 for a, b in overlap) or (d == day and len(overlap) != len(series)):
            raise ValueError(f"{d} 申万收盘交叉核对失败")
        if not path.exists():
            integrity.publish(path, dict(date=d, source="swsresearch/index_analysis_report", prices=data))
        reports[d] = data
    if day not in reports:
        return 0
    if len(absent) == 1:
        collect_changes(ctx, folder, series, days, absent, log)
    sectors, changes = {}, []
    for code, bars in series.items():
        result = make(code, targets[code], bars, bench, reports, absent)
        if result:
            row, chart, recent = result
            integrity.publish(folder/day/(code+".json"), chart)
            sectors[code] = row
            changes.extend(recent)
    if sectors:
        integrity.publish(folder/day/"summary.json", dict(date=day, benchmark=bench[day],
                          rows=sectors, transitions=changes))
    log(f"[收盘] {day} 申万日线缺口 {len(gaps)} 天，核验 {len(sectors)}/{len(series)} 个行业")
    return len(sectors)


def supplement(root, day):
    if not day or date.fromisoformat(day).isoformat() != day:
        return {}
    doc = integrity.read(Path(root)/"sector_history"/day/"summary.json", {})
    return doc if doc.get("date") == day else {}


def combine(rows, doc):
    merged = []
    for row in rows:
        alt = doc.get("rows", {}).get(row.get("code"))
        if (alt and row.get("data_status") == "quote_only" and row.get("source") == "swsresearch"
                and alt.get("name") == row.get("name") and alt.get("code") == row.get("code")
                and alt.get("as_of") == row.get("as_of") == doc.get("date")
                and abs(alt["price"]-row["price"]) < .011):
            row = alt
        merged.append(row)
    return merged


if __name__ == "__main__":
    import env_loader
    env_loader.load_env()
    from data_paths import DATA_DIR
    root = Path(DATA_DIR)
    benchmark = integrity.read(root/"raw"/"klines.json", {})["sh000300"]["nodes"]
    meta = integrity.read(root/"raw"/"sectors_meta.json", {})
    prepare(root, benchmark, {pt: m["name"] for pt, m in meta.items()})
