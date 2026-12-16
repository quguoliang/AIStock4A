"""盘中买卖点提醒与 Webhook 配置路由（独立 router，与 main.py / config_api.py 低耦合）。

路由：
  GET  /api/alerts/intraday/status   守护线程状态 + 脱敏 Webhook 状态 + 今日触发数
  GET  /api/alerts/intraday/history  当日（或指定日期）已推送的提醒记录
  POST /api/alerts/intraday/config   保存/清除 Webhook 与开关（仅本机、脱敏回显）
  POST /api/alerts/intraday/test     发送一条测试通知到指定或全部已配置通道（仅本机）
  POST /api/alerts/intraday/scan     手工触发一次巡检（默认 push=false 仅试扫预览；仅本机）
"""
from __future__ import annotations

import contextlib
import os
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from data_paths import safe_slug

router = APIRouter(prefix="/api/alerts/intraday", tags=["intraday-alert"])
_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "0:0:0:0:0:0:0:1"}


def _ok(response: Response, data: Any) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return {"code": 0, "data": data}


def _require_local(request: Request) -> None:
    bind_host = (os.environ.get("HOST") or "127.0.0.1").strip().lower()
    if bind_host not in _LOCAL_HOSTS:
        raise HTTPException(403, f"HOST={bind_host} 非本机监听地址，已禁止远程修改或测试 Webhook")
    client_host = (request.client.host if request.client else "") or ""
    if client_host not in _LOCAL_HOSTS:
        raise HTTPException(403, "提醒配置接口只允许本机访问（127.0.0.1 / localhost）")


@router.get("/status")
def alert_status(request: Request, response: Response):
    _require_local(request)
    from engines import intraday_alert
    return _ok(response, intraday_alert.get_monitor().describe())


@router.get("/history")
def alert_history(request: Request, response: Response, date: str | None = None):
    _require_local(request)
    if date:
        safe_slug(date, "日期")
    from engines import intraday_alert
    return _ok(response, intraday_alert.load_history(date))


@router.post("/config")
def alert_save_config(request: Request, response: Response, payload: dict = Body(default={})):
    _require_local(request)
    if not isinstance(payload, dict):
        raise HTTPException(400, "请求体必须是 JSON 对象")
    import notify
    from engines import intraday_alert
    channels_in = payload.get("channels")
    clear_in = payload.get("clear")
    settings_in = payload.get("settings")
    if channels_in is not None and not isinstance(channels_in, dict):
        raise HTTPException(400, "channels 必须是对象")
    if settings_in is not None and not isinstance(settings_in, dict):
        raise HTTPException(400, "settings 必须是对象")
    if clear_in is not None and not isinstance(clear_in, list):
        raise HTTPException(400, "clear 必须是字符串数组")
    try:
        changed = notify.save_config(channels_in, clear=clear_in, settings=settings_in)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if changed:
        intraday_alert.get_monitor().wake()
    try:
        import ops_config
        ops_config.write_snapshot()
    except Exception:
        pass
    return _ok(response, {"changed": changed, "status": intraday_alert.get_monitor().describe()})


