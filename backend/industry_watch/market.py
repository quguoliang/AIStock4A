"""按当时的成分逐日计算。行情仅从本地快照或行业追踪独立收盘缓存读取，缺口不补零。"""
from __future__ import annotations

from datetime import date, datetime, time
import json
import math
from pathlib import Path
from statistics import mean
from uuid import uuid4

from scheduler.calendar import CN_TZ, prev_trading_day
from .archive import read, stamp, time_cn


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def display_windows(market):
    """只有首次建池展示明确标注的参考回看，不能补进连续追踪收益。"""
    reference = market.get("pool_mode") == "initial_reference"
    values = market.get("ref_windows" if reference else "windows") or {}
    return (values.get("5") or {}).get("mean"), (values.get("20") or {}).get("mean"), reference


def _same_day(doc, day, at):
    if not isinstance(doc, dict):
        return False
    try:
        built = time_cn(doc["generated_at"])
        return built.date().isoformat() == day and built.hour >= 15 and built <= at
    except (KeyError, ValueError, TypeError):
        return False


def visible_snapshot(path, day, at):
    """辅助文件也必须在截止时已可见。无生成时间的旧图表和信号列表使用文件时间。"""
    doc = read(path)
    if doc is None or not at:
        return None
    if isinstance(doc, dict) and "generated_at" in doc:
        return doc if _same_day(doc, day, at) else None
    try:
        built = datetime.fromtimestamp(path.stat().st_mtime, CN_TZ)
    except OSError:
        return None
    return doc if built.date().isoformat() == day and built.hour >= 15 and built <= at else None


def _post_close_cache(doc, day, at):
    """独立收盘缓存允许次日盘前/盘中拉取已收盘历史日线，但严格禁止未收盘或未来时间。"""
    if not isinstance(doc, dict) or doc.get("date") != day:
        return False
    try:
        built = time_cn(doc["generated_at"])
        market_close = datetime.combine(date.fromisoformat(day), time(15), CN_TZ)
        return built >= market_close and built <= at
    except (KeyError, ValueError, TypeError):
        return False


def quote_cache_path(root, day):
    return Path(root) / "industry_watch" / "quotes" / f"{day}.json"


def save_quotes(root, day, payload):
    # 每批独立落盘，跨进程、跨订阅均不做共享文件的读改写。保留旧版单文件。
    folder = quote_cache_path(root, day).with_suffix("")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid4().hex}.json"
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def _quote_versions(root, day, at):
    path = quote_cache_path(root, day)
    docs = (read(p) for p in [path, *sorted(path.with_suffix("").glob("*.json"))])
    return sorted((d for d in docs if _post_close_cache(d, day, at)),
                  key=lambda d: time_cn(d["generated_at"]), reverse=True)


def _sector_lookup(root):
    mapping = {}
    members_dir = Path(root) / "snapshot" / "members"
    if not members_dir.is_dir():
        return mapping
    for path in sorted(members_dir.glob("pt*.json")):
        doc = read(path)
        if not isinstance(doc, dict):
            continue
        sec = doc.get("name")
        for m in doc.get("members") or []:
            if isinstance(m, dict) and m.get("code") and m["code"] not in mapping:
                mapping[m["code"]] = (m.get("name") or "", sec)
    return mapping


_TECH_FIELDS = (
    "open", "high", "low", "volume", "amount",
    "pivot60", "pivot20", "vol_ma50", "vol_ma20", "vol_win", "vol_ratio",
    "ma20", "ma60", "bars_tail", "recent_breakout",
)


def trading_dates(root, day, count=20):
    cursor = date.fromisoformat(day)
    dates = [day]
    calendar_path = Path(root) / "calendar" / "holidays.json"
    for _ in range(count):
        cursor = prev_trading_day(cursor, calendar_path)
        dates.append(cursor.isoformat())
    return dates


def _bar_change(prices, dates, offset):
    prev = prices.get(dates[offset])
    cur = prices.get(dates[0])
    if number(prev) and number(cur) and prev > 0 and cur > 0:
        return round((cur / prev - 1) * 100, 4)
    return None


