"""
股票跟踪分析平台 · M0/M1 服务端（FastAPI）

职责（M1）：
  1. 读取 jobs/build_snapshot.py 产出的快照（M2 换成 MySQL 查询，接口契约不变）
  2. 对外提供 /api/* 只读接口
  3. 托管 frontend/ 单页前端

启动（影子期默认 8100，生产 8000 全程不动）：
    cd backend && uvicorn main:app --port 8100
    浏览器打开 http://127.0.0.1:8100/
"""
from __future__ import annotations

# 必须最先执行：仓库根 .env 合进 os.environ，后面的 app_profile / storage_runtime
# 与各模块在导入期就读环境变量。真实环境变量优先，文件不覆盖已有值。
import env_loader
env_loader.load_env()

# 运维页只读静态快照（脱敏、不含密钥值）；失败静默降级，不影响服务。
import ops_config
ops_config.write_snapshot()

import json
import math
import os
import re
import threading
import time as _time
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import store
import profile
import tracking

# 读路径开关：默认 files 时这里什么也不做（零侵入）；STORAGE_READ=db 时
# 在进程启动阶段把文件数据自举进 SQLite，并把绿区模块的读函数接到 db.bridge。
# 绿区 6 个存储模块源码一行不改，sha256 仍与生产一致。
import storage_runtime
storage_runtime.install_from_env()

import data_paths
from data_paths import DATA_DIR, safe_slug
HERE = os.path.dirname(os.path.abspath(__file__))
SNAP = os.path.join(DATA_DIR, "snapshot")
CHARTS = os.path.join(SNAP, "charts")
MEMBERS = os.path.join(SNAP, "members")
# 桌面版打包后模块在 PYZ 内、__file__ 链不指向真实目录，允许用环境变量显式指定
# 前端目录（由 packaging/desktop_main.py 在启动时写入 exe 旁的 frontend/）。
# 未设置时行为完全不变，源码模式零影响。
FRONTEND = os.environ.get("ASTOCK_FRONTEND_DIR", "").strip() or \
    os.path.abspath(os.path.join(HERE, "..", "frontend"))

# 进程启动时刻。用来和磁盘上 .py 的 mtime 对比，判断「改了代码但没重启」。
# 只算后端 .py：前端 index.html 每次请求都从磁盘读，改完刷页面就生效，不必重启。
BOOT_TS = _time.time()
CODE_FILES = ("main.py", "data_paths.py", "pnl.py", "stops.py", "store.py",
              "datasource/sectorflow.py", "jobs/eod.py",
              "storage_runtime.py", "db/bridge.py", "db/repository.py")


def _code_state() -> dict:
    """磁盘代码相对当前进程的新鲜度。

    这个检查的价值在于：「修复没生效」在接口层面看不出来——老进程照样返回
    200，只是行为和改之前一样。把 boot_at / code_at 一起暴露，就能一眼分辨
    是代码写错了还是进程没换。
    """
    newest, newest_name = 0.0, ""
    for rel in CODE_FILES:
        p = os.path.join(HERE, *rel.split("/"))
        try:
            m = os.path.getmtime(p)
        except OSError:
            continue
        if m > newest:
            newest, newest_name = m, rel

    def _fmt(t: float) -> str:
        return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if t else ""

    return {
        # 与 ops_config 的快照共用同一个进程级时间戳，前端来源校验才不会误报
        "boot_at": ops_config.BOOT_STAMP,
        "code_at": _fmt(newest),
        "code_file": newest_name,
        # 留 2 秒余量，避开启动瞬间写文件造成的误判
        "stale": bool(newest > BOOT_TS + 2),
    }


app = FastAPI(title="股票跟踪分析平台 API", version="0.1.0-M1")

# 跨域只放行本机自访问（前端由本服务托管，页面与 API 同源，正常使用不依赖 CORS）。
# 之前的 allow_origins=["*"] 会让任意恶意网页跨域读写本机接口（含持仓增删与
# 密钥配置联动），必须收紧。个别特殊部署需要额外来源时用 CORS_ALLOW_ORIGINS 配置。
_CORS_ORIGINS = [x.strip() for x in (os.environ.get("CORS_ALLOW_ORIGINS") or "").split(",")
                 if x.strip()] or [
    "http://127.0.0.1:8000", "http://localhost:8000",
    "http://127.0.0.1:8100", "http://localhost:8100",
    "http://127.0.0.1:8101", "http://localhost:8101",
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)


import integrity


def _load(name: str) -> Any:
    p = os.path.join(SNAP, name)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# 路径分量校验失败（../、斜杠等穿越输入）→ 统一转成 400，不暴露 500 堆栈
@app.exception_handler(data_paths.BadParam)
async def _bad_param_handler(request, exc):
    return JSONResponse(status_code=400,
                        content={"code": 1, "message": str(exc)})


def _meta() -> dict:
    m = _load("market.json") or {}
    return {
        "data_date": m.get("date"),
        "generated_at": m.get("generated_at"),
        "coverage": m.get("coverage", {}),
        "engine": {
            "stage": "温斯坦日线 9 细分态判定树（MA250 / 年线5周斜率±0.3% / RS60 / 均线排列）",
            "pivot": "利弗莫尔 前60日最高收盘关键点，量≥1.3×50日均量，止损=关键点−1.5×ATR20，100分质量分",
            "confirm": "徽标口径=连续3个交易日同态确认；底层 stage_states 保留逐日原值",
        },
    }


@app.get("/api/health")
def health():
    acfg = getattr(app.state, "auth_config", None)
    enabled = bool(acfg and getattr(acfg, "enabled", False))
    required = bool(enabled and getattr(acfg, "required", False))
    allow_reg = (os.environ.get("AUTH_ALLOW_REGISTER") or "").strip().lower() in ("1", "true", "yes", "on")
    return {"code": 0, "data": {
        "ok": True,
        "snapshot": os.path.exists(SNAP),
        "auth_enabled": enabled,
        "auth_required": required,
        "allow_register": bool(enabled and allow_reg),
        **_code_state(),
    }}


@app.get("/api/search")
def search(q: str = "", limit: int = 24):
    """全平台搜索：股票代码 / 名称 + 申万二级行业代码 / 名称。

    结果带 tags（持仓 / 自选 / 异动 / 信号 / 档案 / K线），前端据此决定
    点击后跳到哪个模块定位。索引纯本地（行业 124 + 全 A 股约 5800 只），
    进程内缓存 5 分钟，不联网、不依赖连接器。
    """
    import search_index
    limit = max(1, min(limit, 60))
    return {"code": 0, "data": search_index.search(q, limit, remote=True), "meta": _meta()}


@app.get("/api/market")
def market(response: Response):
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    data, _ = integrity.overview(SNAP)
    if not data.get("date"):
        raise HTTPException(503, "快照未生成：先运行 python -m jobs.build_snapshot")
    data.pop("holdings_missing", None)
    _overlay_market_live_indices(data)
    return {"code": 0, "data": data, "meta": _meta()}


@app.get("/api/sectors")
def sectors(stage: int | None = None, sub: str | None = None, sort: str = "rs60", limit: int = 0):
    _, rows = integrity.overview(SNAP)
    if stage:
        rows = [r for r in rows if r.get("stage") == stage]
    if sub:
        rows = [r for r in rows if sub in (r.get("sub") or "")]
    if sort in ("rs60", "dev30", "dev250", "chg"):
        rows.sort(key=lambda r: (r.get(sort) is None, -(r.get(sort) or 0)))
    if limit:
        rows = rows[:limit]
    return {"code": 0, "data": rows, "meta": _meta()}


@app.get("/api/transitions")
def transitions(days: int = 60, kind: str | None = None, type: str | None = None):
    rows = _load("transitions.json") or []
    m, industries = integrity.overview(SNAP)
    current = {s["code"] for s in industries if s["data_status"] == "ok"}
    recovered = {s["code"] for s in industries if s.get("chart_type") == "close"}
    if recovered:
        from jobs import sector_history
        doc = sector_history.supplement(DATA_DIR, m["date"])
        rows = [r for r in rows if r.get("code") not in recovered]
        rows.extend(t for t in doc.get("transitions", []) if t["code"] in recovered)
        rows.sort(key=lambda t: t["date"], reverse=True)
    rows = [r for r in rows if r.get("kind") != "sector" or r.get("code") in current]
    if kind:
        rows = [r for r in rows if r.get("kind") == kind]
    if type == "up":      # 1→2 突破（进第二阶段）
        rows = [r for r in rows if (r.get("frm_stage") or 1) <= 1 and r.get("to_stage") == 2]
    elif type == "down":  # 2→3 / 3→4
        rows = [r for r in rows if (r.get("to_stage") or 0) > (r.get("frm_stage") or 0)]
    return {"code": 0, "data": rows[:120], "meta": _meta()}


def _focus_pool() -> dict:
    pool = integrity.read(os.path.join(SNAP, "focus_pool.json"))
    if not isinstance(pool, dict) or not isinstance(pool.get("items"), list):
        pool = {"meta": {"picked": None}, "items": []}
    return integrity.assess(pool, _load("market.json") or {})


@app.get("/api/signals")
def signals(response: Response, type: str | None = None, grade: str | None = None,
            limit: int = 200):
    # 关注池每日被 EOD 覆盖写，浏览器/代理一旦缓存住旧 JSON，F5 也看不出变化：
    # 名字和价格还是前一交易日的版本，看起来像「关注模块没更新」。
    response.headers["Cache-Control"] = "no-store"
    rows = _focus_pool()["items"]
    if type in ("buy", "sell"):
        rows = [r for r in rows if r.get("type") == type]
    if grade:
        rows = [r for r in rows if r.get("grade") == grade]
    return {"code": 0, "data": rows[:limit], "meta": _meta()}


@app.get("/api/focus/pool")
def focus_pool(response: Response):
    """关注池口径元信息（扫描只数 / 入选只数 / 规则 / 数据日），供前端标题展示。"""
    response.headers["Cache-Control"] = "no-store"
    d = _focus_pool()
    return {"code": 0,
            "data": {"meta": d.get("meta") or {}, "items": d.get("items") or [],
                     "warmed": d.get("warmed") or {}, "counts": d.get("counts") or {}},
            "meta": _meta()}


# ---------------------------------------------------------------- 多股比对
DEFAULT_SIM_WINDOW = 60        # 相似曲线默认最近 60 个交易日
DEFAULT_SIM_THRESHOLD = 75.0   # 成员与代表股的最低融合分


@app.get("/api/compare")
def compare_api(request: Request, response: Response, codes: str = "",
                mode: str = "absolute", ranges: str = "", fq: str = "qfq",
                period: str = "day", vol: str = "ma20", window: str = "60",
                from_date: str | None = Query(None, alias="from"),
                to_date: str | None = Query(None, alias="to")):
    """多股比对（只读）：统一时间轴或相对交易日对齐，归一化走势 + 量能 + 相似对。

    复用 _chart_data 的图表缓存；缓存缺失会现场抓 K 线并落盘，与个股详情页同源同口径。
    比对结果不落盘，避免缓存住旧行情。算法在 engines/compare.py（纯函数、零依赖）。
    """
    from concurrent.futures import ThreadPoolExecutor
    from engines.compare import CompareParamError, compare, validate_params, DEFAULT_WINDOW

    response.headers["Cache-Control"] = "no-store"
    try:
        try:
            rng = json.loads(ranges) if ranges else {}
        except (ValueError, TypeError) as e:
            raise ValueError("ranges 不是合法的 JSON 对象") from e
        if not isinstance(rng, dict):
            raise ValueError("ranges 必须是按股票代码索引的对象")
        parsed = validate_params(codes, mode, vol, fq, period, rng,
                                 from_date, to_date, window or DEFAULT_WINDOW)
    except (ValueError, CompareParamError) as e:
        raise HTTPException(400, str(e)) from e
    codes_l, mode, vol, fq, period, rng, frm, to, window = parsed

    def one(code):
        try:
            if period != "day":
                from engines.periods import build as build_period
                return code, build_period(code, period,
                                          name=_resolve_name(code) or code, fq=fq)
            return code, _chart_data(code, fq=fq)
        except Exception:
            return code, None

    with ThreadPoolExecutor(max_workers=4) as ex:
        charts = {c: d for c, d in ex.map(one, codes_l) if d}
    warnings = [f"{c} 暂无可用K线数据" for c in codes_l if not charts.get(c)]
    if len(charts) < 2:
        raise HTTPException(404, "所选股票暂无可用K线数据，无法比对")
    try:
        result = compare(charts, codes_l, mode, rng, vol, frm, to,
                         fq=fq, period=period, window=window, warnings=warnings)
    except CompareParamError as e:
        raise HTTPException(400, str(e)) from e
    return {"code": 0, "data": result, "meta": _meta()}


@app.get("/api/compare/plans")
def compare_plans_get(request: Request, response: Response):
    import compare_plans
    response.headers["Cache-Control"] = "no-store"
    try:
        return {"code": 0, "data": compare_plans.list_plans(request), "meta": _meta()}
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e


@app.post("/api/compare/plans")
def compare_plans_save(request: Request, body: dict = Body(...)):
    """只保存展示参数（codes/模式/区间/口径），按 owner 隔离。"""
    import compare_plans
    try:
        return {"code": 0, "data": compare_plans.save_plan(body, request), "meta": _meta()}
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.delete("/api/compare/plans/{pid}")
def compare_plans_delete(pid: str, request: Request):
    import compare_plans
    try:
        return {"code": 0, "data": compare_plans.delete_plan(pid, request), "meta": _meta()}
    except PermissionError as e:
        raise HTTPException(401, str(e)) from e


# ---------------------------------------------------------------- 相似曲线
@app.get("/api/compare/similar")
def compare_similar_get(response: Response, date: str | None = None,
                        threshold: str | None = None):
    """只读按日落盘的相似曲线分组结果；threshold 可在已算好的候选对上即时重分组。

    window 由扫描时确定，改窗口要重新扫描（POST /api/compare/similar/scan）。
    """
    import similar_curves
    from engines.compare import CompareParamError
    from engines.similar import _group, validate_similar_params
    response.headers["Cache-Control"] = "no-store"
    cur = similar_curves.load(date)
    out = {"dates": similar_curves.dates(), "current": cur,
           "status": "ok" if cur else "no_data"}
    th = None
    if threshold is not None:
        try:
            _, th, *_ = validate_similar_params(DEFAULT_SIM_WINDOW, threshold)
        except (ValueError, CompareParamError) as e:
            raise HTTPException(400, str(e)) from e
    if cur and th is not None:
        if cur.get("curves") and cur.get("pairs") is not None:
            groups = _group(cur["curves"], cur["pairs"], th,
                            cur.get("min_group") or 2, cur.get("max_group") or 8,
                            cur.get("max_groups") or 12)
            stats = dict(cur.get("stats") or {})
            stats["groups"] = len(groups)
            stats["grouped"] = sum(len(g["members"]) for g in groups)
            cur = {**cur, "groups": groups, "threshold": th, "stats": stats}
            out["current"] = cur
    return {"code": 0, "data": out, "meta": _meta()}


@app.post("/api/compare/similar/scan")
def compare_similar_scan(body: dict = Body(default={})):
    """遍历当天异动池重算相似曲线分组并落盘；只读写相似曲线目录，不碰共享快照。"""
    import similar_curves
    from engines.compare import CompareParamError
    try:
        d = similar_curves.scan(
            date=body.get("date"), window=body.get("window", DEFAULT_SIM_WINDOW),
            threshold=body.get("threshold", DEFAULT_SIM_THRESHOLD),
            min_group=body.get("min_group"), max_group=body.get("max_group"),
            max_groups=body.get("max_groups"),
            fill_limit=body.get("fill_limit", 60))
    except (CompareParamError, ValueError) as e:
        raise HTTPException(400, str(e)) from e
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"相似曲线分组失败：{type(e).__name__}: {e}") from e
    return {"code": 0, "data": {"dates": similar_curves.dates(), "current": d,
                                "status": "ok"}, "meta": _meta()}


def _watchlist_view() -> list[dict]:
    """自选行情视图 = 当日快照 ∩ 用户清单；清单里新增但快照还没跑到的补占位行。"""
    snap = _load("watchlist.json") or []
    by_code = {r.get("code"): r for r in snap if isinstance(r, dict) and r.get("code")}
    import watchstore
    out = []
    for code, name in watchstore.items():
        row = by_code.get(code)
        if row:
            out.append(dict(row, name=row.get("name") or name))
        else:
            out.append(dict(code=code, name=name, price=None, chg=None, sub=None,
                            stage=None, rs60=None, dist52=None, pivot=None,
                            stop=None, has_chart=False, alert=None, pending=True))
    _overlay_live_quotes(out, is_holding=False)
    return out


