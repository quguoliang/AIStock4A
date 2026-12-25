"""买点评测 · 输入组装与报告渲染

从采集器产出的 raw 数据组装 framework.py / risk_analysis.py 的输入，
并按用户确认的最终模板输出 markdown 报告。

本模块只做纯数据变换，不联网、不落盘。原来放在 tools/run_framework_report.py
里的 build_input / render_report 移到这里，供每日自动评测任务直接复用，
避免生产任务依赖 tools 下的实验脚本。
"""
from __future__ import annotations

import json
from typing import Any, Dict


def _to_float(v, default=None):
    try:
        return float(v) if v not in (None, "", "-") else default
    except (TypeError, ValueError):
        return default


def build_input(code: str, raw: Dict[str, dict]) -> Dict[str, Any]:
    """把按数据源分组的 raw 数据组装成评测输入。

    raw 结构：{"quote": {code: {...}}, "shareholder": {code: {...}}, ...}
    """
    quote = raw["quote"].get(code, {})
    sh = raw["shareholder"].get(code, {})
    chip = raw["chip"].get(code, {})
    fin_rows = raw["finance"].get(code, [])
    fin = fin_rows[0] if fin_rows else {}
    vwap = raw["vwap"].get(code, {})
    anomaly_list = raw["anomaly"].get(code, [])
    anomaly = anomaly_list[0] if anomaly_list else {}

    # 财务派生字段
    rev_yoy = _to_float(fin.get("TORGrowRate"))
    profit_yoy = _to_float(fin.get("NPParentCompanyYOY"))
    net_margin = _to_float(fin.get("NetProfitRatio"))
    profit_ttm = _to_float(fin.get("NPParentCompanyOwnersTTM"))
    # 公允价值收益占比：用 (净利-扣非净利)/净利 近似（无直接字段时）
    np = _to_float(fin.get("NPParentCompanyOwners"))
    deduct = _to_float(fin.get("NPDeductNonRecurringPL"))
    fv_ratio = None
    if np and np > 0 and deduct is not None:
        fv_ratio = max(0.0, (np - deduct) / np)

    # 龙虎榜席位解析
    lhb_rows = raw["lhb"].get(code, [])
    has_hotmoney, has_institution, hotmoney_names = False, False, []
    if lhb_rows:
        detail_str = lhb_rows[0].get("LhbTradingDetails") or "[]"
        try:
            seats = json.loads(detail_str)
        except (ValueError, TypeError):
            seats = []
        for s in seats:
            name = str(s.get("Name") or "")
            tag = str(s.get("HotMoneyTags") or "")
            if "机构专用" in name:
                has_institution = True
            if tag:
                has_hotmoney = True
                if tag not in hotmoney_names:
                    hotmoney_names.append(tag)

    # 公告自降温标记
    notice_flags = []
    for n in raw["notice"].get(code, []):
        notice_flags.append(str(n.get("title") or ""))

    # 新闻标题
    news_titles = [str(n.get("title") or "") for n in raw["news"].get(code, [])]

    return {
        "code": code,
        "name": quote.get("name", code),
        "quote": {
            "price": _to_float(quote.get("price")),
            "circulating_market_cap": _to_float(quote.get("circulating_market_cap")),
            "pe_ratio": _to_float(quote.get("pe_ratio")),
            "turnover_rate": _to_float(quote.get("turnover_rate")),
            "chg_5d": _to_float(quote.get("chg_5d")),
            "chg_20d": _to_float(quote.get("chg_20d")),
            "chg_60d": _to_float(quote.get("chg_60d")),
            "chg_ytd": _to_float(quote.get("chg_ytd")),
            "high_52week": _to_float(quote.get("high_52week")),
        },
        "shareholder": {"top10": sh.get("top10Shareholders") or [],
                        "controller_names": sh.get("controller_names") or []},
        "finance": {"revenue_yoy": rev_yoy, "profit_yoy": profit_yoy,
                    "net_margin": net_margin, "fv_ratio": fv_ratio,
                    "profit_ttm": profit_ttm},
        "chip": chip,
        "chip_structure": {"structure": vwap.get("structure"),
                           "vwap_ratio": vwap.get("vwap_ratio"),
                           "phase1_vwap": vwap.get("phase1_vwap"),
                           "phase2_vwap": vwap.get("phase2_vwap"),
                           "chip_avg_cost": chip.get("chipAvgCost")},
        "anomaly": {"tag_name": anomaly.get("tag"), "keyword_list": anomaly.get("kw") or [],
                    "analysis_content": anomaly.get("content") or ""},
        "news_titles": news_titles,
        "notice_flags": notice_flags,
        "_lhb": {"has_hotmoney": has_hotmoney, "has_institution": has_institution,
                 "hotmoney_names": hotmoney_names},
    }


