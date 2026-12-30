"""盘后行业追踪分析：先整体行业定性，再客观行情筛选突破标的并仅对入围标的生成聚焦摘要。"""
from __future__ import annotations

import os
from pathlib import Path
from statistics import mean

from .archive import CODE, COMMERCIAL, digest, rows, time_cn
from .collect import visible_record
from .market import display_windows, number, visible_snapshot

_BREAKOUT_PRIORITY = {
    "pivot_breakout": 3,
    "recent_followthrough": 2,
    "volume_surge_near_pivot": 1,
}
_GRADE_RANK = {"风险": 5, "A": 4, "B": 3, "C": 2, "pin": 1}
_REGIME_LABELS = {
    "strong": "整体强势",
    "neutral": "结构震荡",
    "weak": "整体承压",
    "divergent": "龙头领涨分化",
    "insufficient": "行情待补",
}


def _pct(v):
    return "—" if not number(v) else f"{v:+.2f}%"


def evidence_grade(ev):
    if ev.get("grade"):
        return ev["grade"]
    st = ev.get("stage") or ""
    if st in ("风险", "撤销"):
        return "风险"
    if st == "关联待核":
        return "C"
    if st in COMMERCIAL:
        return "A"
    return "B"


def _stage_rank(ev):
    g = evidence_grade(ev)
    return (_GRADE_RANK.get(g, 0), ev.get("kind") == "review", ev.get("published") or "")