@app.get("/api/watchlist")
def watchlist():
    return {"code": 0, "data": _watchlist_view(), "meta": _meta()}


class WatchIn(BaseModel):
    code: str
    name: str | None = None


@app.post("/api/watchlist")
def watchlist_add(body: WatchIn):
    """加入自选（已在清单里则只补名字）。行情视图下次收盘快照后补全。"""
    import watchstore
    code = store.norm_code(body.code)
    if not code:
        raise HTTPException(400, "代码格式不对：请输入 6 位数字，或带 sh/sz/bj 前缀")
    name = body.name or _resolve_name(code)
    try:
        row, created = watchstore.add(code, name=name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if created:
        try:
            _chart_data(code)              # 先把 K 线算好并缓存，避免前端点开空白
        except Exception:
            pass
    return {"code": 0,
            "data": dict(item=row, created=created, list=_watchlist_view()),
            "meta": _meta()}


@app.delete("/api/watchlist/{code}")
def watchlist_delete(code: str):
    """从自选清单删除（只删清单与当日快照里的视图，不动行情/K线缓存）"""
    import watchstore
    if not watchstore.remove(code):
        raise HTTPException(404, f"{code} 不在自选清单里")
    return {"code": 0, "data": dict(removed=code, list=_watchlist_view()), "meta": _meta()}


@app.get("/api/holdings")
def holdings():
    """持仓列表 = 用户清单（data/portfolio/holdings.json）+ 实时行情视图

    行情部分每次请求现算（读图表缓存，缺失则现场抓），所以前端增删后立刻能看到
    最新的阶段 / 关键点 / 盈亏，不依赖有没有重跑快照。
    """
    return {"code": 0, "data": _holdings_view(), "meta": _meta()}


def _pnl_date(rows):
    import pnl
    dates = [(_load("market.json") or {}).get("date")]
    dates.extend(r.get("as_of") for r in rows)
    dates.extend(r.get("date") for r in pnl.load_realized() if r.get("day_pnl") is not None)
    return max((str(d)[:10] for d in dates if d), default=None)


@app.get("/api/holdings/pnl")
def holdings_pnl():
    """持仓盈亏汇总：今日盈亏 / 累计盈亏 / 覆盖率 / 各股贡献 + 每日历史

    与前端 calcPnlSummary() 同口径；这里用实时视图现算，便于接口层核对。
    """
    import pnl
    rows = _holdings_view()
    as_of = _pnl_date(rows)
    summary = pnl.summarize(rows, as_of=as_of)
    hist = [dict(h) for h in (pnl.history(10) or []) if isinstance(h, dict)]
    if as_of and (summary.get("covered") or summary["sold_items"]):
        for h in hist:
            if str(h.get("date") or "")[:10] == str(as_of)[:10]:
                h["day_pnl"] = summary.get("day_pnl")
                h["total_pnl"] = summary.get("total_pnl")
                h["market_value"] = summary.get("market_value")
                h["cost_value"] = summary.get("cost_value")
                break
    return {"code": 0,
            "data": {"summary": summary,
                     "history": hist},
            "meta": _meta()}


@app.get("/api/holdings/pnl/history")
def holdings_pnl_history(limit: int = 10):
    """每日盈亏历史（EOD 落盘，一天一条）"""
    import pnl
    return {"code": 0, "data": pnl.history(limit), "meta": _meta()}


@app.get("/api/holdings/pnl/stats")
def holdings_pnl_stats():
    """盈亏统计：按日 / 按月聚合 + 已清仓已实现台账 + 分组历史"""
    import pnl
    return {"code": 0, "data": pnl.stats(), "meta": _meta()}


@app.get("/api/holdings/groups")
def holdings_groups():
    """持仓分组汇总：当前持仓收益 + 已清仓收益 + 历史盈亏，按分组拆解。

    每组金额 = 该组当前持仓盈亏 + 该组已清仓已实现；口径与 /api/holdings/pnl 一致。
    前端据此画分组收益面板；历史逐日/逐月来自 pnl_daily 里定格的分组。
    """
    import pnl
    rows = _holdings_view()
    as_of = _pnl_date(rows)
    items = [pnl.row_pnl(r, ref_date=as_of) for r in rows]
    summary = pnl.group_summary(items, pnl.load_realized(), as_of=as_of)
    stats = pnl.stats()
    return {"code": 0,
            "data": {**summary,
                     "names": store.groups(),
                     "history": stats.get("group_history") or {"daily": {}, "monthly": {}},
                     "total_groups": len(summary["groups"])},
            "meta": _meta()}


@app.get("/api/holdings/pnl/calendar")
def holdings_pnl_calendar(month: str | None = None):
    """盈亏日历：按月返回每个交易日的盈亏金额 + 当日各持仓股的盈亏明细

    month 形如 2026-11；不传则取最新记录所在月份。
    明细从 EOD 开始落盘的那天起才有，早期日期只返回汇总，前端会标注「无个股明细」。
    """
    import pnl
    rows = _holdings_view()
    return {"code": 0,
            "data": pnl.calendar(month, rows=rows, as_of=_pnl_date(rows)),
            "meta": _meta()}


@app.get("/api/holdings/realized")
def holdings_realized():
    """清仓股查看：逐条清仓流水 + 按股票聚合的已实现盈亏与战绩"""
    import pnl
    return {"code": 0, "data": pnl.realized_summary(), "meta": _meta()}


class RealizedNoteIn(BaseModel):
    key: str                       # 台账条目标识：code|清仓日|入库时间
    note: str | None = None        # 传空 = 删除该条笔记


@app.put("/api/holdings/realized/note")
def holdings_realized_note(body: RealizedNoteIn):
    """给某笔清仓交易写/改交易笔记。

    笔记单独落在 data/portfolio/realized_notes.json，不写回台账 ——
    台账是金额的唯一真源，不该被文本编辑污染。
    """
    import pnl
    saved = pnl.save_note(body.key, body.note)
    if saved is None:
        raise HTTPException(404, "找不到对应的清仓记录（key 不匹配台账）")
    return {"code": 0, "data": saved, "meta": _meta()}


class ClearRealizedIn(BaseModel):
    confirm: bool = False          # 必须为 true 才执行，防止误触/爬虫直接打接口


@app.post("/api/holdings/realized/clear")
def holdings_realized_clear(body: ClearRealizedIn):
    """清空已清仓已实现台账，使「累计盈亏」回到等于「持仓盈亏」。

    只清 realized 台账 + 笔记，不动盈亏日历的每日历史（pnl_daily.json）。
    db 档下同步把 realized 表清空，文件仍是权威副本。
    必须显式带 confirm=true，避免误触造成不可逆删除。
    """
    if not body.confirm:
        raise HTTPException(400, "需要 confirm=true 才能清空台账（此操作不可撤销）")
    import pnl
    cleared = pnl.clear_realized()
    return {"code": 0,
            "data": dict(cleared=cleared,
                         realized_total=0.0,
                         summary=pnl.summarize(_holdings_view(),
                                              as_of=(_load("market.json") or {}).get("date"))),
            "meta": _meta()}


class HoldingIn(BaseModel):
    code: str
    name: str | None = None
    cost: float | None = None
    quantity: float | None = None
    note: str | None = None
    group: str | None = None


class HoldingPatch(BaseModel):
    cost: float | None = None
    quantity: float | None = None
    name: str | None = None
    note: str | None = None
    group: str | None = None


@app.post("/api/holdings")
def holdings_add(body: HoldingIn):
    """加入持仓（已在持仓里则更新成本/数量）"""
    code = store.norm_code(body.code)
    if not code:
        raise HTTPException(400, "代码格式不对：请输入 6 位数字，或带 sh/sz/bj 前缀，如 002897 / sz002897")
    name = body.name or _resolve_name(code)
    try:
        row, created = store.add(code, name=name, cost=body.cost,
                                 quantity=body.quantity, group=body.group)
    except ValueError as e:
        raise HTTPException(400, str(e))
    _chart_data(code)                      # 先把 K 线算好并缓存，避免前端点开空白
    # 备注与分组也走 update，让 db 档的写后同步一并触发（add 已带 group，
    # 这里只在真的传了新值时再写，避免无谓地覆盖）。
    if body.note or body.group is not None:
        store.update(code, **{k: v for k, v in (("note", body.note),
                                                ("group", body.group)) if v is not None})
    return {"code": 0,
            "data": dict(item=_holding_row(row), created=created, list=_holdings_view()),
            "meta": _meta()}


@app.patch("/api/holdings/{code}")
def holdings_patch(code: str, body: HoldingPatch):
    """改成本价 / 数量 / 备注 / 分组（group 传空串 = 清掉分组）"""
    row = store.update(code, cost=body.cost, quantity=body.quantity,
                       name=body.name, note=body.note, group=body.group)
    if not row:
        raise HTTPException(404, f"{code} 不在持仓列表里")
    return {"code": 0, "data": dict(item=_holding_row(row), list=_holdings_view()), "meta": _meta()}


class HoldingNoteIn(BaseModel):
    text: str


@app.get("/api/holdings/{code}/notes")
def holding_notes_list(code: str):
    """个股持仓理由时间轴（多版本，独立文件不污染持仓金额真源）"""
    import holdnotes
    norm = store.norm_code(code)
    if not norm:
        raise HTTPException(400, "代码格式不对")
    return {"code": 0, "data": holdnotes.list_notes(norm), "meta": _meta()}


@app.post("/api/holdings/{code}/notes")
def holding_notes_add(code: str, body: HoldingNoteIn):
    """新增一条持仓理由（追加到时间轴末尾）"""
    import holdnotes
    norm = store.norm_code(code)
    if not norm:
        raise HTTPException(400, "代码格式不对")
    try:
        items = holdnotes.add(norm, body.text)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"code": 0, "data": items, "meta": _meta()}


@app.put("/api/holdings/{code}/notes/{note_id}")
def holding_notes_update(code: str, note_id: str, body: HoldingNoteIn):
    """编辑一条持仓理由（保留创建时间，更新修改时间）"""
    import holdnotes
    norm = store.norm_code(code)
    items = holdnotes.update(norm, note_id, body.text)
    if items is None:
        raise HTTPException(404, "找不到该条持仓理由")
    return {"code": 0, "data": items, "meta": _meta()}


@app.delete("/api/holdings/{code}/notes/{note_id}")
def holding_notes_delete(code: str, note_id: str):
    """删除一条持仓理由"""
    import holdnotes
    norm = store.norm_code(code)
    items = holdnotes.remove(norm, note_id)
    if items is None:
        raise HTTPException(404, "找不到该条持仓理由")
    return {"code": 0, "data": items, "meta": _meta()}


@app.delete("/api/holdings/{code}")
def holdings_delete(code: str):
    """从持仓列表删除：把 (现价 − 成本) × 数量 结转为已实现盈亏，累计盈亏保持不变。

    只删清单、结转台账，不动行情缓存。数量/成本缺失时只记审计条目，不影响金额。
    """
    norm = store.norm_code(code)
    row = next((r for r in _holdings_view() if r.get("code") == norm), None)
    if not row:
        raise HTTPException(404, f"{code} 不在持仓列表里")
    if not store.remove(norm):
        raise HTTPException(404, f"{code} 不在持仓列表里")
    import pnl
    as_of = row.get("as_of") or (_load("market.json") or {}).get("date")
    realized = pnl.record_realized(norm, row.get("name"), row.get("price"),
                                   row.get("cost"), row.get("quantity"), date=as_of,
                                   buy_date=row.get("added_at"), group=row.get("group"),
                                   prev_close=row.get("prev_close"))
    # 删掉持仓 = 不再跟踪这只股票：方案停用 + 专属 job 撤掉。
    # 历史期次和简报保留，随时能查，只是不再往里追加新的一期。
    tracked = bool(tracking.load(norm))
    job_removed = False
    if tracked:
        tracking.remove(norm)
        try:
            import tracking_jobs
            job_removed = tracking_jobs.remove(norm)
        except Exception as e:
            print(f"[tracking] 删持仓后撤销任务失败 {norm}: {type(e).__name__}: {e}")
    return {"code": 0,
            "data": dict(removed=norm, realized=realized,
                         tracking_stopped=tracked, job_removed=job_removed,
                         realized_total=pnl.realized_total(),
                         list=_holdings_view()),
            "meta": _meta()}


# ---------------------------------------------------------------- 个股档案
@app.get("/api/profile/{code}")
def stock_profile(code: str, refresh: int = 0):
    """基本信息 + 财务摘要 + 券商研报概述（缓存 24 小时）"""
    d = profile.profile(code, refresh=bool(refresh))
    if not d.get("basic") and not d.get("finance"):
        raise HTTPException(404, f"取不到 {code} 的档案数据")
    return {"code": 0, "data": d, "meta": _meta()}


# ---------------------------------------------------------------- 个股研究档案
# 注意：具体路径要先于 /api/research/{code} 声明，否则 status 会被当成 code 匹配。
@app.get("/api/research/status")
def research_status(code: str | None = None):
    """档案总览 / 单只生成状态（前端按需生成后轮询这里）"""
    import research
    s = research.status()
    if code:
        s["job"] = s["jobs"].get(code) or {}
        s["exists"] = os.path.exists(os.path.join(DATA_DIR, "research", f"{code}.md"))
    return {"code": 0, "data": s, "meta": _meta()}


@app.post("/api/research/{code}/refresh")
def research_refresh(code: str, force: int = 0):
    """按需生成 / 强制重建。后台线程执行，立即返回 queued。"""
    import research
    return {"code": 0, "data": research.generate_async(code, force=bool(force)),
            "meta": _meta()}


@app.get("/api/research/{code}")
def research_get(code: str):
    """读取落盘的六章档案（不联网、不调模型）"""
    import research
    return {"code": 0, "data": research.read(code), "meta": _meta()}


# ---------------------------------------------------------------- 持仓跟踪
class TrackingIn(BaseModel):
    action: str = "plan"                     # plan | activate
    plan: dict | None = None
    frequency: dict | None = None
    dimensions: list | None = None


class TrackingPatch(BaseModel):
    status: str | None = None                # active | paused | stopped
    frequency: dict | None = None


# 频率白名单：用户只能选预设档，不能塞任意 rrule/cron（否则自定义频率负担失控）。
# 与 tracking.FREQ_PRESETS 的 kind 对齐；event 由 EOD 巡检兜底，不注册 cron。
_TRACK_KINDS = {"daily", "weekly", "twice_weekly", "biweekly",
                "monthly", "yearly", "event"}


def _check_frequency(freq: dict | None) -> None:
    if not freq:
        return
    kind = str(freq.get("kind") or "").strip().lower()
    if kind and kind not in _TRACK_KINDS:
        raise HTTPException(400, f"跟踪频率只能是 {sorted(_TRACK_KINDS)} 之一")


@app.get("/api/tracking")
def tracking_list():
    """哪些持仓股已启动跟踪（持仓表用）"""
    return {"code": 0, "data": tracking.list_all(), "meta": _meta()}


@app.get("/api/tracking/{code}")
def tracking_detail(code: str):
    meta = tracking.load(code)
    periods = tracking.period_list(code)
    if not meta:
        raise HTTPException(404, f"{code} 尚未启动跟踪")
    # 环比 / 口径分段 / 健康度都在读接口现算：历史期次已落盘，改口径不能污染历史
    dec = tracking.decorate(meta, periods)
    try:
        import ai as _ai
        llm_ok = bool(_ai.config())
    except Exception:
        llm_ok = False
    job = None
    try:
        import tracking_jobs
        from scheduler.core import get_scheduler
        jd = get_scheduler().state.get_def(tracking_jobs.job_id(code))
        if jd:
            # job_defs.cron 统一存**标准 crontab 口径**（1=周一 … 5=周五），
            # 与 builtin/APScheduler 两个后端都对齐（APScheduler 侧在
            # backends.crontab_to_apscheduler 里映射）。所以这里直接用
            # scheduler.cron.next_fire 算，不要再套 APScheduler 的
            # from_crontab —— 那是 0=周一，会把「每周一 08:20」显示成周日。
            from scheduler.cron import next_fire
            nxt = next_fire(jd["cron"])
            job = {"id": jd["id"], "cron": jd["cron"],
                   "enabled": jd.get("enabled"),
                   "next": nxt.strftime("%Y-%m-%d %H:%M") if nxt else None}
    except Exception:
        pass
    return {"code": 0, "data": dict(
        meta=meta, periods=dec["periods"], cohorts=dec["cohorts"],
        since=dec["since"], cohort_count=dec["cohort_count"],
        # 后端产出通道的现场：最近一次跑了什么、模型配没配、历史诊断
        run=tracking.latest_run(code), runs=tracking.runs(code, 5), llm=llm_ok,
        job=job,
    ), "meta": _meta()}


