"""盘后日期、行情完整性及信号状态。历史快照只读兼容，未知状态禁止自动操作。"""
import json
import math
import os
import tempfile
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from scheduler.calendar import CN_TZ, last_trading_day, prev_trading_day


def fresh_tick(quote, now):
    """盘中统一核验腾讯北京时间和同花顺毫秒时间，允许上游时钟快 5 秒。"""
    try:
        raw = quote.get("quote_time")
        if raw:
            if not isinstance(raw, str) or len(raw) != 14 or not raw.isdigit():
                return None
            tick = datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=CN_TZ)
        else:
            tick = datetime.fromtimestamp(float(quote["timestamp"]) / 1000, CN_TZ)
        now = now.astimezone(CN_TZ)
        if tick.date() == now.date() and -5 <= (now - tick).total_seconds() <= 120:
            return tick
    except (AttributeError, KeyError, ValueError, TypeError, OSError, OverflowError):
        pass
    return None


def fresh_quotes(quotes, now):
    now = now.astimezone(CN_TZ)
    return {c: q for c, q in quotes.items() if isinstance(q, dict) and positive(q.get("price"))
            and q.get("quote_date") == now.date().isoformat() and fresh_tick(q, now)}


def today():
    return datetime.now(CN_TZ).date().isoformat()


def expected_day(now=None):
    now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
    fn = last_trading_day if now.hour >= 15 else prev_trading_day
    return fn(now.date()).isoformat()


