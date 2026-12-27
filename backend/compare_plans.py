"""多股比对的方案保存：按用户隔离，只存展示参数，不存行情数据。

owner_kv 的 DB 档按请求 owner 自动隔离；
multi 档下匿名不读也不写 default 域（那是超管个人数据域，读会串号）。
方案里只有 codes / 时间轴模式 / 区间 / 量能口径 / 复权 / 周期这类参数，
比对结果一律现场算，不落盘，避免缓存旧行情。
"""
from __future__ import annotations

from datetime import datetime
from uuid import uuid4

import owner_kv
from data_paths import safe_slug
from engines.compare import (DEFAULT_WINDOW, MAX_CODES, VALID_FQ, VALID_MODES,
                             VALID_PERIODS, VALID_VIEWS, VALID_VOL_STYLES,
                             VALID_VOLS, WINDOW_CHOICES)

NS = "compare_plans"
MAX_PLANS = 20
MAX_NAME = 40


def _user(request=None):
    return getattr(getattr(request, "state", None), "user", None)


def _guard(request=None):
    # 本地版本使用 auth_config 与 STORAGE_READ，保留原有单机文件模式。
    cfg = getattr(getattr(getattr(request, "app", None), "state", None), "auth_config", None)
    if (getattr(cfg, "required", False) or owner_kv._db_mode()) and not _user(request):
        raise PermissionError("请先登录再保存比对方案")


def _namespace(request):
    # DB 由请求上下文注入 owner。文件模式区分匿名方案和登录用户。
    user = _user(request)
    if owner_kv._db_mode() or not user:
        return NS
    return f"{NS}_{safe_slug(user.get('owner') or 'default')}"


def _all(request=None) -> list[dict]:
    d = owner_kv.kv_get(_namespace(request), {})
    plans = d.get("plans") if isinstance(d, dict) else None
    return [p for p in plans if isinstance(p, dict)] if isinstance(plans, list) else []


def list_plans(request=None) -> dict:
    _guard(request)
    return {"plans": _all(request), "max": MAX_PLANS, "max_codes": MAX_CODES}


def _clean(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("方案格式不正确")
    name = str(payload.get("name") or "").strip()[:MAX_NAME]
    if not name:
        raise ValueError("请填写方案名称")
    codes = payload.get("codes")
    if isinstance(codes, str):
        codes = [c.strip() for c in codes.split(",") if c.strip()]
    if not isinstance(codes, (list, tuple)) or not (2 <= len(codes) <= MAX_CODES):
        raise ValueError(f"方案需要 2~{MAX_CODES} 只股票")
    codes = [str(c).strip().lower() for c in codes]
    if len(set(codes)) != len(codes):
        raise ValueError("方案里有重复股票")
    mode = payload.get("mode") or "absolute"
    vol = payload.get("vol") or "ma20"
    fq = payload.get("fq") or "qfq"
    period = payload.get("period") or "day"
    if mode not in VALID_MODES:
        raise ValueError("mode 仅支持 absolute / relative")
    if vol not in VALID_VOLS:
        raise ValueError("vol 仅支持 ma20 / turnover")
    if fq not in VALID_FQ:
        raise ValueError("fq 仅支持 qfq / bfq / hfq")
    if period not in VALID_PERIODS:
        raise ValueError("period 仅支持 day / week / month / year")
    try:
        window = int(payload.get("window") or DEFAULT_WINDOW)
    except (TypeError, ValueError) as e:
        raise ValueError("window 必须是交易日数量") from e
    if window not in WINDOW_CHOICES:
        raise ValueError("window 仅支持 60 / 120 / 250 个交易日")
    view = payload.get("view") or "line"
    if view not in VALID_VIEWS:
        raise ValueError("view 仅支持 line / candle")
    vol_style = payload.get("vol_style") or "bar"
    if vol_style not in VALID_VOL_STYLES:
        raise ValueError("vol_style 仅支持 bar / line")
    focus = str(payload.get("focus") or "").strip().lower() or None
    if focus and focus not in codes:
        focus = None
    ranges = payload.get("ranges") or {}
    if not isinstance(ranges, dict):
        raise ValueError("ranges 必须是按股票代码索引的对象")
    clean_ranges = {}
    for k, v in ranges.items():
        c = str(k).strip().lower()
        if c not in codes or not isinstance(v, dict):
            continue
        f, t = v.get("from"), v.get("to")
        clean_ranges[c] = {"from": f if isinstance(f, str) else None,
                           "to": t if isinstance(t, str) else None}
    from engines.compare import validate_params
    validate_params(codes, mode, vol, fq, period, clean_ranges,
                    payload.get("from"), payload.get("to"), window)
    return {"name": name, "codes": codes, "mode": mode, "vol": vol,
            "fq": fq, "period": period, "ranges": clean_ranges,
            "window": window, "view": view, "vol_style": vol_style, "focus": focus,
            "from": payload.get("from") if isinstance(payload.get("from"), str) else None,
            "to": payload.get("to") if isinstance(payload.get("to"), str) else None}


def save_plan(payload: dict, request=None) -> dict:
    _guard(request)
    p = _clean(payload)
    plans = _all(request)
    pid = str(payload.get("id") or "").strip()
    if pid:
        found = False
        for i, old in enumerate(plans):
            if str(old.get("id")) == pid:
                p["id"] = pid
                p["created_at"] = old.get("created_at")
                p["updated_at"] = datetime.now().isoformat(timespec="seconds")
                plans[i] = p
                found = True
                break
        if not found:
            raise ValueError("方案不存在")
    else:
        if len(plans) >= MAX_PLANS:
            raise ValueError(f"最多保存 {MAX_PLANS} 个方案，请先删除一个")
        p["id"] = uuid4().hex
        p["created_at"] = datetime.now().isoformat(timespec="seconds")
        plans.append(p)
    owner_kv.kv_set(_namespace(request), {"plans": plans})
    return {"plans": plans, "saved": p}


def delete_plan(pid: str, request=None) -> dict:
    _guard(request)
    plans = [p for p in _all(request) if str(p.get("id")) != str(pid)]
    owner_kv.kv_set(_namespace(request), {"plans": plans})
    return {"plans": plans}


__all__ = ["NS", "MAX_PLANS", "list_plans", "save_plan", "delete_plan"]
