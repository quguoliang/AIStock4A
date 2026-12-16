"""同花顺扩展与盘中实时突破雷达路由（独立 router，与 main.py 保持低耦合）。

所有接口在未配置 HITHINK_FINANCE_API_KEY 时优雅返回 available=false（绝不 500）；
所有 GET 响应禁用缓存，绝不返回任何密钥明文。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Response

from data_paths import safe_slug

router = APIRouter(tags=["hithink"])


def _ok(response: Response, data):
    response.headers["Cache-Control"] = "no-store"
    return {"code": 0, "data": data}


def _unavail():
    return {"available": False, "reason": "未配置 HITHINK_FINANCE_API_KEY 或处于限流/鉴权冷却期"}


# ---------------------------------------------------------------- 盘中实时突破雷达
@router.get("/api/signals/live")
def signals_live(response: Response, near: int = 1, rebuild: int = 0, enrich: int = 1):
    """盘中实时突破雷达：腾讯快照为主、同花顺兜底，叠加异动解读/热股排名与持仓止损预警。"""
    from engines import intraday_pivot
    data = intraday_pivot.scan_live(include_near=bool(near),
                                    enrich_hithink=bool(enrich),
                                    rebuild=bool(rebuild))
    return _ok(response, data)


@router.get("/api/signals/watch-pool")
def signals_watch_pool(response: Response, rebuild: int = 0):
    """读取（或重建）盘中临界突破候选池 breakout_watch.json。"""
    from engines import intraday_pivot
    data = intraday_pivot.build_watch_pool() if rebuild else intraday_pivot._load_watch()
    return _ok(response, data)


# ---------------------------------------------------------------- 同花顺状态与日历同步
@router.get("/api/hithink/status")
def hithink_status(response: Response):
    from datasource import hithink, market_dump
    from scheduler import calendar
    return _ok(response, {
        **hithink.status(),
        "market_dump": {
            "engine": market_dump.parquet_engine(),
            "has_data": market_dump.has_data(),
            "dir": market_dump.DUMP_DIR,
        },
        "calendar": calendar.describe(),
    })


@router.post("/api/hithink/calendar/sync")
def hithink_calendar_sync(response: Response):
    """从同花顺同步全年 A 股交易日历到 holidays.json。"""
    from scheduler import calendar
    res = calendar.sync_from_hithink()
    if not res.get("ok"):
        raise HTTPException(400, res.get("reason") or "同步失败")
    return _ok(response, res)


# ---------------------------------------------------------------- 集合竞价
@router.get("/api/hithink/auction")
def hithink_auction(response: Response, date: str | None = None,
                    stage: str = "auto", codes: str = ""):
    if date:
        safe_slug(date, "日期")
    from engines import auction_watch
    code_list = [c.strip() for c in codes.split(",") if c.strip()] or None
    return _ok(response, auction_watch.overview(day=date, stage=stage, codes=code_list))


# ---------------------------------------------------------------- 热股榜 / 飙升榜
@router.get("/api/hithink/hot")
def hithink_hot(response: Response, kind: str = "hot", period: str = "day", limit: int = 50):
    from datasource import hithink
    if not hithink.available():
        return _ok(response, {**_unavail(), "items": []})
    lim = max(1, min(100, int(limit)))
    try:
        items = (hithink.skyrocket_list(period, lim) if kind == "skyrocket"
                 else hithink.hot_stock_list(period, lim))
    except Exception as e:
        return _ok(response, {"available": True, "error": f"{type(e).__name__}: {e}", "items": []})
    return _ok(response, {"available": True, "kind": kind, "period": period,
                          "count": len(items), "items": items})


# ---------------------------------------------------------------- 连板天梯 / 涨停统计 / 官方监控
@router.get("/api/hithink/ladder")
def hithink_ladder(response: Response, date: str | None = None):
    if date:
        safe_slug(date, "日期")
    from datasource import hithink
    if not hithink.available():
        return _ok(response, {**_unavail(), "ladder": None, "statistics": None,
                              "monitor": [], "limit_break": [], "limit_down": []})
    out = {"available": True, "ladder": None, "statistics": None,
           "monitor": [], "limit_break": [], "limit_down": []}
    for key, fn in (
        ("ladder", hithink.limit_up_ladder),
        ("statistics", lambda: hithink.limit_up_statistics(date)),
        ("monitor", lambda: hithink.abnormal_monitor("current")),
        ("limit_break", lambda: hithink.limit_break_pool(date)),
        ("limit_down", lambda: hithink.limit_down_pool(date)),
    ):
        try:
            out[key] = fn()
        except Exception as e:
            out.setdefault("errors", {})[key] = f"{type(e).__name__}: {e}"
    return _ok(response, out)


# ---------------------------------------------------------------- 龙虎榜 / 游资 / 营业部
@router.get("/api/hithink/dragon-tiger")
def hithink_dragon_tiger(response: Response, date: str | None = None,
                         board_type: str = "all"):
    if date:
        safe_slug(date, "日期")
    from datasource import hithink
    if not hithink.available():
        return _ok(response, {**_unavail(), "stock_items": [], "hot_money_items": []})
    try:
        data = hithink.dragon_tiger_list(date, board_type) or {}
    except Exception as e:
        return _ok(response, {"available": True, "error": f"{type(e).__name__}: {e}",
                              "stock_items": [], "hot_money_items": []})
    return _ok(response, {"available": True, **data})


@router.get("/api/hithink/dragon-tiger/stock/{code}")
def hithink_dragon_tiger_stock(response: Response, code: str, date: str | None = None):
    safe_slug(code, "股票代码")
    if date:
        safe_slug(date, "日期")
    from datasource import hithink
    if not hithink.available():
        return _ok(response, _unavail())
    try:
        items = hithink.dragon_tiger_stock_institution(code, date)
    except Exception as e:
        return _ok(response, {"available": True, "error": str(e), "items": []})
    return _ok(response, {"available": True, "code": code, "items": items})


@router.get("/api/hithink/department/{dept_id}")
def hithink_department(response: Response, dept_id: str, page: int = 1,
                       size: int = 30, min_net_buy: int | None = None):
    safe_slug(dept_id, "营业部ID")
    from datasource import hithink
    if not hithink.available():
        return _ok(response, _unavail())
    classic = {}
    history = {}
    try:
        classic = hithink.dragon_tiger_dept_classic(dept_id)
    except Exception as e:
        classic = {"error": str(e)}
    try:
        history = hithink.dragon_tiger_dept_history(dept_id, page=page, size=size,
                                                    min_net_buy=min_net_buy)
    except Exception as e:
        history = {"error": str(e)}
    return _ok(response, {"available": True, "classic": classic, "history": history})


# ---------------------------------------------------------------- 同花顺概念 / 行业板块（独立视图，不混申万）
@router.get("/api/hithink/concepts")
def hithink_concepts(response: Response, tag: str = "cn_concept",
                     q: str = "", limit: int = 60, with_quote: int = 1):
    from datasource import hithink
    if not hithink.available():
        return _ok(response, {**_unavail(), "items": []})
    try:
        rows = list(hithink.ths_index_list(tag) or [])
    except Exception as e:
        return _ok(response, {"available": True, "error": str(e), "items": []})
    kw = (q or "").strip().lower()
    if kw:
        rows = [r for r in rows if kw in (r.get("name") or "").lower()
                or kw in (r.get("thscode") or "").lower()]
    total = len(rows)
    # 批量补实时涨跌（默认最多取前 100 只防高并发；未过滤时也只补前 100 只按涨幅排序）
    lim = max(1, min(200, int(limit)))
    if with_quote and rows:
        sample = rows[:100]
        try:
            snaps = hithink.snapshots([r["thscode"] for r in sample if r.get("thscode")]) or {}
        except Exception:
            snaps = {}
        enriched = []
        for r in sample:
            s = snaps.get(r["thscode"]) or {}
            enriched.append({
                "thscode": r["thscode"], "name": r.get("name"),
                "price": s.get("price"), "chg": s.get("chg"),
                "amount": s.get("amount"),
            })
        enriched.sort(key=lambda x: -(x["chg"] if x.get("chg") is not None else -999))
        items = enriched[:lim]
    else:
        items = rows[:lim]
    return _ok(response, {"available": True, "tag": tag, "total": total,
                          "quoted": min(total, 100) if with_quote else 0, "items": items})


@router.get("/api/hithink/concepts/{thscode}/stocks")
def hithink_concept_stocks(response: Response, thscode: str, with_quote: int = 1):
    safe_slug(thscode, "板块代码")
    from datasource import hithink
    if not hithink.available():
        return _ok(response, {**_unavail(), "items": []})
    try:
        stocks = hithink.ths_index_stocks(thscode) or []
    except Exception as e:
        return _ok(response, {"available": True, "error": str(e), "items": []})
    if with_quote and stocks:
        try:
            snaps = hithink.snapshots([s["code"] for s in stocks[:200]]) or {}
        except Exception:
            snaps = {}
        out = []
        for s in stocks[:200]:
            q = snaps.get(s["code"]) or {}
            out.append({**s, "price": q.get("price"), "chg": q.get("chg"), "amount": q.get("amount")})
        out.sort(key=lambda x: -(x["chg"] if x.get("chg") is not None else -999))
    else:
        out = stocks[:200]
    return _ok(response, {"available": True, "thscode": thscode.upper(),
                          "total": len(stocks), "items": out})


# ---------------------------------------------------------------- 公告解读 & 热门深度专题
@router.get("/api/hithink/notice/{seq}")
def hithink_notice_detail(response: Response, seq: str):
    safe_slug(seq, "公告序号")
    from datasource import hithink
    if not hithink.available():
        return _ok(response, _unavail())
    try:
        data = hithink.news_notice_detail(seq)
    except Exception as e:
        raise HTTPException(502, f"公告解读获取失败：{e}")
    return _ok(response, {"available": True, **(data or {})})


@router.get("/api/hithink/topics")
def hithink_topics(response: Response, limit: int = 10, important_only: int = 0):
    from datasource import hithink
    if not hithink.available():
        return _ok(response, {**_unavail(), "items": []})
    try:
        items = hithink.news_topics(limit=limit, important_only=bool(important_only)) or []
    except Exception as e:
        return _ok(response, {"available": True, "error": str(e), "items": []})
    return _ok(response, {"available": True, "count": len(items), "items": items})


def mount(app) -> bool:
    app.include_router(router)
    return True


__all__ = ["router", "mount"]