@app.post("/api/tracking/{code}")
def tracking_post(code: str, body: TrackingIn):
    """action=plan 生成方案草案；action=activate 保存并启用"""
    prof = profile.profile(code)
    name = _resolve_name(code) or (prof.get("basic") or {}).get("name") or code
    if body.action == "plan":
        plan = tracking.build_plan(code, name, prof)
        return {"code": 0, "data": plan, "meta": _meta()}

    _check_frequency(body.frequency)
    # 多用户上限：每个用户最多跟踪 5 只（已激活的才算，停用的不占名额）。
    # 用 tracking.list_all() —— db 档下它按请求 owner 隔离，天然只数当前用户。
    active_count = sum(1 for row in (tracking.list_all() or {}).values()
                       if (row.get("status") or "active") == "active"
                       and row.get("code") != code)
    if active_count >= 5:
        raise HTTPException(400, "最多同时跟踪 5 只，请先停止其它跟踪再启动")
    plan = body.plan or tracking.build_plan(code, name, prof)
    plan.update(code=code, name=plan.get("name") or name, status="active")
    if body.frequency:
        plan["frequency"] = body.frequency
    if body.dimensions:
        plan["dimensions"] = body.dimensions
    plan.setdefault("automation", dict(id=None, state="pending_agent"))
    saved = tracking.save(plan)
    # 只有显式点「启动跟踪」才会走到 activate，这里才登记定时任务。
    # 失败不回滚方案：方案本身有效，运维能从 /api/jobs 补登记。
    try:
        import tracking_jobs
        tracking_jobs.upsert(code)
    except Exception as e:
        print(f"[tracking] 定时任务登记失败 {code}: {type(e).__name__}: {e}")
    return {"code": 0, "data": saved, "meta": _meta()}


@app.patch("/api/tracking/{code}")
def tracking_patch(code: str, body: TrackingPatch):
    meta = tracking.load(code)
    if not meta:
        raise HTTPException(404, f"{code} 尚未启动跟踪")
    if body.status:
        meta["status"] = body.status
    _check_frequency(body.frequency)
    if body.frequency:
        meta["frequency"] = body.frequency
    saved = tracking.save(meta)
    if body.frequency:
        try:
            import tracking_jobs
            tracking_jobs.upsert(code)       # 改频率要同步改专属 job 的 cron
        except Exception as e:
            print(f"[tracking] 更新定时任务失败 {code}: {type(e).__name__}: {e}")
    return {"code": 0, "data": saved, "meta": _meta()}


@app.delete("/api/tracking/{code}")
def tracking_delete(code: str):
    if not tracking.remove(code):
        raise HTTPException(404, f"{code} 尚未启动跟踪")
    stopped_job = False
    try:
        import tracking_jobs
        stopped_job = tracking_jobs.remove(code)   # 取消跟踪 = 同时撤掉定时 job
    except Exception as e:
        print(f"[tracking] 撤销定时任务失败 {code}: {type(e).__name__}: {e}")
    return {"code": 0, "data": dict(stopped=code, job_removed=stopped_job,
                                    index=tracking.list_all()), "meta": _meta()}


class BackfillIn(BaseModel):
    weeks: int = 8
    force: bool = False


@app.post("/api/tracking/{code}/backfill")
def tracking_backfill(code: str, body: BackfillIn):
    """首期回填：按方案维度补最近 N 期（只补能从历史数据算出的维度）"""
    if not tracking.load(code):
        raise HTTPException(404, f"{code} 尚未启动跟踪")
    from jobs.backfill_tracking import backfill
    made = backfill(code, body.weeks, body.force)
    return {"code": 0, "data": dict(made=made, periods=tracking.period_list(code)), "meta": _meta()}


# ---- 跟踪期：后端自己跑（不再依赖会话侧自动化） ----
_TRACK_RUNNING: dict[str, float] = {}


class RunIn(BaseModel):
    force: bool = False


@app.post("/api/tracking/{code}/run")
def tracking_run(code: str, body: RunIn | None = None):
    """手动跑一期。后台起子进程，立刻返回，结果由 /runs 轮询。

    同步跑会让浏览器等到 http 超时（一层检索就要 10~20 秒，四层跑满可能一分钟），
    所以这里只负责「点火」，进度看 runs 记录。
    """
    if not tracking.load(code):
        raise HTTPException(404, f"{code} 尚未启动跟踪")
    import subprocess
    import sys
    now = _time.time()
    last = _TRACK_RUNNING.get(code) or 0
    if now - last < 120:
        return {"code": 0, "data": dict(started=False, reason="上一次还在跑，稍等",
                                        since=int(now - last)), "meta": _meta()}
    args = [sys.executable, "-m", "jobs.tracking_review", "--code", code]
    if body and body.force:
        args.append("--force")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        subprocess.Popen(args, cwd=HERE, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        raise HTTPException(500, f"启动失败：{type(e).__name__}: {e}")
    _TRACK_RUNNING[code] = now
    return {"code": 0, "data": dict(started=True, command=" ".join(args)), "meta": _meta()}


@app.get("/api/tracking/{code}/runs")
def tracking_runs(code: str, limit: int = 8):
    if not tracking.load(code):
        raise HTTPException(404, f"{code} 尚未启动跟踪")
    return {"code": 0, "data": dict(runs=tracking.runs(code, limit),
                                    latest=tracking.latest_run(code)), "meta": _meta()}


# ---------------------------------------------------------------- 界面风格
class ThemeIn(BaseModel):
    theme: str


@app.get("/api/ui/theme")
def ui_theme_get():
    import ui_config
    return {"code": 0, "data": ui_config.describe(), "meta": _meta()}


@app.post("/api/ui/theme")
def ui_theme_set(body: ThemeIn):
    import ui_config
    try:
        t = ui_config.set_theme(body.theme)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"code": 0, "data": {"theme": t}, "meta": _meta()}


@app.get("/api/alerts")
def alerts():
    """站内提醒：自选 + 持仓 在最近 14 个自然日内触发的买卖点

    优先读 EOD 管道生成的 alerts.json（jobs.eod 产出），缺失时回退为实时计算，
    保证前端在只跑过 build_snapshot 的环境里也能出提醒。
    """
    m = _load("market.json") or {}
    if not m.get("batch_id") or m.get("date") != integrity.expected_day():
        return {"code": 0, "data": [], "meta": _meta()}
    snap = _load("alerts.json")
    if snap and snap.get("batch_id") == m["batch_id"] and isinstance(snap.get("items"), list):
        return {"code": 0, "data": snap["items"],
                "meta": dict(_meta(), generated_at=snap.get("generated_at"),
                             base_date=snap.get("base_date"))}

    watch = {r["code"] for r in (_load("watchlist.json") or [])}
    hold = {r["code"] for r in (_load("holdings.json") or [])}
    m = _load("market.json") or {}
    data_date = m.get("date") or ""
    try:
        from datetime import date as _date, timedelta as _td
        y, mo, d = (int(x) for x in data_date.split("-"))
        cutoff = (_date(y, mo, d) - _td(days=14)).isoformat()
    except Exception:
        cutoff = ""
    out = []
    for s in (_load("signals.json") or []):
        if s["code"] not in watch and s["code"] not in hold:
            continue
        if s.get("batch_id") != m["batch_id"] or integrity.lifecycle(s, data_date, cutoff) not in ("active", "sell"):
            continue
        out.append(dict(s, scope="holding" if s["code"] in hold else "watchlist"))
    out.sort(key=lambda s: s["date"], reverse=True)
    return {"code": 0, "data": out[:30], "meta": _meta()}


@app.get("/api/framework/{code}")
def framework_eval(code: str, date: str = ""):
    """买点评测：读取已落盘的定价框架 + 筹码/股东/VWAP + 风险评测结果。

    评测由 jobs/build_framework_eval.py 按需生成，落盘在
    {DATA_DIR}/reports/framework_traces/{code}_{date}.json。
    date 为空时取该标的最新一份；没跑过评测返回 exists=False，
    前端降级为「未跑评测」提示并支持手动重跑，不报错、不阻塞图表。
    """
    import glob as _glob
    base = os.path.join(DATA_DIR, "reports", "framework_traces")
    slug = safe_slug(code, "股票代码")
    day = safe_slug(date, "日期") if date else ""
    if not os.path.isdir(base):
        return {"code": 0, "data": {"exists": False, "code": code, "date": day or None,
                                    "dates": []}}

    all_files = _glob.glob(os.path.join(base, f"{slug}_*.json"))
    date_re = re.compile(r"^" + re.escape(slug) + r"_(\d{4}-\d{2}-\d{2})\.json$")
    avail_dates = sorted((m.group(1) for p in all_files
                          if (m := date_re.match(os.path.basename(p)))),
                         reverse=True)

    if day:
        p = os.path.join(base, f"{slug}_{day}.json")
        files = [p] if os.path.exists(p) else []
    else:
        files = sorted(all_files, reverse=True)
    if not files:
        return {"code": 0, "data": {"exists": False, "code": code,
                                    "date": day or None, "dates": avail_dates}}
    p = files[0]
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        d["exists"] = True
        d["dates"] = avail_dates
        d["trace_date"] = os.path.basename(p)[len(slug) + 1:-5]
        d.setdefault("eval_date", d["trace_date"])
        return {"code": 0, "data": d}
    except Exception as e:
        return {"code": 0, "data": {"exists": False, "code": code,
                                    "dates": avail_dates, "error": str(e)}}


@app.post("/api/framework/scan")
def framework_scan(source: str = "all", date: str = "", codes: str = "", limit: int = 0):
    """按需触发买点评测（单票或关注买点/异动个股）。"""
    import subprocess
    import sys
    if date:
        safe_slug(date, "日期")
    for c in [x.strip() for x in codes.split(",") if x.strip()]:
        safe_slug(c, "股票代码")
    if source not in ("all", "focus", "screener"):
        raise HTTPException(400, "source 只支持 all / focus / screener")
    limit = max(0, min(int(limit), 300))
    cmd = [sys.executable, "-m", "jobs.build_framework_eval", "--source", source]
    if limit > 0:
        cmd += ["--limit", str(limit)]
    if date:
        cmd += ["--date", date]
    if codes:
        cmd += ["--codes", codes]
    try:
        p = subprocess.run(cmd, cwd=HERE,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=1800)
        return {"code": 0, "data": {"ok": p.returncode == 0, "tail": (p.stdout or "")[-800:],
                                    "error": (p.stderr or "")[-300:]}, "meta": _meta()}
    except Exception as e:
        raise HTTPException(500, f"评测任务执行失败：{type(e).__name__}: {e}")


@app.get("/api/chart/{code}")
def chart(code: str, response: Response, refresh: int = 0, period: str = "day",
          fq: str = "qfq", live: int = 0):
    """K 线图数据。

    period=day      → 原有日线（快照缓存 / 现场生成，含阶段带、信号、枢轴）
    period=week/month/year → 本地日K聚合的多周期K（见 engines/periods.py）
    fq=qfq/bfq/hfq  → 前复权 / 不复权 / 后复权；阶段与买卖点始终按前复权计算，
                      再按日期与复权比例对齐到当前口径，只改价格与均线。
    live=1          → 仅交易时段/午休在内存叠加当日实时日K柱（不写盘、不改阶段/信号）。

    快照里已有的标的直接读文件；行业下钻点到的成分股没有预生成文件，
    这里改用公开行情接口现场抓 K 线并计算（约 0.3 秒），结果落盘缓存。
    """
    safe_slug(code, "股票代码")
    if fq not in ("qfq", "bfq", "hfq"):
        raise HTTPException(400, "fq 仅支持 qfq / bfq / hfq")
    # charts/pt*.json 每日被快照覆盖写。浏览器若启发式缓存住旧 JSON，
    # 图上仍是上一版 K 线，看起来就像「数据没更新 / 有断层」。
    response.headers["Cache-Control"] = "no-store"
    # 板块指数（pt 开头）：K 线由 EOD 从东财 BK 源补齐后写入 klines.json，
    # 再由 build_snapshot 生成 charts/pt*.json。这里优先读该缓存并正常返回，
    # 前端点板块才能出图。只有缓存确实不存在/无数据时才回落空图，
    # 避免前端拿到 null 再 .slice() 崩；绝不现场走腾讯 pt 源（只回 1 根）。
    if str(code).lower().startswith("pt"):
        try:
            sector = next((r for r in integrity.overview(SNAP)[1] if r["code"] == code
                           and r["data_status"] == "ok"), None)
            if sector and sector.get("chart_type") == "close":
                p = os.path.join(DATA_DIR, "sector_history", safe_slug(sector["as_of"]), f"{safe_slug(code)}.json")
                d = integrity.read(p, {})
                if (d.get("code") == code and d.get("dates") and d["dates"][-1] == sector["as_of"]
                        and d["close"][-1] == sector["price"]):
                    return {"code": 0, "data": _chart_with_meta(d), "meta": _meta()}
                raise ValueError("收盘序列日期或收盘价不一致")
            p = os.path.join(CHARTS, f"{safe_slug(code)}.json")
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    d = json.load(f)
                if (d and d.get("dates") and any(
                        r["code"] == code and r["data_status"] == "ok" and r["as_of"] == d["dates"][-1]
                        for r in integrity.overview(SNAP)[1])):
                    name = d.get("name")
                    if not name or name == code:
                        d["name"] = _name_of(code) or name or code
                    return {"code": 0, "data": _chart_with_meta(d), "meta": _meta()}
        except Exception:
            pass
        empty = dict(code=code, name=_name_of(code) or code,
                     dates=[], bars=[], volumes=[], pivot_line=[],
                     ma30=[], ma60=[], ma120=[], ma250=[], bands=[],
                     pivots=[], signals=[], last=None)
        return {"code": 0, "data": _chart_with_meta(empty), "meta": _meta()}
    if period != "day":
        from engines.periods import build as build_period
        d = build_period(code, period, name=_resolve_name(code) or code, fq=fq)
        if not d:
            cn = {"week": "周", "month": "月", "year": "年"}.get(period, period)
            raise HTTPException(404, (
                f"{code} 暂无可用于聚合{cn}K的日K：未纳入每日批量历史库，也没有日K图缓存，"
                "在线补历史也未成功。请先在日K视图打开一次该标的（会自动缓存），再切周期；"
                "若是新上市标的，则历史交易日确实不足。"
            ))
        return {"code": 0, "data": _chart_with_meta(d), "meta": _meta()}
    d = _chart_data(code, refresh=bool(refresh), fq=fq)
    if not d:
        raise HTTPException(404, f"无 {code} 的图表数据（该标的尚未抓取历史K线，接口也未能取到）")
    if not d.get("name") or d.get("name") == code:
        resolved = _resolve_name(code)
        if resolved and resolved != code:
            d["name"] = resolved
            _write_chart(code, d, fq)
    return {"code": 0, "data": _overlay_chart_live_bar(code, d, fq=fq, live=bool(live)), "meta": _meta()}


# ---------------------------------------------------------------- 成分股下钻
from datasource.tencent import TencentSource          # noqa: E402
from engines.stage import compute_series, STAGE_NAME    # noqa: E402
from engines.pivot import scan                         # noqa: E402
from engines.chart import chart_payload, fq_break_date  # noqa: E402

_SRC: TencentSource | None = None
_BENCH: dict[str, float] | None = None
_BENCH_DATE: str | None = None
_MEMBER_NAMES: dict[str, str] | None = None
_STOCK_NAMES: dict[str, str] | None = None


def _src() -> TencentSource:
    global _SRC
    if _SRC is None:
        _SRC = TencentSource()
    return _SRC


def _bench() -> dict[str, float]:
    """沪深300 收盘序列（按日期缓存，避免每次请求都去抓）"""
    global _BENCH, _BENCH_DATE
    today = __import__("time").strftime("%Y-%m-%d")
    if _BENCH is not None and _BENCH_DATE == today:
        return _BENCH
    rows = _src().fetch_kline(["sh000300"], limit=420).get("sh000300") or []
    _BENCH = {r["date"]: r["close"] for r in rows}
    _BENCH_DATE = today
    return _BENCH


def _all_stock_names() -> dict[str, str]:
    """全 A 股「代码→名称」表（tools/build_stock_names.py 生成），首次加载后常驻内存。"""
    global _STOCK_NAMES
    if _STOCK_NAMES is None:
        d = _load("stock_names.json") or {}
        _STOCK_NAMES = {r["code"]: r.get("name") or r["code"]
                        for r in (d.get("items") or []) if r.get("code")}
    return _STOCK_NAMES


def _name_of(code: str) -> str:
    for fn in ("watchlist.json", "holdings.json"):
        for r in (_load(fn) or []):
            if r.get("code") == code:
                return r.get("name") or code
    # 异动页下钻 / 全局搜索点进来的成分股往往不在自选与持仓快照里，
    # 以前会退化成代码显示；这里用全市场名称表兜底。
    return _all_stock_names().get(code) or code