FRAME_CN = {"institution": "机构主导", "manipulator": "游资/题材主导",
            "hybrid": "机构 + 游资混合"}


def _num(v, default=None):
    try:
        return float(v) if v not in (None, "", "-") else default
    except (TypeError, ValueError):
        return default


def plain_summary(data: Dict[str, Any], fr: dict) -> Dict[str, Any]:
    """把评测原始读数翻译成用户能直接看懂的资金属性与筹码结构说明。"""
    c, t = fr["conclusion"], fr["trace"]
    m = t.get("shareholder_metrics") or {}
    lhb = data.get("_lhb") or {}
    inst, ctrl, pub = m.get("inst_ratio"), m.get("controller_ratio"), m.get("public_count")
    inst_s = f"{inst:.0%}" if inst is not None else "—"
    ctrl_s = f"{ctrl:.0%}" if ctrl is not None else "—"
    seats = []
    if lhb.get("has_institution"):
        seats.append("机构专用席位")
    if lhb.get("has_hotmoney"):
        names = lhb.get("hotmoney_names") or []
        seats.append("游资席位" + ("（" + "/".join(names) + "）" if names else ""))
    fund_basis = (f"机构/产业资本占前十大持股 {inst_s}，控盘方占前十大持股 {ctrl_s}，"
                  f"公募/社保/ETF {pub if pub is not None else '—'} 家；"
                  f"龙虎榜：{'、'.join(seats) if seats else '无席位数据'}")

    detail = t.get("shareholder_detail") or []
    kinds: Dict[str, float] = {}
    total = 0.0
    for h in detail:
        pct = _num(h.get("pct"), 0.0) or 0.0
        k = str(h.get("kind") or "individual")
        kinds[k] = kinds.get(k, 0.0) + pct
        if k != "excluded":
            total += pct
    if detail:
        inv = kinds.get("institutional", 0.0) + kinds.get("industry", 0.0)
        ctl = kinds.get("controller", 0.0)
        rest = kinds.get("private", 0.0) + kinds.get("individual", 0.0)
        if inst is not None and (inst >= 0.5 or (pub or 0) >= 3 and inst >= 0.3):
            verdict = "机构扎堆，偏机构定价"
        elif inst is not None and (inst < 0.2 or (ctrl is not None and ctrl >= 0.4)):
            verdict = "机构参与少、控盘方/自然人主导，偏游资题材博弈"
        else:
            verdict = "机构与游资都有参与，属混合博弈"
        holder_summary = (f"从股东名册看：前十大合计持股 {total:.1f}%（占总股本），其中机构/产业资本 {inv:.1f}%"
                          f"（{pub or 0} 家公募/社保/ETF）、控盘方 {ctl:.1f}%、"
                          f"私募/自然人 {rest:.1f}% → {verdict}")
    else:
        holder_summary = "无股东数据，无法判断资金属性"

    chip = data.get("chip") or {}
    cs = data.get("chip_structure") or {}
    quote = data.get("quote") or {}
    avg = _num(chip.get("chipAvgCost"))
    profit = _num(chip.get("chipProfitRate"))
    conc = _num(chip.get("chipConcentration90"))
    price = _num(quote.get("price")) or _num(chip.get("closePrice"))
    p1, p2 = _num(cs.get("phase1_vwap")), _num(cs.get("phase2_vwap"))
    ratio, struct = _num(cs.get("vwap_ratio")), cs.get("structure") or "—"

    chip_lines = []
    if avg is not None:
        if price and price > 0:
            prem = (price - avg) / avg * 100
            tail = (f"现价高于成本约 {prem:.1f}%，整体平均浮盈" if prem >= 0
                    else f"现价低于成本约 {-prem:.1f}%，整体平均套牢")
        else:
            tail = "暂无现价对照"
        chip_lines.append(f"最新筹码平均成本 **{avg:.2f} 元**：{tail}")
    else:
        chip_lines.append("最新筹码平均成本：暂无数据")
    if profit is not None:
        judge = ("几乎全部持仓盈利，获利了结压力大" if profit >= 95 else
                 "多数持仓盈利，仍有抛压" if profit >= 70 else
                 "约一半持仓盈利，多空分歧" if profit >= 40 else
                 "多数持仓套牢，上方解套抛压重")
        chip_lines.append(f"获利盘 **{profit:.1f}%**：约 {profit / 10:.1f} 成筹码在赚钱，{judge}")
    else:
        chip_lines.append("获利盘：暂无数据")
    if conc is not None:
        judge = ("筹码高度集中，主力控盘痕迹明显" if conc <= 20 else
                 "筹码较集中" if conc <= 30 else "筹码偏分散，缺少明显控盘")
        chip_lines.append(f"90% 集中度 **{conc:.2f}**：数值越低越集中，属{judge}")
    else:
        chip_lines.append("90% 集中度：暂无数据")
    if p1 and p2 and ratio:
        pct = (ratio - 1) * 100
        judge = (f"后期进场成本比前期高约 {pct:.1f}%，属于分批抬升、边拉边换手的接力盘，不是低位一次性建仓"
                 if struct == "阶梯式" else
                 f"两阶段成本基本持平（差 {pct:+.1f}%），属于成本集中、无明显阶梯建仓痕迹")
        chip_lines.append(f"近 40 日两阶段成交均价（全市场区间均价，非庄家成本）**{p1:.2f} → {p2:.2f}（比值 {ratio:.3f}，{struct}）**：{judge}")
    else:
        chip_lines.append("近 40 日两阶段成交均价：暂无数据")
    tags = []
    if struct == "阶梯式":
        tags.append("阶梯式接力")
    elif struct == "集中式":
        tags.append("成本集中")
    if conc is not None:
        tags.append("高度集中" if conc <= 20 else ("较集中" if conc <= 30 else "偏分散"))
    if profit is not None and profit >= 95:
        tags.append("高获利盘抛压")
    chip_headline = "、".join(tags) or "数据不足，暂无法定性"

    return {
        "fund_label": FRAME_CN.get(c["base_framework"], c["base_framework"]),
        "fund_basis": fund_basis,
        "holder_summary": holder_summary,
        "chip_headline": chip_headline,
        "chip_lines": chip_lines,
        "chip_source": chip.get("source") or ("data_chip" if avg is not None else "none"),
    }