def _clean_bars_before(raw_bars, day):
    by_date = {}
    for b in raw_bars or []:
        if not isinstance(b, dict):
            continue
        d = b.get("date")
        if not isinstance(d, str) or not d or d > day:
            continue
        c = b.get("close")
        if not number(c) or c <= 0:
            continue
        v = b.get("volume")
        if v is not None and not (number(v) and v > 0):
            continue
        by_date[d] = b
    return [by_date[d] for d in sorted(by_date)]


def _compute_technicals(valid_bars, day):
    """基于 <= day 的升序有效日线计算可选 OHLCV 与突破指标（绝不生成 ma250）。"""
    if not valid_bars or valid_bars[-1].get("date") != day:
        return {}
    cur = valid_bars[-1]
    out = {}
    has_ohlcv = all(number(cur.get(k)) and cur[k] > 0 for k in ("open", "high", "low", "volume"))
    if number(cur.get("open")) and cur["open"] > 0:
        out["open"] = round(float(cur["open"]), 4)
    if number(cur.get("high")) and cur["high"] > 0:
        out["high"] = round(float(cur["high"]), 4)
    if number(cur.get("low")) and cur["low"] > 0:
        out["low"] = round(float(cur["low"]), 4)
    if number(cur.get("volume")) and cur["volume"] > 0:
        out["volume"] = round(float(cur["volume"]), 2)
    if number(cur.get("amount")) and cur["amount"] >= 0:
        out["amount"] = round(float(cur["amount"]), 2)

    all_closes = [float(b["close"]) for b in valid_bars]
    hist_closes = all_closes[:-1]
    if len(hist_closes) >= 60:
        out["pivot60"] = round(max(hist_closes[-60:]), 4)
    if len(hist_closes) >= 20:
        out["pivot20"] = round(max(hist_closes[-20:]), 4)
    if len(all_closes) >= 20:
        out["ma20"] = round(mean(all_closes[-20:]), 4)
    if len(all_closes) >= 60:
        out["ma60"] = round(mean(all_closes[-60:]), 4)

    def _vol_avg(idx, win):
        if idx < win:
            return None
        seg = valid_bars[idx - win:idx]
        if not all(number(b.get("volume")) and b["volume"] > 0 for b in seg):
            return None
        return sum(float(b["volume"]) for b in seg) / win

    cur_idx = len(valid_bars) - 1
    vm50 = _vol_avg(cur_idx, 50)
    vm20 = _vol_avg(cur_idx, 20)
    if vm50 is not None:
        out["vol_ma50"] = round(vm50, 2)
    if vm20 is not None:
        out["vol_ma20"] = round(vm20, 2)
    vol_base = vm50 if vm50 is not None else vm20
    if vm50 is not None:
        out["vol_win"] = 50
    elif vm20 is not None:
        out["vol_win"] = 20
    if vol_base and vol_base > 0 and "volume" in out:
        out["vol_ratio"] = round(out["volume"] / vol_base, 3)

    if has_ohlcv:
        tail = []
        for b in valid_bars[-10:]:
            if all(number(b.get(k)) and b[k] > 0 for k in ("open", "high", "low", "volume")):
                tail.append(dict(
                    date=b["date"],
                    open=round(float(b["open"]), 4),
                    close=round(float(b["close"]), 4),
                    high=round(float(b["high"]), 4),
                    low=round(float(b["low"]), 4),
                    volume=round(float(b["volume"]), 2),
                ))
        if tail:
            out["bars_tail"] = tail

        # 近 5 个交易日内的突破延续检测（最近 1~4 个交易日出现放量突破，当日仍站稳）
        recent_bo = None
        for idx in range(max(20, cur_idx - 4), cur_idx):
            lookback = 60 if idx >= 60 else (20 if idx >= 20 else 0)
            if not lookback:
                continue
            pv = max(all_closes[idx - lookback:idx])
            v_bar = valid_bars[idx].get("volume")
            v_ma = _vol_avg(idx, 50) or _vol_avg(idx, 20)
            if not (number(v_bar) and v_ma and v_ma > 0):
                continue
            vr = float(v_bar) / v_ma
            if all_closes[idx] > pv and vr >= 1.3:
                recent_bo = dict(
                    date=valid_bars[idx]["date"], close=all_closes[idx],
                    pivot=round(pv, 4),
                    lookback=lookback,
                    vol_ratio=round(vr, 3),
                    days_ago=cur_idx - idx,
                )
        if recent_bo is not None:
            out["recent_breakout"] = recent_bo
    return out