def analyze_industry(topic, market, *, evidence=None, updates=None, headlines=None, risks=None):
    """第一阶段：基于客观行情指标、产业链环节分布与最新核实事实生成行业整体分析（零幻觉）。"""
    key = topic["key"]
    name = topic["name"]
    links = topic.get("links") or []
    ignored = set(topic.get("ignored") or [])
    evidence = evidence or []
    updates = updates or []
    headlines = headlines or []
    risks = risks or []

    covered = int(market.get("covered") or 0)
    size = int(market.get("size") or 0)
    up = int(market.get("up") or 0)
    mean_chg = market.get("mean")
    idx_chg = market.get("index")
    sw_chg = market.get("industry")
    leader_chg = market.get("leader_chg")
    ex_leader = market.get("ex_leader")

    breadth_ratio = round(up / covered, 4) if covered > 0 else None
    excess_vs_index = round(mean_chg - idx_chg, 4) if (number(mean_chg) and number(idx_chg)) else None
    excess_vs_sw = round(mean_chg - sw_chg, 4) if (number(mean_chg) and number(sw_chg)) else None

    if covered == 0 or not number(mean_chg):
        trend_regime = "insufficient"
    elif (breadth_ratio or 0) >= 0.6 and (excess_vs_index or 0) > 0 and mean_chg > 0:
        trend_regime = "strong"
    elif (number(leader_chg) and number(ex_leader) and leader_chg > 0
          and (leader_chg - ex_leader) >= 3.0 and ex_leader < 0 and (breadth_ratio or 0) < 0.45):
        trend_regime = "divergent"
    elif (breadth_ratio or 0) <= 0.35 and mean_chg < 0:
        trend_regime = "weak"
    else:
        trend_regime = "neutral"

    stocks_by_code = {s["code"]: s for s in (market.get("stocks") or []) if isinstance(s, dict) and s.get("code")}
    link_breakdown = []
    companies = {}
    for link in links:
        by_code = {}
        for ev in evidence:
            if (ev.get("topic") != key or ev.get("link") != link or not ev.get("code")
                    or ev["code"] in ignored or not visible_record(ev)):
                continue
            code = ev["code"]
            if code not in by_code or _stage_rank(ev) > _stage_rank(by_code[code]):
                by_code[code] = ev
        a_cnt = 0
        b_cnt = 0
        chgs = []
        up_cnt = 0
        for code, ev in by_code.items():
            if code not in companies or _stage_rank(ev) > _stage_rank(companies[code]):
                companies[code] = ev
            g = evidence_grade(ev)
            if g == "A":
                a_cnt += 1
            elif g == "B":
                b_cnt += 1
            st = stocks_by_code.get(code)
            if st and number(st.get("chg")):
                chgs.append(float(st["chg"]))
                if st["chg"] > 0:
                    up_cnt += 1
        link_breakdown.append(dict(
            link=link,
            total=len(by_code),
            a_count=a_cnt,
            b_count=b_cnt,
            covered=len(chgs),
            up=up_cnt,
            mean_chg=round(mean(chgs), 2) if chgs else None,
        ))

    active_links = [r for r in link_breakdown if r["covered"] > 0 and r["mean_chg"] is not None]
    active_links.sort(key=lambda r: r["mean_chg"], reverse=True)
    lead_links = [r["link"] for r in active_links[:2] if r["mean_chg"] > 0]
    lag_links = [r["link"] for r in active_links[-2:] if r["mean_chg"] < 0]

    w5, w20, reference = display_windows(market)
    window_label = "当前名单参考回看（非历史追踪业绩）" if reference else "中期动量"

    regime_cn = _REGIME_LABELS[trend_regime]
    if trend_regime == "insufficient":
        headline = f"{name}今日覆盖成分行情待补（池内 {size} 家），暂无法做当日强弱定性"
    else:
        ex_desc = f"，{'跑赢' if excess_vs_index >= 0 else '跑输'}沪深300 {abs(excess_vs_index):.2f}%" if excess_vs_index is not None else ""
        link_desc = f"，{'与'.join(lead_links)}环节领涨" if lead_links else ""
        headline = f"{name}今日等权 {_pct(mean_chg)}（{regime_cn}）{ex_desc}{link_desc}"

    key_drivers = []
    if covered > 0:
        pct_up = round((breadth_ratio or 0) * 100, 1)
        key_drivers.append(f"涨跌广度：覆盖 {covered}/{size} 家，上涨 {up} 家（占比 {pct_up:.1f}%）")
    else:
        key_drivers.append(f"行情覆盖：当前已核实池 {size} 家，暂缺有效收盘行情数据")
    if number(w5) or number(w20):
        key_drivers.append(f"{window_label}：5日等权 {_pct(w5)}，20日等权 {_pct(w20)}")
    if number(ex_leader) and number(leader_chg):
        key_drivers.append(f"分化检验：领涨个体 {_pct(leader_chg)}，剔除领涨后等权 {_pct(ex_leader)}")
    if lead_links:
        lead_str = "、".join(f"{r['link']}({_pct(r['mean_chg'])})" for r in active_links[:2] if r["mean_chg"] > 0)
        key_drivers.append(f"环节表现：{lead_str} 表现占优")
    elif lag_links:
        lag_str = "、".join(f"{r['link']}({_pct(r['mean_chg'])})" for r in active_links[-2:] if r["mean_chg"] < 0)
        key_drivers.append(f"环节表现：{lag_str} 相对承压")
    # 一家公司可横跨多个环节。总数和筛选共用主题内唯一的公司等级。
    company_grades = {code: evidence_grade(ev) for code, ev in companies.items()}
    a_total = sum(g == "A" for g in company_grades.values())
    b_total = sum(g == "B" for g in company_grades.values())
    key_drivers.append(f"按公司去重：A级商业化 {a_total} 家、B级验证推进 {b_total} 家，本期新核实 {len(updates)} 项、待核线索 {len(headlines)} 条、风险提示 {len(risks)} 条")

    if trend_regime == "insufficient":
        summary = (f"{name}当前共追踪 {a_total + b_total} 家已核实公司（A级 {a_total} 家、B级 {b_total} 家），"
                   f"当日有效收盘行情暂缺。建议先补齐收盘行情后再结合环节进展筛选。")
    else:
        parts = [f"{name}处于「{regime_cn}」状态，等权涨跌 {_pct(mean_chg)}，上涨 {up}/{covered} 家"]
        if excess_vs_index is not None:
            parts[-1] += f"，相对沪深300超额 {excess_vs_index:+.2f}%"
        if excess_vs_sw is not None:
            parts[-1] += f"、相对申万对照 {excess_vs_sw:+.2f}%"
        parts[-1] += "。"
        if lead_links:
            parts.append(f"产业链内部以{'、'.join(lead_links)}环节占优" +
                         (f"，{'、'.join(lag_links)}相对落后。" if lag_links else "。"))
        elif number(ex_leader) and trend_regime == "divergent":
            parts.append(f"板块靠少数个股拉动，剔除领涨后等权 {_pct(ex_leader)}，需防跟风分化。")
        if updates or risks:
            parts.append(f"本期新增核实进展 {len(updates)} 项，待核风险提示 {len(risks)} 项，优先关注基本面有直接依据且量价协同的标的。")
        summary = "".join(parts)

    return dict(
        headline=headline,
        trend_regime=trend_regime,
        breadth_ratio=breadth_ratio,
        excess_vs_index=excess_vs_index,
        excess_vs_sw=excess_vs_sw,
        link_breakdown=link_breakdown,
        company_grades=company_grades,
        key_drivers=key_drivers,
        summary=summary,
    )


