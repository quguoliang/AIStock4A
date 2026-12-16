"""本地一键数据同步（EOD / 快照构建）后台触发与状态查询路由（仅本机）。

路由（前缀 /api/sync）：
  GET  /api/sync/status   当前同步状态、阶段、最近日志与 market.json 就绪情况
  POST /api/sync/run      启动一次后台同步（mode: quick | eod | full | rebuild，单实例防重）
  POST /api/sync/cancel   终止当前运行中的同步进程组（含子进程）

安全约束（与 config_api.py / intraday_alert_api.py 一致）：
  1. 严格白名单 mode → 固定命令参数，绝不拼接 shell 或透传任意参数。
  2. 仅本机可访问（同时校验 HOST 与 client.host）；CONFIG_API_ENABLED=0 或 HOST 非本机时不挂载路由。
  3. 子进程设 ASTOCK_OPS_SNAPSHOT=0，避免覆盖常驻服务实例快照；服务退出时自动回收子进程组。
"""
from __future__ import annotations

import collections
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from data_paths import DATA_DIR

HERE = os.path.dirname(os.path.abspath(__file__))
SNAP = os.path.join(DATA_DIR, "snapshot")
CN_TZ = timezone(timedelta(hours=8))
_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "0:0:0:0:0:0:0:1"}
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

MODES: dict[str, dict[str, Any]] = {
    "quick": {
        "label": "快速同步（基础快照）",
        "desc": "抓取指数、板块、持仓/自选日K与情绪并生成快照（约 1–2 分钟，跳过 5000 股成分扫描与 AI 研报）",
        "args": ["-m", "jobs.eod", "--quick"],
    },
    "eod": {
        "label": "全量同步（含成分股）",
        "desc": "完整 EOD（含 124 个行业成分股与全市场关注池/突破候选池，首次约 8–15 分钟，支持断点续跑；跳过 AI 研报）",
        "args": ["-m", "jobs.eod", "--skip-research"],
    },
    "full": {
        "label": "完整 EOD（含 AI 研报）",
        "desc": "在全量同步基础上额外生成持仓与 Top20 个股研究档案（首次耗时较长）",
        "args": ["-m", "jobs.eod"],
    },
    "rebuild": {
        "label": "仅重建本地快照",
        "desc": "跳过网络抓取，直接用本地已有 raw 数据重建快照（约数秒）",
        "args": ["-m", "jobs.eod", "--skip-fetch", "--skip-research"],
    },
}

router = APIRouter(prefix="/api/sync", tags=["sync"])


def _now_str() -> str:
    return datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _today_str() -> str:
    return datetime.now(CN_TZ).strftime("%Y-%m-%d")


def _clean_line(line: str) -> str:
    s = _ANSI_RE.sub("", line.rstrip("\r\n"))
    s = _CTRL_RE.sub("", s)
    return s[:300]


def _market_info() -> tuple[bool, str | None, str | None]:
    p = os.path.join(SNAP, "market.json")
    if not os.path.isfile(p):
        return False, None, None
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return True, d.get("date"), d.get("generated_at")
    except (OSError, ValueError):
        pass
    return True, None, None


def _kill_group(proc: subprocess.Popen, sig: int) -> None:
    try:
        if os.name != "nt":
            os.killpg(proc.pid, sig)
        else:
            proc.terminate() if sig == signal.SIGTERM else proc.kill()
    except ProcessLookupError:
        pass
    except OSError:
        try:
            proc.terminate() if sig == signal.SIGTERM else proc.kill()
        except OSError:
            pass