@app.get("/api/stock/news")
def stock_news(code: str, size: int = 10):
    from datasource import evidence
    code = store.norm_code(code)
    if not re.fullmatch(r"(?:sh|sz|bj)[0-9]{6}", code):
        raise HTTPException(400, "无效股票代码")
    limit = max(1, min(30, size))
    name = _name_of(code)
    try:
        rows = evidence.news(code, name if name != code else code[2:], limit=limit)
    except Exception:
        raise HTTPException(503, "个股新闻暂不可用") from None
    items = []
    seen = set()
    for row in rows or []:
        title = str(row.get("title") or "").strip()
        if not title or title in seen:
            continue
        seen.add(title)
        url = str(row.get("url") or "").strip()
        items.append(dict(title=title, source=str(row.get("source") or "东方财富"),
                          time=str(row.get("date") or row.get("time") or ""),
                          url=url if url.startswith(("https://", "http://")) else None))
        if len(items) >= limit:
            break
    return {"code": 0, "data": {"code": code, "items": items}, "meta": _meta()}


def _resolve_name(code: str) -> str | None:
    """代码 → 中文名：先查自选/持仓快照，再查成分股索引，最后问行情接口"""
    n = _name_of(code)
    if n and n != code:
        return n
    n = _find_member_name(code)
    if n:
        return n
    try:
        q = _src().quotes([code])
        if q and q.get(code, {}).get("name"):
            return q[code]["name"]
    except Exception:
        pass
    return None


_CHART_REBUILD_COOLDOWN_LOCK = threading.Lock()
_CHART_REBUILD_COOLDOWN: dict[tuple[str, str], tuple[str, float]] = {}
_CHART_REBUILD_COOLDOWN_SEC = 300.0
_CHART_REBUILD_FAIL_COOLDOWN_SEC = 60.0


def _chart_data(code: str, refresh: bool = False, fq: str = "qfq") -> dict | None:
    """读图表缓存；缓存落后于最新交易日或缺失时现场重算"""
    try:
        safe_slug(code, "股票代码")     # 拒绝 ..、斜杠等路径穿越输入
    except ValueError:
        return None
    fq = fq if fq in ("qfq", "bfq", "hfq") else "qfq"
    expected = integrity.expected_day()
    ckey = (str(code).lower(), fq)
    p = _chart_cache_path(code, fq)
    cached: dict | None = None
    if os.path.exists(p) and not refresh:
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            d = None
        if d and d.get("dates"):
            invalid_fq = (
                d.get("fq", fq) != fq
                or (fq != "bfq" and not str(code).lower().startswith("pt")
                    and fq_break_date(d.get("dates"), d.get("bars"), code=code))
            )
            if not invalid_fq:
                d.setdefault("fq", fq)
                last_date = d["dates"][-1]
                if last_date == expected:
                    with _CHART_REBUILD_COOLDOWN_LOCK:
                        _CHART_REBUILD_COOLDOWN.pop(ckey, None)
                    if not str(code).lower().startswith("pt"):
                        _ensure_turnover(code, d, fq)
                    return d
                if last_date < expected:
                    cached = d
                    with _CHART_REBUILD_COOLDOWN_LOCK:
                        cd = _CHART_REBUILD_COOLDOWN.get(ckey)
                    if cd and cd[0] == expected and _time.monotonic() < cd[1]:
                        if not str(code).lower().startswith("pt"):
                            _ensure_turnover(code, d, fq)
                        return d
    rebuilt = _build_chart(code, fq=fq)
    now_mono = _time.monotonic()
    if rebuilt:
        rebuilt_last = (rebuilt.get("dates") or [""])[-1]
        with _CHART_REBUILD_COOLDOWN_LOCK:
            if rebuilt_last == expected:
                _CHART_REBUILD_COOLDOWN.pop(ckey, None)
            else:
                _CHART_REBUILD_COOLDOWN[ckey] = (expected, now_mono + _CHART_REBUILD_COOLDOWN_SEC)
        return rebuilt
    if cached is not None:
        with _CHART_REBUILD_COOLDOWN_LOCK:
            _CHART_REBUILD_COOLDOWN[ckey] = (expected, now_mono + _CHART_REBUILD_FAIL_COOLDOWN_SEC)
        return cached
    return None


def _holding_row(item: dict, track_idx: dict | None = None) -> dict:
    """清单条目 + 图表缓存 → 前端要的持仓行"""
    code = item["code"]
    name = item.get("name") or ""
    cost, qty = item.get("cost"), item.get("quantity")
    row = dict(code=code, name=name or code, cost=cost, quantity=qty,
               added_at=item.get("added_at"), note=item.get("note"),
               group=item.get("group"),   # 分组：空 = 未分组，统计时统一落「未分组」
               as_of=None,          # 该股行情所属交易日，由下方 K 线缓存回填
               price=None, chg=None, sub=None, stage=None, stage_name=None,
               sub_confirmed=None, dist52=None, rs60=None, pivot=None, stop=None,
               last_signal=None, has_chart=False, pnl=None, market_value=None,
               tracking=(track_idx or {}).get(code))
    ch = _chart_data(code)
    sector, sub_sector = tracking.sector_of(code)
    row["sector"] = sector
    if not ch:
        return row
    l = ch["last"]
    bars = ch.get("bars") or []
    prev = bars[-2][1] if len(bars) >= 2 else None
    sig = (ch.get("signals") or [None])[-1]
    pivots = ch.get("pivots") or []
    row.update(
        name=(name if name and name != code else (ch.get("name") or code)),
        as_of=(ch.get("dates") or [None])[-1],   # 这根 K 线的交易日，盈亏基准日用它
        price=l["close"], prev_close=prev,
        chg=(round((l["close"] / prev - 1) * 100, 2) if prev else None),
        sub=l["sub"], stage=l["stage"], stage_name=STAGE_NAME.get(l["stage"]),
        sub_confirmed=l["confirmed"], dist52=l["dist52"], rs60=l["rs60"],
        pivot=(pivots[-1]["price"] if pivots else None),
        stop=(sig.get("stop") if sig else None),
        last_signal=sig, has_chart=True,
        pnl=(round((l["close"] / cost - 1) * 100, 2) if cost else None),
        market_value=(round(l["close"] * qty, 2) if qty else None),
    )
    return row


_LIVE_QUOTE_LOCK = threading.Lock()
_LIVE_QUOTE_CACHE: dict[str, tuple[float, dict, str, bool]] = {}
_LIVE_QUOTE_FAIL_UNTIL = 0.0
_LIVE_QUOTE_STALE_RETRY_SEC = 10.0
_CN_TZ = timezone(timedelta(hours=8))


def _live_quote_ttl(now_cn: datetime | None = None) -> float:
    n = _cn_now(now_cn)
    mins = n.hour * 60 + n.minute
    if n.weekday() < 5 and (9 * 60 + 15) <= mins <= (15 * 60 + 15):
        return 10.0
    return 180.0


def _fetch_live_quotes(codes: list[str], *, now: datetime | None = None) -> dict[str, dict]:
    """批量拉取腾讯实时快照（带短 TTL 缓存与失败退避，同花顺兜底）；失败静默降级。"""
    global _LIVE_QUOTE_FAIL_UNTIL
    if (os.environ.get("ASTOCK_LIVE_OVERLAY") or "1").strip().lower() in ("0", "false", "no", "off"):
        return {}
    syms = list(dict.fromkeys(str(c).lower() for c in codes if c))
    if not syms:
        return {}
    from scheduler.calendar import session_state
    now_cn = _cn_now(now)
    session = session_state(now_cn)
    now_mono = _time.monotonic()
    ttl = _live_quote_ttl(now_cn)
    result: dict[str, dict] = {}
    missing: list[str] = []
    with _LIVE_QUOTE_LOCK:
        for s in syms:
            entry = _LIVE_QUOTE_CACHE.get(s)
            if entry and now_mono < entry[0] and entry[2] == session:
                if not entry[3] or _is_session_quote_usable(entry[1], now_cn, session):
                    result[s] = entry[1]
                    continue
            missing.append(s)
        if not missing or now_mono < _LIVE_QUOTE_FAIL_UNTIL:
            return result
        fetched: dict[str, dict] = {}
        try:
            from datasource.tencent import TencentSource
            raw_tx = TencentSource().snapshots(missing) or {}
            for k, v in raw_tx.items():
                if isinstance(v, dict):
                    kl = str(k).lower()
                    fetched[kl] = dict(v, source="tencent") if not v.get("source") else v
        except Exception as e:
            print(f"[live-overlay] 腾讯实时快照失败：{type(e).__name__}: {e}")
        still_missing = [
            s for s in missing
            if not _is_session_quote_usable(fetched.get(s), now_cn, session) and not s.startswith("pt")
        ]
        if still_missing:
            try:
                from datasource import hithink
                if hithink.available():
                    fb = hithink.snapshots(still_missing) or {}
                    for k, v in fb.items():
                        if not (isinstance(v, dict) and integrity.positive(v.get("price"))):
                            continue
                        kl = str(k).lower()
                        cand = dict(v, source="hithink") if not v.get("source") else v
                        if _is_session_quote_usable(cand, now_cn, session) or _quote_is_newer(cand, fetched.get(kl)):
                            fetched[kl] = cand
            except Exception:
                pass
        stamp = _time.monotonic()
        if fetched:
            for k, v in fetched.items():
                if isinstance(v, dict) and integrity.positive(v.get("price")):
                    kl = k.lower()
                    usable = _is_session_quote_usable(v, now_cn, session)
                    expire_at = stamp + (ttl if usable else min(ttl, _LIVE_QUOTE_STALE_RETRY_SEC))
                    _LIVE_QUOTE_CACHE[kl] = (expire_at, v, session, usable)
                    result[kl] = v
        else:
            _LIVE_QUOTE_FAIL_UNTIL = stamp + 10.0
    return result


def _cn_now(now: datetime | None = None) -> datetime:
    n = now if now is not None else datetime.now(_CN_TZ)
    return n.replace(tzinfo=_CN_TZ) if n.tzinfo is None else n.astimezone(_CN_TZ)


def _can_overlay_chart_live(now: datetime | None = None, session: str | None = None) -> bool:
    from scheduler.calendar import session_state
    now_cn = _cn_now(now)
    st = session if session is not None else session_state(now_cn)
    return st in ("盘中", "午休") and now_cn.hour < 15


def _parse_quote_tick(quote: dict, now: datetime) -> datetime | None:
    if not isinstance(quote, dict):
        return None
    try:
        raw = quote.get("quote_time")
        if raw:
            if not isinstance(raw, str) or len(raw) != 14 or not raw.isdigit():
                return None
            tick = datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=_CN_TZ)
        elif quote.get("timestamp") is not None:
            tick = datetime.fromtimestamp(float(quote["timestamp"]) / 1000, _CN_TZ)
        else:
            return None
        now_cn = _cn_now(now)
        if tick.date() != now_cn.date():
            return None
        return tick
    except (AttributeError, KeyError, ValueError, TypeError, OSError, OverflowError):
        return None


def _pad_series(seq: Any, target_len: int, fill: Any) -> list[Any]:
    lst = list(seq) if isinstance(seq, list) else []
    if len(lst) < target_len:
        lst.extend([fill] * (target_len - len(lst)))
    elif len(lst) > target_len:
        lst = lst[:target_len]
    return lst


def _chart_with_meta(d: dict, now: datetime | None = None) -> dict:
    from scheduler.calendar import session_state
    now_cn = _cn_now(now)
    session = session_state(now_cn)
    return {
        **d,
        "is_live": False,
        "live_bar": None,
        "session_state": session,
        "trading_hours": (session == "盘中" and now_cn.hour < 15),
    }


def _overlay_chart_live_bar(code: str, d: dict, *, fq: str = "qfq",
                            live: bool = False, now: datetime | None = None) -> dict:
    """在内存浅拷贝上叠加当日盘中实时日 K 柱；绝不落盘、不改阶段与买卖点。"""
    from scheduler.calendar import session_state
    now_cn = _cn_now(now)
    session = session_state(now_cn)
    trading_hours = (session == "盘中" and now_cn.hour < 15)
    base = {
        **d,
        "is_live": False,
        "live_bar": None,
        "session_state": session,
        "trading_hours": trading_hours,
    }
    if not live or fq == "hfq" or str(code).lower().startswith("pt"):
        return base
    if not _can_overlay_chart_live(now_cn, session=session):
        return base
    today = now_cn.date().isoformat()
    prev_day = _prev_trade_day_iso(now_cn)
    dates = d.get("dates") or []
    bars = d.get("bars") or []
    if not dates or len(dates) != len(bars) or dates[-1] != prev_day:
        return base
    try:
        quotes = _fetch_live_quotes([code]) or {}
    except Exception:
        return base
    sym = str(code).lower()
    q = quotes.get(sym) or quotes.get(code)
    if not isinstance(q, dict):
        return base
    if session == "盘中":
        q = integrity.fresh_quotes({sym: q}, now_cn).get(sym)
        if not q:
            return base
        tick = _parse_quote_tick(q, now_cn)
        if tick is None:
            return base
    else:
        if q.get("quote_date") != today or not integrity.positive(q.get("price")):
            return base
        tick = _parse_quote_tick(q, now_cn)
        if tick is None or tick.date() != now_cn.date():
            return base
        if tick.time() < dtime(11, 25) or (now_cn - tick).total_seconds() < -5:
            return base
    op, close, low, high = q.get("open"), q.get("price"), q.get("low"), q.get("high")
    if not all(integrity.positive(v) for v in (op, close, low, high)):
        return base
    op_f, close_f, low_f, high_f = float(op), float(close), float(low), float(high)
    if not (low_f <= min(op_f, close_f) <= max(op_f, close_f) <= high_f):
        return base
    raw_vol = q.get("volume")
    vol = (round(float(raw_vol), 2)
           if (type(raw_vol) in (int, float) and math.isfinite(raw_vol) and raw_vol >= 0)
           else 0)
    raw_tr = q.get("turnover")
    turnover_val = (round(float(raw_tr), 2)
                    if (type(raw_tr) in (int, float) and math.isfinite(raw_tr) and raw_tr >= 0)
                    else None)
    raw_prev = q.get("prev")
    if integrity.positive(raw_prev):
        prev_close = round(float(raw_prev), 2)
    elif bars:
        prev_close = bars[-1][1]
    else:
        prev_close = None
    raw_chg = q.get("chg")
    if type(raw_chg) in (int, float) and math.isfinite(raw_chg):
        chg = round(float(raw_chg), 2)
    elif prev_close and prev_close > 0:
        chg = round((close_f / prev_close - 1.0) * 100.0, 2)
    else:
        chg = None
    raw_qt = q.get("quote_time")
    if isinstance(raw_qt, str) and len(raw_qt) == 14 and raw_qt.isdigit():
        quote_time = raw_qt
    else:
        quote_time = tick.strftime("%Y%m%d%H%M%S")
    source = q.get("source") or "tencent"

    op_r, close_r, low_r, high_r = round(op_f, 2), round(close_f, 2), round(low_f, 2), round(high_f, 2)
    base_len = len(dates)
    new_dates = [*dates, today]
    new_bars = [*bars, [op_r, close_r, low_r, high_r]]
    new_volumes = [*_pad_series(d.get("volumes"), base_len, 0), vol]
    new_turnover = [*_pad_series(d.get("turnover"), base_len, None), turnover_val]
    closes = [float(b[1]) for b in new_bars]
    new_pivot_val = round(max(closes[-61:-1]), 2) if len(closes) > 60 else None
    new_pivot_line = [*_pad_series(d.get("pivot_line"), base_len, None), new_pivot_val]
    ma_updates: dict[str, list[Any]] = {}
    for key, window in (("ma30", 30), ("ma60", 60), ("ma120", 120), ("ma250", 250)):
        ma_val = round(sum(closes[-window:]) / window, 2) if len(closes) >= window else None
        ma_updates[key] = [*_pad_series(d.get(key), base_len, None), ma_val]

    live_bar = {
        "date": today,
        "open": op_r,
        "close": close_r,
        "low": low_r,
        "high": high_r,
        "volume": vol,
        "turnover": turnover_val,
        "prev_close": prev_close,
        "chg": chg,
        "quote_time": quote_time,
        "source": source,
    }
    return {
        **base,
        "dates": new_dates,
        "bars": new_bars,
        "volumes": new_volumes,
        "turnover": new_turnover,
        "pivot_line": new_pivot_line,
        **ma_updates,
        "is_live": True,
        "live_bar": live_bar,
    }


