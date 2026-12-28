"""共用工作台和手动 CLI 的入口。"""
from __future__ import annotations

from calendar import monthrange
from datetime import datetime
from pathlib import Path

from scheduler.calendar import CN_TZ
from .archive import STAGES, archive, initialized, read, rows, save_topic, stamp, time_cn, topics, verify
from .collect import collect, members, pull
from .market import fetch_closed_quotes
from .report import build, recheck, schedule_context


def anniversary(timestamp, months):
    day = time_cn(timestamp).date()
    year, month = divmod(day.month - 1 + months, 12)
    year += day.year
    return day.replace(year=year, month=month + 1,
                       day=min(day.day, monthrange(year, month + 1)[1])).isoformat()


def board(root, owner, action="read", data=None, *, now=None, provider=None,
          batch=None, web_search=None, fetch_quotes=False):
    root = Path(root)
    retrieval = None
    if (provider or web_search) and action == "collect":
        # 网络等待不占写锁。收到响应之后才记首次可见时间，跨过 20 点的结果顺延。
        ref_now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
        with archive(root, owner, ref_now) as db:
            active = [t for t in topics(db).values() if t["active"]]
            queried = sorted({c for t in active for c in members(db, t)})
            ev_names = {r["code"]: r["name"] for r in rows(db, "evidence") if r.get("code")}
            ctx = schedule_context(db, root, ref_now)
        if active:
            if provider:
                retrieval = (queried, *pull(provider, queried, topic_list=active, web_search=web_search, now=ref_now))
                if fetch_quotes:
                    fetch_closed_quotes(provider, queried, ctx["market_day"].isoformat(),
                                        root, ref_now, names=ev_names)
            elif callable(web_search):
                fetched, failed = web_search(active)
                retrieval = (queried, fetched or [], failed or [])
    now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
    data = data or {}
    if action not in ("read", "topic", "verify", "collect", "freeze"):
        raise ValueError("未知操作")
    started = initialized(root, owner) or action != "read"
    if action == "verify":
        names = read(root / "snapshot" / "stock_names.json") or {}
        known = {s.get("code"): s.get("name") for s in names.get("items", []) if isinstance(s, dict)}
        if not isinstance(data.get("code"), str) or known.get(data["code"]) != data.get("name"):
            raise ValueError("公司与本地证券名录不一致或缺少名录，请先核对公告主体")
    with archive(root, owner, now, write=action != "read") as db:
        result = None
        if action == "topic":
            result = save_topic(db, now, data)
        elif action == "collect":
            result = collect(db, root, now, retrieval=retrieval, batch=batch)
        elif action == "verify":
            result = verify(db, now, data)
        day = data.get("day") if action == "read" else None
        if day:
            record = next(rows(db, "daily", key=day), None)
            if not record:
                raise ValueError("找不到当日原稿")
            report = record["report"]
        else:
            report = build(db, root, now, freeze=action == "freeze")
        dates = [r[0] for r in db.execute("SELECT key FROM log WHERE kind='daily' ORDER BY key DESC")]
        evidence = list(rows(db, "evidence"))
        linked = {e.get("source_id") for e in evidence}
        pending = [e for e in rows(db, "news", latest=True) if e["id"] not in linked]
        for event in pending:
            if event["version"] > 1:
                event["history"] = list(rows(db, "news", key=event["key"]))[1:]
        subscriptions = list(topics(db).values())
        for t in subscriptions:
            t.update(review=anniversary(t["seen"], 1), until=anniversary(t["created"], t["months"]))
        return dict(started=started, now=stamp(now), result=result, stages=STAGES,
                    topics=subscriptions, changes=list(rows(db, "topic")),
                    evidence=evidence, pending=pending, runs=list(rows(db, "run", latest=True)),
                    report=report, dates=dates, recheck=list(recheck(db, report, now)))