def _snapshot_aux(root, market_day, market):
    if not root or not market.get("snapshot_ready") or not market.get("snapshot_at"):
        return {}, {}
    at = time_cn(market["snapshot_at"])
    snap = Path(root) / "snapshot"
    bw_map = {}
    bw_doc = visible_snapshot(snap / "breakout_watch.json", market_day, at)
    if isinstance(bw_doc, dict) and bw_doc.get("as_of") == market_day:
        for item in bw_doc.get("items") or []:
            if isinstance(item, dict) and item.get("code"):
                bw_map[item["code"]] = item
    sig_map = {}
    sig_doc = visible_snapshot(snap / "signals.json", market_day, at)
    if isinstance(sig_doc, list):
        for s in sig_doc:
            if (not isinstance(s, dict) or s.get("type") != "buy" or s.get("status") == "false_break"
                    or not number(s.get("price")) or not number(s.get("pivot"))
                    or not s["price"] > s["pivot"] > 0
                    or not number(s.get("vol_ratio")) or s["vol_ratio"] < 1.3):
                continue
            dt = str(s.get("date") or "")[:10]
            code = s.get("code")
            if not code or dt not in market.get("recent_sessions", []):
                continue
            if code not in sig_map or dt > sig_map[code]["date"]:
                sig_map[code] = dict(s, date=dt)
    return bw_map, sig_map


def _ma_status(close, ma20, ma60):
    c = float(close)
    has20 = number(ma20) and ma20 > 0
    has60 = number(ma60) and ma60 > 0
    if has20 and has60:
        if c >= ma20 and c >= ma60:
            return "站上MA20/MA60"
        if c >= ma20:
            return "站上MA20"
        if c >= ma60:
            return "站上MA60"
        return "均线下方"
    if has20:
        return "站上MA20" if c >= ma20 else "MA20下方"
    if has60:
        return "站上MA60" if c >= ma60 else "MA60下方"
    return ""


def _confirmed_breakout(stock, signal, sessions):
    # 末尾几根日线无法证明突破了 20/60 日前高。只信完整窗口计算或有量价的快照信号。
    recent = stock.get("recent_breakout")
    if isinstance(recent, dict) and recent.get("date") in sessions[1:]:
        price = recent.get("close")
        if price is None:  # 兼容旧缓存，用同期 K 线验证成交价
            price = next((bar.get("close") for bar in stock.get("bars_tail") or []
                          if isinstance(bar, dict) and bar.get("date") == recent["date"]), None)
        if (recent.get("lookback") in (20, 60) and number(price)
                and number(recent.get("pivot")) and price > recent["pivot"] > 0
                and number(recent.get("vol_ratio")) and recent["vol_ratio"] >= 1.3):
            return recent
    if signal and signal["date"] in sessions[1:]:
        return dict(signal, lookback=60)
    return None