def _select_session_live_quote(
    q: dict | None,
    now_cn: datetime,
    *,
    session: str,
    base_date: str = "",
) -> tuple[dict, datetime] | None:
    """按交易时段校验单条实时盘口：覆盖盘中、午休及当日收盘后 EOD 产出前窗口。"""
    if not isinstance(q, dict) or not integrity.positive(q.get("price")):
        return None
    today = now_cn.date().isoformat()
    if str(q.get("quote_date") or "")[:10] != today:
        return None
    tick = _parse_quote_tick(q, now_cn)
    if tick is None or tick.date() != now_cn.date():
        return None
    age = (now_cn - tick).total_seconds()
    if age < -5:
        return None
    if session == "盘中":
        if age <= 120:
            return q, tick
        # 13:00 午后刚开盘首笔快照尚未推送前，允许短暂沿用早盘收盘盘口避免闪回昨收
        if dtime(13, 0) <= now_cn.time() < dtime(13, 1) and tick.time() >= dtime(11, 25):
            return q, tick
        return None
    if session == "午休":
        return (q, tick) if tick.time() >= dtime(11, 25) else None
    if session == "盘后":
        if base_date and base_date >= today:
            return None
        return (q, tick) if tick.time() >= dtime(14, 55) else None
    return None


def _is_session_quote_usable(q: dict | None, now_cn: datetime, session: str) -> bool:
    if not isinstance(q, dict) or not integrity.positive(q.get("price")):
        return False
    if session in ("盘中", "午休", "盘后"):
        return _select_session_live_quote(q, now_cn, session=session) is not None
    return True


def _quote_recency_key(q: dict | None) -> tuple[str, str]:
    if not isinstance(q, dict):
        return ("", "")
    qdate = str(q.get("quote_date") or "")[:10]
    raw_qt = q.get("quote_time")
    if isinstance(raw_qt, str) and len(raw_qt) == 14 and raw_qt.isdigit():
        return (qdate or f"{raw_qt[:4]}-{raw_qt[4:6]}-{raw_qt[6:8]}", raw_qt)
    ts = q.get("timestamp")
    if ts is not None:
        try:
            dt = datetime.fromtimestamp(float(ts) / 1000.0, _CN_TZ)
            return (qdate or dt.date().isoformat(), dt.strftime("%Y%m%d%H%M%S"))
        except (TypeError, ValueError, OSError, OverflowError):
            pass
    return (qdate, "")


def _quote_is_newer(cand: dict, cur: dict | None) -> bool:
    if not isinstance(cur, dict) or not integrity.positive(cur.get("price")):
        return True
    return _quote_recency_key(cand) > _quote_recency_key(cur)


def _prev_trade_day_iso(now_cn: datetime) -> str:
    try:
        from scheduler.calendar import prev_trading_day
        return prev_trading_day(now_cn.date()).isoformat()
    except Exception:
        return integrity.expected_day(now_cn)


def _overlay_market_live_indices(data: dict, *, now: datetime | None = None) -> None:
    """在内存副本上为 /api/market 的四大指数叠加当日实时盘口，不落盘、不改日线阶段。"""
    if not isinstance(data, dict):
        return
    from scheduler.calendar import session_state
    now_cn = _cn_now(now)
    session = session_state(now_cn)
    today = now_cn.date().isoformat()
    data["session_state"] = session
    data["indices_live"] = False
    indices = data.get("indices")
    if not isinstance(indices, list) or not indices:
        return
    if session not in ("盘中", "午休", "盘后"):
        return
    snap_date = str(data.get("date") or "")[:10]
    if session == "盘后" and snap_date and snap_date >= today:
        return
    codes = [
        str(r.get("code") or "").lower()
        for r in indices
        if isinstance(r, dict) and r.get("code") and not r.get("no_data")
    ]
    if not codes:
        return
    raw_quotes = _fetch_live_quotes(codes)
    if not raw_quotes:
        return
    prev_day = _prev_trade_day_iso(now_cn)
    updated: list[dict] = []
    latest_tick: datetime | None = None
    hit_any = False
    for item in indices:
        if not isinstance(item, dict):
            updated.append(item)
            continue
        r = dict(item)
        code = str(r.get("code") or "").lower()
        matched = (
            None
            if r.get("no_data") or not code
            else _select_session_live_quote(
                raw_quotes.get(code), now_cn, session=session, base_date=snap_date
            )
        )
        if not matched:
            updated.append(r)
            continue
        q, tick = matched
        price_raw = float(q["price"])
        price = round(price_raw, 2)
        last_close = r.get("price")
        try:
            prev = float(q.get("prev")) if q.get("prev") is not None else 0.0
        except (TypeError, ValueError):
            prev = 0.0
        prev_close = None
        chg = None
        if prev > 0 and math.isfinite(prev):
            prev_close = round(prev, 2)
            chg = round((price_raw / prev - 1.0) * 100.0, 2)
        else:
            if snap_date == prev_day and integrity.positive(last_close):
                prev_close = round(float(last_close), 2)
                chg = round((price_raw / float(last_close) - 1.0) * 100.0, 2)
            elif q.get("chg") is not None:
                try:
                    c_val = float(q["chg"])
                    if math.isfinite(c_val):
                        chg = round(c_val, 2)
                except (TypeError, ValueError):
                    pass
        r["price"] = price
        if snap_date != today:
            r["prev_close"] = prev_close
            r["chg"] = chg
        else:
            if prev_close is not None:
                r["prev_close"] = prev_close
            elif integrity.positive(r.get("prev_close")) and chg is None:
                chg = round((price_raw / float(r["prev_close"]) - 1.0) * 100.0, 2)
            if chg is not None:
                r["chg"] = chg
        r["is_live"] = True
        r["quote_date"] = today
        r["quote_time"] = tick.strftime("%H:%M")
        r["quote_at"] = tick.strftime("%Y%m%d%H%M%S")
        hit_any = True
        if latest_tick is None or tick > latest_tick:
            latest_tick = tick
        updated.append(r)
    if hit_any:
        data["indices"] = updated
        data["indices_live"] = True
        data["indices_quote_date"] = today
        if latest_tick is not None:
            data["indices_quote_time"] = latest_tick.strftime("%H:%M")


def _overlay_live_quotes(rows: list[dict], *, is_holding: bool, now: datetime | None = None) -> None:
    """用最新实时盘口覆盖日线缓存价，保证盘中、午休及当日 EOD 前持仓/自选与盈亏实时更新。"""
    if not rows:
        return
    from scheduler.calendar import session_state
    now_cn = _cn_now(now)
    session = session_state(now_cn)
    if session not in ("盘中", "午休", "盘后"):
        return
    today = now_cn.date().isoformat()
    codes = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("code"):
            continue
        cur_date = str(r.get("as_of") or "")[:10]
        if session == "盘后" and cur_date and cur_date >= today:
            continue
        codes.append(r["code"])
    if not codes:
        return
    raw_quotes = _fetch_live_quotes(codes)
    if not raw_quotes:
        return
    prev_day = _prev_trade_day_iso(now_cn)
    for r in rows:
        if not isinstance(r, dict):
            continue
        code = str(r.get("code") or "").lower()
        cur_date = str(r.get("as_of") or "")[:10]
        matched = _select_session_live_quote(
            raw_quotes.get(code), now_cn, session=session, base_date=cur_date
        )
        if not matched:
            continue
        q, tick = matched
        try:
            price = float(q.get("price"))
        except (TypeError, ValueError):
            continue
        if not (price > 0 and price == price):
            continue
        qdate = str(q.get("quote_date") or "")[:10]
        if qdate and cur_date and qdate < cur_date:
            continue
        last_close = r.get("price")
        r["price"] = price
        try:
            prev = float(q.get("prev")) if q.get("prev") is not None else 0.0
        except (TypeError, ValueError):
            prev = 0.0
        if qdate != cur_date:
            r["prev_close"] = last_close if cur_date == prev_day else None
            r["chg"] = None
        if prev > 0 and prev == prev:
            r["prev_close"] = prev
            r["chg"] = round((price / prev - 1.0) * 100.0, 2)
        elif q.get("chg") is not None:
            r["chg"] = q.get("chg")
        elif r.get("prev_close") and integrity.positive(r.get("prev_close")):
            r["chg"] = round((price / float(r["prev_close"]) - 1.0) * 100.0, 2)
        if qdate:
            r["as_of"] = qdate
        r["is_live"] = True
        r["quote_time"] = tick.strftime("%H:%M")
        if is_holding:
            cost = r.get("cost")
            qty = r.get("quantity")
            if cost is not None:
                try:
                    c_val = float(cost)
                    if c_val > 0:
                        r["pnl"] = round((price / c_val - 1.0) * 100.0, 2)
                except (TypeError, ValueError):
                    pass
            if qty is not None:
                try:
                    q_val = float(qty)
                    if q_val >= 0:
                        r["market_value"] = round(price * q_val, 2)
                except (TypeError, ValueError):
                    pass
            sd = r.get("stop_dyn")
            if isinstance(sd, dict) and sd.get("stop"):
                try:
                    sp = float(sd["stop"])
                    sd_copy = dict(sd)
                    sd_copy["close"] = price
                    from stops import risk
                    sd_copy["status"], sd_copy["distance_pct"] = risk(price, sp)
                    r["stop_dyn"] = sd_copy
                except (TypeError, ValueError):
                    pass


def _holdings_view() -> list[dict]:
    """整个持仓列表的视图，保持用户在清单里的顺序"""
    try:
        tracking._reindex()   # 自动化任务直接写盘不触发索引，这里每次刷新保证期数/判定同步
    except Exception:
        pass
    idx = tracking.list_all()
    rows = [_holding_row(item, idx) for item in store.load()]
    # ---- 动态止损合并（每日收盘重算；数据过期时懒更新）----
    try:
        import stops as stops_mod
        td = (_load("market.json") or {}).get("date")
        sd = stops_mod.load(current_trade_date=td)
        for r in rows:
            item = sd.get("items", {}).get(r["code"])
            if str(r.get("added_at") or "")[:10] == integrity.today() and td != integrity.today():
                item = stops_mod.entry_stop(r, integrity.today())
            elif sd.get("date") != integrity.expected_day():
                item = stops_mod.compute_one(r["code"], r, None)
            if item:
                r["stop_dyn"] = item
                r["stop_history"] = (sd.get("history") or {}).get(r["code"]) or []
    except Exception as e:
        print(f"[holdings] 止损合并失败：{type(e).__name__}: {e}")
    _overlay_live_quotes(rows, is_holding=True)
    return rows


def _attach_turnover(code: str, bars: list[dict]) -> None:
    """给现场抓来的日 K 补换手率；失败静默，绝不影响出图。"""
    try:
        from jobs.backfill_turnover import fill_bars
        fill_bars(code, bars)
    except Exception:
        pass


_TURNOVER_TRY: dict[str, float] = {}       # code → 上次尝试时间戳（失败也记，防反复撞东财）
_TURNOVER_COOLDOWN = 600                   # 秒


def _chart_cache_path(code: str, fq: str = "qfq") -> str:
    """按复权口径隔离图缓存；qfq 沿用旧文件名以兼容存量。"""
    return os.path.join(CHARTS, f"{safe_slug(code)}.json" if fq == "qfq"
                        else f"{safe_slug(code)}_{fq}.json")


def _write_chart(code: str, d: dict, fq: str = "qfq") -> None:
    """原子写回图表缓存（失败静默：缓存写不进去不该影响这次出图）。"""
    try:
        os.makedirs(CHARTS, exist_ok=True)
        p = _chart_cache_path(code, fq)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, p)
    except Exception as e:
        print(f"[chart] {code} 缓存写回失败：{type(e).__name__}: {e}")


def _has_turnover(d: dict) -> bool:
    """缓存里的换手率是否可用：长度对齐 + 最近 5 根有值。"""
    dates = d.get("dates") or []
    tr = d.get("turnover") or []
    if not dates or len(tr) != len(dates):
        return False
    return any(x is not None for x in tr[-5:])


def _ensure_turnover(code: str, d: dict, fq: str = "qfq") -> None:
    """缓存 payload 缺换手率时自愈一次，补到就写回缓存。

    turnover 字段是后加的，早期生成的 charts/*.json 没有这一项，
    前端 tooltip 于是整块不显示「换手」。这里按 dates/bars 反解出日 K，
    交给 backfill_turnover.fill_bars 取东财 f61（只填空缺），成功后
    补进 payload 并原子写回缓存，下次直接命中，不再请求。

    失败静默且带 10 分钟冷却：换手率是增强项，绝不能拖慢或打断出图；
    指数/板块（pt、sh000、sz399）由 fill_bars 内部直接跳过。
    """
    if _has_turnover(d):
        return
    now = _time.time()
    key = f"{code}:{fq}"
    if now - _TURNOVER_TRY.get(key, 0) < _TURNOVER_COOLDOWN:
        return
    _TURNOVER_TRY[key] = now
    dates = d.get("dates") or []
    bars = d.get("bars") or []
    vols = d.get("volumes") or []
    old = d.get("turnover") or []
    rows = []
    for i, dt in enumerate(dates):
        if i >= len(bars):
            break
        b = bars[i]
        if not isinstance(b, (list, tuple)) or len(b) < 4:
            continue
        rows.append({"date": dt, "open": b[0], "close": b[1], "low": b[2], "high": b[3],
                     "volume": vols[i] if i < len(vols) else 0,
                     "turnover": old[i] if i < len(old) else None})
    if not rows:
        return
    try:
        from jobs.backfill_turnover import fill_bars
        added = fill_bars(code, rows, days=max(260, len(rows)))
    except Exception:
        return
    if not added:
        return
    m = {r["date"]: r.get("turnover") for r in rows}
    d["turnover"] = [m.get(dt) if m.get(dt) is not None
                     else (old[i] if i < len(old) else None)
                     for i, dt in enumerate(dates)]
    _write_chart(code, d, fq)
    print(f"[chart] {code}:{fq} 补换手率 {added} 根")


def _align_fq_signals(qrows, qseries, qpivots, qsigs, rows):
    """把前复权算出的阶段/信号按日期对齐到指定复权口径（显示与计算解耦）。

    判定始终用前复权，切换复权只调整图上价格与均线：同日价格按复权因子成比例
    缩放，因此阶段带、买卖点日期与档位完全不变。
    """
    qmap = {r["date"]: r["close"] for r in qrows}
    ratio = {r["date"]: r["close"] / qmap[r["date"]]
             for r in rows if r["date"] in qmap and qmap[r["date"]]}
    if not ratio or not qseries or qseries[-1]["date"] != rows[-1]["date"]:
        return None

    def scale(obj, keys):
        k = ratio.get(obj.get("date"))
        if not k:
            return None
        out = dict(obj)
        for key in keys:
            if out.get(key) is not None:
                out[key] = round(float(out[key]) * k, 2)
        return out

    series = []
    for x in qseries:
        y = scale(x, ("close", "ma30", "ma60", "ma120", "ma250"))
        if y:
            series.append(y)
    pivots = [y for p in qpivots if (y := scale(p, ("price", "atr20", "stop")))]
    sigs = [y for s in qsigs if (y := scale(s, ("pivot", "price", "atr20", "stop")))]
    return (series, pivots, sigs) if series else None


def _short_history_series(qrows: list[dict], bench_by_date: dict[str, float] | list[dict]) -> list[dict]:
    """不足 275 根日线（无法成形 MA250）时的降级图表序列（保留可用的 MA30/60/120）。"""
    if isinstance(bench_by_date, list):
        bench_map = {
            b["date"]: b["close"]
            for b in bench_by_date
            if isinstance(b, dict) and b.get("date") and b.get("close")
        }
    elif isinstance(bench_by_date, dict):
        bench_map = bench_by_date
    else:
        bench_map = {}
    closes = [float(r["close"]) for r in qrows]
    out = []
    for i, r in enumerate(qrows):
        p = closes[i]
        ma30 = round(sum(closes[i - 29:i + 1]) / 30, 2) if i + 1 >= 30 else None
        ma60 = round(sum(closes[i - 59:i + 1]) / 60, 2) if i + 1 >= 60 else None
        ma120 = round(sum(closes[i - 119:i + 1]) / 120, 2) if i + 1 >= 120 else None
        dev30 = round((p / ma30 - 1) * 100, 1) if ma30 else None
        chg60 = (p / closes[i - 60] - 1) * 100 if i >= 60 else None
        b0 = bench_map.get(r["date"])
        b60 = bench_map.get(qrows[i - 60]["date"]) if i >= 60 else None
        rs60 = round(chg60 - ((b0 / b60 - 1) * 100), 1) if (chg60 is not None and b0 and b60) else None
        hi52 = max(closes[max(0, i - 249):i + 1])
        dist52 = round((p / hi52 - 1) * 100, 1) if hi52 else None
        out.append(dict(
            date=r["date"], close=round(p, 2), volume=r.get("volume", 0),
            ma30=ma30, ma60=ma60, ma120=ma120, ma250=None,
            slope_5w=None, dev30=dev30, dev250=None,
            rs60=rs60, dist52=dist52, sub="数据积累中", stage=None,
        ))
    return out


