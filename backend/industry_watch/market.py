"""按当时的成分逐日计算。行情仅从本地快照或行业追踪独立收盘缓存读取，缺口不补零。"""
from __future__ import annotations

from datetime import date, datetime, time
import json
import math
from pathlib import Path
from statistics import mean

from scheduler.calendar import CN_TZ
from .archive import read, stamp, time_cn


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def _same_day(doc, day, at):
    if not isinstance(doc, dict):
        return False
    try:
        built = time_cn(doc["generated_at"])
        return built.date().isoformat() == day and built.hour >= 15 and built <= at
    except (KeyError, ValueError, TypeError):
        return False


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
    path = quote_cache_path(root, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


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


def _bar_change(bars, offset):
    if len(bars) <= offset:
        return None
    prev = bars[-1 - offset].get("close")
    cur = bars[-1].get("close")
    if number(prev) and number(cur) and prev > 0 and cur > 0:
        return round((cur / prev - 1) * 100, 4)
    return None


def fetch_closed_quotes(provider, codes, day, root, now, names=None):
    """显式 CLI 联网拉取指定已收盘交易日的复权日线，写入行业追踪独立缓存，不触碰全局 snapshot。"""
    if not hasattr(provider, "stock_bars_batch"):
        return None
    target_codes = sorted({c for c in codes if c})
    bars_map = provider.stock_bars_batch(["sh000300"] + target_codes, limit=25, end=day, fq="qfq") or {}
    sector_map = _sector_lookup(root)
    names = names or {}
    idx_bars = [b for b in (bars_map.get("sh000300") or []) if b.get("date") <= day]
    idx_ok = bool(idx_bars and idx_bars[-1].get("date") == day)
    stocks = {}
    for code in target_codes:
        bars = [b for b in (bars_map.get(code) or []) if b.get("date") <= day]
        if not bars or bars[-1].get("date") != day:
            continue
        close = bars[-1].get("close")
        chg = _bar_change(bars, 1)
        if not number(close) or close <= 0 or not number(chg):
            continue
        sec_name, sector = sector_map.get(code, ("", None))
        stocks[code] = dict(
            code=code,
            name=names.get(code) or sec_name or code,
            sector=sector,
            industry=None,
            close=round(float(close), 4),
            chg=chg,
            chg5=_bar_change(bars, 5),
            chg20=_bar_change(bars, 20),
        )
    if not stocks and not idx_ok:
        return None
    payload = dict(
        date=day,
        generated_at=stamp(now),
        source=getattr(provider, "__name__", "provider"),
        index=_bar_change(idx_bars, 1) if idx_ok else None,
        index5=_bar_change(idx_bars, 5) if idx_ok else None,
        index20=_bar_change(idx_bars, 20) if idx_ok else None,
        stocks=stocks,
    )
    save_quotes(root, day, payload)
    return payload


def quotes(root, codes, day, previous, at):
    folder = Path(root) / "snapshot"
    market = read(folder / "market.json")
    date_str = market.get("date") if isinstance(market, dict) else None
    result = dict(date=date_str, ready=False, index=None, index5=None, index20=None, stocks={})
    if day == date_str and _same_day(market, day, at):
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
                    series = read(folder / "charts" / path.name)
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

    # 若全局快照未更新、有成分缺口或缺少 5/20 日参考涨幅，用行业追踪独立收盘日线缓存补齐
    need_cache = (not result["ready"] or bool(codes.difference(result["stocks"]))
                  or result["index5"] is None or result["index20"] is None
                  or any(s.get("chg5") is None or s.get("chg20") is None for s in result["stocks"].values()))
    if need_cache:
        cached = read(quote_cache_path(root, day))
        if _post_close_cache(cached, day, at):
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
                    if existing.get("chg5") is None and number(row.get("chg5")):
                        existing["chg5"] = row["chg5"]
                    if existing.get("chg20") is None and number(row.get("chg20")):
                        existing["chg20"] = row["chg20"]
                    continue
                if not number(row.get("close")) or row["close"] <= 0 or not number(row.get("chg")):
                    continue
                result["stocks"][code] = dict(
                    code=code, name=row.get("name") or code, sector=row.get("sector"),
                    industry=row.get("industry") if number(row.get("industry")) else None,
                    close=row["close"], chg=row["chg"],
                    chg5=row.get("chg5") if number(row.get("chg5")) else None,
                    chg20=row.get("chg20") if number(row.get("chg20")) else None,
                )
    return result


def pool(topic, evidence):
    if not topic or not topic["active"]:
        return set()
    return {e["code"] for e in evidence if e["topic"] == topic["key"] and e["code"]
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
        series = [d.get(key) for d in history[:size]]
        if len(series) == size and all(number(n) for n in series):
            return round((math.prod(1 + n / 100 for n in series) - 1) * 100, 3)
    return {str(n): {k: change(n, k) for k in ("mean", "index", "industry")} for n in (5, 20)}