def render_report(code: str, data: Dict[str, Any], fr: dict, risk: dict) -> str:
    """用户确认的最终模板：结论层 + 评测过程层四块。"""
    c = fr["conclusion"]
    t = fr["trace"]
    name = data["name"]
    plain = plain_summary(data, fr)
    regime_cn = "情绪接管" if c["current_regime"] == "sentiment" else "常态"
    flags = c.get("hype_flags") or []
    hit = f"已命中 {len(flags)} 条：{'；'.join(str(x) for x in flags).replace('|', '/')}。" if flags else "当前未命中情绪信号。"
    regime_note = (
        "命中≥2条短线情绪信号（近5日涨≥30%、20日涨≥50%、换手≥10%、异动/风险公告），"
        "价格更易被短线情绪推动，波动和回撤风险抬高。"
        if c.get("current_regime") == "sentiment" else
        "常态＝没触发「情绪接管」：上述 4 类信号命中不足 2 条，"
        "走势主要按资金属性与筹码结构运行，不代表没有风险。"
    ) + hit
    risk_cn = {"high": "高", "mid": "中", "low": "低"}.get(risk["risk_level"], risk["risk_level"])

    lines = [f"# {name}（{code}）框架评测", "", "## 一、结论层", "",
             "| 项目 | 结果 |", "|---|---|",
             f"| **资金属性（模型综合）** | **{plain['fund_label']}**（{c['base_framework']}）｜综合得分 **{c['score']:.3f}** |",
             f"| **判断依据** | {plain['fund_basis']} |",
             f"| **当前状态** | `{c['current_regime']}`（{regime_cn}）｜{regime_note} |",
             f"| **上涨理由** | {c['hype_reason']}｜题材：{'/'.join(c['hype_tags'][:3])} |",
             f"| **风险等级** | `{risk['risk_level']}`（{risk_cn}）｜风险分 **{risk['risk_score']}/100** |",
             "", "## 二、评测过程层", "", "**① 股东分类明细**", "",
             "| 股东 | 持股% | 命中关键词 | 理由 |", "|---|---|---|---|"]
    for h in t["shareholder_detail"]:
        reason = {"institutional": "机构", "industry": "产业资本", "private": "私募",
                  "controller": "实控人/平台", "individual": "自然人",
                  "excluded": "排除出定价力量"}.get(h["kind"], h["kind"])
        lines.append(f"| {h['name']} | {h['pct']} | {h['keyword']} | {reason} |")
    lines += ["", f"**总结**：{plain['holder_summary']}"]

    lines += ["", "**② 评估维度**", "", "| 维度 | 数值 |", "|---|---|"]
    metrics = t.get("shareholder_metrics") or {}
    inst = metrics.get("inst_ratio")
    ctrl = metrics.get("controller_ratio")
    pub = metrics.get("public_count", 0)
    sh_cell = (f"机构占比{inst:.0%}、控盘方{ctrl:.0%}、公募{pub}家"
               if inst is not None and ctrl is not None else "无股东数据")
    lines.append(f"| 股东名册 | {sh_cell} |")
    q = data["quote"]
    lines.append(f"| 市值 | {q['circulating_market_cap']:.0f}亿 |" if q["circulating_market_cap"] else "| 市值 | — |")
    lines.append(f"| 估值 | PE {q['pe_ratio']}{'（估值锚失效）' if t.get('valuation_anchor_invalid') else ''} |"
                 if q["pe_ratio"] is not None else "| 估值 | — |")
    cs = data["chip_structure"]
    chipdata = data["chip"]
    lines.append("| 筹码结构 | " + "；".join(plain["chip_lines"]) + " |")
    lines += ["", f"**筹码结构一句话**：{plain['chip_headline']}"]

    he = t["hype_evidence"]
    lines += ["", "**③ 上涨理由**", ""]
    if he.get("tag"):
        lines.append(f"同花顺异动解读：`tag={he['tag']}`，关键词 {'/'.join(he['keywords'][:5])}")
    else:
        lines.append("同花顺异动解读：无（当日无涨停异动解读）")
    if he.get("content"):
        content = he["content"].replace("\n", " ")
        lines.append(f"解读要点：{content[:350]}")
    lines.append(f"成色判定：**{c['hype_reason']}**")

    lines += ["", "**④ 风险提示**", "", "| 信号 | 当前值 | 告警阈值 |", "|---|---|---|"]
    for f in risk["flags"]:
        lines.append(f"| {f['信号']} | {f['当前值']} | {f['告警阈值']} |")
    lines += ["", "以上为数据分析，不构成买卖建议。", ""]
    return "\n".join(lines)
