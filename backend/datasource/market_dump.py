"""同花顺 Market Dumps（全市场 Parquet）本地缓存与前复权读取（可选加速层）。

支持三种官方 dump：
  · daily-k             近 10 年全市场未复权日 K
  · daily-k-10d         近 10 交易日增量未复权日 K
  · adjustment-factors  全量分红/送股/配股事件流

读取引擎优先级：duckdb > pyarrow > None（未安装时不报错，上层自动退回 REST 抓取）。
"""
from __future__ import annotations

from bisect import bisect_left
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

from data_paths import DATA_DIR
from datasource.base import normalize_nodes

CN_TZ = timezone(timedelta(hours=8))
DUMP_DIR = os.path.join(DATA_DIR, "raw", "market_dumps")
META_PATH = os.path.join(DUMP_DIR, "meta.json")
KINDS = ("daily-k", "daily-k-10d", "adjustment-factors")


def dump_path(kind: str) -> str:
    return os.path.join(DUMP_DIR, f"{kind}.parquet")


def parquet_engine() -> str | None:
    try:
        import duckdb  # noqa: F401
        return "duckdb"
    except ImportError:
        pass
    try:
        import pyarrow.parquet  # noqa: F401
        return "pyarrow"
    except ImportError:
        pass
    return None


def has_full() -> bool:
    """本地存在 10 年全量 daily-k Parquet 且已安装 duckdb/pyarrow 时返回 True。"""
    return parquet_engine() is not None and os.path.isfile(dump_path("daily-k"))


def has_data(full_only: bool = False) -> bool:
    """本地存在可用日 K Parquet 且已安装 duckdb/pyarrow 时返回 True。"""
    if parquet_engine() is None:
        return False
    if full_only:
        return os.path.isfile(dump_path("daily-k"))
    return os.path.isfile(dump_path("daily-k")) or os.path.isfile(dump_path("daily-k-10d"))