def fetch_closed_quotes(provider, codes, day, root, now, names=None):
    """显式 CLI / 联网同步拉取指定已收盘交易日的复权日线，写入行业追踪独立缓存，不触碰全局 snapshot。"""
    target_codes = sorted({c for c in codes if c})
    all_codes = ["sh000300"] + target_codes
    bars_map = {}
    used_sources = []
    if hasattr(provider, "stock_bars_batch"):
        try:
            bars_map = provider.stock_bars_batch(all_codes, limit=80, end=day, fq="qfq") or {}
            if bars_map:
                used_sources.append(getattr(provider, "__name__", "provider"))
        except Exception:
            bars_map = {}
    missing_codes = [c for c in all_codes if not bars_map.get(c)]
    if missing_codes:
        try:
            from datasource.tencent import TencentSource
            fb = TencentSource().fetch_kline(missing_codes, limit=80, end=day, fq="qfq") or {}
            if fb:
                for k, v in fb.items():
                    if v:
                        bars_map[k] = v
                used_sources.append("tencent-public")
        except Exception:
            pass
    if not bars_map:
        return None
    sector_map = _sector_lookup(root)
    names = names or {}
    # 停牌或数据缺行时不能用更早的第 N 根 K 线冒充第 N 个交易日。
    dates = trading_dates(root, day)
    date_set = set(dates)

    clean_map = {c: _clean_bars_before(bars_map.get(c), day) for c in all_codes}

    def closes(code):
        return {b["date"]: b.get("close") for b in clean_map.get(code) or []
                if b.get("date") in date_set}

    index = closes("sh000300")
    stocks = {}
    for code in target_codes:
        prices = closes(code)
        close = prices.get(day)
        chg = _bar_change(prices, dates, 1)
        if not number(close) or close <= 0 or not number(chg):
            continue
        sec_name, sector = sector_map.get(code, ("", None))
        row = dict(
            code=code,
            name=names.get(code) or sec_name or code,
            sector=sector,
            industry=None,
            close=round(float(close), 4),
            chg=chg,
            chg5=_bar_change(prices, dates, 5),
            chg20=_bar_change(prices, dates, 20),
        )
        tech = _compute_technicals(clean_map.get(code), day)
        if tech:
            row.update(tech)
        stocks[code] = row
    if not stocks and not number(index.get(day)):
        return None
    payload = dict(
        date=day,
        # 收到日线之后再取时间，跨过截止点的请求不得倒签。
        generated_at=stamp(now() if callable(now) else now),
        source="+".join(dict.fromkeys(used_sources)) if used_sources else getattr(provider, "__name__", "provider"),
        index=_bar_change(index, dates, 1),
        index5=_bar_change(index, dates, 5),
        index20=_bar_change(index, dates, 20),
        stocks=stocks,
    )
    save_quotes(root, day, payload)
    return payload


