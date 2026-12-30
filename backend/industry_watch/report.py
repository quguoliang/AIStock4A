"""北京时间 20:00 封存。只生成文本预览，晚到风险单独标注，不改变原稿。"""
from __future__ import annotations

from datetime import datetime, time, timedelta
import re

from scheduler import calendar
from .analysis import analyze_industry, restore_focus, screen_topic_breakouts, summarize_report
from .archive import COMMERCIAL, DANGER, append, read, rows, stamp, topics
from .catalog import SAMPLES
from .collect import members, norm, off_topic, risk_text, statement
from .market import compound, metrics, pool, quotes


def close_at(day):
    return datetime.combine(day, time(20), calendar.CN_TZ)


def schedule_context(db, root, now, freeze=False):
    """统一计算报告交易日、时段、行情基准日与观察目标日。"""
    cal = root / "calendar" / "holidays.json"
    today = now.date()
    is_trade_day = calendar.is_trading_day(today, cal)
    day = today
    if not is_trade_day:
        if freeze:
            raise ValueError("休市日只采集，不归档日报")
        day = calendar.next_trading_day(today, cal)
    elif not freeze and now > close_at(day) and not topics(db, close_at(day)):
        day = calendar.next_trading_day(day, cal)
    t_hm = now.timetz().replace(tzinfo=None)
    if not is_trade_day:
        session = "休市"
    elif day > today:
        session = "盘后顺延"
    elif t_hm < time(9, 30):
        session = "盘前"
    elif t_hm < time(15, 0):
        session = "盘中"
    else:
        session = "盘后"
    previous = calendar.prev_trading_day(day, cal)
    following = calendar.next_trading_day(day, cal)
    market_day = day if session == "盘后" else previous
    market_prev = calendar.prev_trading_day(market_day, cal)
    observe_day = day if session in ("盘前", "休市", "盘后顺延") else following
    return dict(
        cal=cal, day=day, previous=previous, following=following,
        session=session, market_day=market_day, market_prev=market_prev,
        observe_day=observe_day,
    )


def visible(item, since, start):
    """跨截止时刻到达的上一期消息标记迟到，更早的旧文只留档。"""
    if item["seen"] <= stamp(since) or item.get("kind") == "sample":
        return False
    # 晚于截止才看到，且披露日就是刚过去的交易日。保留当天仅有日期的公告。
    late = (item["published"][:10] == since.date().isoformat()
            and item["published"] <= stamp(since) and item["seen"][:10] == since.date().isoformat()
            and start <= stamp(since))
    item["late"] = late
    return late or item.get("version", 1) > 1 or item["published"] > stamp(since)


def pct(v):
    return "—" if v is None else f"{v:+.2f}%"


def risk_events(news, evidence):
    for e in evidence:
        if e["stage"] in ("风险", "撤销"):
            yield dict(codes=[e["code"]], title=f'{e["name"]} · {e["stage"]} · {e["fact"]}', url=e["url"])
    for item in news:
        if item["risk"]:
            yield dict(codes=item["codes"], title="待复核 · " + item["title"], url=item["url"])


def opportunity(event, stock, blocked, day, next_day):
    notes = list(blocked)
    if event["stage"] not in COMMERCIAL:
        notes.append("尚无对应产品的商业确认")
    if not event.get("upper"):
        notes.append("缺少人工核定的观察区间")
    if event.get("due") and event["due"] < next_day:
        notes.append("核验节点已到期")
    if DANGER.search(event["fact"]):
        notes.append("正文存在风险或不确定性")
    if not stock:
        notes.append("无有效收盘价")
    elif event.get("upper") and not event["lower"] <= stock["close"] <= event["upper"]:
        notes.append("收盘已离开观察区间")
    return dict(code=event["code"], name=event["name"], topic=event["topic"], fact=event["fact"],
                effect=event["effect"], risk=event["risk"], check=event["check"], url=event["url"],
                upper=event.get("upper"), lower=event.get("lower"), blocked=notes,
                reaction="消息在收盘后或盘中核实，等待完整交易日" if
                max(event["seen"], event["published"]) >= day + "T09:30"
                else f'当日涨跌 {pct(stock["chg"]) if stock else "—"}，无法单独归因',
                expires=next_day)