@router.post("/test")
def alert_test(request: Request, response: Response, payload: dict = Body(default={})):
    _require_local(request)
    import notify
    from datetime import datetime
    from engines.intraday_alert import CN_TZ, alert_settings

    target = str((payload or {}).get("channel") or "all").strip().lower()
    if target == "all":
        ch_list = notify.configured_channels()
        if not ch_list:
            return _ok(response, {"ok": False, "reason": "尚未配置任何 Webhook，请先粘贴地址并保存", "results": {}})
    elif target in notify.CHANNELS:
        ch_list = [target]
    else:
        raise HTTPException(400, f"不支持的通道：{target}")

    cfg_st = alert_settings()
    mode_lbl = {
        "alert_confirm": "09:45 预警 + 14:35 确认",
        "confirm_only": "仅 14:35 尾盘确认",
        "off": "已关闭（仅推持仓与自选）",
    }.get(cfg_st["market_mode"], cfg_st["market_mode"])
    s4_lbl = {
        "light_10": "轻仓 10% 试错",
        "observe": "仅观察（建议 0 股）",
        "mute": "暂停新增买点",
    }.get(cfg_st["s4_policy"], cfg_st["s4_policy"])
    cap_yuan = float(cfg_st.get("capital") or 50000.0)
    ts = datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    title = "[AIStock4A] 盘中提醒通道测试"
    body = (
        f"- **测试状态**：连接成功\n"
        f"- **发送时间**：`{ts}`\n"
        f"- **监控范围**：持仓止损/止盈/破位；自选与全市场 {cfg_st['market_min_grade']} 档临界池（{mode_lbl}）；14:40 无买点小结\n"
        f"- **仓位策略**：总资金 `{cap_yuan:,.0f}` 元 · S4 {s4_lbl} · 单笔风险 `{cfg_st['risk_per_trade_pct']:g}%`\n\n"
        f"> 以上为通道连通性测试消息，仅供参考，不构成投资建议。"
    )
    results = notify.send(title, body, level="info", channels=ch_list)
    ok_all = bool(results) and all(v.get("ok") for v in results.values())
    any_ok = any(v.get("ok") for v in results.values())
    return _ok(response, {
        "ok": ok_all,
        "partial": any_ok and not ok_all,
        "results": results,
    })


@router.post("/scan")
def alert_scan(request: Request, response: Response, payload: dict = Body(default={})):
    _require_local(request)
    from engines import intraday_alert
    raw_p = payload if isinstance(payload, dict) else {}
    push = bool(raw_p.get("push", False))
    force = bool(raw_p["force_session"]) if raw_p.get("force_session") is not None else (not push)
    include_market = bool(raw_p["include_market"]) if raw_p.get("include_market") is not None else (not push)
    try:
        res = intraday_alert.get_monitor().run_now(push=push, force_session=force, include_market=include_market)
    except Exception as e:
        raise HTTPException(502, f"盘中扫描失败：{type(e).__name__}: {e}") from e
    if res.get("skipped") == "closed_no_push":
        raise HTTPException(400, res.get("push_reason") or "非交易时段禁止强制真实推送，请改用 push=false 试扫")
    return _ok(response, res)


def mount(app) -> bool:
    """挂载路由，并在应用 startup/shutdown 时启停盘中提醒守护线程（兼容已有 lifespan）。"""
    from engines import intraday_alert
    cfg_enabled = (os.environ.get("CONFIG_API_ENABLED") or "1").strip().lower() not in ("0", "false", "no", "off")
    bind_host = (os.environ.get("HOST") or "127.0.0.1").strip().lower()
    if cfg_enabled and bind_host in _LOCAL_HOSTS:
        app.include_router(router)
    else:
        why = "CONFIG_API_ENABLED=0" if not cfg_enabled else f"HOST={bind_host} 非本机地址"
        print(f"[intraday-alert] {why}，仅保留后台守护线程，未挂载配置与状态路由")
    mon = intraday_alert.get_monitor()

    def _start() -> None:
        try:
            mon.start()
        except Exception as e:  # noqa: BLE001
            print(f"[intraday-alert] 守护线程启动失败，服务照常运行：{type(e).__name__}: {e}")

    def _stop() -> None:
        try:
            mon.stop()
        except Exception:
            pass

    if hasattr(app, "add_event_handler"):
        app.add_event_handler("startup", _start)
        app.add_event_handler("shutdown", _stop)
        return True

    prev_lifespan = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def _wrapped(_app):
        async with prev_lifespan(_app):
            _start()
            try:
                yield
            finally:
                _stop()

    app.router.lifespan_context = _wrapped
    return True


__all__ = ["router", "mount"]