def _fetch_clean_bars_for_chart(code: str, fq: str, src) -> tuple[list[dict], str]:
    """取 K 线并保留 10~59 根短历史新股的同源数据，避免 clean_fq_bars 因 <60 误判为断层。"""
    from datasource.base import clean_fq_bars, normalize_nodes

    def _call(codes, limit=420, fq="qfq"):
        try:
            return src.fetch_kline(codes, limit=limit, fq=fq)
        except TypeError:
            if fq != "qfq":
                raise
            return src.fetch_kline(codes, limit=limit)

    try:
        raw_map = _call([code], limit=420, fq=fq)
    except Exception:
        return clean_fq_bars(code, 420, src.fetch_kline, fq=fq, verbose=True)

    primary = normalize_nodes((raw_map or {}).get(code) or [])
    if 10 <= len(primary) < 60:
        if fq == "bfq":
            return primary, "primary"
        dates = [b["date"] for b in primary]
        rows = [[b.get("open"), b.get("close"), b.get("low"), b.get("high")] for b in primary]
        if not fq_break_date(dates, rows, code=code):
            return primary, "primary"
    return clean_fq_bars(code, 420, lambda *a, **kw: raw_map, fq=fq, verbose=True)


def _build_chart(code: str, fq: str = "qfq") -> dict | None:
    """现场抓 K 线 → 补换手率 → 算阶段 → 产出图表 payload，并写缓存"""
    try:
        safe_slug(code, "股票代码")     # 写缓存文件名同样要过穿越校验
        fq = fq if fq in ("qfq", "bfq", "hfq") else "qfq"
        src = _src()
        bars, qsrc = _fetch_clean_bars_for_chart(code, fq, src)
        if not bars or qsrc == "unclean":
            return None
        closed = integrity.expected_day()
        bars = [bar for bar in bars if bar["date"] <= closed]
        if not bars:
            return None
        _attach_turnover(code, bars)
        rows = bars
        bench = _bench()
        if isinstance(bench, list):
            bench = {b["date"]: b["close"] for b in bench if isinstance(b, dict) and b.get("date") and b.get("close")}
        if fq == "qfq":
            qrows = rows
        else:
            qrows, qsrc0 = _fetch_clean_bars_for_chart(code, "qfq", src)
            qrows = [bar for bar in qrows if bar["date"] <= closed]
            if not qrows or qsrc0 == "unclean":
                return None
        qseries = compute_series(qrows, bench, keep=len(qrows))
        if not qseries:
            if len(qrows) < 10:
                return None
            qseries = _short_history_series(qrows, bench)
            qpivots, qsigs = [], []
        else:
            qpivots, qsigs = scan(qrows, qseries)
        if fq == "qfq":
            series, pivots, sigs = qseries, qpivots, qsigs
        else:
            aligned = _align_fq_signals(qrows, qseries, qpivots, qsigs, rows)
            if not aligned:
                return None
            series, pivots, sigs = aligned
        name = _name_of(code)
        if name == code:
            # 从成分股快照里补名字（一次扫描所有行业索引太重，只查已缓存的行业文件）
            name = _find_member_name(code) or code
        d = chart_payload(code, name, rows, series, pivots, sigs)
        d["fq"] = fq
        _write_chart(code, d, fq)
        return d
    except Exception as e:  # 网络异常不应该把整个接口打成 500
        print(f"[chart] {code}:{fq} 现场生成失败：{e}")
        return None


def _find_member_name(code: str) -> str | None:
    """在已生成的成分股快照里查中文名（首次调用建一次全局索引，之后 O(1)）"""
    global _MEMBER_NAMES
    if _MEMBER_NAMES is None:
        _MEMBER_NAMES = {}
        if os.path.isdir(MEMBERS):
            for fn in os.listdir(MEMBERS):
                if not fn.endswith(".json") or fn.startswith("_"):
                    continue
                try:
                    with open(os.path.join(MEMBERS, fn), encoding="utf-8") as f:
                        d = json.load(f)
                except Exception:
                    continue
                for m in d.get("members", []):
                    if m.get("code"):
                        _MEMBER_NAMES.setdefault(m["code"], m.get("name"))
    return _MEMBER_NAMES.get(code)


def _load_members(code: str) -> dict | None:
    try:
        safe_slug(code, "板块代码")
    except ValueError:
        return None
    p = os.path.join(MEMBERS, f"{code}.json")
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _build_members(code: str) -> dict | None:
    """该行业还没有快照时现场生成（约 2 秒：取成分股 + 并发抓 K 线 + 算阶段）"""
    try:
        safe_slug(code, "板块代码")
    except ValueError:
        return None
    sectors = {s["code"]: s for s in (_load("sectors.json") or [])}
    meta = sectors.get(code)
    if not meta:
        return None
    try:
        from jobs.fetch_members import build_sector
        return build_sector(code, meta, _src(), _bench())
    except Exception as e:
        print(f"[members] {code} 现场生成失败：{e}")
        return None


def _live_calibrate_members(data: dict) -> dict:
    """成分股价格类字段用实时快照校准（阶段/RS60 等指标口径仍为快照 as_of 日）。

    成员快照是每天一次的全量计算（约 6 分钟），盘中不会重跑；但现价/涨跌/
    距52周高可以直接从实时快照覆盖，成本是每 60 只一次请求。
    """
    rows = data.get("members") or []
    if not rows:
        return data
    from scheduler.calendar import session_state
    if session_state() != "盘中":
        return data
    try:
        snaps = integrity.fresh_quotes(_src().snapshots([r.get("code") for r in rows]), datetime.now(_CN_TZ))
    except Exception as e:
        print(f"[members] 实时校准失败：{e}")
        return data
    n = 0
    qdate = None
    for r in rows:
        q = snaps.get(r.get("code"))
        if (not q or q.get("price") is None
                or q.get("quote_date") != integrity.today()):
            continue
        r["price"] = r["close"] = q["price"]
        r["chg"] = q.get("chg")
        h52 = q.get("high52")
        if h52:
            try:
                r["dist52"] = round((q["price"] / h52 - 1) * 100, 1)
            except Exception:
                pass
        if q.get("quote_date"):
            qdate = q["quote_date"]
        n += 1
    if n:
        data = dict(data, live_as_of=datetime.now().strftime("%Y-%m-%d %H:%M"),
                    live_quote_date=qdate, live_calibrated=n)
    return data


@app.get("/api/sector/{code}/members")
def sector_members(code: str, stage: int | None = None, sub: str | None = None, refresh: int = 0):
    """某个行业的成分股阶段明细（板块 → 个股下钻）

    返回全部成分股，前端负责按阶段/细分态筛选；服务端也支持 stage/sub 过滤便于排查。
    """
    data = None if refresh else _load_members(code)
    if not data:
        data = _build_members(code)
    if not data:
        raise HTTPException(404, f"{code} 不是有效的行业代码，或该行业暂无成分股数据")

    market, sectors = integrity.overview(SNAP)
    sector = next((s for s in sectors if s["code"] == code), {})
    rows = [r for r in data["members"] if r.get("last_date") == market.get("date")]
    data = dict(data, members=rows, analyzed=len(rows), excluded=len(data["members"])-len(rows),
                dist={str(i): sum(r.get("stage") == i for r in rows) for i in range(1, 5)},
                sector_stage=sector.get("stage"), sector_sub=sector.get("sub"),
                sector_as_of=sector.get("as_of"))
    data = _live_calibrate_members(data)

    rows = data.get("members", [])
    if stage:
        rows = [r for r in rows if r.get("stage") == stage]
    if sub:
        rows = [r for r in rows if r.get("sub") == sub]
    if stage or sub:
        data = dict(data, members=rows, filtered=len(rows))
    return {"code": 0, "data": data, "meta": _meta()}


@app.get("/api/members/index")
def members_index():
    """哪些行业已有成分股快照（前端用来提示"可下钻"）"""
    p = os.path.join(MEMBERS, "_index.json")
    if not os.path.exists(p):
        return {"code": 0, "data": {}, "meta": _meta()}
    ix = integrity.read(p, {})
    for sector in integrity.overview(SNAP)[1]:
        if sector["code"] in ix:
            ix[sector["code"]].update(sector_stage=sector["stage"], sector_sub=sector["sub"])
    return {"code": 0, "data": ix, "meta": _meta()}


@app.get("/api/live/{code}")
def live_bar(code: str, response: Response):
    """当日实时行情（含今开/最高/最低/量），供前端拼进 K 线最后一根（腾讯优先，同花顺兜底）"""
    if response is not None:
        response.headers["Cache-Control"] = "no-store"
    from datasource.tencent import TencentSource
    from scheduler.calendar import session_state
    now_cn = _cn_now()
    session = session_state(now_cn)
    sym = code.lower()
    q = None
    last_err = None
    try:
        raw_q = TencentSource().snapshots([sym]).get(sym)
        if isinstance(raw_q, dict):
            q = dict(raw_q, source="tencent") if not raw_q.get("source") else raw_q
    except Exception as e:
        last_err = e
    if not _is_session_quote_usable(q, now_cn, session) and not sym.startswith("pt"):
        try:
            from datasource import hithink
            if hithink.available():
                fb_q = hithink.snapshots([sym]).get(sym)
                if isinstance(fb_q, dict) and integrity.positive(fb_q.get("price")):
                    fb_q = dict(fb_q, source="hithink") if not fb_q.get("source") else fb_q
                    if _is_session_quote_usable(fb_q, now_cn, session) or _quote_is_newer(fb_q, q):
                        q = fb_q
                        if not q.get("name"):
                            q["name"] = _name_of(sym) or sym
        except Exception as e2:
            last_err = last_err or e2
    if not q or not q.get("price"):
        if last_err is not None:
            raise HTTPException(status_code=502, detail=f"实时行情取数失败：{last_err}")
        raise HTTPException(status_code=404, detail="该代码暂无实时行情")
    today = now_cn.date().isoformat()
    raw_qt = str(q.get("quote_time") or "")
    if len(raw_qt) >= 12 and raw_qt[:12].isdigit():
        time_hhmm = f"{raw_qt[8:10]}:{raw_qt[10:12]}"
    else:
        tick = _parse_quote_tick(q, now_cn)
        time_hhmm = tick.strftime("%H:%M") if tick is not None else now_cn.strftime("%H:%M")
    qdate = str(q.get("quote_date") or "")[:10] or None
    is_today = (qdate == today) if qdate else (session_state(now_cn) in ("盘中", "午休", "盘后"))
    return {"code": 0, "data": {
        **q,
        "date": qdate or today,
        "time": time_hhmm,
        "is_today": is_today,
    }, "meta": _meta()}


_INTRADAY: dict[str, tuple[float, dict]] = {}      # code:days → (抓取时间, 数据)


_SECTORFLOW = {"t": 0.0, "data": None}


@app.get("/api/market/flow")
def market_flow():
    """申万行业主力资金流排行，按主力净流入降序；带本地阶段/RS60 富化。

    主源东财（496 个一/二/三级，带超大单拆分），东财限流时自动切腾讯（124 个
    二级，与本地板块一一对应），两者都失败则回落上次成功抓取的磁盘缓存。
    返回里 source / stale / asof / note 说明当前口径，前端据此提示。
    """
    import time as _t
    from datasource.sectorflow import attach_local, ranking, upstream_state
    now = _t.time()
    if _SECTORFLOW["data"] and now - _SECTORFLOW["t"] < 300:
        return {"code": 0, "data": _SECTORFLOW["data"], "meta": _meta()}
    try:
        d = ranking()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"资金流取数失败：{type(e).__name__}: {e}")
    payload = {
        "rows": attach_local(d.get("rows") or []),
        "source": d.get("source"), "stale": bool(d.get("stale")),
        "asof": d.get("asof"), "note": d.get("note") or "",
        "upstream": d.get("upstream") or upstream_state(),
    }
    _SECTORFLOW["t"] = now
    _SECTORFLOW["data"] = payload
    return {"code": 0, "data": payload, "meta": _meta()}


@app.get("/api/upstream/status")
def upstream_status():
    """上游连通性诊断：一眼区分「代理端口挂了」还是「东财把 IP 封了」。

    这两种故障在日志里都表现为 curl rc=56 schannel，极易误判——前者改代理
    配置即可，后者只能冷处理等解禁，处理方向完全相反，所以单独暴露出来。
    2026-11-27 P0：熔断状态改由 nethttp 统一维护（按 host、跨进程共享），
    这里直接读聚合结果，覆盖东财全部域名而不只是板块资金流那一条链路。
    """
    from datasource import nethttp
    return {"code": 0, "data": nethttp.status(), "meta": _meta()}


@app.get("/api/market/flow/history")
def market_flow_history(bk: str, days: int = 30):
    """单板块近 N 日主力资金流（默认 30 日，上限 120 日），供连续对比。

    BK 代码（东财）返回逐日 + 超大/大单拆分；PT 代码（腾讯备源）没有逐日历史，
    返回「今日 / 近5日 / 近20日」三段摘要，结构一致、前端可直接画柱图。
    """
    from datasource.sectorflow import history
    try:
        d = history(bk, days)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"板块资金流历史取数失败：{type(e).__name__}: {e}")
    if not d.get("days"):
        raise HTTPException(404, f"{bk} 无资金流历史数据")
    return {"code": 0, "data": d, "meta": _meta()}


_ETF_NAT: dict[str, tuple[float, dict]] = {}


@app.get("/api/market/etf-national")
def market_etf_national():
    """国家队资金跟踪：8 只宽基 ETF 的份额反推 + 净申购 + 疑似信号。

    份额口径而不是主力净流入：一篮子股票换 ETF 的套利会把 f62 推得很高而份额
    不动，只有一级申赎能改变份额。代价是没有任何官方日频披露，「谁的钱」无从
    确认，所以接口里所有判读都是「疑似」。

    请求预算：日常一天 1 次（挂在 EOD 成功分支），本接口只读本地 JSON；只有
    「工作日 15:05 之后且当天还没有记录」才会补抓一次，同一天最多 3 次。
    """
    import time as _t
    from datasource.etfwatch import ensure_today
    now = _t.time()
    hit = _ETF_NAT.get("data"), _ETF_NAT.get("t") or 0.0
    if hit[0] and now - hit[1] < 120:
        return {"code": 0, "data": hit[0], "meta": _meta()}
    d = ensure_today()
    _ETF_NAT.update({"data": d, "t": now})
    return {"code": 0, "data": d, "meta": _meta()}


@app.get("/api/market/etf-national/raw")
def market_etf_national_raw(days: int = 30):
    """原始记录（按日、按份额），排查「某天数字为什么跳」用。"""
    from datasource.etfwatch import POOL, _load
    st = _load()
    ds = sorted((st.get("days") or {}).keys())[-max(1, min(int(days or 30), 120)):]
    return {"code": 0, "data": {
        "pool": [{"code": p["code"], "name": p["name"], "mgr": p["mgr"], "idx": p["idx"]}
                 for p in POOL],
        "days": [{"date": d, "src": (st["days"][d] or {}).get("src"),
                  "draft": (st["days"][d] or {}).get("draft"),
                  "quote_clock": (st["days"][d] or {}).get("quote_clock"),
                  "rows": (st["days"][d] or {}).get("rows") or []} for d in ds],
        "updated_at": st.get("updated_at"), "last_try": st.get("last_try"),
        "backfill": st.get("backfill"),
    }, "meta": _meta()}


_FLOW_SECTOR: dict[str, tuple[float, dict]] = {}