def read(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def publish(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        tmp = Path(f.name)
        try:
            json.dump(obj, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def positive(x):
    return type(x) in (int, float) and math.isfinite(x) and x > 0


def valid_bars(rows):
    prev = ""
    for r in rows:
        day = r.get("date")
        prices = [r.get(k) for k in ("open", "close", "high", "low")]
        try:
            if date.fromisoformat(day).isoformat() != day:
                return False
        except (ValueError, TypeError):
            return False
        if day <= prev or not all(map(positive, prices)):
            return False
        o, c, h, low = prices
        if not low <= min(o, c) <= max(o, c) <= h:
            return False
        prev = day
    return bool(rows)


def sentiment(s, day):
    if not isinstance(s, dict) or not s or s.get("source") == "fallback-constant":
        return {"status": "missing"}
    meta = {"date": s.get("date"), "source": s.get("source")}
    if not day or day != s.get("date"):
        return dict(meta, status="stale")
    keys = ("up", "down", "flat", "total")
    if (any(type(s.get(k)) is not int or s[k] < 0 for k in keys)
            or not s["total"] or s["total"] != s["up"] + s["down"] + s["flat"]):
        return dict(meta, status="invalid")
    return dict(s, status="ok", up_ratio=round(s["up"]*100/s["total"], 2),
                down_ratio=round(s["down"]*100/s["total"], 2),
                updown_ratio=round(s["up"]/s["down"], 2) if s["down"] else None)


def sector(row, day, as_of):
    status = ("missing" if not as_of else "stale" if as_of != day else
              "insufficient" if not row.get("has_chart") or not row.get("stage") else "ok")
    if (status == "insufficient" and row.get("data_status") == "quote_only"
            and positive(row.get("price")) and row.get("chg") is not None):
        status = "quote_only"
    out = dict(row, as_of=as_of, data_status=status)
    if status != "ok":
        for k in ("stage sub sub_confirmed price chg rs60 dev30 dev250 slope_5w "
                  "dist52 changed changed_from").split():
            if status != "quote_only" or k not in ("price", "chg"):
                out[k] = None
    return out


def overview(root):
    """market.json 内嵌同批板块，旧格式从实际图表恢复日期。"""
    root = Path(root)
    m = read(root / "market.json") or {}
    day = m.get("date")
    rows = m.pop("sector_rows", None)
    if rows is not None:
        rows = [sector(r, day, r.get("as_of")) for r in rows]
    else:
        rows = []
        for r in read(root / "sectors.json", []):
            chart = read(root / "charts" / (r["code"] + ".json")) or {}
            dates = chart.get("dates") or [None]
            rows.append(sector(r, day, dates[-1] if r.get("has_chart") else None))
    if any(r.get("data_status") == "quote_only" for r in rows):
        from jobs import sector_history
        rows = sector_history.combine(rows, sector_history.supplement(root.parent, day))
    valid = [r for r in rows if r["data_status"] == "ok"]
    counts = Counter(r["stage"] for r in valid)
    for d in m.get("distribution", []):
        d["count"] = counts[d["stage"]]
    m["s2_list"] = [r["name"] for r in valid if r["stage"] == 2]
    coverage = m.setdefault("coverage", {})
    coverage["sectors_current"] = len(valid)
    coverage["sectors_with_chart"] = sum(bool(r.get("has_chart")) for r in rows)
    coverage["implied_sectors"] = sum(bool(r.get("implied_dates")) for r in valid)
    coverage["close_only_charts"] = sum(r.get("chart_type") == "close" for r in valid)
    coverage["quotes_current"] = sum(r["data_status"] in ("ok", "quote_only") for r in rows)
    s = m["sentiment"] = sentiment(m.get("sentiment"), day)
    expected = expected_day()
    issues = []
    if day != expected:
        issues.append(f"按本地交易日历应为 {expected}，当前仅供历史查看")
    if m.get("holdings_missing"):
        issues.append("持仓行情不完整，暂停模拟记账")
    if not m.get("batch_id"):
        issues.append("旧版快照未核验批次，请重新生成盘后快照")
    if len(m.get("indices", [])) != 4 or any(i.get("no_data") for i in m.get("indices", [])):
        issues.append("指数数据不完整")
    if s["status"] != "ok":
        issues.append("市场情绪缺失、过期或家数不一致")
    total = coverage.get("sectors_total", len(rows))
    if not total or len(valid) != total:
        issues.append(f"行业收盘 {coverage['quotes_current']}/{total}，可算阶段 {len(valid)}/{total}")
    m["health"] = dict(expected=expected, issues=issues, status="degraded" if issues else "ok",
                       sector_dates=dict(Counter(r["as_of"] or "未知" for r in rows)))
    return m, rows


def lifecycle(row, day, start):
    if not day or not start or not row.get("date") or row["date"] > day:
        return "unknown"
    if row["date"] < start:
        return "expired"
    if row.get("price_conflict"):
        return "conflict"
    if row.get("last_date") != day:
        return "unverified"
    if row.get("type") == "sell":
        return "sell"
    price, stop, pivot = (row.get(k) for k in ("close", "stop", "pivot"))
    if row.get("type") != "buy" or not all(map(positive, (price, stop, pivot))) or stop >= pivot:
        return "unknown"
    if price <= stop:
        return "stopped"
    if price <= pivot:
        return "failed"
    if row.get("status") in ("failed", "invalid", "expired", "false_break"):
        return "failed"
    return "active"


def assess(pool, market):
    meta = pool.setdefault("meta", {})
    day = pool.get("date")
    aligned = bool(day and day == market.get("date") == pool.get("signals_as_of")
                   and market.get("batch_id") and pool.get("batch_id") == market["batch_id"])
    current = aligned and day == expected_day()
    for r in pool.get("items", []):
        r["lifecycle"] = lifecycle(r, day, pool.get("window_from"))
        r["current"] = current
    meta["current"] = current
    meta["batch_id"] = pool.get("batch_id")
    meta["states"] = dict(Counter(x["lifecycle"] for x in pool.get("items", [])))
    return pool


def archive(root, pool, market, quotes):
    """保留首次发布的当日新信号，按基准交易日记录后续收盘变化，不回填历史预测。"""
    root = Path(root)
    day = market["date"]
    if not pool["meta"]["current"]:
        return
    history = root.parent / "signal_history"
    history.mkdir(exist_ok=True)
    bars = read(root.parent / "raw" / "klines.json", {}).get("sh000300", {}).get("nodes", [])
    bench = {r["date"]: r["close"] for r in bars if r["date"] <= day}
    if not positive(bench.get(day)):
        raise RuntimeError("缺少信号日基准行情")
    items = [{k: r.get(k) for k in ("code", "type", "date", "close", "quality", "grade",
              "pivot", "stop", "lifecycle", "stage", "last_date", "source")}
             for r in pool["items"] if r["date"] == day]
    entry = dict(date=day, batch_id=market["batch_id"], generated_at=pool["generated_at"],
                 version="focus-v2", rules=pool["rules"], benchmark=bench[day], items=items)
    def once(path, obj):
        # 同目录硬链接原子创建，不覆盖已经公布的版本。
        tmp = history / (market["batch_id"] + "-" + path.name + ".tmp")
        if path.exists():
            return
        publish(tmp, obj)
        try:
            os.link(tmp, path)
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
    once(history / (day + ".json"), entry)
    days = sorted(bench)
    for n in (1, 5, 20):
        if len(days) <= n:
            continue
        prev = days[-1-n]
        prior = read(history / (prev + ".json"))
        if not prior:
            continue
        results = []
        for r in prior["items"]:
            q = quotes.get(r["code"]) or {}
            price = q.get("close") if q.get("last_date") == day else None
            change = (round((price / r["close"] - 1)*100, 4)
                      if positive(price) and positive(r["close"]) else None)
            results.append(dict(code=r["code"], type=r["type"], close=price, change_pct=change))
        once(history / f"{prev}-T{n}.json", dict(date=day, items=results,
             benchmark_pct=round((bench[day]/prior["benchmark"]-1)*100, 4)))


def trade_block(root, day, pool=None):
    market, _ = overview(root)
    if day != market.get("date") or day != expected_day() or not market.get("batch_id"):
        return "行情日期或快照批次未核验"
    if market.get("holdings_missing"):
        return "持仓收盘价不完整"
    if pool is not None:
        if market["coverage"].get("implied_sectors"):
            return "行业含反算前收，仅供阶段观察"
        if market["health"]["issues"]:
            return "；".join(market["health"]["issues"])
        if not assess(pool, market)["meta"]["current"]:
            return "关注池日期或批次不一致"
    return None