def _chart_quote(folder, code, day, previous, sessions, at):
    doc = visible_snapshot(folder / "charts" / f"{code}.json", day, at)
    if not isinstance(doc, dict):
        return None
    dates = doc.get("dates") or []
    bars = doc.get("bars") or []
    if (doc.get("code", code) != code or doc.get("fq", "qfq") != "qfq"
            or not dates or len(dates) != len(bars) or dates[-1] != day or len(bars) < 2):
        return None
    try:
        cur_bar = bars[-1]
        prev_bar = bars[-2]
        close = float(cur_bar[1])
        prev_close = float(prev_bar[1])
        if not (number(close) and close > 0 and number(prev_close) and prev_close > 0):
            return None
        chg = round((close / prev_close - 1) * 100, 4) if dates[-2] == previous else None
        if chg is None:
            return None
        vols = doc.get("volumes") or []
        valid_bars = []
        for idx, dt in enumerate(dates[-80:]):
            b_idx = len(dates) - min(80, len(dates)) + idx
            b = bars[b_idx]
            if not isinstance(b, (list, tuple)) or len(b) < 4:
                continue
            v = vols[b_idx] if b_idx < len(vols) else None
            valid_bars.append(dict(
                date=dt, open=b[0], close=b[1], low=b[2], high=b[3],
                volume=v if number(v) and v > 0 else None,
            ))
        valid_bars = _clean_bars_before(valid_bars, day)
        prices = {bar["date"]: bar["close"] for bar in valid_bars}
        chg5 = _bar_change(prices, sessions, 5)
        chg20 = _bar_change(prices, sessions, 20)
        tech = _compute_technicals(valid_bars, day)
        return dict(
            code=code, name=doc.get("name") or code, sector=None, industry=None,
            close=round(close, 4), chg=chg, chg5=chg5, chg20=chg20, **tech,
        )
    except (TypeError, ValueError, IndexError):
        return None


def quotes(root, codes, day, previous, at):
    folder = Path(root) / "snapshot"
    market = read(folder / "market.json")
    date_str = market.get("date") if isinstance(market, dict) else None
    result = dict(date=date_str, ready=False, index=None, index5=None, index20=None, stocks={})
    snapshot_valid = bool(day == date_str and _same_day(market, day, at))
    # 独立缓存只能补报价，不能授权读取主站图表或信号。
    result["snapshot_ready"] = snapshot_valid
    result["snapshot_at"] = stamp(at) if snapshot_valid else None
    sessions = trading_dates(root, day)
    result["recent_sessions"] = sessions[:5]
    if snapshot_valid:
        result["ready"] = True
        for row in market.get("indices") or []:
            if isinstance(row, dict) and row.get("code") == "sh000300" and not row.get("no_data") and number(row.get("chg")):
                result["index"] = row["chg"]
        sectors = {}
        for path in sorted((folder / "members").glob("pt*.json")):
            doc = read(path)
            if not _same_day(doc, day, at) or doc.get("as_of") != day:
                continue
            for m in doc.get("members") or []:
                if not isinstance(m, dict) or m.get("code") not in codes or m.get("last_date") != day:
                    continue
                if not number(m.get("close")) or m["close"] <= 0 or not number(m.get("chg")):
                    continue
                if path.stem not in sectors:
                    series = visible_snapshot(folder / "charts" / path.name, day, at)
                    val = None
                    if (isinstance(series, dict) and series.get("code") == path.stem
                            and (series.get("dates") or [])[-2:] == [previous, day]):
                        try:
                            a, b = (r[1] for r in series["bars"][-2:])
                            if number(a) and number(b) and min(a, b) > 0:
                                val = round((b / a - 1) * 100, 4)
                        except (KeyError, TypeError, IndexError, ValueError):
                            pass
                    sectors[path.stem] = val
                result["stocks"][m["code"]] = dict(
                    code=m["code"], name=m.get("name") or m["code"], sector=doc.get("name"),
                    industry=sectors[path.stem], close=m["close"], chg=m["chg"],
                    chg5=m.get("chg5") if number(m.get("chg5")) else None,
                    chg20=m.get("chg20") if number(m.get("chg20")) else None,
                )

    # 独立日线明确记录缺失的交易日收益不能再用旧缓存或图表填回。
    # 旧格式完全没有该字段时仍可回退，主站已有的有效收益保持优先。
    missing_windows = set()

    def merge_windows(code, existing, row):
        for field in ("chg5", "chg20"):
            if existing.get(field) is not None or (code, field) in missing_windows:
                continue
            if number(row.get(field)):
                existing[field] = row[field]
            elif field in row and row[field] is None:
                missing_windows.add((code, field))

    # 主站快照优先，其次按证券选取截止前的最新有效行情。
    for cached in _quote_versions(root, day, at):
        if isinstance(cached.get("stocks"), dict):
            result["date"] = day
            result["ready"] = True
            if result["index"] is None and number(cached.get("index")):
                result["index"] = cached["index"]
            if result["index5"] is None and number(cached.get("index5")):
                result["index5"] = cached["index5"]
            if result["index20"] is None and number(cached.get("index20")):
                result["index20"] = cached["index20"]
            for code, row in (cached.get("stocks") or {}).items():
                if code not in codes or not isinstance(row, dict):
                    continue
                if code in result["stocks"]:
                    existing = result["stocks"][code]
                    if row.get("close") != existing["close"]:
                        continue
                    merge_windows(code, existing, row)
                    for tf in _TECH_FIELDS:
                        if existing.get(tf) is None and row.get(tf) is not None:
                            existing[tf] = row[tf]
                    continue
                if not number(row.get("close")) or row["close"] <= 0 or not number(row.get("chg")):
                    continue
                entry = dict(
                    code=code, name=row.get("name") or code, sector=row.get("sector"),
                    industry=row.get("industry") if number(row.get("industry")) else None,
                    close=row["close"], chg=row["chg"],
                    chg5=None, chg20=None,
                )
                merge_windows(code, entry, row)
                for tf in _TECH_FIELDS:
                    if row.get(tf) is not None:
                        entry[tf] = row[tf]
                result["stocks"][code] = entry

    if snapshot_valid:
        for code in sorted(codes):
            cq = _chart_quote(folder, code, day, previous, sessions, at)
            if not cq:
                continue
            if code not in result["stocks"]:
                result["stocks"][code] = cq
            else:
                existing = result["stocks"][code]
                if abs(float(existing["close"]) - float(cq["close"])) <= 0.02:
                    merge_windows(code, existing, cq)
                    for tf in _TECH_FIELDS:
                        if existing.get(tf) is None and cq.get(tf) is not None:
                            existing[tf] = cq[tf]
    return result


