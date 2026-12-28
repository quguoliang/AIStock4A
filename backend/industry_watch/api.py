"""只开放本地归档、人工复核和预览，无外部检索或投递接口。"""
from __future__ import annotations

import os
import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from data_paths import DATA_PATH
from .service import board

router = APIRouter(prefix="/api/industry-watch", tags=["行业追踪"])


def handle(request, action, data):
    user = getattr(request.state, "user", None)
    required = getattr(getattr(request.app.state, "auth_config", None), "required", False)
    protected = required or os.getenv("STORAGE_READ", "").lower() == "db" or os.getenv("AUTH_REQUIRED") == "1"
    headers = {"Cache-Control": "private, no-store"}
    if not user and protected:
        return JSONResponse({"message": "请先登录"}, 401, headers=headers)
    # 单机匿名档独立于登录用户，owner 永远不从请求参数获取。
    owner = ("user:" + (user.get("owner") or "default")) if user else "local"
    try:
        payload = board(DATA_PATH, owner, action, data)
        return JSONResponse(payload, headers=headers)
    except (ValueError, TypeError, OverflowError) as exc:
        return JSONResponse({"message": str(exc) if isinstance(exc, ValueError) else "参数格式错误"},
                            400, headers=headers)
    except (sqlite3.Error, OSError):
        return JSONResponse({"message": "独立档案暂不可用，请稍后刷新"}, 503, headers=headers)


@router.get("")
def overview(request: Request, day: str = ""):
    return handle(request, "read", {"day": day})


@router.post("/{action}")
def update(action: str, request: Request, body: dict):
    if action not in ("topic", "collect", "verify", "freeze"):
        return JSONResponse({"message": "未知操作"}, 404)
    return handle(request, action, body)

