"""只检查数据和进程状态，绝不触发扫描、发送消息或交易。"""
import math
import os
from datetime import datetime
from pathlib import Path

import integrity
from scheduler.calendar import CN_TZ, session_state


def performance(folder, day):
    """同一天同一标的只取第一条。缺价、未到期均不计入分母。"""
    periods = ("T", "T+1", "T+5", "T+20")
    values = {k: [] for k in periods}
    samples = observed = 0
    for path in sorted(folder.glob("????-??-??.json"))[-120:]:
        doc = integrity.read(path, {})
        if doc.get("date") != path.stem or path.stem > day:
            continue
        seen = set()
        for it in sorted(doc.get("items") or [], key=lambda x: x.get("time", "")):
            code = it.get("code")
            if not code or code in seen:
                continue
            seen.add(code)
            samples += 1
            observed += bool(it.get("observe_only"))
            for key in periods:
                target = path.stem if key == "T" else (it.get("targets") or {}).get(key)
                v = (it.get("returns") or {}).get(key)
                if (target and target <= day and type(v) in (int, float) and math.isfinite(v)):
                    values[key].append(v)
    return dict(samples=samples, observe_only=observed, periods=[
        dict(period=key, covered=len(v), positive=sum(x > 0 for x in v),
             win_rate=round(100*sum(x > 0 for x in v)/len(v), 2) if v else None,
             mean=round(sum(v)/len(v), 2) if v else None) for key, v in values.items()])


def run_summary(runs, job):
    recent = sorted((r for r in runs if r["job_type"] == job and r["status"] in ("ok", "error")),
                    key=lambda r: r["started_at"], reverse=True)[:30]
    errors = sum(r["status"] == "error" for r in recent)
    streak = next((i for i, r in enumerate(recent) if r["status"] == "ok"), len(recent))
    return {"total": len(recent), "errors": errors, "streak": streak}


def quote_check(day, source=None):
    # 用公共指数做连通性检查，不发送持仓代码。盘前允许上一个收盘日。
    try:
        if source is None:
            from datasource.tencent import TencentSource
            source = TencentSource()
        quote = source.snapshots(["sh000001"]).get("sh000001", {})
        return bool(integrity.positive(quote.get("price")) and
                    quote.get("quote_date") in (day, integrity.today()))
    except Exception:
        return False


def report(root, runs, monitor, channels, holdings, probe=False):
    root = Path(root)
    snap = root/"snapshot"
    portfolio = root/"portfolio"
    now = datetime.now(CN_TZ)
    market, sectors = integrity.overview(snap)
    day = market.get("date") or ""
    batch = market.get("batch_id")
    checks = []
    def add(label, ok, detail):
        checks.append(dict(label=label, ok=bool(ok), detail=detail))

    health = market["health"]
    add("收盘批次", day and not health["issues"], " · ".join(health["issues"]) or day)
    cov = market["coverage"]
    count = cov["sectors_current"]
    implied = sum(bool(s.get("implied_dates")) for s in sectors)
    add("行业阶段", count and count == len(sectors),
        f"{count}/{len(sectors)} 可计算 · {implied} 个含反算前收")
    pool = integrity.read(snap/"focus_pool.json", {})
    aligned = integrity.assess(pool, market)["meta"]["current"]
    add("关注池", aligned and pool.get("items"), f"{len(pool.get('items') or [])} 只 · {pool.get('date') or '缺失'}")
    active = {r.get("code") for r in holdings}
    rows = integrity.read(snap/"holdings.json", [])
    priced = {r.get("code") for r in rows if r.get("as_of") == day and batch
              and r.get("batch_id") == batch and integrity.positive(r.get("price"))}
    add("持仓收盘", active == priced, f"{len(active & priced)}/{len(active)} 同批次")
    stops = integrity.read(portfolio/"stops.json", {})
    n = len(active & set(stops.get("items") or {})) if stops.get("date") == day else 0
    add("动态止损", n == len(active), f"{n}/{len(active)} 有有效日期的止损")
    pnl = next((x for x in integrity.read(portfolio/"pnl_daily.json", []) if x.get("date") == day), None)
    add("盈亏记录", pnl is not None and pnl.get("covered") == pnl.get("total"),
        f"{pnl.get('covered')}/{pnl.get('total')} 只已记账" if pnl else "缺少当日记录")
    add("盘中巡检", monitor.get("enabled") and monitor.get("running") and not monitor.get("last_error"),
        f"{session_state(now)} · {monitor.get('interval_sec', '—')} 秒 · 本次启动后扫描 {monitor.get('scan_count', 0)} 次")
    add("通知渠道", channels, "、".join(channels) or "未配置")
    if day and active and os.getenv("HOLDINGS_DIGEST_PUSH", "1") != "0":
        folder = portfolio/"daily_reports"/day
        pages = integrity.read(folder/"pages.json", [])
        sent = integrity.read(folder/"sent.json", {})
        expected = [f"{ch}-{i}" for ch in channels for i in range(1, len(pages)+1)]
        received = sum(sent.get(k) is True for k in expected)
        add("持仓日报", received and received == len(expected), f"成功回执 {received}/{len(expected)}")
    if probe:
        ok = quote_check(health["expected"])
        add("盘前行情", ok, "指数报价日期有效" if ok else "指数接口异常或报价过期")
    for job, title in (("news_half_hour", "新闻分析"), ("rumor_half_hour", "传闻分析")):
        stats = run_summary(runs, job)
        add(title, stats["total"] and stats["streak"] < 2,
            f"最近 {stats['total']} 轮失败 {stats['errors']} 次 · 当前连续失败 {stats['streak']} 次")
    return dict(as_of=day, generated_at=now.isoformat(timespec="seconds"),
                ok=all(c["ok"] for c in checks), checks=checks,
                radar=performance(portfolio/"radar_reviews", day))


def live(state, probe=False):
    import notify
    import store
    from data_paths import DATA_PATH
    from engines import intraday_alert
    monitor = intraday_alert.get_monitor().describe()
    holdings = (store.load() if getattr(store.load, "__storage__", None) == "db"
                else integrity.read(DATA_PATH/"portfolio"/"holdings.json", None))
    if not isinstance(holdings, list):
        raise ValueError("持仓清单不可用")
    return report(DATA_PATH, state.list_runs(180), monitor,
                  notify.configured_channels(), holdings, probe=probe)
