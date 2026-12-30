"""共用工作台和手动 CLI 的入口。"""
from __future__ import annotations

from calendar import monthrange
from datetime import datetime
from pathlib import Path

from scheduler.calendar import CN_TZ
from .analysis import evidence_grade, generate_focus
from .archive import (STAGES, append, archive, initialized, read, refresh_catalog, rows, save_topic,
                      stamp, time_cn, topics, verify)
from .collect import collect, members, name_index, off_topic, pull, visible_record
from .disclosures import Scan
from .market import fetch_closed_quotes
from .report import build, close_at, preview, recheck, schedule_context


def anniversary(timestamp, months):
    day = time_cn(timestamp).date()
    year, month = divmod(day.month - 1 + months, 12)
    year += day.year
    return day.replace(year=year, month=month + 1,
                       day=min(day.day, monthrange(year, month + 1)[1])).isoformat()


def board(root, owner, action="read", data=None, *, now=None, provider=None,
          batch=None, web_search=None, fetch_quotes=False, disclosure_scan=None,
          only_topic=None, trigger=""):
    root = Path(root)
    fixed_now = now
    collection_failed = False
    retrieval = None
    scans = None
    if (provider or web_search or disclosure_scan or fetch_quotes) and action == "collect":
        # 网络等待不占写锁。收到响应之后才记首次可见时间，跨过 20 点的结果顺延。
        ref_now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
        # 老档在构造查询列表前升级。首次联网仍等采集完成才建立持久档案。
        existing = initialized(root, owner)
        with archive(root, owner, ref_now, write=existing) as db:
            if existing:
                refresh_catalog(db, ref_now)
            active = [t for t in topics(db).values() if t["active"]
                      and (not only_topic or only_topic == t["key"])]
            queried = sorted({c for t in active for c in members(db, t)})
            checked = {r["key"]: r for r in rows(db, "checked", latest=True)} if disclosure_scan else {}
            ev_names = {r["code"]: r["name"] for r in rows(db, "evidence") if r.get("code")}
            ctx = schedule_context(db, root, ref_now)
        if disclosure_scan:
            catalogue = name_index(root)
            scans = {}
            for t in active:
                try:
                    scans[t["key"]] = disclosure_scan(t, catalogue, ref_now, checked)
                except Exception:
                    scans[t["key"]] = Scan(t["id"], gaps=["公告核验暂不可用"])
        if active:
            fetched, failed = [], []
            if provider:
                try:
                    fetched, failed = pull(provider, queried, topic_list=active, web_search=web_search, now=ref_now)
                except Exception:
                    failed.append("个股资讯采集失败")
            elif callable(web_search):
                try:
                    fetched, failed = web_search(active)
                except Exception:
                    failed.append("公开资讯检索失败")
            news_ok = bool(fetched or ((provider or web_search) and not failed))
            quotes_ok = False
            if fetch_quotes:
                try:
                    batch_quotes = fetch_closed_quotes(provider, queried, ctx["market_day"].isoformat(),
                                                       root, lambda: now or datetime.now(CN_TZ), names=ev_names)
                    quotes_ok = bool(batch_quotes and batch_quotes.get("stocks"))
                except Exception:
                    failed.append("行情采集失败")
            # 部分来源有缺口时仍可展示其余成果，所有来源都失败时不能凭旧缓存报采集成功。
            disclosure_ok = any(s.hits or s.checked or not s.gaps for s in (scans or {}).values())
            collection_failed = not (news_ok or quotes_ok or disclosure_ok)
            if not provider and disclosure_scan:
                failed = [*(failed or []), "个股资讯源不可用"]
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
            refresh_catalog(db, now)
            result = collect(db, root, now, retrieval=retrieval, batch=batch,
                             scans=scans, trigger=trigger)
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
        # 当前版本已判为误匹配时不可让旧版 C 级在线上重新出现。
        hidden = {e["key"] for e in rows(db, "evidence", latest=True) if not visible_record(e)}
        evidence = [e for e in rows(db, "evidence") if e["key"] not in hidden and visible_record(e)]
        # 为历史样本和人工记录补展示等级，不改写归档证据。
        for ev in evidence:
            if ev.get("code"):
                ev["grade"] = evidence_grade(ev)
        linked = {e.get("source_id") for e in evidence}
        pending = [e for e in rows(db, "news", latest=True) if e["id"] not in linked and not off_topic(e)]
        for event in pending:
            if event["version"] > 1:
                event["history"] = list(rows(db, "news", key=event["key"]))[1:]
        subscriptions = list(topics(db).values())
        runs = list(rows(db, "run", latest=True))
        ran = {r["key"] for r in runs}
        for t in subscriptions:
            t.update(review=anniversary(t["seen"], 1), until=anniversary(t["created"], t["months"]))
            t["initializing"] = bool(t["active"] and t["key"] not in ran and len(t["key"]) == 32
                                     and (now - time_cn(t["created"])).total_seconds() < 300)
        payload = dict(started=started, now=stamp(now), result=result, stages=STAGES,
                       topics=subscriptions, changes=list(rows(db, "topic")),
                       evidence=evidence, pending=pending, runs=runs,
                       report=report, dates=dates, recheck=list(recheck(db, report, now)))

    if collection_failed:
        payload["collection_failed"] = True
    if action == "collect" and fetch_quotes and now <= close_at(ctx["day"]):
        generated = generate_focus(report, only_topic)
        completed = (fixed_now or datetime.now(CN_TZ)).astimezone(CN_TZ)
        if generated and completed <= close_at(ctx["day"]):
            with archive(root, owner, completed, write=True) as db:
                for key, item, text in generated:
                    append(db, "focus", key, completed, dict(summary=text))
                    item.update(focus_summary=text, summary_source="model")
            report["preview"] = preview(report)
    return payload
