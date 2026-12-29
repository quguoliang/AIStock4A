"""提供按账户隔离的订阅、后台首轮核验、联网同步和预览。"""
from __future__ import annotations

import os
import sqlite3
import threading

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask

from data_paths import DATA_PATH
from .runner import Busy, first_scan, live_options as _live_sync_options, sync_lock
from .service import board

router = APIRouter(prefix="/api/industry-watch", tags=["行业追踪"])
_SYNC_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _owner_lock(owner: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _SYNC_LOCKS.get(owner)
        if lock is None:
            lock = threading.Lock()
            _SYNC_LOCKS[owner] = lock
        return lock


def schedule_status():
    from scheduler.api import _holder
    scheduler = _holder.get("scheduler")
    state = dict(enabled=False, time="19:10", message="每日调度未运行")
    try:
        if scheduler and scheduler.backend.running:
            if scheduler.dry_run:
                state["message"] = "调度处于演练模式，不会自动联网"
            else:
                for job in scheduler.backend.list():
                    if job["id"] == "industry_watch":
                        state.update(enabled=True, message="每天 19:10 自动追踪（北京时间）",
                                     next_run_at=job.get("next_run_at"))
                        break
    except Exception:
        state["message"] = "调度状态不可用"
    return state


def handle(request, action, data):
    user = getattr(request.state, "user", None)
    required = getattr(getattr(request.app.state, "auth_config", None), "required", False)
    protected = required or os.getenv("STORAGE_READ", "").lower() == "db" or os.getenv("AUTH_REQUIRED") == "1"
    headers = {"Cache-Control": "private, no-store"}
    if not user and protected:
        return JSONResponse({"message": "请先登录"}, 401, headers=headers)
    # 单机匿名档独立于登录用户，owner 永远不从请求参数获取。
    owner = ("user:" + (user.get("owner") or "default")) if user else "local"
    lock = None
    if action == "sync":
        lock = _owner_lock(owner)
        if not lock.acquire(blocking=False):
            return JSONResponse({"message": "联网同步正在进行中，请稍候"}, 409, headers=headers)
    try:
        if action == "sync":
            with sync_lock(DATA_PATH, owner):
                payload = board(DATA_PATH, owner, "collect", data, **_live_sync_options())
        else:
            payload = board(DATA_PATH, owner, action, data)
        background = None
        payload["schedule"] = schedule_status()
        if action == "topic" and not data.get("key") and data.get("active", True):
            background = BackgroundTask(first_scan, DATA_PATH, owner, payload["result"])
        return JSONResponse(payload, headers=headers, background=background)
    except Busy:
        return JSONResponse({"message": "自动追踪正在进行中，请稍候"}, 409, headers=headers)
    except (ValueError, TypeError, OverflowError) as exc:
        return JSONResponse({"message": str(exc) if isinstance(exc, ValueError) else "参数格式错误"},
                            400, headers=headers)
    except (sqlite3.Error, OSError):
        return JSONResponse({"message": "独立档案暂不可用，请稍后刷新"}, 503, headers=headers)
    finally:
        if lock is not None:
            lock.release()


@router.get("")
def overview(request: Request, day: str = ""):
    return handle(request, "read", {"day": day})


@router.post("/{action}")
def update(action: str, request: Request, body: dict):
    if action not in ("topic", "collect", "verify", "freeze", "sync"):
        return JSONResponse({"message": "未知操作"}, 404)
    return handle(request, action, body)