@app.get("/api/market/flow/sector")
def market_flow_sector(bk: str):
    """单个东财申万行业的详情：真实成分股 + 近 30 日资金 + 本地近似板块。

    首页资金流的行业清单（496 个）与板块模块（124 个本地申万二级）不是同一套
    分类，像「集成电路制造」在本地根本没有同名行。这个接口让板块页可以直接
    展示该资金流行业自己的成分股，而不是只给一个含糊的近似板块。
    """
    import time as _t
    from datasource.sectorflow import (CACHE_DIR, CLIST_URL, _get, _load_map,
                                       _num, _read_json, _write_json,
                                       attach_local, history, ranking,
                                       upstream_state)
    bk = str(bk or "").strip().upper()
    if not bk.startswith("BK"):
        raise HTTPException(400, f"板块代码不合法：{bk}")
    hit = _FLOW_SECTOR.get(bk)
    if hit and _t.time() - hit[0] < 300:
        return {"code": 0, "data": hit[1], "meta": _meta()}

    # 成分股明细以前是直连无缓存：东财一限流就 502。和 ranking()/history() 一样
    # 落盘兜底；熔断期间直接读缓存，不再反复撞东财（越点越糟）。
    ck_path = os.path.join(CACHE_DIR, f"sectorflow_members_{bk}.json")
    try:
        rows = attach_local(ranking()["rows"])
    except Exception:  # noqa: BLE001 - 东财全链路熔断时 ranking 也会失败，不能挡住备源
        rows = []
    row = next((r for r in rows if r.get("bk") == bk), None)
    name = (row or {}).get("name") or bk
    members, pn = [], 1
    fetch_err = None
    st = upstream_state()
    if st.get("blocked"):
        fetch_err = RuntimeError(f"东财限流熔断中（{st.get('why') or '上游不可用'}）")
    else:
        try:
            while pn <= 5:
                q = ("?pn=%d&pz=100&po=1&np=1&fltt=2&invt=2&fid=f62"
                     "&fs=b:%s&fields=f12,f14,f2,f3,f62,f184" % (pn, bk))
                d = (_get(CLIST_URL + q, timeout=10, retry=1).get("data") or {})
                diff = d.get("diff") or []
                for x in diff:
                    c = str(x.get("f12") or "").strip()
                    if not c:
                        continue
                    pfx = "sh" if c.startswith(("6", "9")) else ("bj" if c.startswith(("4", "8")) else "sz")
                    members.append({
                        "code": pfx + c, "name": x.get("f14"),
                        "price": _num(x.get("f2")), "chg": _num(x.get("f3")),
                        "main": _num(x.get("f62")), "main_pct": _num(x.get("f184")),
                    })
                if len(diff) < 100 or len(members) >= (d.get("total") or 0):
                    break
                pn += 1
            if not members:
                raise RuntimeError("东财成分股返回空")
        except Exception as e:  # noqa: BLE001
            fetch_err = e

    if fetch_err is not None:
        # 东财不可用时先切 Tushare 备源（dc_member + 当日批量 daily/moneyflow），
        # 拿不到再退回缓存；只有两者都空才 502。Tushare 为盘后口径，明确标注。
        try:
            from datasource import tushare
            if tushare.available():
                tmembers = tushare.sector_members(bk)
                if tmembers:
                    tname = (tushare._bk_name_map().get(bk + ".DC")
                             or tushare._bk_name_map().get(bk) or name)
                    tdays = []
                    try:
                        tdays = history(bk, 30).get("days") or []
                    except Exception:  # noqa: BLE001
                        pass
                    mp = (_load_map() or {}).get(bk) or {}
                    asof = _t.strftime("%Y-%m-%d %H:%M:%S")
                    tdata = {
                        "bk": bk, "name": tname, "total": len(tmembers),
                        "members": sorted(tmembers,
                                          key=lambda m: (m["main"] is not None, m["main"] or 0),
                                          reverse=True),
                        "days": tdays,
                        "local": {
                            "code": (row or {}).get("code"),
                            "name": (row or {}).get("local_name"),
                            "match": (row or {}).get("match") or mp.get("match") or "none",
                            "coverage": (row or {}).get("coverage") or mp.get("coverage") or 0,
                            "via": (row or {}).get("via") or mp.get("via"),
                            "hits": (row or {}).get("hits") or mp.get("hits") or 0,
                            "total": (row or {}).get("total") or mp.get("total") or 0,
                            "stage": (row or {}).get("stage"), "rs60": (row or {}).get("rs60"),
                        },
                        "source": "tushare", "stale": False, "asof": asof,
                        "note": (f"东财暂不可用（{str(fetch_err)[:60]}），已切 Tushare 盘后口径；"
                                 "价格/资金为最近交易日收盘值"),
                    }
                    _write_json(ck_path, {"saved_at": asof, "data": tdata})
                    _FLOW_SECTOR[bk] = (_t.time(), tdata)
                    return {"code": 0, "data": tdata, "meta": _meta()}
        except Exception:  # noqa: BLE001 - 备源失败继续走缓存
            pass
        # 有缓存就降级返回（与板块列表一致：200 + stale，不让页面报错）
        ck = _read_json(ck_path) or {}
        cached = ck.get("data") or {}
        if cached.get("members"):
            out = dict(cached)
            out.update({
                "source": "cache", "stale": True,
                "asof": ck.get("saved_at") or cached.get("asof"),
                "note": (f"东财暂不可用（{str(fetch_err)[:80]}），"
                         f"显示上次成功抓取的数据；上游恢复后自动重试"),
            })
            _FLOW_SECTOR[bk] = (_t.time(), out)
            return {"code": 0, "data": out, "meta": _meta()}
        raise HTTPException(502, f"{name} 成分股取数失败：{type(fetch_err).__name__}: {fetch_err}")

    try:
        days = history(bk, 30).get("days") or []
    except Exception:
        days = []
    mp = (_load_map() or {}).get(bk) or {}
    data = {
        "bk": bk, "name": name, "total": len(members),
        "members": sorted(members, key=lambda m: (m["main"] is not None, m["main"] or 0), reverse=True),
        "days": days,
        "local": {
            "code": (row or {}).get("code"), "name": (row or {}).get("local_name"),
            "match": (row or {}).get("match") or mp.get("match") or "none",
            "coverage": (row or {}).get("coverage") or mp.get("coverage") or 0,
            "via": (row or {}).get("via") or mp.get("via"),
            "hits": (row or {}).get("hits") or mp.get("hits") or 0,
            "total": (row or {}).get("total") or mp.get("total") or 0,
            "stage": (row or {}).get("stage"), "rs60": (row or {}).get("rs60"),
        },
    }
    asof = _t.strftime("%Y-%m-%d %H:%M:%S")
    data.update({"source": "eastmoney", "stale": False, "asof": asof})
    _write_json(ck_path, {"saved_at": asof, "data": data})
    _FLOW_SECTOR[bk] = (_t.time(), data)
    return {"code": 0, "data": data, "meta": _meta()}


# ---------------------------------------------------------------- 每日消息
@app.get("/api/news/index")
def news_index(limit: int = 30):
    """可用日期清单 + 每日条数与摘要，供消息页切换日期。"""
    import news
    return {"code": 0, "data": news.index(limit), "meta": _meta()}


@app.get("/api/news")
def news_daily(date: str | None = None):
    """某日的重要资讯与影响分析简报；不传 date 返回最新一期。"""
    import news
    d = news.load(date)
    if not d:
        raise HTTPException(404, f"暂无 {date or '任何日期'} 的资讯简报（每日自动化任务尚未产出）")
    return {"code": 0, "data": d, "meta": _meta()}


# ---------------------------------------------------------------- 自动交易配置
@app.get("/api/autotrade/config")
def autotrade_get_config():
    """自动交易参数（非密钥，可回显）；前端设置页回填用。"""
    import autotrade_config
    data = autotrade_config.load()
    # 附带当前生效单票金额（自动模式=总金额/数量），供前端实时核对，口径与建仓一致。
    data["effective_amount"] = autotrade_config.effective_amount_per_stock(data)
    return {"code": 0, "data": data, "meta": _meta()}


@app.post("/api/autotrade/config")
def autotrade_set_config(payload: dict = Body(...)):
    """修改自动交易参数：只接受白名单字段（非密钥），写入即生效。

    不加 config_api._check_local：那是给「写密钥」接口用的本机硬校验，
    request.client.host 只看直连 IP，生产经反向代理访问时会是网关 IP 而误判 403。
    本接口只写业务数值开关，与持仓/分组等其它写接口一致，访问边界交由外层网关控制。
    """
    import autotrade_config
    try:
        data = autotrade_config.save(payload)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"code": 0, "data": data, "meta": _meta()}


@app.get("/api/autotrade/preview")
def autotrade_preview(date: str | None = None):
    """只读试算：今天会买什么、哪些持仓会触发止损；不落盘、不改持仓。"""
    import autotrade
    if date:
        safe_slug(date, "日期")
    day = date or autotrade.market_date()
    return {"code": 0,
            "data": {"date": day,
                     "buy": autotrade.buy_a_grade(day, dry_run=True),
                     "sell": autotrade.check_and_sell(day, dry_run=True),
                     "swap": autotrade.load_swap(),
                     "swap_expire": autotrade.expire_swap(day, dry_run=True)},
            "meta": _meta()}