def merge_candidates(reports):
    candidates, blocked = {}, set()
    for report in reports:
        for risk in report["risks"]:
            blocked.update(risk["codes"])
        for event in report["analysis"]:
            code = event["code"]
            if event["blocked"]:
                continue
            if code not in candidates:
                candidates[code] = {**event, "themes": [report["name"]]}
            else:
                existing = candidates[code]
                existing["lower"] = max(existing["lower"], event["lower"])
                existing["upper"] = min(existing["upper"], event["upper"])
                if existing["lower"] >= existing["upper"]:
                    blocked.add(code)
                if report["name"] not in existing["themes"]:
                    existing["themes"].append(report["name"])
    return [v for k, v in candidates.items() if k not in blocked][:3]


def _observe_heading(report):
    session = report.get("session", "盘后")
    if session == "盘前":
        return f'今日开盘条件观察 · {report["next"]}'
    if session in ("休市", "盘后顺延"):
        return f'下一交易日开盘条件观察 · {report["next"]}'
    if session == "盘中":
        return f'次日条件观察（待 {report["day"]} 收盘及 20:00 截止后确认） · {report["next"]}'
    return f'次日条件观察 · {report["next"]}'


_MARKET_NEWS = re.compile(r"涨停|跌停|连板|涨超|跌超|盘初|盘中|早盘|午报|领涨|领跌|逆势涨|[0-9一二三四五]+板")
_FUND_NEWS = re.compile("ETF|投资工具", re.I)
_PROGRESS = re.compile(r"制备|中试|送样|验证|认证|量产|交付|融资|招标|中标|签约|订单|导入|研发|投产|发布")
_STATEMENT = re.compile(r"互动平台|投资者关系|公司回复|公司回答|公司表示|答疑室|公告称")


def _headline(e, tracked):
    title = e["title"]
    content = title + " " + e["summary"]
    issuer = next((v["code"] for v in e.get("companies", [])
                   if v["code"] in tracked and v.get("name") and v["name"] in title), None)
    official = e.get("channel") == "news_notices"
    response = _STATEMENT.search(content)
    # 旧库可能只因提问中的“尚未”被标记。正文排序用答复复判，
    # 原始风险、复核和候选拦截仍按归档记录处理。
    risk = e["risk"] and DANGER.search(risk_text(title + " " + statement(e["summary"])))
    if risk or e["version"] > 1 or e.get("late"):
        return 6, ("revision", e["id"])
    if official:
        return 5, ("notice", e["url"])
    if _FUND_NEWS.search(title):
        return -1, ("fund", e["published"][:10])
    if _MARKET_NEWS.search(title):
        return 0, ("market", e["published"][:10])
    if issuer and (response or _PROGRESS.search(title)):
        return 4, ("issuer", issuer)
    if e["hit"] in ("数据中心电压线索", "混合场景待核"):
        return 3, ("issuer", issuer) if issuer else ("voltage", norm(title))
    if _PROGRESS.search(title):
        amount = re.search(r"(\d+(?:\.\d+)?)亿元.*?(pre-?ipo|[A-Z]\+?轮)", title, re.I)
        firm = re.search(r"[\u4e00-\u9fff]{2,5}(?:新能源|科技|电子|电气)", content)
        if amount and firm and "融资" in title:
            return 2, ("financing", firm[0], amount[1], norm(amount[2]), e["published"][:7])
        return 2, ("progress", norm(title))
    return 1, ("other", issuer or norm(title))