def _load_meta() -> dict:
    try:
        with open(META_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_meta(meta: dict) -> None:
    os.makedirs(DUMP_DIR, exist_ok=True)
    tmp = META_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    os.replace(tmp, META_PATH)


def download(kind: str = "daily-k-10d", timeout: int = 180) -> dict[str, Any]:
    """拉取预签名 URL 并流式下载到本地 Parquet（不向预签名 URL 发送 API Key）。"""
    if kind not in KINDS:
        raise ValueError(f"不支持的 dump 类型：{kind}")
    from datasource import hithink
    if not hithink.available():
        return {"ok": False, "kind": kind, "reason": "HITHINK_FINANCE_API_KEY 未配置"}
    info = hithink.market_dump_download_url(kind)
    url = (info.get("presigned_url") or info.get("download_url") or info.get("url") or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        return {"ok": False, "kind": kind, "reason": "接口未返回合法的 HTTP(S) presigned_url"}
    os.makedirs(DUMP_DIR, exist_ok=True)
    dst = dump_path(kind)
    tmp = dst + ".tmp"
    req = urllib.request.Request(url, headers={"User-Agent": "AIStock4A/1.0"})
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as out:
            while True:
                buf = resp.read(256 * 1024)
                if not buf:
                    break
                out.write(buf)
                total += len(buf)
        os.replace(tmp, dst)
    except Exception as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return {"ok": False, "kind": kind, "reason": f"{type(e).__name__}: {e}"}
    meta = _load_meta()
    meta[kind] = {"downloaded_at": datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M:%S"),
                  "bytes": total, "path": dst}
    _save_meta(meta)
    return {"ok": True, "kind": kind, "bytes": total, "path": dst, "engine": parquet_engine()}


def _ms_to_day(ms) -> str | None:
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(float(ms) / 1000.0, CN_TZ).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return None


def _apply_qfq(bars: list[dict], events: list[dict]) -> list[dict]:
    """按分红/送股/配股事件流做比例前复权（基于未复权前收盘计算各期因子，避免多期串联偏差）。"""
    if not bars or not events:
        return bars
    # 同一除权日的分红/送股/配股合并后共同作用，避免对同一 raw_prev_c 重复拆分
    grouped: dict[str, list[float]] = {}
    for ev in events:
        ex_d = ev.get("ex_date")
        if not ex_d:
            continue
        acc = grouped.setdefault(ex_d, [0.0, 0.0, 0.0, 0.0])
        div = float(ev.get("div") or 0.0)
        bonus = float(ev.get("bonus") or 0.0)
        ar = float(ev.get("allot_ratio") or 0.0)
        ap = float(ev.get("allot_price") or 0.0)
        acc[0] += div
        acc[1] += bonus
        acc[2] += ar
        acc[3] += ar * ap

    n = len(bars)
    dates = [b["date"] for b in bars]
    step_mult: list[float] = [1.0] * n
    for ex_d, (div, bonus, ar, ar_ap) in grouped.items():
        idx = bisect_left(dates, ex_d)
        if idx <= 0 or idx >= n:
            continue
        raw_prev_c = bars[idx - 1].get("close")
        if not raw_prev_c or raw_prev_c <= 0:
            continue
        denom = 1.0 + bonus + ar
        if denom <= 0:
            continue
        ex_ref = (raw_prev_c - div + ar_ap) / denom
        if ex_ref <= 0:
            continue
        step_mult[idx - 1] *= ex_ref / raw_prev_c

    out = [dict(b) for b in bars]
    cum = 1.0
    for j in range(n - 1, -1, -1):
        cum *= step_mult[j]
        if cum != 1.0:
            for k in ("open", "high", "low", "close"):
                out[j][k] = round(out[j][k] * cum, 4)
    return out


def _read_duckdb(ths_codes: list[str], start_ms: int, end_ms: int) -> tuple[dict, dict]:
    import duckdb
    con = duckdb.connect(":memory:")
    try:
        files = [dump_path(k) for k in ("daily-k", "daily-k-10d") if os.path.isfile(dump_path(k))]
        if not files:
            return {}, {}
        placeholders = ",".join("?" for _ in ths_codes)
        raw_bars: dict[str, dict[str, dict]] = {}
        # 按 daily-k → daily-k-10d 顺序读取，确保较新的 10 日增量确定性覆盖重叠日期
        for p in files:
            esc_p = p.replace("'", "''")
            sql = f"""
                SELECT thscode, date_ms, open_price, high_price, low_price, close_price, volume, turnover
                FROM read_parquet('{esc_p}')
                WHERE thscode IN ({placeholders}) AND date_ms BETWEEN ? AND ?
                ORDER BY thscode, date_ms
            """
            for row in con.execute(sql, ths_codes + [start_ms, end_ms]).fetchall():
                ths, dms, op, hi, lo, cl, vol, turn = row
                d = _ms_to_day(dms)
                if not d or cl is None:
                    continue
                raw_bars.setdefault(ths, {})[d] = {
                    "date": d, "open": op, "high": hi, "low": lo, "close": cl,
                    "volume": round(float(vol) / 100.0, 2) if vol is not None else 0.0,
                    "amount": float(turn) if turn is not None else None,
                }
        events: dict[str, list[dict]] = {}
        fp = dump_path("adjustment-factors")
        if os.path.isfile(fp) and raw_bars:
            esql = f"""
                SELECT thscode, ex_date_ms, dividend_per_share, per_share_bonus,
                       allotment_ratio, allotment_price
                FROM read_parquet('{fp.replace(chr(39), chr(39)*2)}')
                WHERE thscode IN ({placeholders})
            """
            for row in con.execute(esql, ths_codes).fetchall():
                ths, ems, div, bonus, ar, ap = row
                d = _ms_to_day(ems)
                if d:
                    events.setdefault(ths, []).append({
                        "ex_date": d, "div": div, "bonus": bonus,
                        "allot_ratio": ar, "allot_price": ap,
                    })
        return raw_bars, events
    finally:
        con.close()


def _read_pyarrow(ths_codes: list[str], start_ms: int, end_ms: int) -> tuple[dict, dict]:
    import pyarrow.parquet as pq
    raw_bars: dict[str, dict[str, dict]] = {}
    cols = ["thscode", "date_ms", "open_price", "high_price", "low_price",
            "close_price", "volume", "turnover"]
    flt = [("thscode", "in", ths_codes), ("date_ms", ">=", start_ms), ("date_ms", "<=", end_ms)]
    for k in ("daily-k", "daily-k-10d"):
        p = dump_path(k)
        if not os.path.isfile(p):
            continue
        tbl = pq.read_table(p, columns=cols, filters=flt)
        for r in tbl.to_pylist():
            d = _ms_to_day(r.get("date_ms"))
            if not d or r.get("close_price") is None:
                continue
            vol = r.get("volume")
            raw_bars.setdefault(r["thscode"], {})[d] = {
                "date": d, "open": r.get("open_price"), "high": r.get("high_price"),
                "low": r.get("low_price"), "close": r.get("close_price"),
                "volume": round(float(vol) / 100.0, 2) if vol is not None else 0.0,
                "amount": float(r["turnover"]) if r.get("turnover") is not None else None,
            }
    events: dict[str, list[dict]] = {}
    fp = dump_path("adjustment-factors")
    if os.path.isfile(fp) and raw_bars:
        tbl = pq.read_table(fp, filters=[("thscode", "in", ths_codes)])
        for r in tbl.to_pylist():
            d = _ms_to_day(r.get("ex_date_ms"))
            if d:
                events.setdefault(r["thscode"], []).append({
                    "ex_date": d, "div": r.get("dividend_per_share"),
                    "bonus": r.get("per_share_bonus"),
                    "allot_ratio": r.get("allotment_ratio"),
                    "allot_price": r.get("allotment_price"),
                })
    return raw_bars, events


def read_bars(codes: list[str], limit: int = 500, end: str | None = None,
              fq: str = "qfq", min_bars: int = 1, require_full: bool = False) -> dict[str, list[dict]]:
    """从本地 Parquet 批量读取日 K；若要求前复权但缺少复权因子文件则返回空（防混入未复权）。

    require_full=True 时要求存在 10 年全量 daily-k.parquet，避免仅含 10 日增量时误判历史完整。
    """
    eng = parquet_engine()
    if eng is None or not has_data(full_only=require_full):
        return {}
    if fq == "qfq" and not os.path.isfile(dump_path("adjustment-factors")):
        return {}
    from datasource import hithink
    stocks = [c for c in dict.fromkeys(codes or [])
              if c and not hithink.is_index_code(c) and not str(c).lower().startswith("pt")]
    if not stocks:
        return {}
    ths_map = {hithink.code_to_ths(c): c for c in stocks}
    end_d = datetime.strptime(hithink._iso_day(end), "%Y-%m-%d").date() if end else datetime.now(CN_TZ).date()
    start_d = end_d - timedelta(days=min(3650, max(60, int(limit * 1.8) + 40)))
    start_ms = int(datetime.combine(start_d, datetime.min.time(), tzinfo=CN_TZ).timestamp() * 1000)
    end_ms = int(datetime.combine(end_d, datetime.max.time(), tzinfo=CN_TZ).timestamp() * 1000)

    raw_bars, events = (_read_duckdb(list(ths_map.keys()), start_ms, end_ms)
                        if eng == "duckdb" else _read_pyarrow(list(ths_map.keys()), start_ms, end_ms))
    out: dict[str, list[dict]] = {}
    for ths, byd in raw_bars.items():
        bars = normalize_nodes(list(byd.values()))
        if fq == "qfq":
            bars = _apply_qfq(bars, events.get(ths) or [])
        if limit > 0:
            bars = bars[-limit:]
        if len(bars) >= min_bars:
            out[ths_map[ths]] = bars
    return out


__all__ = ["DUMP_DIR", "KINDS", "dump_path", "parquet_engine", "has_full", "has_data",
           "download", "read_bars"]