def _build_focus_summary(item, ev):
    """为筛选入围的突破公司生成确定性聚焦摘要（含基本面依据与待核事项）。"""
    vr_text = f"{item['vol_ratio']:.2f}x" if number(item.get("vol_ratio")) else "放量"
    pv_text = f"{item['pivot_price']:.2f}" if number(item.get("pivot_price")) else "关键位"
    chg5_text = f"，5日{item['chg5']:+.2f}%" if number(item.get("chg5")) else ""
    tech_part = f"{item['breakout_label']}({pv_text}，量比{vr_text}，当日{item['chg']:+.2f}%{chg5_text})"
    if ev:
        fact = str(ev.get("fact") or "").strip().rstrip("。")
        check = str(ev.get("check") or "").strip().rstrip("。")
        ev_part = f"{ev.get('link') or '核心'}环节[{ev.get('stage') or item['grade']}]：{fact[:68]}"
        tail = f"。待核：{check[:48]}。" if check else "。"
        if item.get("has_risk"):
            tail += "（含风险提示待核）"
        return f"{tech_part}；{ev_part}{tail}"
    return f"{tech_part}；主题自选重点跟踪标的，建议补齐公告及客户验证证据。"


def _focus_key(market_day, item):
    # 账户独立保存。日期、价量、证据或风险变化都不能复用原文。
    return digest([market_day, item])


def restore_focus(db, at, market_day, items):
    if os.getenv("INDUSTRY_WATCH_LLM", "").strip() != "1":
        return
    for item in items:
        entry = next(rows(db, "focus", at, key=_focus_key(market_day, item)), None)
        if entry:
            item.update(focus_summary=entry["summary"], summary_source="model")


def generate_focus(report, only_topic=None):
    """仅联网采集在写锁外调用，跨主题最多八家公司。读档、整理本地资讯不调用模型。"""
    if os.getenv("INDUSTRY_WATCH_LLM", "").strip() != "1" or report["status"] == "已归档":
        return []
    targets = [item for item in report["breakouts"][:8]
               if (not only_topic or item["topic"] == only_topic)
               and item.get("summary_source") != "model" and not item.get("has_risk")]
    if not targets:
        return []
    try:
        import ai
        if not ai.config():
            return []
    except Exception:
        return []
    generated = []
    for item in targets:
        case = {k: item.get(k) for k in ("name", "code", "topic_name", "link", "grade", "stage",
                                         "breakout_label", "close", "chg", "chg5", "vol_ratio", "focus_summary")}
        case["date"] = report["market_day"]
        prompt = "仅用给定量价和证据写一条70字内的突破观察摘要。保留待核状态，不给交易建议或目标价。"
        try:
            text = "".join(ai.chat_stream(case, [{"role": "user", "content": prompt}])).strip()
        except Exception:
            continue
        if (12 <= len(text) <= 160 and "模型调用失败" not in text and text != ai.CHAT_FALLBACK
                and not any(bad in text for bad in ("建议买入", "建议卖出", "目标价", "止损位"))):
            generated.append((_focus_key(report["market_day"], item), item, text))
    return generated