class SyncRunner:
    """单实例后台 EOD 同步调度器。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._cancel_requested = False
        self.run_id: str | None = None
        self.mode: str | None = None
        self.status: str = "idle"
        self.step: str = ""
        self.started_at: str | None = None
        self.finished_at: str | None = None
        self._started_ts: float = 0.0
        self._finished_ts: float = 0.0
        self.exit_code: int | None = None
        self.log_file: str | None = None
        self._logs: collections.deque[str] = collections.deque(maxlen=200)

    def _is_running_locked(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _snapshot_locked(self) -> dict[str, Any]:
        running = self._is_running_locked()
        elapsed = 0.0
        if self._started_ts:
            end_ts = time.time() if running else (self._finished_ts or time.time())
            elapsed = max(0.0, round(end_ts - self._started_ts, 1))
        has_market, mdate, mgen = _market_info()
        meta = MODES.get(self.mode or "") or {}
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "mode_label": meta.get("label") or "",
            "status": "running" if running else self.status,
            "running": running,
            "step": self.step,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_sec": elapsed,
            "exit_code": self.exit_code,
            "log_file": self.log_file,
            "logs": list(self._logs)[-80:],
            "has_market": has_market,
            "market_date": mdate,
            "market_generated_at": mgen,
            "modes": [
                {"id": k, "label": v["label"], "desc": v["desc"]}
                for k, v in MODES.items()
            ],
        }

    def describe(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked()

    def start(self, mode: str) -> tuple[bool, str, dict[str, Any]]:
        if mode not in MODES:
            raise ValueError(f"不支持的同步模式：{mode}（可选：{', '.join(MODES)}）")
        with self._lock:
            if self._is_running_locked():
                return False, "已有同步任务正在运行，请等待完成或先取消", self._snapshot_locked()
            args = MODES[mode]["args"]
            env = dict(os.environ)
            env["PYTHONUNBUFFERED"] = "1"
            env["ASTOCK_OPS_SNAPSHOT"] = "0"
            popen_kw: dict[str, Any] = {
                "cwd": HERE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "bufsize": 1,
                "env": env,
            }
            if os.name != "nt":
                popen_kw["start_new_session"] = True
            proc = subprocess.Popen([sys.executable, *args], **popen_kw)
            rid = uuid.uuid4().hex[:10]
            self._proc = proc
            self._cancel_requested = False
            self.run_id = rid
            self.mode = mode
            self.status = "running"
            self.step = f"正在启动：{MODES[mode]['label']}"
            self.started_at = _now_str()
            self.finished_at = None
            self._started_ts = time.time()
            self._finished_ts = 0.0
            self.exit_code = None
            self.log_file = f"logs/eod-{_today_str()}.log"
            self._logs.clear()
            self._logs.append(f"[{datetime.now(CN_TZ):%H:%M:%S}] 已启动：{MODES[mode]['label']}")
            t = threading.Thread(target=self._watch, args=(proc, rid), name=f"sync-eod-{rid}", daemon=True)
            t.start()
            return True, "", self._snapshot_locked()

    def _watch(self, proc: subprocess.Popen, rid: str) -> None:
        try:
            if proc.stdout is not None:
                for raw in proc.stdout:
                    line = _clean_line(raw)
                    if not line.strip():
                        continue
                    with self._lock:
                        if self.run_id != rid:
                            continue
                        self._logs.append(line)
                        if "[RUN] " in line:
                            self.step = line.split("[RUN] ", 1)[1].strip()[:120]
                        elif "[OK] " in line and not line.startswith("   "):
                            self.step = line.split("[OK] ", 1)[1].strip()[:120]
                        elif "[FAIL] " in line:
                            self.step = line.split("[FAIL] ", 1)[1].strip()[:120]
        except Exception:
            pass
        finally:
            try:
                rc = proc.wait()
            except Exception:
                rc = -1
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
            with self._lock:
                if self.run_id != rid:
                    return
                self._proc = None
                self.exit_code = rc
                self.finished_at = _now_str()
                self._finished_ts = time.time()
                if self._cancel_requested:
                    self.status = "cancelled"
                    self.step = "已手动取消同步"
                elif rc == 0:
                    self.status = "ok"
                    self.step = "同步完成"
                elif rc == 1:
                    self.status = "partial"
                    self.step = "部分抓取失败，已用可用数据生成快照"
                else:
                    self.status = "failed"
                    self.step = f"同步失败（退出码 {rc}）"

    def cancel(self) -> tuple[bool, str, dict[str, Any]]:
        with self._lock:
            if not self._is_running_locked():
                return False, "当前没有正在运行的同步任务", self._snapshot_locked()
            proc = self._proc
            assert proc is not None
            self._cancel_requested = True
            self.step = "正在取消同步任务…"
            self._logs.append(f"[{datetime.now(CN_TZ):%H:%M:%S}] 收到取消请求，正在停止子进程…")
            snap = self._snapshot_locked()

        def _terminate() -> None:
            _kill_group(proc, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _kill_group(proc, getattr(signal, "SIGKILL", signal.SIGTERM))

        threading.Thread(target=_terminate, name="sync-cancel", daemon=True).start()
        return True, "", snap

    def stop(self) -> None:
        with self._lock:
            proc = self._proc if self._is_running_locked() else None
            if proc is not None:
                self._cancel_requested = True
        if proc is None:
            return
        _kill_group(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            _kill_group(proc, getattr(signal, "SIGKILL", signal.SIGTERM))


_RUNNER: SyncRunner | None = None
_RUNNER_LOCK = threading.Lock()


def get_runner() -> SyncRunner:
    global _RUNNER
    if _RUNNER is None:
        with _RUNNER_LOCK:
            if _RUNNER is None:
                _RUNNER = SyncRunner()
    return _RUNNER


def _ok(response: Response, data: Any) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return {"code": 0, "data": data}


def _require_local(request: Request) -> None:
    bind_host = (os.environ.get("HOST") or "127.0.0.1").strip().lower()
    if bind_host not in _LOCAL_HOSTS:
        raise HTTPException(403, f"HOST={bind_host} 非本机监听地址，已禁止远程触发数据同步")
    client_host = (request.client.host if request.client else "") or ""
    if client_host not in _LOCAL_HOSTS:
        raise HTTPException(403, "数据同步接口只允许本机访问（127.0.0.1 / localhost）")


@router.get("/status")
def sync_status(request: Request, response: Response):
    _require_local(request)
    return _ok(response, get_runner().describe())


@router.post("/run")
def sync_run(request: Request, response: Response, payload: dict = Body(default={})):
    _require_local(request)
    if payload is not None and not isinstance(payload, dict):
        raise HTTPException(400, "请求体必须是 JSON 对象")
    raw_mode = (payload or {}).get("mode", "quick")
    if not isinstance(raw_mode, str):
        raise HTTPException(400, "mode 必须是字符串")
    mode = raw_mode.strip().lower() or "quick"
    try:
        started, reason, status = get_runner().start(mode)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"启动同步进程失败：{type(e).__name__}: {e}") from e
    return _ok(response, {"started": started, "reason": reason, "status": status})


@router.post("/cancel")
def sync_cancel(request: Request, response: Response):
    _require_local(request)
    cancelled, reason, status = get_runner().cancel()
    return _ok(response, {"cancelled": cancelled, "reason": reason, "status": status})


def mount(app) -> bool:
    """挂载本地数据同步路由，并在应用退出时回收运行中的子进程组。"""
    cfg_enabled = (os.environ.get("CONFIG_API_ENABLED") or "1").strip().lower() not in ("0", "false", "no", "off")
    bind_host = (os.environ.get("HOST") or "127.0.0.1").strip().lower()
    if not (cfg_enabled and bind_host in _LOCAL_HOSTS):
        why = "CONFIG_API_ENABLED=0" if not cfg_enabled else f"HOST={bind_host} 非本机地址"
        print(f"[sync] {why}，未挂载本地数据同步路由")
        return False

    app.include_router(router)
    runner = get_runner()

    def _stop() -> None:
        try:
            runner.stop()
        except Exception:
            pass

    if hasattr(app, "add_event_handler"):
        app.add_event_handler("shutdown", _stop)
        return True

    prev_lifespan = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def _wrapped(_app):
        async with prev_lifespan(_app):
            try:
                yield
            finally:
                _stop()

    app.router.lifespan_context = _wrapped
    return True


__all__ = ["MODES", "SyncRunner", "router", "get_runner", "mount"]