@app.post("/api/autotrade/run")
def autotrade_run(date: str | None = None, buy_only: int = 0, sell_only: int = 0):
    """手动触发一次自动交易（真实记账）。生产由 EOD 自动调；这里供补跑。

    直接同进程执行并返回与 preview 一致的 {buy, sell} 结构，前端才能读到
    made/sold 数量。旧实现走 handler 子进程、返回的是 {command, returncode,
    stdout_tail...} 诊断字典，前端读 d.buy 永远为空 → 误报「建仓 0 只」。
    主服务启动时已 storage_runtime.install_from_env() 装好 db 钩子，写入同样落库。
    """
    import autotrade
    if date:
        safe_slug(date, "日期")
    day = date or autotrade.market_date()
    out: dict = {"date": day}
    try:
        out["swap_expire"] = autotrade.expire_swap(day, dry_run=False)
        if not sell_only:
            out["buy"] = autotrade.buy_a_grade(day, dry_run=False)
        if not buy_only:
            out["sell"] = autotrade.check_and_sell(day, dry_run=False)
        out["swap"] = autotrade.load_swap()
        out["ok"] = True
    except Exception as e:                       # noqa: BLE001
        out["ok"] = False
        out["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    return {"code": 0, "data": out, "meta": _meta()}


@app.get("/api/autotrade/swap")
def autotrade_get_swap():
    """读取当前换仓提案（供页面提示用户确认）。"""
    import autotrade
    return {"code": 0, "data": autotrade.load_swap(), "meta": _meta()}


@app.post("/api/autotrade/swap/decision")
def autotrade_swap_decision(decision: str = "accept", date: str | None = None):
    """用户确认换仓：decision=accept 执行 / dismiss 保持不动（当日锁定）。"""
    import autotrade
    if decision not in ("accept", "dismiss"):
        raise HTTPException(400, "decision 只能是 accept 或 dismiss")
    if date:
        safe_slug(date, "日期")
    return {"code": 0,
            "data": autotrade.apply_swap(date or autotrade.market_date(),
                                         decision=decision, dry_run=False),
            "meta": _meta()}


# ---------------------------------------------------------------- 市场小作文早报
# 传闻与事实严格隔离：这里只读 rumor_digest 产出的早报，不碰 news 事实层。
RUMOR_DIR = os.path.join(SNAP, "rumors")


@app.get("/api/rumors/index")
def rumors_index(limit: int = 30):
    """可用早报日期清单（倒序），供小作文页签切换日期。"""
    try:
        names = os.listdir(RUMOR_DIR)
    except OSError:
        names = []
    dates = []
    for n in names:
        m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.json", n)
        if not m:
            continue
        day = m.group(1)
        # md 不存在时早报仍可读（json 自带全文所需字段），不因此隐藏该日期
        dates.append(day)
    dates.sort(reverse=True)
    return {"code": 0,
            "data": {"dates": dates[:max(1, min(int(limit), 365))],
                     "latest": dates[0] if dates else None},
            "meta": _meta()}


def _rumor_paths(date: str | None) -> tuple[str, str, str]:
    day = safe_slug(date, "日期") if date else (rumors_index(limit=1)["data"]["latest"] or "")
    if not day:
        raise HTTPException(404, "暂无小作文早报（每日 8:30 整理任务尚未产出）")
    day = safe_slug(day, "日期")
    return day, os.path.join(RUMOR_DIR, day + ".json"), os.path.join(RUMOR_DIR, day + ".md")


@app.get("/api/rumors/digest")
def rumors_digest(date: str | None = None):
    """某日小作文早报：结构化字段 + markdown 原文；不传 date 读最新一期。"""
    day, jp, mp = _rumor_paths(date)
    if not os.path.exists(jp):
        raise HTTPException(404, f"暂无 {day} 的小作文早报")
    try:
        with open(jp, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise HTTPException(500, f"{day} 早报读取失败：{type(e).__name__}")
    try:
        with open(mp, encoding="utf-8") as f:
            markdown = f.read()
    except OSError:
        markdown = ""
    d["markdown"] = markdown
    return {"code": 0, "data": d, "meta": _meta()}


@app.get("/api/rumors/raw")
def rumors_raw(date: str | None = None):
    """早报 markdown 原文，供浏览器直接打开与复制转发。"""
    day, jp, mp = _rumor_paths(date)
    if not os.path.exists(mp):
        raise HTTPException(404, f"暂无 {day} 的早报原文")
    try:
        with open(mp, encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise HTTPException(500, f"{day} 早报原文读取失败：{type(e).__name__}")
    return Response(content=text, media_type="text/markdown; charset=utf-8")


@app.get("/api/intraday/{code}")
def intraday_points(code: str, days: int = 1, date: str | None = None):
    """分时（价格 / 均价 / 分钟量）。

    两种用法：
      · 不传 date —— 当日分时，供 K 线图切换成"分时"视图；days=2..5 可取多日
      · 传 date=2026-11-04 —— 指定交易日的历史分时，供日K下方联动子图用
        （近 5 日用 1 分钟粒度，更早退到 5 分钟粒度，历史日结果落盘只算一次）

    当日数据 30 秒缓存（够看，又不至于被东财限流）；收盘后同一份数据整天有效。
    """
    import time as _t
    from datasource.evidence import trend_points, trend_on
    code = code.lower()
    key = f"{code}:{date}" if date else f"{code}:{days}"
    now = _t.time()
    hit = _INTRADAY.get(key)
    if hit and now - hit[0] < 30:
        return {"code": 0, "data": hit[1], "meta": _meta()}
    try:
        d = trend_on(code, date) if date else trend_points(code, days)
    except Exception as e:
        raise HTTPException(502, f"分时取数失败：{type(e).__name__}: {e}")
    if not d.get("points"):
        raise HTTPException(404, f"无 {code} 的分时数据（可能停牌或代码无效）")
    _INTRADAY[key] = (now, d)
    return {"code": 0, "data": d, "meta": _meta()}


@app.get("/api/screener")
def screener(date: str | None = None):
    """量能异动清单；date 不传则返回最近一期，同时带回可用日期列表"""
    import screener
    d = screener.load(date)
    return {"code": 0, "data": {"dates": screener.dates(), "current": d}, "meta": _meta()}


@app.post("/api/screener/scan")
def screener_scan():
    """手动触发全市场量能异动扫描（约 30~60 秒）"""
    import screener
    try:
        d = screener.scan()
        return {"code": 0, "data": {"dates": screener.dates(), "current": d}, "meta": _meta()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/dragon")
def dragon(date: str | None = None, refresh: int = 0):
    """擒龙三档视图：确认龙 / 退位龙 / 只观察 + 盘中晋级轨迹。

    只读 data/dragon/ 的落盘结果（由 dragon_daily / dragon_intraday 产出）。
    refresh=1 时触发一次盘中腾讯快照验证（零东财请求），便于手动刷新。
    date 不传取最近一期潜龙池。
    """
    from engines import dragon as dg
    if date:
        safe_slug(date, "日期")
    if refresh:
        try:
            dg.intraday_check("close", date or datetime.now().strftime("%Y-%m-%d"))
        except Exception:
            pass  # 手动刷新失败不影响读已有结果
    return {"code": 0, "data": dg.current(date), "meta": _meta()}


@app.get("/api/dragon/tomorrow")
def dragon_tomorrow(date: str | None = None, build: int = 0):
    """首板低吸 · 明日关注池：从当日涨停池筛首板、剔一字/秒板/ST/北交所。

    只读 watchlist-{date}.json（由盘后 job 生成），零网络。
    build=1 时现场从涨停池缓存派生一次（不额外请求东财，涨停池本身已缓存）。
    返回的是「视图」：items 只含手动剔除后还留着的票，另带 removed 供恢复。
    """
    import engine_watchlist as wl
    if date:
        safe_slug(date, "日期")
    else:
        # 不传日期 → 最近一个有内容的池子（周末不会落到空池上）
        date = wl.default_date()
    d = wl.view(date, build_pool=bool(build))
    return {"code": 0, "data": d, "meta": _meta()}


@app.post("/api/dragon/tomorrow/remove")
def dragon_tomorrow_remove(date: str | None = None, codes: str = "",
                           action: str = "remove"):
    """手动从关注池删票（或恢复）——只留符合自己规则的，减少无谓轮询与误盯。

    删掉的票不再进 judge_all / live_scan，也就是说：
      · 「刷新判定」不会再去拉它的东财 5min；
      · 盘中盯盘每 30 秒那一轮不会扫它、腾讯快照也不会带它。
    名单落在 watchlist-excl-{date}.json，被删的池子重建后依然保持删除，
    因此不用担心「重建关注池又把删掉的票拉回来」。

    action：remove（默认）/ restore / clear（把这一天删过的全恢复）。
    codes 逗号分隔；clear 时忽略 codes。
    """
    import engine_watchlist as wl
    if date:
        safe_slug(date, "日期")
    act = (action or "remove").strip().lower()
    if act not in ("remove", "restore", "clear"):
        raise HTTPException(400, f"action 只支持 remove / restore / clear：{action!r}")
    day = date or wl.default_date()
    if act == "clear":
        lst = wl.load_excluded(day)
        wl.set_excluded(day, lst, remove=False)
    else:
        lst = [c.strip().lower() for c in (codes or "").split(",") if c.strip()]
        if not lst:
            raise HTTPException(400, "codes 不能为空（多只用逗号分隔）")
        for c in lst:
            safe_slug(c, "股票代码")
        wl.set_excluded(day, lst, remove=(act == "remove"))
    return {"code": 0, "data": wl.view(day), "meta": _meta()}


@app.post("/api/dragon/tomorrow/stage")
def dragon_tomorrow_stage(date: str | None = None, codes: str = "", limit: int = 40):
    """给还没有阶段徽标的票补算日K（走图表缓存 → 会落盘），只为列表能显示 S1~S4。

    默认只补「缺的」，也可指定 codes 强制重算；limit 兜底防止一次抓太多（269 只那种
    异常池子会点到一半）——补不完就再点一次，已补的下次不再计入。
    """
    import engine_watchlist as wl
    if date:
        safe_slug(date, "日期")
    day = date or wl.default_date()
    want = [c.strip().lower() for c in (codes or "").split(",") if c.strip()]
    if not want:
        want = wl.stage_missing(day)
    lim = max(1, min(int(limit or 40), 120))
    todo, skipped = want[:lim], want[lim:]
    built, failed = [], []
    if todo:
        from concurrent.futures import ThreadPoolExecutor

        def _one(c):
            try:
                d = _chart_data(c)
                return c, bool(d and (d.get("last") or {}).get("stage"))
            except Exception:
                return c, False

        with ThreadPoolExecutor(max_workers=6) as ex:
            for c, ok in ex.map(_one, todo):
                (built if ok else failed).append(c)
        wl.drop_stage_cache(todo)
    return {"code": 0, "data": {**wl.view(day),
                                "stage_fill": {"asked": len(want), "built": len(built),
                                               "failed": failed, "skipped": len(skipped)}},
            "meta": _meta()}


@app.get("/api/dragon/tomorrow/dates")
def dragon_tomorrow_dates(limit: int = 20):
    """明日关注池可回溯日期列表。"""
    import engine_watchlist as wl
    return {"code": 0, "data": wl.latest(min(max(limit, 1), 60)), "meta": _meta()}


@app.get("/api/dragon/tomorrow/live")
def dragon_tomorrow_live(date: str | None = None, as_of: str | None = None):
    """盘中盯盘：给关注池跑当前时点判定，只回「可挂单 / 观察」，供前端自动轮询。

    与 /verdict 的区别：结果不落盘（盘中每 30 秒会把复盘缓存覆盖成中间态）。
    判定按 (T+1, 时点) 在内存缓存，10:00 后锁定时长 30 分钟、只刷现价，
    所以一次轮询通常只有 1 个腾讯快照请求（60 只/次），不会打东财 5min。
    """
    import engine_watchlist as wl
    if date:
        safe_slug(date, "日期")
    if as_of:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", (as_of or "").strip())
        if not m or not (0 <= int(m.group(1)) <= 23 and 0 <= int(m.group(2)) <= 59):
            raise HTTPException(400, f"时点不合法：{as_of!r}（应为 HH:MM，如 10:00）")
        as_of = f"{int(m.group(1)):02d}:{m.group(2)}"
    try:
        d = wl.live_scan(date, as_of)
    except Exception as e:
        raise HTTPException(502, f"盯盘扫描失败：{type(e).__name__}: {e}")
    return {"code": 0, "data": d, "meta": _meta()}


@app.post("/api/dragon/tomorrow/verdict")
def dragon_tomorrow_verdict(date: str | None = None, as_of: str = "10:00",
                            refresh: int = 1, codes: str | None = None):
    """批量给关注池里每只票打 T+1 的 10:00 承接标签（可挂单/追高/放弃…），落盘缓存。

    逐只跑东财 5min，并发 6；结果写回 watchlist-{date}.json 的 `verdicts`，
    列表接口之后零网络读取。codes 传逗号分隔的代码时只算这几只并 merge
    （前端按 50 只分批调用，池子 200+ 只时能边算边看进度）。
    T+1 还没到时不发请求，全部标 pending（等那天 10:00 后再点）。
    """
    import engine_watchlist as wl
    if date:
        safe_slug(date, "日期")
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", (as_of or "").strip())
    if not m or not (0 <= int(m.group(1)) <= 23 and 0 <= int(m.group(2)) <= 59):
        raise HTTPException(400, f"决策时点不合法：{as_of!r}（应为 HH:MM，如 10:00）")
    as_of = f"{int(m.group(1)):02d}:{m.group(2)}"
    code_list = [c.strip().lower() for c in (codes or "").split(",") if c.strip()]
    for c in code_list:
        safe_slug(c, "股票代码")
    try:
        d = wl.judge_all(date, as_of, bool(refresh), codes=code_list or None)
    except Exception as e:
        raise HTTPException(502, f"批量判定失败：{type(e).__name__}: {e}")
    return {"code": 0, "data": {"date": d.get("date"), "t1": d.get("t1"),
                               "verdicts": d.get("verdicts") or {},
                               "verdict_meta": d.get("verdict_meta") or {}},
            "meta": _meta()}


@app.get("/api/m5/{code}")
def m5_analyze(code: str, date: str | None = None, as_of: str | None = None):
    """首板低吸 · 盘中 5min 承接判定。

    取东财当日 5min K 线（30 秒缓存），算早盘涨幅/回撤/买盘量比，
    按 10:00 时点做「可挂单 / 放弃 / 追高别碰 / 观察」三色（实为四档）判定。
    as_of 可传 '09:35'/'10:30'/'15:00' 切换决策时点；默认 10:00。
    date 不传取当日；传历史日走 5min 缓存（10 分钟进程内）。
    """
    from engine_m5 import analyze
    code = code.lower()
    if date:
        safe_slug(date, "日期")
    if as_of:
        # as_of 只参与逻辑比较、不拼路径，不能用 safe_slug（'10:00' 的冒号会被挡成 400）。
        # 这里按 HH:MM 校验并归一化，避免 '9:5' 这种形态和 K 线时间串比不出结果。
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", as_of.strip())
        if not m or not (0 <= int(m.group(1)) <= 23 and 0 <= int(m.group(2)) <= 59):
            raise HTTPException(400, f"决策时点不合法：{as_of!r}（应为 HH:MM，如 10:00）")
        as_of = f"{int(m.group(1)):02d}:{m.group(2)}"
    try:
        d = analyze(code, date, as_of)
    except Exception as e:
        raise HTTPException(502, f"5min 承接判定失败：{type(e).__name__}: {e}")
    return {"code": 0, "data": d, "meta": _meta()}


@app.get("/api/dragon/dates")
def dragon_dates(limit: int = 20):
    """擒龙可回溯日期列表（含已验证 + 最新待验证池），零网络只读落盘。"""
    from engines import dragon as dg
    return {"code": 0, "data": dg.history_dates(min(max(limit, 1), 60)), "meta": _meta()}


@app.get("/api/dragon/evolution")
def dragon_evolution(days: int = 10):
    """龙头接力矩阵 + 每日交接摘要，跨日聚合已有 verdict，零网络。"""
    from engines import dragon as dg
    return {"code": 0, "data": dg.evolution(min(max(days, 2), 30)), "meta": _meta()}


@app.post("/api/dragon/run")
def dragon_run(mode: str = "daily", date: str | None = None, slot: str = "close"):
    """手动触发擒龙任务（盘后建池 / 盘中验证），返回子进程日志。"""
    from scheduler import handlers
    ctx = {"dry_run": False, "trade_date": date}
    params = {"mode": mode, "slot": slot}
    return {"code": 0, "data": handlers.h_dragon(params, ctx), "meta": _meta()}


@app.get("/api/flow-radar")
def flow_radar(date: str | None = None, refresh: int = 0):
    """板块资金雷达：资金流 → 强势股 → 理由，每日一张因果表。

    默认读 data/radar/flow-radar-{date}.json（15:55 定时任务产出）；
    refresh=1 时现算并落盘，失败仍返回已有结果，不让前端白屏。
    """
    from engines import flow_radar as fr
    if date:
        safe_slug(date, "日期")
    if refresh:
        try:
            fr.build(date, live=True)
        except Exception:
            pass  # noqa: BLE001 手动刷新失败不影响读已有落盘
    d = fr.load(date)
    if not d:
        raise HTTPException(404, f"暂无 {date or '任何日期'} 的资金雷达（15:55 定时任务尚未产出）")
    return {"code": 0, "data": d, "meta": _meta()}


@app.post("/api/flow-radar/run")
def flow_radar_run(date: str | None = None, offline: int = 0):
    """手动触发板块资金雷达，返回子进程日志。offline=1 只读磁盘缓存。"""
    from scheduler import handlers
    if date:
        safe_slug(date, "日期")
    ctx = {"dry_run": False, "trade_date": date}
    return {"code": 0,
            "data": handlers.h_flow_radar({"date": date, "offline": bool(offline)}, ctx),
            "meta": _meta()}


@app.get("/api/ai/case/{code}")
def ai_case(code: str, date: str | None = None, refresh: int = 0, hard: int = 0):
    """异动证据包（公告/龙虎榜/资金流/分时/涨停池 + 本地盘口板块）。

    refresh=1 只重取「盘中会变」的源（分时/日K/资金流），公告/龙虎榜/新闻命中缓存；
    hard=1    才是全部重打，给排查与人工兜底用。
    """
    from datasource import evidence
    try:
        d = evidence.build_case(code, date, refresh=bool(refresh), hard=bool(hard))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"证据获取失败：{e}")
    return {"code": 0, "data": d, "meta": _meta()}


@app.get("/api/ai/brief/{code}")
def ai_brief(code: str, date: str | None = None, refresh: int = 0):
    """异动解读：规则归因打底 + 预生成/模型叙述（source 表示当前生效通道）"""
    import ai as ai_mod
    from datasource import evidence
    try:
        case = evidence.build_case(code, date)
        d = ai_mod.brief(case, refresh=bool(refresh))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"解读生成失败：{e}")
    d["quote"], d["tech"] = case.get("quote"), case.get("tech")
    d["industry"] = case.get("industry")
    d["source_status"] = case.get("source_status")
    return {"code": 0, "data": d, "meta": _meta()}


class ChatIn(BaseModel):
    messages: list[dict] = []
    date: str | None = None


@app.post("/api/ai/chat/{code}")
def ai_chat(code: str, body: ChatIn):
    """多轮对话（SSE 流式）。无模型通道时返回一段说明文本，不报错"""
    import ai as ai_mod
    from fastapi.responses import StreamingResponse
    from datasource import evidence
    try:
        case = evidence.build_case(code, body.date)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"证据获取失败：{e}")

    def gen():
        try:
            for chunk in ai_mod.chat_stream(case, body.messages):
                yield "data: " + json.dumps({"delta": chunk}, ensure_ascii=False) + "\n\n"
        except Exception as e:
            yield "data: " + json.dumps({"error": str(e)}, ensure_ascii=False) + "\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@app.get("/")
def index(request: Request):
    """按参数 / UA / Cookie 选择 React 工作台或经典桌面/移动端首页。

    默认返回 React 构建产物 frontend/app/index.html（同时适配桌面与手机响应式）；
    ?view=mobile 或 Cookie astock_view=mobile 可访问经典轻量手机版 frontend/mobile.html；
    ?legacy=1 可临时切回经典单文件桌面/手机版。
    """
    ua = (request.headers.get("user-agent") or "").lower()
    view = request.query_params.get("view") or request.cookies.get("astock_view") or ""
    legacy = (request.query_params.get("legacy") or "").strip().lower() in ("1", "true", "yes")
    mobile_ua = any(k in ua for k in ("mobile", "android", "iphone", "ipod", "micromessenger"))

    react_entry = os.path.join(FRONTEND, "app", "index.html")
    if view == "mobile":
        p = os.path.join(FRONTEND, "mobile.html")
    elif not legacy and os.path.exists(react_entry):
        p = react_entry
    else:
        want_mobile = (view == "mobile") or (view != "desktop" and mobile_ua)
        fname = "mobile.html" if want_mobile else "index.html"
        p = os.path.join(FRONTEND, fname)

    if not os.path.exists(p):
        p = os.path.join(FRONTEND, "index.html")
    if not os.path.exists(p):
        return JSONResponse({"code": 404, "message": "frontend/index.html 不存在"}, status_code=404)
    # 页面迭代频繁：禁用缓存，确保浏览器每次都拿最新 HTML/JS；
    # Vary 防止反代把不同端缓存串用。
    return FileResponse(p, media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-cache, no-store, must-revalidate",
                                 "Vary": "User-Agent, Cookie"})


if os.path.isdir(FRONTEND):
    app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


# ---------------------------------------------------------------- 阶段1：认证与多用户底座
# 先于 config_api / intraday_alert_api / sync_api 挂载，确保 app.state.auth_config 就绪。
# 默认宽松（AUTH_REQUIRED=0）：无 token 落 owner=default，现有前端零改动照常用。
# 挂载失败只降级认证，不影响 Web 服务；AUTH_ENABLED=0 可完全关闭（影子差分用）。
if (os.getenv("AUTH_ENABLED") or "1").strip().lower() not in ("0", "false", "no", "off"):
    try:
        import auth_api
        auth_api.mount(app)
    except Exception as _ae:                       # noqa: BLE001
        print(f"[auth] 挂载失败，服务照常运行：{type(_ae).__name__}: {_ae}")


# 独立行业研究档案；每日追踪由可选调度层统一注册。
from industry_watch.api import router as industry_watch_router
app.include_router(industry_watch_router)

# ---------------------------------------------------------------- Key 自助配置
# 只有 POST 端点：影子差分按 openapi 的 GET 路由集合比对（见 tools/diff_apis.py），
# 纯 POST 不进那份清单，所以默认开启也不打破 32:32。未开启 AUTH_REQUIRED=1 且 HOST 非本机时
# mount() 会自行拒绝，避免写密钥的接口暴露到公网。设 CONFIG_API_ENABLED=0 可整体关闭。
if (os.getenv("CONFIG_API_ENABLED") or "1").strip().lower() not in ("0", "false", "no", "off"):
    try:
        import config_api
        config_api.mount(app)
    except Exception as _ce:                     # noqa: BLE001
        print(f"[config] 挂载失败，服务照常运行：{type(_ce).__name__}: {_ce}")


try:
    import hithink_api
    hithink_api.mount(app)
except Exception as _he:                         # noqa: BLE001
    print(f"[hithink] 路由挂载失败，服务照常运行：{type(_he).__name__}: {_he}")

# ---------------------------------------------------------------- 可选调度层
# 默认关闭：影子期不注册任何新路由，保证原有 32 个 GET 路由集合与响应逐字段一致。
# 设 SCHEDULER_ENABLED=1 才挂载 /api/jobs/*；启动失败也只降级调度，不影响 Web 服务。
# SCHEDULER_DRY_RUN 默认开，未显式关闭前不会真的抓行情或写业务数据。
if (os.getenv("SCHEDULER_ENABLED") or "").strip().lower() in ("1", "true", "yes"):
    try:
        from scheduler.api import mount as mount_scheduler, router as scheduler_router
        app.include_router(scheduler_router)
        mount_scheduler(app)
    except Exception as _e:                     # noqa: BLE001
        print(f"[scheduler] 挂载失败，服务照常运行：{type(_e).__name__}: {_e}")

# 盘中买卖点自动巡检与 Webhook 提醒（挂在 scheduler 之后，兼容 lifespan 包装）
try:
    import intraday_alert_api
    intraday_alert_api.mount(app)
except Exception as _iae:                       # noqa: BLE001
    print(f"[intraday-alert] 挂载失败，服务照常运行：{type(_iae).__name__}: {_iae}")

# 本地一键数据同步（仅本机，包装 lifespan 以便退出时回收子进程组）
try:
    import sync_api
    sync_api.mount(app)
except Exception as _sae:                       # noqa: BLE001
    print(f"[sync] 挂载失败，服务照常运行：{type(_sae).__name__}: {_sae}")