def screen_topic_breakouts(topic, market, market_day, *, evidence=None, risks=None,
                           root=None, index_chg=None, limit=8):
    """第二阶段：全池轻量客观行情筛选 -> 仅对入围突破标的生成聚焦分析摘要。"""
    key = topic["key"]
    topic_name = topic["name"]
    links = set(topic.get("links") or [])
    ignored = set(topic.get("ignored") or [])
    evidence = evidence or []
    risks = risks or []

    risk_codes = set()
    for r in risks:
        risk_codes.update(r.get("codes") or [])
    for ev in evidence:
        if ev.get("topic") == key and ev.get("code") and ev.get("stage") in ("风险", "撤销"):
            risk_codes.add(ev["code"])

    candidates = {}
    for ev in evidence:
        if ev.get("topic") != key or not ev.get("code"):
            continue
        code = ev["code"]
        if not CODE.fullmatch(code) or code in ignored or ev.get("link") not in links:
            continue
        if ev.get("stage") in ("风险", "撤销") or ev.get("grade") == "风险":
            continue
        if not visible_record(ev):
            continue
        if code not in candidates or _stage_rank(ev) > _stage_rank(candidates[code]):
            candidates[code] = ev

    for pin in topic.get("pins") or []:
        if CODE.fullmatch(pin) and pin not in ignored and pin not in candidates:
            candidates[pin] = None

    stocks_map = market.get("stocks") or {}
    sessions = market.get("recent_sessions") or [market_day]
    bw_map, sig_map = _snapshot_aux(root, market_day, market)
    screened_count = 0
    hits = []

    for code, ev in candidates.items():
        st = stocks_map.get(code)
        if not isinstance(st, dict) or not number(st.get("close")) or st["close"] <= 0 or not number(st.get("chg")):
            continue
        screened_count += 1
        close = float(st["close"])
        chg = float(st["chg"])
        chg5 = float(st["chg5"]) if number(st.get("chg5")) else None
        chg20 = float(st["chg20"]) if number(st.get("chg20")) else None
        bw = bw_map.get(code)
        sig = sig_map.get(code)

        if number(st.get("pivot60")) and st["pivot60"] > 0:
            pivot_price = float(st["pivot60"])
            lookback = 60
        elif number(st.get("pivot20")) and st["pivot20"] > 0:
            pivot_price = float(st["pivot20"])
            lookback = 20
        elif bw and number(bw.get("next_pivot")) and bw["next_pivot"] > 0:
            pivot_price = float(bw["next_pivot"])
            lookback = 60
        elif sig and sig["date"] == market_day:
            pivot_price = float(sig["pivot"])
            lookback = 60
        else:
            pivot_price = None
            lookback = 60

        vol_ratio = float(st["vol_ratio"]) if number(st.get("vol_ratio")) else None
        if vol_ratio is None and number(st.get("volume")) and bw and number(bw.get("vol_ma50")) and bw["vol_ma50"] > 0:
            vol_ratio = round(float(st["volume"]) / float(bw["vol_ma50"]), 3)
        elif vol_ratio is None and sig and str(sig.get("date") or "")[:10] == market_day and number(sig.get("vol_ratio")):
            vol_ratio = float(sig["vol_ratio"])

        ma20 = st.get("ma20")
        ma60 = st.get("ma60")
        ma_status = _ma_status(close, ma20, ma60)
        ma_ok = ((not (number(ma20) and ma20 > 0) or close >= ma20)
                 and (not (number(ma60) and ma60 > 0) or close >= ma60))

        dist_pct = round((close / pivot_price - 1) * 100, 2) if (pivot_price and pivot_price > 0) else None

        bo_type = None
        bo_label = ""
        bo_date = market_day
        bo_days_ago = 0
        bo_pivot = pivot_price
        bo_vol_ratio = vol_ratio

        # 1. 当日放量突破关键点
        if pivot_price and close > pivot_price and chg > 0 and vol_ratio is not None and vol_ratio >= 1.3:
            bo_type = "pivot_breakout"
            bo_label = f"放量突破{lookback}日关键点"

        # 2. 在真实交易日窗口内站稳了突破日的关键点。
        if bo_type is None and chg5 is not None and chg5 > 0:
            rbo = _confirmed_breakout(st, sig, sessions)
            if rbo and close >= rbo["pivot"] * 0.98:
                bo_type = "recent_followthrough"
                lookback = rbo["lookback"]
                bo_label = f"近5日突破{lookback}日关键点延续"
                bo_date = rbo["date"]
                bo_days_ago = sessions.index(bo_date)
                bo_pivot = float(rbo["pivot"])
                bo_vol_ratio = vol_ratio or rbo["vol_ratio"]
                dist_pct = round((close / bo_pivot - 1) * 100, 2)

        # 3. 放量逼近前高临界
        if (bo_type is None and pivot_price and dist_pct is not None
                and -3.0 <= dist_pct <= 0.0
                and vol_ratio is not None and vol_ratio >= 1.3
                and (chg >= 2.0 or (chg5 is not None and chg5 >= 6.0))
                and ma_ok):
            bo_type = "volume_surge_near_pivot"
            bo_label = f"放量逼近{lookback}日关键点"

        if bo_type is None:
            continue

        grade = evidence_grade(ev) if ev else "pin"
        item = dict(
            code=code,
            name=(ev.get("name") if ev else None) or st.get("name") or code,
            topic=key,
            topic_name=topic_name,
            link=(ev.get("link") if ev else None) or "自选跟踪",
            grade=grade,
            source_kind=ev.get("kind") if ev else "pin",
            stage=(ev.get("stage") if ev else None) or "自选关注",
            close=round(close, 2),
            chg=round(chg, 2),
            chg5=round(chg5, 2) if chg5 is not None else None,
            chg20=round(chg20, 2) if chg20 is not None else None,
            pivot_price=round(bo_pivot, 2) if bo_pivot is not None else None,
            lookback=lookback,
            breakout_type=bo_type,
            breakout_label=bo_label,
            breakout_date=bo_date,
            breakout_days_ago=bo_days_ago,
            vol_ratio=round(bo_vol_ratio, 2) if bo_vol_ratio is not None else None,
            dist_to_pivot_pct=dist_pct,
            ma_status=ma_status,
            has_risk=code in risk_codes,
        )
        item["focus_summary"] = _build_focus_summary(item, ev)
        excess = (chg - float(index_chg)) if number(index_chg) else chg
        item["_sort"] = (
            _BREAKOUT_PRIORITY[bo_type],
            1 if bo_days_ago == 0 else 0,
            bo_vol_ratio or 0.0,
            excess,
            chg5 or 0.0,
        )
        hits.append(item)

    hits.sort(key=lambda r: r["_sort"], reverse=True)
    selected = []
    for item in hits[:limit]:
        clean_item = {k: v for k, v in item.items() if k != "_sort"}
        selected.append(clean_item)
    return selected, screened_count


