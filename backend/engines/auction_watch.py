"""09:25 集合竞价监控引擎（基于同花顺扶摇 API）。

汇总三类数据：
  1. 潜龙池 + 自选 + 持仓 的集合竞价快照（匹配价、竞价涨幅、匹配额、未匹配量、昨量比、量比）
  2. 短线风向标竞价基准（short-term-benchmark）
  3. 集合竞价个股机会筛选（auction-stock-opportunities）
"""
from __future__ import annotations

from datetime import datetime, time as _time, timedelta, timezone
from typing import Any

CN_TZ = timezone(timedelta(hours=8))


def _default_stage() -> str:
    t = datetime.now(CN_TZ).timetz().replace(tzinfo=None)
    return "live" if _time(9, 15) <= t < _time(9, 26) else "final"


def _pool_codes() -> tuple[list[str], dict[str, dict]]:
    codes: list[str] = []
    meta: dict[str, dict] = {}
    try:
        from engines import dragon
        cur = dragon.current() or {}
        for lane in ("confirmed", "pending", "observing"):
            for it in cur.get(lane) or []:
                c = it.get("code")
                if c and c not in meta:
                    codes.append(c)
                    meta[c] = {"name": it.get("name"), "lbc": it.get("now_lbc") or it.get("lbc"),
                               "zbc": it.get("zbc"), "origin": "潜龙"}
        if not codes and cur.get("pool"):
            for it in (cur["pool"].get("items") or []):
                c = it.get("code")
                if c and c not in meta:
                    codes.append(c)
                    meta[c] = {"name": it.get("name"), "lbc": it.get("lbc"),
                               "zbc": it.get("zbc"), "origin": "潜龙"}
    except Exception:
        pass
    try:
        from config import universe
        for c in universe.hold_codes():
            if c not in meta:
                codes.append(c)
                meta[c] = {"name": None, "origin": "持仓"}
        for c, nm in universe.watch_items():
            if c not in meta:
                codes.append(c)
                meta[c] = {"name": nm, "origin": "自选"}
    except Exception:
        pass
    return codes[:100], meta


def _tag_row(row: dict, m: dict) -> list[str]:
    tags: list[str] = []
    pct = row.get("pct")
    vr = row.get("volume_ratio")
    if pct is not None:
        if pct >= 9.7:
            tags.append("一字/涨停竞价")
        elif (m.get("zbc") or 0) > 0 and pct >= 1.5:
            tags.append("弱转强")
        elif pct >= 2.0 and (vr or 0) >= 3.0:
            tags.append("放量高开")
        elif pct <= -4.0:
            tags.append("大幅低开/核按钮")
    if (row.get("unmatched") or 0) > 0 and (pct or 0) >= 9.5:
        tags.append("有未匹配买单")
    return tags


def overview(day: str | None = None, stage: str = "auto",
             codes: list[str] | None = None) -> dict[str, Any]:
    from datasource import hithink
    if not hithink.available():
        return {"available": False, "reason": "未配置 HITHINK_FINANCE_API_KEY 或处于冷却期",
                "snapshots": [], "benchmark": [], "opportunities": []}
    st = _default_stage() if stage == "auto" else ("live" if stage == "live" else "final")
    if codes:
        target = list(dict.fromkeys(codes))[:100]
        meta = {c: {"origin": "指定"} for c in target}
    else:
        target, meta = _pool_codes()

    snap_rows: list[dict] = []
    if target:
        try:
            snaps = hithink.auction_snapshot(target, stage=st) or {}
            for c, r in snaps.items():
                m = meta.get(c) or {}
                item = {**r, "origin": m.get("origin"), "lbc": m.get("lbc"),
                        "name": r.get("name") or m.get("name") or c,
                        "tags": _tag_row(r, m)}
                snap_rows.append(item)
            snap_rows.sort(key=lambda x: -(x.get("pct") if x.get("pct") is not None else -999))
        except Exception as e:
            snap_rows = []
            snap_err = f"{type(e).__name__}: {e}"
        else:
            snap_err = None
    else:
        snap_err = None

    bm_items, opp_items = [], []
    bm_date, opp_date = day, day
    try:
        bm = hithink.auction_benchmark(day) or {}
        bm_items = bm.get("item") or []
        bm_date = bm.get("date") or day
    except Exception:
        pass
    try:
        opp = hithink.auction_opportunities(day, exclude_st=True, size=20) or {}
        opp_items = opp.get("item") or []
        opp_date = opp.get("trade_date") or day
    except Exception:
        try:
            dates = hithink.auction_opportunity_dates() or []
            if dates and isinstance(dates[0], str):
                opp = hithink.auction_opportunities(dates[0], exclude_st=True, size=20) or {}
                opp_items = opp.get("item") or []
                opp_date = opp.get("trade_date") or dates[0]
        except Exception:
            pass

    return {
        "available": True,
        "generated_at": datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "stage": st,
        "pool_count": len(target),
        "snapshot_error": snap_err,
        "snapshots": snap_rows,
        "benchmark_date": bm_date,
        "benchmark": bm_items,
        "opportunities_date": opp_date,
        "opportunities": opp_items,
    }


__all__ = ["overview"]