def _digest(events, tracked, used, limit=5):
    """预览有限版面优先留给公告与公司进展，不丢弃明细或合并风险。"""
    ranked = [(e, *_headline(e, tracked)) for e in events]
    ranked.sort(key=lambda x: (x[1], x[1] == 0 and "概念" in x[0]["title"]
                               and bool(x[0]["summary"]), x[0]["published"]), reverse=True)
    selected = []
    for event, priority, group in ranked:
        if group in used or priority < 0:
            continue
        used.add(group)
        selected.append(event)
        if len(selected) == limit:
            break
    return selected


def _summary(e):
    summary = statement(e["summary"])
    if not summary or norm(summary) == norm(e["title"]):
        return ""
    sentences = [s.strip() for s in re.split(r"(?<=[。！？])", summary) if s.strip()]
    # 优先保留进度的限制条件，尤其是“仍需验证”等容易被截掉的后半句。
    key = next((s for s in sentences if re.search("仍需|尚未|待验证|仍有差距|中试阶段|客户导入", s)), sentences[0])
    if norm(key) in norm(e["title"]):
        return ""
    return " · " + key[:100] + ("…" if len(key) > 100 else "")


def preview(report):
    session = report.get("session", "盘后")
    market_day = report.get("market_day") or report["day"]
    head_note = (f'（{report["status"]} · 行情截至 {market_day} 收盘）'
                 if market_day != report["day"] else "")
    lines = [f'行业追踪  ·  {report["day"]}{head_note}  ·  飞书预览',
             f'{report["status"]}  ·  北京时间 {report["as_of"][:16].replace("T", " ")}  ·  仅预览']
    for r in report["topics"]:
        for item in r["risks"][:3]:
            lines.append(f'风险 | {r["name"]} · {item["title"][:90]}')
    if not report["topics"]:
        lines.append("本期无有效订阅。")
    elif (report.get("overall_summary") or {}).get("headline"):
        lines.append(report["overall_summary"]["headline"])
    for r in report["topics"]:
        m = r["market"]
        initial = m.get("pool_mode") == "initial_reference"
        breadth = f'上涨 {m["up"]} 家' if m["covered"] else "广度暂无数据"
        if m["size"]:
            coverage = (f'覆盖 {m["covered"]}/{m["size"]} · 按当前名单回看（非历史追踪业绩）'
                        if initial else f'覆盖 {m["covered"]}/{m["size"]}')
        else:
            coverage = "等待前一日名单"
        lines.append("")
        lines.append(f'【{r["name"]}】 等权 {pct(m["mean"])} · {breadth} · {coverage}')
        if r.get("monitored") and r["monitored"] != r["eligible"]:
            lines.append(f'当前监控 {r["monitored"]} 家 · 有直接依据 {r["eligible"]} 家'
                         f' · 其余 {r["monitored"] - r["eligible"]} 家仅跟踪')
        w5, w20 = m["windows"]["5"]["mean"], m["windows"]["20"]["mean"]
        ref = m.get("ref_windows") or {}
        if initial and w5 is None and (ref.get("5", {}).get("mean") is not None or ref.get("20", {}).get("mean") is not None):
            r5 = ref.get("5", {})
            r20 = ref.get("20", {})
            lines.append(
                f'参考回看 5 日 {pct(r5.get("mean"))}（沪深300 {pct(r5.get("index"))}）'
                f' · 20 日 {pct(r20.get("mean"))}（沪深300 {pct(r20.get("index"))}）'
                f' · 当日沪深 300 {pct(m["index"])}'
                + (f' · 申万对照 {pct(m["industry"])}' if m["industry"] is not None else "")
            )
        else:
            lines.append(
                f'5 日 {pct(w5)} · 20 日 {pct(w20)}'
                f' · 沪深 300 {pct(m["index"])} · 申万对照 {pct(m["industry"])}'
            )
        if m["leader"]:
            lchg = f' {pct(m["leader_chg"])}' if m.get("leader_chg") is not None else ""
            lead = "跌幅最小" if (m.get("leader_chg") or 0) < 0 else "涨幅居首"
            lines.append(f'{lead} {m["leader"]}{lchg} · 剔除后 {pct(m["ex_leader"])}')
        ia = r.get("industry_analysis") or {}
        if ia.get("headline"):
            lines.append(f'整体分析 · {ia["headline"]}')
        if ia.get("summary"):
            lines.append(ia["summary"] if ia.get("headline") else f'整体分析 · {ia["summary"]}')
        if r.get("breakouts"):
            lines.append("突破聚焦 · " + "，".join(f'{b["name"]}({b["breakout_label"]})' for b in r["breakouts"][:3]))
        if r["gaps"]:
            lines.append("暂停候选 · " + "，".join(r["gaps"]))
        for e in r["updates"][:3]:
            lines.extend([
                f'{"迟到 · " if e["late"] else ""}{e["name"]} · {e.get("grade") or e["previous"] or "首次核实"} → {e["stage"]} · {e["fact"][:100]}',
                f'传导 · {e["effect"]}  待查 · {e["check"]}',
                e["url"],
            ])
        for e in r.get("headlines", r["news"][:5]):
            tag = "迟到待核" if e["late"] else "更正待核" if e["version"] > 1 else e.get("hit") or "待核"
            lines.extend([f'{tag} · {e["published"][:10]} · {e["title"][:90]}{_summary(e)}', e["url"]])
        for e in (r.get("recent_news") or [])[:5]:
            tag = f'首跑回看 · {e.get("hit") or "待核"}'
            lines.extend([f'{tag} · {e["published"][:10]} · {e["title"][:90]}{_summary(e)}', e["url"]])
        if not r["updates"] and not r["news"] and not r.get("recent_news"):
            lines.append("本次未收录新增事实。")
        lines.append("下一步 · " + r["checkpoints"])
    if report.get("breakouts"):
        lines.extend(["", f'近期突破公司摘要（{len(report["breakouts"])} 家）'])
        for b in report["breakouts"]:
            lines.append(f'{b["name"]} {b["code"]} · {b["topic_name"]}·{b["link"]} · {b["focus_summary"]}')
    lines.extend(["", _observe_heading(report)])
    if not report["candidates"]:
        lines.append("暂无符合条件的公司，继续观察。")
    for c in report["candidates"]:
        lines.extend([
            f'{c["name"]} {c["code"]} · {" / ".join(c["themes"])} · {c["fact"][:100]}',
            f'{c["effect"]} · {c["reaction"]}',
            f'仅在 {c["lower"]:g}–{c["upper"]:g} 元内复核，越界、不可交易或出现新风险则撤销。{c["risk"]}',
        ])
    return "\n".join(lines + ["仅供研究。预览和归档不会触发交易或推送。"])