def summarize_report(topic_reports, screened_count):
    """汇总跨主题整体分析与前 12 家近期突破公司，返回 (cross_breakouts, overall_summary, analysis_meta)。"""
    by_code = {}
    for tr in topic_reports:
        for item in tr.get("breakouts") or []:
            code = item["code"]
            score = (
                _BREAKOUT_PRIORITY.get(item.get("breakout_type"), 0),
                1 if item.get("breakout_days_ago") == 0 else 0,
                item.get("vol_ratio") or 0.0,
                item.get("chg5") or 0.0,
            )
            if code not in by_code or score > by_code[code][0]:
                by_code[code] = (score, item)

    ranked = sorted(by_code.values(), key=lambda x: x[0], reverse=True)
    cross_breakouts = [item for _, item in ranked[:12]]

    topics_total = len(topic_reports)
    topics_up = sum(1 for tr in topic_reports if number((tr.get("market") or {}).get("mean")) and tr["market"]["mean"] > 0)
    highlights = []
    for tr in topic_reports:
        ia = tr.get("industry_analysis") or {}
        if ia.get("headline"):
            highlights.append(ia["headline"])
    if not topic_reports:
        overall_headline = "暂无活跃追踪主题。"
    elif not screened_count:
        overall_headline = f"活跃主题 {topics_total} 个，有效行情不足，尚无法判断是否有突破。"
    else:
        overall_headline = (
            f"活跃主题 {topics_total} 个（{topics_up} 个等权上涨），"
            f"客观筛选近期突破聚焦 {len(cross_breakouts)} 家公司。"
        )
    overall_summary = dict(
        headline=overall_headline,
        topics_up=topics_up,
        topics_total=topics_total,
        breakout_total=len(cross_breakouts),
        highlights=highlights,
    )
    analysis_meta = dict(
        screened_count=screened_count,
        breakout_count=len(cross_breakouts),
        focused_count=len(cross_breakouts),
        indiscriminate_full_scan=False,
    )
    return cross_breakouts, overall_summary, analysis_meta
