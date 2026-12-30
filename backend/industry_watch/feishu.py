"""行业追踪盘后飞书推送：Card 2.0/Markdown 构造、推送门禁、单日幂等回执与沙箱隔离。"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime
import inspect
import json
import os
import sqlite3
from uuid import uuid4
from pathlib import Path

import data_paths
from data_paths import safe_slug
import notify
from scheduler import calendar
from scheduler.core import scheduler_dry_run
from .archive import append, archive, db_path, initialized, read, rows, stamp, time_cn
from .market import display_windows, number


def _is_default_root(root) -> bool:
    return os.path.normcase(os.path.abspath(str(root))) == os.path.normcase(os.path.abspath(str(data_paths.DATA_DIR)))


def push_config_path(root) -> Path:
    return Path(root) / "industry_watch" / "push_config.json"


def read_push_config(root) -> dict:
    doc = read(push_config_path(root))
    if not isinstance(doc, dict):
        return {"push_enabled": True}
    enabled = doc.get("push_enabled")
    return {
        "push_enabled": bool(enabled) if isinstance(enabled, bool) else True,
        "updated_at": doc.get("updated_at"),
    }


def write_push_config(root, push_enabled: bool, *, now=None) -> dict:
    if not isinstance(push_enabled, bool):
        raise ValueError("push_enabled 必须是布尔值")
    now_cn = (now or datetime.now(calendar.CN_TZ)).astimezone(calendar.CN_TZ)
    path = push_config_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"push_enabled": push_enabled, "updated_at": stamp(now_cn)}
    tmp = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return payload


def feishu_channel_config(root) -> dict:
    """隔离读取飞书配置：root != DATA_DIR 时绝不读取宿主默认 backend/data/.secrets/notify.json。"""
    if _is_default_root(root):
        cfg = notify.load_config().get("feishu") or {}
        return {
            "webhook": str(cfg.get("webhook") or "").strip(),
            "secret": str(cfg.get("secret") or "").strip(),
            "source": cfg.get("source") or "none",
        }
    sec_doc = read(Path(root) / ".secrets" / "notify.json")
    feishu_doc = sec_doc.get("feishu") if isinstance(sec_doc, dict) and isinstance(sec_doc.get("feishu"), dict) else {}
    f_url = str(feishu_doc.get("webhook") or "").strip()
    f_sec = str(feishu_doc.get("secret") or "").strip()
    e_url = (os.environ.get("NOTIFY_FEISHU_WEBHOOK") or "").strip()
    e_sec = (os.environ.get("NOTIFY_FEISHU_SECRET") or "").strip()
    return {
        "webhook": f_url or e_url,
        "secret": f_sec or e_sec,
        "source": "both" if (f_url and e_url) else ("file" if f_url else ("env" if e_url else "none")),
    }


def protected_mode():
    return (os.getenv("AUTH_REQUIRED", "").strip().lower() in ("1", "yes", "true", "on")
            or os.getenv("STORAGE_READ", "").strip().lower() == "db")


def resolve_push_owner(root, *, user_store=None, required=False) -> str | None:
    """只认明确绑定或已核实的管理员 owner。不能通过档案数量或登录名猜测。"""
    explicit = (os.getenv("INDUSTRY_WATCH_PUSH_OWNER") or "").strip()
    if explicit:
        if explicit == "local":
            return explicit
        try:
            return "user:" + safe_slug(explicit.removeprefix("user:"), "推送账户")
        except ValueError:
            return None
    if not required and not protected_mode():
        return "local"

    username = (os.getenv("AUTH_ADMIN_USER") or "").strip() or "admin"
    try:
        if user_store is not None:
            user = user_store.get(username)
        else:
            # 子进程不启动认证服务，也不创建、迁移用户库。隔离数据目录只读自己的库。
            from db.conn import load_config
            cfg = load_config()
            if cfg.backend != "sqlite":
                return None
            path = Path(cfg.path) if _is_default_root(root) else Path(root) / "astock.db"
            if not path.is_file():
                return None
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute("SELECT role, owner, disabled FROM users WHERE username=?",
                                   (username,)).fetchone()
                user = dict(row) if row else None
        if user and user.get("role") == "admin" and not user.get("disabled") and user.get("owner"):
            return "user:" + safe_slug(user["owner"], "管理员归属")
    except (OSError, sqlite3.Error, ValueError):
        return None
    return None


def _delivery_dir(root, owner) -> Path:
    return db_path(root, owner).parent / "delivery"


def _delivery_file(root, owner, day: str, *, test=False) -> Path:
    suffix = "feishu-test" if test else "feishu"
    return _delivery_dir(root, owner) / f"{safe_slug(day, '日期')}-{suffix}.json"


def _formal_receipt(row):
    if not isinstance(row, dict) or not row.get("day"):
        return False
    # 旧版试发会把周末回执记到下周，甚至写入未来日期。只排除可判定的非正式记录。
    if "report_day" not in row and row.get("at"):
        try:
            sent = time_cn(row["at"])
            return sent.date().isoformat() == row["day"] and sent.hour >= 15
        except (TypeError, ValueError):
            pass
    return True


def _reserve(root, owner, now, receipt):
    # archive(write=True) 在读取前 BEGIN IMMEDIATE。提交占位后再联网，不跨网络持有写锁。
    day = receipt["day"]
    with archive(root, owner, now, write=True) as db:
        history = [r for r in rows(db, "push", key=day) if _formal_receipt(r)]
        last = history[0] if history else None
        legacy = read(_delivery_file(root, owner, day))
        if (any(row["status"] == "sent" for row in history)
                or (_formal_receipt(legacy) and legacy.get("status") == "sent")):
            return "duplicate"
        if last and last["status"] in ("sending", "unknown"):
            return last["status"]
        append(db, "push", day, now, dict(receipt, status="sending", reason="投递中，结果待确认"))
    return None


def _record_receipt(root, owner, now, receipt, *, test=False):
    day = receipt["day"]
    with archive(root, owner, now, write=True) as db:
        append(db, "push_test" if test else "push", day, now, receipt)
    # SQLite 为去重依据，JSON 保留给原有运维工具。
    path = _delivery_file(root, owner, day, test=test)
    tmp = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
    finally:
        tmp.unlink(missing_ok=True)


def _latest_receipt(root, owner) -> dict | None:
    if not owner:
        return None
    if initialized(root, owner):
        with archive(root, owner, datetime.now(calendar.CN_TZ)) as db:
            last = next((r for r in rows(db, "push") if _formal_receipt(r)), None)
            if last:
                return {k: v for k, v in last.items() if k not in ("id", "key", "seen")}
    ddir = _delivery_dir(root, owner)
    if not ddir.is_dir():
        return None
    for path in sorted(ddir.glob("*-feishu.json"), reverse=True):
        doc = read(path)
        if _formal_receipt(doc):
            return doc
    return None


def get_push_status(root, *, now=None, schedule=None, user_store=None, required=False) -> dict:
    """只读返回脱敏后的飞书推送状态与最近回执，绝不落盘。"""
    now_cn = (now or datetime.now(calendar.CN_TZ)).astimezone(calendar.CN_TZ)
    today = now_cn.date().isoformat()
    ch = feishu_channel_config(root)
    cfg = read_push_config(root)
    dry_run = scheduler_dry_run()
    target_owner = resolve_push_owner(root, user_store=user_store, required=required)
    last_push = _latest_receipt(root, target_owner)
    today_doc = last_push if last_push and last_push["day"] == today else None

    if isinstance(today_doc, dict) and today_doc.get("status") in ("sent", "skipped", "failed", "dry_run", "sending", "unknown"):
        today_status = today_doc["status"]
    elif dry_run:
        today_status = "dry_run"
    elif not target_owner or (os.getenv("INDUSTRY_WATCH_FEISHU") or "").strip() == "0" or not cfg.get("push_enabled", True):
        today_status = "skipped"
    else:
        today_status = "pending"

    sched_enabled = bool(schedule.get("enabled")) if isinstance(schedule, dict) else False
    return {
        "feishu_configured": bool(ch.get("webhook")),
        "masked_webhook": notify.mask_url(ch.get("webhook")),
        "has_secret": bool(ch.get("secret")),
        "push_enabled": bool(cfg.get("push_enabled", True)),
        "owner_resolved": bool(target_owner),
        "disabled_by_env": (os.getenv("INDUSTRY_WATCH_FEISHU") or "").strip() == "0",
        "schedule_time": "19:10",
        "scheduler_enabled": sched_enabled,
        "dry_run": dry_run,
        "today_status": today_status,
        "last_push": last_push,
    }


def _pct(v) -> str:
    return "—" if not number(v) else f"{v:+.2f}%"


def build_message(report: dict) -> dict:
    """构造飞书 Card 2.0 报文与 Markdown 回退文本（先整体行业分析，后近期突破公司摘要）。"""
    day = report.get("day") or ""
    market_day = report.get("market_day") or day
    topics_list = report.get("topics") or []
    breakouts = report.get("breakouts") or []
    overall = report.get("overall_summary") or {}

    title = f"【行业追踪盘后分析】{day}"
    subtitle = f"{len(topics_list)} 个活跃主题 · 突破聚焦 {len(breakouts)} 家 · 收盘 {market_day}"

    md_lines = [f"## {title}", f"> {subtitle}"]
    if overall.get("headline"):
        md_lines.extend(["", f"**总览**：{overall['headline']}"])

    md_lines.extend(["", "### 一、整体行业分析"])
    topic_elements = []
    if not topics_list:
        md_lines.append("本期无活跃订阅主题。")
        topic_elements.append({"tag": "markdown", "content": "本期无活跃订阅主题。"})
    for tr in topics_list:
        m = tr.get("market") or {}
        ia = tr.get("industry_analysis") or {}
        w5, w20, reference = display_windows(m)
        source = "当前名单参考回看（非历史追踪业绩）" if reference else "连续追踪复合"
        head_line = (
            f"**{tr['name']}** · 等权 **{_pct(m.get('mean'))}** · "
            f"上涨 {m.get('up', 0)}/{m.get('covered', 0)}/{m.get('size', 0)} · "
            f"沪深300 {_pct(m.get('index'))} · {source} · 5日 {_pct(w5)} · 20日 {_pct(w20)}"
        )
        block = [head_line]
        gaps = [g for g in tr.get("gaps", []) if not g.startswith("未到 20:00")]
        if gaps:
            block.append("- 数据提示：" + "、".join(gaps))
        if ia.get("headline"):
            block.append(f"- 定性：{ia['headline']}")
        if ia.get("summary"):
            block.append(f"- 结论：{ia['summary']}")
        updates = tr.get("updates") or []
        if updates:
            up_str = "；".join(f"{u['name']}({u['stage']})" for u in updates[:3])
            block.append(f"- 新核实进展：{up_str}")
        risks = tr.get("risks") or []
        if risks:
            rk_str = "；".join(str(r.get("title") or "")[:48] for r in risks[:2])
            block.append(f"- 风险提示：{rk_str}")
        md_lines.extend(block)
        md_lines.append("")
        topic_elements.append({"tag": "markdown", "content": "\n".join(block)})

    md_lines.append("### 二、近期突破公司摘要")
    if breakouts:
        bo_lines = []
        for b in breakouts[:12]:
            vr = f"{b['vol_ratio']:.2f}x" if number(b.get("vol_ratio")) else "—"
            chg5 = _pct(b.get("chg5"))
            line = (
                f"- **{b['name']} `{b['code']}`** | {b['topic_name']}·{b['link']} | "
                f"**{b['breakout_label']}** | 当日 {_pct(b.get('chg'))} / 5日 {chg5} | 量比 {vr}\n"
                f"  {b['focus_summary']}"
            )
            bo_lines.append(line)
        md_lines.extend(bo_lines)
        bo_md = "\n".join(bo_lines)
    else:
        empty_msg = ("今日追踪池暂无符合客观突破条件的新增标的。"
                     if (report.get("analysis_meta") or {}).get("screened_count")
                     else "有效行情不足，尚无法判断是否有突破。")
        md_lines.append(empty_msg)
        bo_md = empty_msg

    disclaimer = "仅供参考，不构成投资建议。"
    md_lines.extend(["", f"> {disclaimer}"])
    markdown = "\n".join(md_lines)

    topics_up = overall.get("topics_up") or 0
    template = "green" if topics_list and topics_up > len(topics_list) / 2 else "blue"
    elements = []
    if overall.get("headline"):
        elements.append({"tag": "markdown", "content": f"**盘后总览**：{overall['headline']}"})
        elements.append({"tag": "hr"})
    elements.append({"tag": "markdown", "content": "**一、整体行业分析**"})
    elements.extend(topic_elements)
    elements.append({"tag": "hr"})
    elements.append({"tag": "markdown", "content": f"**二、近期突破公司摘要**\n{bo_md}"})
    elements.append({"tag": "hr"})
    elements.append({"tag": "markdown", "content": f"*{disclaimer}*"})

    app_url = notify.public_app_url()
    if app_url:
        elements.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": "打开行业追踪"},
            "type": "primary",
            "behaviors": [{"type": "open_url", "default_url": f"{app_url}/?tab=industry"}],
        })

    card = {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title[:120]},
            "subtitle": {"tag": "plain_text", "content": subtitle[:120]},
            "template": template,
        },
        "body": {"elements": elements},
    }
    return {
        "title": title,
        "markdown": markdown,
        "card": card,
        "stats": {
            "day": day,
            "market_day": market_day,
            "topics": len(topics_list),
            "breakouts": len(breakouts),
        },
    }


def _invoke_send_fn(send_fn, msg, report):
    try:
        params = inspect.signature(send_fn).parameters
    except (TypeError, ValueError):
        params = {"card": None}
    # 回调自身抛错时不能再尝试另一种签名，否则可能重复发送。
    if any(p and p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        res = send_fn(title=msg["title"], markdown=msg["markdown"], card=msg["card"], report=report)
    elif "card" in params:
        res = send_fn(msg["title"], msg["markdown"], msg["card"])
    else:
        res = send_fn(msg["title"], msg["markdown"])
    if isinstance(res, dict):
        return {"ok": bool(res.get("ok", True)), "reason": str(res.get("reason") or "")}
    return {"ok": bool(res) if res is not None else True, "reason": ""}


def _deliver(root, msg, report, send_fn=None) -> dict:
    if callable(send_fn):
        return _invoke_send_fn(send_fn, msg, report)
    if _is_default_root(root):
        res = notify.send(
            msg["title"], msg["markdown"],
            level="info", channels=["feishu"], feishu_card=msg["card"],
        )
        return res.get("feishu") or {"ok": False, "reason": "飞书发送失败"}
    ch = feishu_channel_config(root)
    raw_url = ch.get("webhook") or ""
    if not raw_url:
        return {"ok": False, "reason": "飞书 Webhook 未配置"}
    url = notify.validate_url("feishu", raw_url)
    return notify._send_feishu(
        url, ch.get("secret") or "", msg["title"], msg["markdown"],
        "info", 10, card=msg["card"],
    )


def _skip(day, code, reason):
    return dict(ok=True, skipped=code, status="skipped", reason=reason, day=day)


def _market_gate(root, now):
    today = now.date().isoformat()
    path = root / "calendar" / "holidays.json"
    doc = read(path)
    coverage = doc.get("coverage") if isinstance(doc, dict) else None
    if (not isinstance(coverage, list) or len(coverage) != 2
            or not all(isinstance(d, str) for d in coverage)
            or coverage[0] > calendar.prev_trading_day(now.date(), path).isoformat()
            or coverage[1] < calendar.next_trading_day(now.date(), path).isoformat()):
        return _skip(today, "no_calendar", "交易日历未覆盖今日及相邻交易日，暂缓推送")
    if now.hour < 15 or not calendar.is_trading_day(now.date(), path):
        return _skip(today, "market_not_closed", "仅在交易日收盘后正式推送")


def push_daily(root, *, now=None, owner=None, force=False, dry_run=False, day="",
               send_fn=None, collected=None, user_store=None, required=False,
               expected_day="", expected_market_day="") -> dict:
    """force 专用于人工测试，绝不占用正式投递回执。历史报告仅可预览或测试。"""
    from .service import board

    root = Path(root)
    now_cn = (now or datetime.now(calendar.CN_TZ)).astimezone(calendar.CN_TZ)
    today = now_cn.date().isoformat()
    formal = not dry_run and not force
    if day:
        if date.fromisoformat(day).isoformat() != day or day > today:
            raise ValueError("请选择有效且不晚于今天的日报日期")
        if formal and day != today:
            raise ValueError("正式推送仅限当日，历史原稿仅可预览或测试")
    if not dry_run:
        if (os.getenv("INDUSTRY_WATCH_FEISHU") or "").strip() == "0":
            return _skip(today, "disabled_env", "环境配置已关闭行业推送")
        if scheduler_dry_run():
            return _skip(today, "dry_run", "调度处于演练模式，未发送")
        if formal:
            if not read_push_config(root)["push_enabled"]:
                return _skip(today, "disabled_config", "飞书每日推送已关闭")
            blocked = _market_gate(root, now_cn)
            if blocked:
                return blocked

    target = resolve_push_owner(root, user_store=user_store, required=required)
    if not target:
        return _skip(today, "no_owner", "无法确认推送归属，请指定 INDUSTRY_WATCH_PUSH_OWNER")
    if owner is not None and owner != target:
        return _skip(today, "owner_mismatch", "当前档案与推送归属不一致，未使用其他账户的订阅")
    if formal and collected is not None and db_path(root, target).parent.name not in collected:
        return _skip(today, "not_collected", "目标档案本轮未完成采集，暂缓推送")
    if not dry_run and not initialized(root, target):
        return _skip(today, "uninitialized", "研究档案尚未初始化")

    # 指定历史日期必须有真实原稿，禁止构造过去或未来的评估时钟。
    report = board(root, target, "read", {"day": day if day != today else ""}, now=now_cn)["report"]
    report_day = report["day"]
    market_day = report.get("market_day") or report_day
    if ((expected_day and report_day != expected_day)
            or (expected_market_day and market_day != expected_market_day)):
        raise ValueError("报告或行情日期已变化，请重新预览")
    if not report["topics"]:
        return _skip(report_day, "no_topics", "无活跃订阅主题")
    if formal:
        if report_day != today or market_day != today or report.get("session") != "盘后":
            return _skip(today, "wrong_session", "报告日期与当日收盘不一致")
        if (not (report.get("analysis_meta") or {}).get("screened_count")
                or any(t["market"].get("missing") for t in report["topics"])):
            return _skip(today, "incomplete_quotes", "当日收盘行情不足，补齐后可重试")

    msg = build_message(report)
    if dry_run:
        return dict(ok=True, dry_run=True, status="dry_run", day=report_day, **msg)
    if send_fn is None and not feishu_channel_config(root).get("webhook"):
        return _skip(today, "unconfigured", "飞书 Webhook 未配置")

    receipt = dict(day=today, at=stamp(now_cn), report_day=report_day, market_day=market_day,
                   topics=msg["stats"]["topics"], breakouts=msg["stats"]["breakouts"])
    if force:
        msg["title"] = "【测试】" + msg["title"]
        msg["card"]["header"]["title"]["content"] = msg["title"]
        msg["markdown"] = "【测试发送】\n" + msg["markdown"]
    else:
        occupied = _reserve(root, target, now_cn, receipt)
        if occupied == "duplicate":
            return dict(ok=True, skipped="duplicate", status="sent", day=today,
                        reason="当日已完成飞书推送", stats=msg["stats"])
        if occupied:
            return _skip(today, occupied, "已有发送任务或投递结果待确认，请核对群消息")
    try:
        res = _deliver(root, msg, report, send_fn=send_fn)
        reason = str(res.get("reason") or "")
        status = "sent" if res.get("ok") else "failed"
        if status == "failed" and ("超时" in reason or "timed out" in reason.lower()
                                   or "timeout" in reason.lower() or "网络错误" in reason):
            status = "unknown"
    except Exception as exc:
        status, reason = "unknown", f"投递结果待确认（{type(exc).__name__}）"
    receipt.update(status=status, reason=reason)
    _record_receipt(root, target, now_cn, receipt, test=force)
    return dict(ok=status == "sent", dry_run=False, test=force, status=status,
                reason=reason, day=report_day, stats=msg["stats"])
