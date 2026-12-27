"""相似曲线：按日落盘 + 扫描取数。读本地快照，缺失缓存限量补抓；不改共享快照。

结果写到 data/similar_curves/<date>.json，由 EOD 成功后生成、页面手动重新分组触发。
GET 接口只读这里的结果，不会因为有人打开页面就重扫全池。
"""
from __future__ import annotations

import json
import os
import time
from threading import Lock
from datetime import datetime

from data_paths import DATA_PATH, safe_slug
from engines.similar import (DEFAULT_THRESHOLD, DEFAULT_WINDOW, scan_pool,
                             validate_similar_params)

OUT = DATA_PATH / "similar_curves"
CHARTS = DATA_PATH / "snapshot" / "charts"
MIN_SCAN_INTERVAL = 30.0     # 手动重复触发的最小间隔（秒），防止连点打满 CPU
DEFAULT_FILL_LIMIT = 60      # 单次最多补抓多少只缺失缓存
_last_scan = 0.0
_scan_lock = Lock()


def dates() -> list[str]:
    try:
        return sorted(p.stem for p in OUT.glob("*.json") if p.stem[:4].isdigit())
    except OSError:
        return []


def load(date: str | None = None) -> dict | None:
    """date 为空取最近一期；文件不存在返回 None（路由据此给明确状态）。"""
    if date:
        try:
            safe_slug(date, "日期")
        except ValueError:
            return None
        p = OUT / f"{date}.json"
    else:
        ds = dates()
        if not ds:
            return None
        p = OUT / f"{ds[-1]}.json"
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write(date: str, data: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    p = OUT / f"{safe_slug(date)}.json"
    tmp = str(p) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, p)


def _read_chart(code: str, date: str | None, fq: str = "qfq") -> dict | None:
    """只读图表缓存；缺失或末根落后于异动日的交给上层计入 excluded。"""
    try:
        name = f"{safe_slug(code)}.json" if fq == "qfq" else f"{safe_slug(code)}_{fq}.json"
        p = CHARTS / name
        if not p.exists():
            return None
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or not d.get("dates"):
            return None
        if date and d["dates"][-1] < date:
            return None
        return d
    except (OSError, ValueError, TypeError):
        return None


def _fill_charts(codes: list[str], date: str | None, limit: int) -> dict:
    """限量补抓缺失的图表缓存（前复权，并发 4），失败静默计入 excluded。

    异动池里当天才活跃的股票常常还没进图表缓存；不补就会把大部分候选直接排除。
    限量 + 限频保证手动重算不会变成全市场抓数。补抓结果只用于本次扫描，不回写共享行情。
    """
    if limit <= 0 or not codes:
        return {}
    try:
        from datasource.base import clean_fq_bars
        from datasource.tencent import TencentSource
    except Exception:  # noqa: BLE001
        return {}
    from concurrent.futures import ThreadPoolExecutor

    def one(code):
        try:
            safe_slug(code)
            with TencentSource() as src:
                bars, source = clean_fq_bars(code, 420, src.fetch_kline)
            if source != "unclean" and bars:
                return code, {"code": code, "dates": [b["date"] for b in bars],
                              "bars": [[b["open"], b["close"], b["low"], b["high"]] for b in bars],
                              "volumes": [b.get("volume") for b in bars]}
        except Exception:  # noqa: BLE001
            pass
        return code, None

    with ThreadPoolExecutor(max_workers=4) as ex:
        return {c: d for c, d in ex.map(one, codes[:limit]) if d}


def scan(date: str | None = None, window=DEFAULT_WINDOW,
         threshold=DEFAULT_THRESHOLD, min_group=None, max_group=None,
         max_groups=None, fill_limit: int = DEFAULT_FILL_LIMIT,
         force: bool = False) -> dict:
    """扫描当天异动池并落盘；参数非法抛 CompareParamError（路由转 400）。"""
    if date is not None and not isinstance(date, str):
        raise ValueError("日期格式应为 YYYY-MM-DD")
    with _scan_lock:
        return _scan(date, window, threshold, min_group, max_group, max_groups, fill_limit, force)


def _scan(date, window, threshold, min_group, max_group, max_groups, fill_limit, force):
    global _last_scan
    kw = {k: v for k, v in (("min_group", min_group), ("max_group", max_group),
                            ("max_groups", max_groups)) if v is not None}
    window, threshold, *rest = validate_similar_params(window, threshold, **kw)
    if not force and time.time() - _last_scan < MIN_SCAN_INTERVAL:
        cur = load(date)
        if cur:
            return {**cur, "rate_limited": True}
    import screener
    d = screener.load(date)
    if not d:
        raise FileNotFoundError("该日期没有异动扫描结果，请先跑异动扫描")
    pool = d.get("items") or []
    date = d.get("date") or date or datetime.now().strftime("%Y-%m-%d")
    charts, codes = {}, []
    for row in pool:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip().lower()
        if not code:
            continue
        codes.append(code)
        c = _read_chart(code, date)
        if c:
            charts[code] = c
    missing = [c for c in codes if c not in charts]
    try:
        limit = max(0, min(int(fill_limit), 200))
    except (TypeError, ValueError):
        limit = DEFAULT_FILL_LIMIT
    filled = _fill_charts(missing, date, limit)
    charts.update(filled)
    result = scan_pool(pool, charts, window=window, threshold=threshold,
                       date=date, **kw)
    result["filled"] = len(filled)
    result["fill_skipped"] = max(0, len(missing) - limit)
    result.update({
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "scanned_at": d.get("scanned_at"),
        "source": "screener", "fq": "qfq", "rate_limited": False,
    })
    _write(str(date), result)
    _last_scan = time.time()
    return result


__all__ = ["dates", "load", "scan", "MIN_SCAN_INTERVAL", "DEFAULT_FILL_LIMIT"]
