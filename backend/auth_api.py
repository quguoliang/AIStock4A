"""认证与用户管理路由 + 请求级 owner 注入中间件。

挂载方式（与 config_api / scheduler 一致，可选、失败不影响主服务）：
    import auth_api
    auth_api.mount(app)

宽松/强制两档 + 精准防护：
  AUTH_REQUIRED=0（默认）：无 token 落到 owner=default，现有前端与影子差分照常用；
                          带 token 则注入对应 owner。
  AUTH_REQUIRED=1：/api/* 除白名单外一律要求有效 access token，否则 401。
  AUTH_WRITE_GUARD=1（默认，独立于上面两档）：即使宽松档，所有会改动持仓/盈亏的
                    写接口（POST/PUT/PATCH/DELETE /api/holdings*）仍必须登录，否则 401；
                    GET 与所有行情接口不受影响。用 AUTH_WRITE_GUARD=0 可关闭该保护。

owner 只从 token 解析，请求体/查询参数里的 owner 一律忽略 —— 这是隔离的红线。
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

import auth
from auth import (AuthConfig, AuthError, UserStore, current_owner, current_user,
                  decode_token, make_token)

HERE = os.path.dirname(os.path.abspath(__file__))

# 未登录也允许的路由：登录、注册、令牌刷新、健康检查与首页外壳。
# 强制鉴权模式下，/api/upstream/status、OpenAPI 文档与 /static/ops-config* 一律需登录。
_PUBLIC_EXACT = {
    "/api/auth/login", "/api/auth/register", "/api/auth/refresh", "/api/health", "/",
}
_PUBLIC_PREFIX = ("/static",)
_DOCS_PATHS = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "0:0:0:0:0:0:0:1"}

_LOGIN_WINDOW_SEC = 300.0
_LOGIN_MAX_FAILS = 15
_login_fails: dict[str, list[float]] = {}
_login_lock = threading.Lock()

router = APIRouter(prefix="/api/auth", tags=["auth"])

_cfg: AuthConfig | None = None
_store: UserStore | None = None


def _ctx() -> tuple[AuthConfig, UserStore]:
    global _cfg, _store
    if _cfg is None or _store is None:
        raise RuntimeError("auth_api 未挂载")
    return _cfg, _store


def _store_from_request(request: Request) -> UserStore:
    """优先复用服务挂载时的 store；测试里可直接注入 app.state.user_store。"""
    injected = getattr(request.app.state, "user_store", None)
    return injected or _ctx()[1]


def _bearer(request: Request) -> str | None:
    h = request.headers.get("authorization") or ""
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return None


def _ver_ok(user: dict, claims: dict) -> bool:
    """token 版本是否仍有效。注意 ver=0 是合法的初始值，不能用 `or` 兜底。"""
    try:
        cur = int(user.get("token_ver") if user.get("token_ver") is not None else 0)
        seen = int(claims.get("ver") if claims.get("ver") is not None else -1)
        return cur == seen
    except (TypeError, ValueError):
        return False


# 写持仓/盈亏数据的接口前缀：这些会真正改动个人资产，宽松档下也要拦。
# 读接口（GET）与所有行情/关注/擒龙接口不受影响，保持匿名可读。
_WRITE_GUARD_PREFIX = "/api/holdings"
_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def needs_write_auth(method: str, path: str) -> bool:
    """是否属于「会改动持仓」的写接口（精准防护判定，供中间件与自检复用）。"""
    return method.upper() in _WRITE_METHODS and (
        path == _WRITE_GUARD_PREFIX or path.startswith(_WRITE_GUARD_PREFIX + "/"))


def _user_from_token(token: str | None, cfg: AuthConfig,
                     store: UserStore) -> dict | None:
    if not token:
        return None
    try:
        payload = decode_token(token, cfg, expect_typ="access")
    except AuthError:
        return None
    user = store.get(payload.get("sub") or "")
    if not user or user.get("disabled"):
        return None
    if not _ver_ok(user, payload):
        return None                       # 已改密/禁用/改角色，旧 token 吊销
    # token 里的 owner 只作参考，真实归属以库里的用户为准，防篡改。
    return user


def _issue(user: dict, cfg: AuthConfig) -> dict:
    sub = user["username"]
    ver = int(user.get("token_ver") or 0)
    owner = user.get("owner") or "default"
    role = user.get("role") or "user"
    access = make_token(sub, role, ver, owner, "access", cfg.access_ttl, cfg)
    refresh = make_token(sub, role, ver, owner, "refresh", cfg.refresh_ttl, cfg)
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "Bearer",
        "expires_in": cfg.access_ttl,
        "must_change_password": bool(user.get("must_change_pw")),
        "user": {"username": sub, "role": role, "owner": owner,
                 "display_name": user.get("display_name") or sub},
    }


def _env_flag(name: str, default: bool) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


def _client_ip(request: Request | None) -> str:
    if request is None:
        return "unknown"
    direct = (request.client.host if request.client else "") or ""
    if direct in _LOCAL_HOSTS:
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            return real_ip
        xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        if xff:
            return xff
    return direct or "unknown"


def _check_login_rate(ip: str) -> None:
    now = time.monotonic()
    cutoff = now - _LOGIN_WINDOW_SEC
    with _login_lock:
        if len(_login_fails) > 4096:
            stale = [k for k, ts in _login_fails.items() if not ts or ts[-1] <= cutoff]
            for k in stale:
                _login_fails.pop(k, None)
        recent = [t for t in _login_fails.get(ip, ()) if t > cutoff]
        if recent:
            _login_fails[ip] = recent
        else:
            _login_fails.pop(ip, None)
        if len(recent) >= _LOGIN_MAX_FAILS:
            raise HTTPException(status_code=429, detail="登录失败次数过多，请 5 分钟后再试")


def _record_login_result(ip: str, ok: bool) -> None:
    now = time.monotonic()
    cutoff = now - _LOGIN_WINDOW_SEC
    with _login_lock:
        if ok:
            _login_fails.pop(ip, None)
            return
        recent = [t for t in _login_fails.get(ip, ()) if t > cutoff]
        recent.append(now)
        _login_fails[ip] = recent


def auth_required_active(app: Any) -> bool:
    acfg = getattr(getattr(app, "state", None), "auth_config", None)
    return bool(acfg and getattr(acfg, "enabled", False) and getattr(acfg, "required", False))


def can_mount_local_or_admin(app: Any, allow_remote_flag: str | None = None) -> tuple[bool, str]:
    """判断敏感运维路由（config / sync / intraday-alert）是否允许挂载。

    - AUTH_REQUIRED=1：认证模块已就绪即挂载，改为在请求级校验管理员 JWT（不受 HOST=0.0.0.0 限制）。
    - AUTH_REQUIRED=0：沿用旧口径，仅当 HOST 为本机地址时挂载。
    """
    if not _env_flag("CONFIG_API_ENABLED", True):
        return False, "CONFIG_API_ENABLED=0"
    req_env = _env_flag("AUTH_ENABLED", True) and _env_flag("AUTH_REQUIRED", False)
    if req_env:
        if not auth_required_active(app):
            return False, "AUTH_REQUIRED=1 但认证模块未就绪"
        if allow_remote_flag and not _env_flag(allow_remote_flag, True):
            return False, f"{allow_remote_flag}=0"
        return True, "admin"
    bind_host = (os.environ.get("HOST") or "127.0.0.1").strip().lower()
    if bind_host in _LOCAL_HOSTS:
        return True, "local"
    return False, f"HOST={bind_host} 非本机地址"


def require_local_or_admin(request: Request, label: str = "此接口",
                           allow_remote_flag: str | None = None) -> None:
    """请求级守卫：强制鉴权模式下要求已登录 admin（忽略反向代理 127.0.0.1 来源），否则仅限本机直连。"""
    req_env = _env_flag("AUTH_ENABLED", True) and _env_flag("AUTH_REQUIRED", False)
    if req_env or auth_required_active(request.app):
        if not auth_required_active(request.app):
            raise HTTPException(status_code=503, detail="认证模块未就绪，已拒绝访问")
        if allow_remote_flag and not _env_flag(allow_remote_flag, True):
            raise HTTPException(status_code=403, detail=f"{label}已禁止远程访问（{allow_remote_flag}=0）")
        user = getattr(request.state, "user", None)
        if not user:
            raise HTTPException(status_code=401, detail="未登录或凭据已失效，请先登录")
        if user.get("role") != "admin":
            raise HTTPException(status_code=403, detail=f"{label}仅超级管理员可访问")
        return
    bind_host = (os.environ.get("HOST") or "127.0.0.1").strip().lower()
    if bind_host not in _LOCAL_HOSTS:
        raise HTTPException(status_code=403, detail=f"HOST={bind_host} 非本机监听地址，已禁止远程访问")
    direct = (request.client.host if request.client else "") or ""
    if direct not in _LOCAL_HOSTS:
        raise HTTPException(status_code=403, detail=f"{label}只允许本机访问（127.0.0.1 / localhost）")


def _require_admin(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not user or user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="仅超级管理员可执行")
    return user


# ------------------------------------------------------------ 登录 / 令牌
@router.post("/login")
def login(payload: dict = Body(...), request: Request = None) -> dict:
    cfg, _ = _ctx()
    ip = _client_ip(request)
    _check_login_rate(ip)
    store = _store_from_request(request)
    user = store.authenticate(payload.get("username") or "", payload.get("password") or "")
    if not user:
        _record_login_result(ip, False)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    _record_login_result(ip, True)
    return _issue(user, cfg)


@router.post("/register")
def register(payload: dict = Body(...), request: Request = None) -> dict:
    """公开注册。默认关闭（AUTH_ALLOW_REGISTER=1 才开）；新用户 role 固定 user、
    owner=username，不能自选 owner/role，防止越权建超管或挂到别人数据下。
    """
    if (os.environ.get("AUTH_ALLOW_REGISTER") or "").strip().lower() not in (
            "1", "true", "yes", "on"):
        raise HTTPException(status_code=403, detail="注册未开放，请联系管理员建号")
    cfg, _ = _ctx()
    store = _store_from_request(request)
    username = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    if len(username) < 3 or len(username) > 32:
        raise HTTPException(status_code=400, detail="用户名需 3-32 字符")
    if not username.replace("_", "").replace("-", "").isalnum():
        raise HTTPException(status_code=400, detail="用户名只能含字母数字、下划线、连字符")
    try:
        user = store.create(username, password, role="user", owner=username,
                            display_name=payload.get("display_name"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _issue(user, cfg)


@router.post("/refresh")
def refresh(payload: dict = Body(...), request: Request = None) -> dict:
    cfg, _ = _ctx()
    store = _store_from_request(request)
    token = payload.get("refresh_token") or ""
    try:
        claims = decode_token(token, cfg, expect_typ="refresh")
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e))
    user = store.get(claims.get("sub") or "")
    if not user or user.get("disabled"):
        raise HTTPException(status_code=401, detail="用户不可用")
    if not _ver_ok(user, claims):
        raise HTTPException(status_code=401, detail="凭据已失效，请重新登录")
    return _issue(user, cfg)


@router.get("/me")
def me(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(status_code=401, detail="未登录")
    return {"username": user["username"], "role": user.get("role"),
            "owner": user.get("owner") or "default",
            "display_name": user.get("display_name") or user["username"],
            "must_change_password": bool(user.get("must_change_pw"))}


@router.post("/logout")
def logout(request: Request) -> dict:
    """JWT 无状态，logout 靠前端丢弃 token；这里 bump 版本号强制吊销当前令牌。"""
    user = getattr(request.state, "user", None)
    if user:
        _store_from_request(request)._bump(user["username"])
    return {"ok": True}


@router.post("/change-password")
def change_password(payload: dict = Body(...), request: Request = None) -> dict:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(status_code=401, detail="未登录")
    old = payload.get("old_password") or ""
    new = payload.get("new_password") or ""
    store = _store_from_request(request)
    fresh = store.authenticate(user["username"], old)
    if not fresh:
        raise HTTPException(status_code=400, detail="原密码错误")
    store.set_password(user["username"], new)
    store.clear_must_change(user["username"])
    return {"ok": True, "note": "密码已更新，请用新 token 重新登录"}


# ------------------------------------------------------------ 用户管理（超管）
@router.get("/users")
def list_users(request: Request) -> dict:
    _require_admin(request)
    return {"items": _store_from_request(request).list_users()}


@router.post("/users")
def create_user(payload: dict = Body(...), request: Request = None) -> dict:
    _require_admin(request)
    store = _store_from_request(request)
    try:
        user = store.create(
            payload.get("username") or "", payload.get("password") or "",
            role=payload.get("role") or "user",
            owner=(payload.get("owner") or "").strip() or None,
            display_name=payload.get("display_name"),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "user": {k: user[k] for k in
                                 ("username", "role", "owner", "display_name")}}


@router.patch("/users/{username}")
def patch_user(username: str, payload: dict = Body(...), request: Request = None) -> dict:
    _require_admin(request)
    store = _store_from_request(request)
    if not store.get(username):
        raise HTTPException(status_code=404, detail="用户不存在")
    if username == "admin" and payload.get("role") == "user":
        raise HTTPException(status_code=400, detail="不能降级超管")
    try:
        if "password" in payload:
            store.set_password(username, payload["password"])
        if "role" in payload:
            store.set_role(username, payload["role"])
        if "disabled" in payload:
            store.set_disabled(username, bool(payload["disabled"]))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


# ------------------------------------------------------------ 中间件
def _is_public(path: str) -> bool:
    return path in _PUBLIC_EXACT or any(path.startswith(p) for p in _PUBLIC_PREFIX)


def install(app: FastAPI, cfg: AuthConfig | None = None,
            store: UserStore | None = None) -> tuple[AuthConfig, UserStore]:
    global _cfg, _store
    from db.repository import get_repository
    cfg = cfg or AuthConfig()
    store = store or UserStore(get_repository().connection)
    cfg_ok = store.ensure_admin(cfg)
    if cfg_ok:
        print(f"[auth] 已创建超管 {cfg.admin_user}（首次登录请改密）", flush=True)
    _cfg, _store = cfg, store
    app.state.auth_config = cfg
    app.state.user_store = store

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        token_owner, token_user = "default", None
        token = _bearer(request)
        user = _user_from_token(token, cfg, store)
        if user:
            token_owner = user.get("owner") or "default"
            token_user = user
        # contextvar 设置 → 下游 repository 自动按这个 owner 读写；请求结束重置。
        o_tok = current_owner.set(token_owner)
        u_tok = current_user.set(user)
        request.state.user = user
        try:
            path = request.url.path
            must_auth = False
            if request.method != "OPTIONS":
                # 全站强制档：所有 /api/*（白名单外）、文档与运维快照都要登录
                must_auth = cfg.required and path_needs_auth(path) and not user
                # 精准防护（默认开）：宽松档下，改动持仓的写接口仍必须登录。
                # 这样匿名能看行情和持仓（按需登录体验不变），但删/改/加持仓一律拦下。
                if not user and cfg.write_guard and needs_write_auth(request.method, path):
                    must_auth = True
            if must_auth:
                return JSONResponse({"detail": "未登录或凭据已失效，请先登录"},
                                    status_code=401)
            return await call_next(request)
        finally:
            current_owner.reset(o_tok)
            current_user.reset(u_tok)

    app.include_router(router)
    return cfg, store


def path_needs_auth(path: str) -> bool:
    """强制档下需要鉴权的路径：所有 /api/*（白名单除外）、API 文档与运维快照。"""
    if path in _DOCS_PATHS or path.startswith("/static/ops-config"):
        return True
    if not path.startswith("/api/"):
        return False
    return not _is_public(path)


def mount(app: FastAPI) -> tuple[AuthConfig, UserStore] | None:
    """按 AUTH_ENABLED 决定是否挂载；失败降级不影响主服务。"""
    cfg = AuthConfig()
    if not cfg.enabled:
        return None
    return install(app, cfg)


__all__ = [
    "mount", "install", "AuthConfig", "UserStore", "router",
    "auth_required_active", "can_mount_local_or_admin", "require_local_or_admin",
]
