"""行业追踪的首次采集、手动同步和按自然日调度共用入口。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import re
import sqlite3

from scheduler.calendar import CN_TZ
from .archive import ArchiveRef, append, archive, db_path, digest, topics
from .collect import public_topic_search
from .disclosures import scan
from .feishu import protected_mode, push_daily
from .service import board


class Busy(Exception):
    pass


@contextmanager
def sync_lock(root, owner, timeout=0):
    """独立 SQLite 互斥锁，进程退出自动释放；网络请求不占档案写锁。"""
    folder = db_path(root, owner).parent
    folder.mkdir(parents=True, exist_ok=True)
    lock = sqlite3.connect(folder / "sync.sqlite3", timeout=timeout)
    try:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc):
                raise
            raise Busy from exc
        yield
    finally:
        lock.close()


def live_options():
    provider = None
    try:
        from datasource import hithink
        if hithink.available():
            provider = hithink
    except Exception:
        pass
    return dict(provider=provider, web_search=public_topic_search,
                fetch_quotes=True, disclosure_scan=scan)


def first_scan(root, owner, key):
    """请求返回后再进行首轮检索。新建主题不会重新扫描本账户的其他订阅。"""
    try:
        with sync_lock(root, owner, timeout=120):
            board(root, owner, "collect", only_topic=key, trigger="首次追踪", **live_options())
    except Exception:
        now = datetime.now(CN_TZ)
        with archive(root, owner, now, write=True) as db:
            if topics(db).get(key, {}).get("active"):
                append(db, "run", key, now, dict(source="首次追踪", scanned=0, accepted=0,
                       invalid=0, gaps=["首次采集未完成，将在下次同步重试"], codes=[], healthy=False))


def subscriptions(root):
    base = Path(root) / "industry_watch"
    # 只访问本机已经创建的独立档案；单机模式首次调度也能启动内置主题。
    local = digest("local")
    protected = protected_mode()
    if not protected and not (base / local).is_symlink() and not (base / local / "archive.sqlite3").is_symlink():
        yield "local"
    for path in sorted(base.glob("*/archive.sqlite3")):
        if (path.parent.name != local and re.fullmatch("[0-9a-f]{64}", path.parent.name)
                and path.is_file() and not path.is_symlink() and not path.parent.is_symlink()):
            yield ArchiveRef(path.parent.name)


def daily(root, *, now=None, push=True, send_fn=None):
    summary = dict(archives=0, topics=0, discovered=0, changes=0, checked=0, gaps=0, errors=0)
    collected = set()
    for owner in subscriptions(root):
        try:
            with sync_lock(root, owner, timeout=120):
                with archive(root, owner, now or datetime.now(CN_TZ)) as db:
                    if not any(t["active"] for t in topics(db).values()):
                        continue
                payload = board(root, owner, "collect", now=now, trigger="每日追踪", **live_options())
                summary["archives"] += 1
                for run in payload["result"].values():
                    summary["topics"] += 1
                    summary["gaps"] += int(bool(run["gaps"]))
                    for field in ("discovered", "changes", "checked"):
                        summary[field] += run.get(field, 0)
                if payload["result"] and not payload.get("collection_failed"):
                    collected.add(db_path(root, owner).parent.name)
        except Exception:
            # 调度日志只记录汇总，不将账户名、私有订阅或凭据写入共享日志。
            summary["errors"] += 1
    if push:
        try:
            push_res = push_daily(root, now=now, send_fn=send_fn, collected=collected)
            summary["push"] = {k: v for k, v in push_res.items() if k not in ("card", "markdown")}
            if push_res.get("status") in ("failed", "unknown") and not push_res.get("skipped"):
                summary["errors"] += 1
        except Exception:
            summary["errors"] += 1
    else:
        summary["push"] = {"ok": True, "skipped": "no_push", "status": "skipped", "reason": "本次跳过推送"}
    return summary