def build(db, root, now, freeze=False):
    ctx = schedule_context(db, root, now, freeze=freeze)
    cal = ctx["cal"]
    day, previous, following = ctx["day"], ctx["previous"], ctx["following"]
    session, market_day, market_prev = ctx["session"], ctx["market_day"], ctx["market_prev"]
    observe_day = ctx["observe_day"]
    cutoff = close_at(day)
    key = day.isoformat()
    saved = next(rows(db, "daily", key=key), None)
    if saved:
        return saved["report"]
    at = min(now, cutoff)
    cal_data = read(cal)
    coverage = cal_data.get("coverage") if isinstance(cal_data, dict) else None
    covered = (isinstance(coverage, list) and len(coverage) == 2
               and all(isinstance(v, str) for v in coverage)
               and coverage[0] <= previous.isoformat() and following.isoformat() <= coverage[1])
    since = close_at(previous)
    active = {k: t for k, t in topics(db, at).items() if t["active"]}
    if freeze and (now < cutoff or not covered or not active):
        raise ValueError("仅在日历覆盖的交易日 20:00 后归档截止前已启用的主题")
    # 新闻以报告期为准，收益的名单和历史窗口都只跟实际收盘日走。
    roster_at = close_at(market_prev)
    before = topics(db, roster_at)
    universe = list(rows(db, "evidence", roster_at, latest=True))
    evidence = list(rows(db, "evidence", at, latest=True))
    news = [e for e in rows(db, "news", at, latest=True) if not off_topic(e)]
    reviewed = {e.get("source_id") for e in rows(db, "evidence", at)}
    runs = {r["key"]: r for r in rows(db, "run", at, latest=True)}
    pools = {k: pool(before.get(k), universe) for k in active}
    current_pools = {k: pool(t, evidence) for k, t in active.items()}
    tracked_by_topic = {k: set(members(db, t, at)) for k, t in active.items()}
    # 上次采集后新公开的内置样本仅参与行情筛选，不追溯写入正式收益池。
    existing = {(e["topic"], e["code"]) for e in evidence}
    extra_samples = [s for s in SAMPLES if s["topic"] in active and s["code"]
                     and (s["topic"], s["code"]) not in existing
                     and s["published"] <= market_day.isoformat()
                     and s["link"] in active[s["topic"]]["links"]
                     and s["code"] not in active[s["topic"]]["ignored"]]
    codes = set.union({s["code"] for s in extra_samples}, *pools.values(), *current_pools.values(),
                      *tracked_by_topic.values())
    market = quotes(root, codes, market_day.isoformat(), market_prev.isoformat(), at)
    def archived_markets(trading_day):
        iso = trading_day.isoformat()
        record = next(rows(db, "daily", at, key=iso), None)
        if not record:
            return {}
        original = record["report"]
        if original.get("market_day", original["day"]) != iso:
            return {}
        return {t["key"]: t["market"] for t in original["topics"]}

    # 周末、次日开盘前及盘中沿用上次封存的收盘记录，禁止再把它复合一次。
    closed = archived_markets(market_day) if market_day != day else {}
    history = []
    cursor = market_prev
    for _ in range(19):
        past = archived_markets(cursor)
        if not past:
            break
        history.append(past)
        cursor = calendar.prev_trading_day(cursor, cal)

    recent_floor = (at.date() - timedelta(days=6)).isoformat()
    reports = []
    total_screened = 0
    for k, t in active.items():
        if k in closed:
            stats = dict(closed[k])
        elif pools[k]:
            stats = metrics(pools[k], market, pool_mode="prior_day")
        else:
            stats = metrics(current_pools[k], market, pool_mode="initial_reference")
        stats["windows"] = compound([stats] + [h.get(k, {}) for h in history])
        updates = [e for e in evidence if e["topic"] == k and visible(e, since, t["created"])
                   and e.get("grade") != "C"
                   and e["code"] not in t["ignored"] and e["link"] in t["links"]]
        tracked = tracked_by_topic[k]
        # 观察股的行情只供展示，不能混入前日等权池或历史窗口。
        watch_stocks = [{field: value for field, value in market["stocks"][code].items()
                         if field not in ("bars_tail", "recent_breakout")}
                        for code in sorted(tracked) if code in market["stocks"]]

        fresh = [e for e in news if e["topic"] == k and visible(e, since, t["created"])
                 and e["id"] not in reviewed and (not e["codes"] or set(e["codes"]).difference(t["ignored"]))]
        fresh.sort(key=lambda e: e["published"], reverse=True)
        used = set()
        headlines = _digest(fresh, tracked, used)
        fresh_ids = {e["id"] for e in fresh}
        recent_news = []
        if not pools[k] and t["created"] > stamp(since):
            recent_news = [
                e for e in news
                if e["topic"] == k and e["id"] not in reviewed and e["id"] not in fresh_ids
                and e["hit"] != "公司风险"
                and e["published"][:10] >= recent_floor and e["published"] <= stamp(since)
                and (not e["codes"] or set(e["codes"]).difference(t["ignored"]))
            ]
            recent_news = _digest(recent_news, tracked, used, limit=3)
        ongoing = [e for e in evidence if e["topic"] == k and e["code"] not in t["ignored"]
                   and e["link"] in t["links"]]
        unresolved = [e for e in news if e["topic"] == k and e["risk"] and e["id"] not in reviewed
                      and (e in fresh or (e["codes"] and e["published"] >= t["created"]))
                      and (not e["codes"] or set(e["codes"]).difference(t["ignored"]))]
        risks = list(risk_events(unresolved, ongoing))
        for e in ongoing:
            if e.get("due") and e["due"] <= key:
                risks.append(dict(codes=[e["code"]], title=e["name"] + " · 节点到期，待复核", url=e["url"]))
        run = runs.get(k)
        gaps = []
        if not covered:
            gaps.append("日历覆盖不足")
        if session != "盘后":
            gaps.append(f"当日尚未收盘，行情取最近收盘日 {market_day.isoformat()}")
        if at < cutoff:
            gaps.append("未到 20:00 截止时间")
        if not market["ready"]:
            gaps.append(f"缺少 {market_day.isoformat()} 收盘快照")
        if not pools[k]:
            gaps.append("无前一交易日已核实成分")
        elif stats["missing"]:
            gaps.append(f'缺 {len(stats["missing"])} 家行情')
        if (not run or not run["healthy"] or run["seen"] < key + "T15:00"
                or run["codes"] != members(db, t, at) or run["seen"] < t["seen"]):
            gaps.append("当日主题来源未核齐")
        analysis = []
        for e in updates:
            blockers = gaps.copy()
            if any(not r["codes"] or e["code"] in r["codes"] for r in risks):
                blockers.append("存在未排除风险")
            if e["published"] <= stamp(since):
                blockers.append("历史修订仅复核")
            analysis.append(opportunity(e, market["stocks"].get(e["code"]), blockers, key, observe_day.isoformat()))
        industry_analysis = analyze_industry(
            t, stats, evidence=evidence, updates=updates, headlines=headlines, risks=risks,
        )
        topic_breakouts, topic_screened = screen_topic_breakouts(
            t, market, market_day.isoformat(), evidence=evidence + extra_samples, risks=risks,
            root=root, index_chg=market.get("index"),
        )
        restore_focus(db, at, market_day.isoformat(), topic_breakouts)
        total_screened += topic_screened
        reports.append(dict(
            key=k, name=t["name"], market=stats, gaps=gaps,
            monitored=len(tracked), eligible=len(current_pools[k]), watch_stocks=watch_stocks,
            screened_count=topic_screened,
            news=fresh, headlines=headlines, recent_news=recent_news, updates=updates,
            risks=risks, analysis=analysis, checkpoints=t["checkpoints"],
            industry_analysis=industry_analysis, breakouts=topic_breakouts,
        ))
    cross_breakouts, overall_summary, analysis_meta = summarize_report(reports, total_screened)
    status = "已归档" if freeze else {
        "盘前": "盘前预览", "盘中": "盘中预览", "休市": "休市预览",
    }.get(session, "草稿")
    result = dict(
        day=key, next=observe_day.isoformat(), session=session,
        market_day=market_day.isoformat(), as_of=stamp(at),
        market_date=market["date"], status=status, topics=reports,
        candidates=merge_candidates(reports),
        breakouts=cross_breakouts,
        overall_summary=overall_summary,
        analysis_meta=analysis_meta,
    )
    result["preview"] = preview(result)
    if freeze:
        append(db, "daily", key, now, {"report": result})
    return result


def recheck(db, report, now):
    """原稿永不重写。单独展示截止后风险和观察期限。"""
    events = [r for r in rows(db, "news", now) if r["seen"] > report["as_of"]]
    updates = [r for r in rows(db, "evidence", now) if r["seen"] > report["as_of"]]
    changes = list(risk_events(events, updates))
    after = stamp(now) > report["next"] + "T15:00:00.000000+08:00"
    for c in report["candidates"]:
        if any(c["code"] in r["codes"] or not r["codes"] for r in changes):
            state = "出现新风险，撤销观察"
        elif after:
            state = "已过观察期"
        elif any(e["code"] == c["code"] for e in updates):
            state = "证据已更新，暂停复核"
        else:
            state = "开盘前需重新核对风险与可交易性"
        yield {"code": c["code"], "state": state}