def pool(topic, evidence):
    if not topic or not topic["active"]:
        return set()
    blocked = {e["code"] for e in evidence if e["topic"] == topic["key"]
               and e.get("kind") == "auto" and e["stage"] == "风险"}
    return {e["code"] for e in evidence if e["topic"] == topic["key"] and e["code"]
            and e["code"] not in blocked
            and (e.get("kind") != "auto" or e.get("grade") in ("A", "B"))
            and e["stage"] not in ("关联待核", "撤销", "风险")
            and e["code"] not in topic["ignored"] and e["link"] in topic["links"]}


def metrics(codes, market, pool_mode="prior_day"):
    stocks = [market["stocks"][c] for c in sorted(codes) if c in market["stocks"]]
    complete = bool(stocks and len(stocks) == len(codes))
    top = max(stocks, key=lambda r: r["chg"]) if complete else None
    ref = {}
    for n, field, idx_field in ((5, "chg5", "index5"), (20, "chg20", "index20")):
        vals = [s.get(field) for s in stocks]
        ref[str(n)] = dict(
            mean=round(mean(vals), 3) if complete and all(number(v) for v in vals) else None,
            index=round(market[idx_field], 3) if number(market.get(idx_field)) else None,
            industry=None,
        )
    return dict(
        size=len(codes), covered=len(stocks), up=sum(s["chg"] > 0 for s in stocks),
        missing=sorted(codes.difference(market["stocks"])),
        stocks=stocks, index=market["index"],
        industry=round(mean(s["industry"] for s in stocks), 4)
        if complete and all(s["industry"] is not None for s in stocks) else None,
        mean=round(mean(s["chg"] for s in stocks), 4) if complete else None,
        leader=top["name"] if top else None,
        leader_chg=top["chg"] if top else None,
        ex_leader=round(mean(s["chg"] for s in stocks if s is not top), 4)
        if complete and len(stocks) > 1 else None,
        pool_mode=pool_mode,
        ref_windows=ref,
    )


def compound(history):
    def change(size, key):
        series = [d.get(key) if d.get("pool_mode") != "initial_reference" else None
                  for d in history[:size]]
        if len(series) == size and all(number(n) for n in series):
            return round((math.prod(1 + n / 100 for n in series) - 1) * 100, 3)
    return {str(n): {k: change(n, k) for k in ("mean", "index", "industry")} for n in (5, 20)}
