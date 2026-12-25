"""定价框架判定器 framework_detector v2.0（AStock-V2 内置版）

用途：判断一只 A 股属于「机构定价(institution)」还是「控盘定价(manipulator)」，
      并输出炒作逻辑、四维得分与完整 trace（评测过程，供用户核对）。

设计原则：
  1. 纯函数 + 数据契约：所有输入是普通 dict，不依赖任何行情 SDK / 网络 / 数据源。
     数据由调用方（tools/run_framework_report.py）喂入。
  2. 底子与阶段分离：base_framework 是长期属性（股东结构+市值+估值+筹码），
     current_regime 是阶段属性（涨幅/换手/异动公告），两者可同时成立、互不矛盾。
  3. 结论 + trace 双轨：conclusion 给前端 headline，trace 给评测过程逐项核对。
  4. 阈值集中在 CONFIG，便于按市场风格调优。

输入数据契约（全部可选，缺字段自动降级为中性，见 classify docstring）。
输出：dict（JSON 可序列化），字段见 classify() docstring。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# 1. 配置：所有阈值集中于此
# ---------------------------------------------------------------------------
CONFIG = {
    # 市值门槛（亿元）
    "mcap_institution": 150,       # >= 150 亿：机构定价物理门槛
    "mcap_manipulator": 80,        # < 80 亿：坐庄舒适区
    # 股东维度
    "inst_ratio_high": 0.35,       # 真机构持股占比高线
    "inst_ratio_low": 0.15,
    "controller_ratio_high": 0.25, # 控盘方占比高线（越高越像庄股）
    "public_fund_count_high": 3,   # 公募/社保/ETF/外资家数 >= 3 为强机构信号
    # 估值维度
    "pe_max_valid": 100,           # PE 有效区间上限
    "net_margin_absurd": 1.0,      # 净利率 > 100% → 利润非主营
    "fv_ratio_high": 0.5,          # 公允价值收益/净利 > 50% → 利润质量差
    "profit_yoy_hype": 50,         # 净利增速 > 50% 且营收 < 0 → 非经常性驱动
    # 阶段属性（情绪接管）
    "hype_chg5d": 30,
    "hype_chg20d": 50,
    "hype_turnover": 10,
    # 四维权重
    "weights": {
        "shareholder": 0.35,
        "market_cap": 0.15,
        "valuation": 0.25,
        "chip": 0.25,
    },
    "threshold_institution": 0.65,
    "threshold_manipulator": 0.40,
}

# ---------------------------------------------------------------------------
# 2. 股东分类器：五分类（修正版）
# ---------------------------------------------------------------------------
# 真机构：公募/社保/保险/ETF/QFII/外资/年金/券商自营
INSTITUTION_KEYS = ["社保", "保险", "ETF", "交易型开放式指数", "QFII", "香港中央结算",
                    "证券投资基金", "基金", "年金", "养老金", "证券投资", "理财"]
# 产业资本：产业集团/国资/上下游实体（不含"有限公司"这种泛词）
# 注意：持股平台已在 CONTROLLER_KEYS 优先拦截，这里可放心识别实体企业
INDUSTRY_KEYS = ["集团", "控股集团", "产业投资", "国资", "军工集团", "科技投资",
                 "股份有限公司", "科技有限公司", "实业", "绿能", "资本控股", "投资有限公司"]
# 私募强特征词：优先级最高（避免"私募证券投资基金"被当公募）
PRIVATE_STRONG_KEYS = ["私募", "信托", "资管", "投资管理"]
# 私募弱特征词：仅在无 controller 特征时才判 private（"合伙企业"可能是实控人平台）
PRIVATE_WEAK_KEYS = ["合伙企业", "有限合伙"]
# 控盘方：实控人/一致行动人/员工持股平台/持股平台
CONTROLLER_KEYS = ["员工持股", "回购专用", "企业管理", "股权投资", "持股平台",
                   "信息咨询", "控股有限公司", "实业集团"]
# 特殊：直接排除出定价力量（回购账户等）
EXCLUDE_KEYS = ["回购专用证券账户"]
# 外资机构（QFII/国际投行）
FOREIGN_KEYS = ["高盛", "摩根", "瑞银", "UBS", "花旗", "美林", "野村"]


def classify_holder(name: str, controller_names: Optional[List[str]] = None) -> str:
    """返回 institutional / industry / private / controller / individual / excluded。

    优先级：excluded > 强私募 > controller > institutional > 弱私募 > industry > individual。
    - 强私募词（私募/信托）优先，避免"私募证券投资基金"被当公募；
    - 实控人平台词（股权投资/企业管理）先于弱私募词（合伙企业），
      否则"石河子三和股权投资合伙企业"这类会被误判为私募；
    - controller_names 是可传入的实控人姓名列表，命中则归 controller。
    """
    name = str(name or "")
    if any(k in name for k in EXCLUDE_KEYS):
        return "excluded"
    if any(k in name for k in PRIVATE_STRONG_KEYS):
        return "private"
    if controller_names and any(n and n in name for n in controller_names):
        return "controller"
    if any(k in name for k in CONTROLLER_KEYS):
        return "controller"
    if any(k in name for k in INSTITUTION_KEYS) or any(k in name for k in FOREIGN_KEYS):
        return "institutional"
    if any(k in name for k in PRIVATE_WEAK_KEYS):
        return "private"
    if any(k in name for k in INDUSTRY_KEYS):
        return "industry"
    return "individual"


def shareholder_score(top10: List[Dict[str, Any]],
                      controller_names: Optional[List[str]] = None) -> Dict[str, Any]:
    """股东维度：返回得分 + 三读数 + 逐股分类明细（trace）。

    三读数：inst_ratio（真机构占比）/ controller_ratio（控盘方占比）/ public_count（真公募家数）。
    """
    detail: List[Dict[str, Any]] = []
    if not top10:
        return {"score": 0.5, "inst_ratio": None, "controller_ratio": None,
                "public_count": 0, "detail": [], "note": "无股东数据，中性处理"}

    kinds = {"institutional": 0.0, "industry": 0.0, "private": 0.0,
             "controller": 0.0, "individual": 0.0, "excluded": 0.0}
    public_count = 0
    for h in top10:
        name = str(h.get("name", ""))
        pct = float(h.get("holdPct", 0) or 0)
        kind = classify_holder(name, controller_names)
        kinds[kind] += pct
        # 命中关键词记录（trace 用，顺序与 classify_holder 一致）
        hit = next((k for k in PRIVATE_STRONG_KEYS if k in name), None) \
              or next((k for k in CONTROLLER_KEYS if k in name), None) \
              or next((k for k in INSTITUTION_KEYS if k in name), None) \
              or next((k for k in FOREIGN_KEYS if k in name), None) \
              or next((k for k in PRIVATE_WEAK_KEYS if k in name), None) \
              or next((k for k in INDUSTRY_KEYS if k in name), None) \
              or "无"
        detail.append({"name": name, "pct": round(pct, 2), "keyword": hit, "kind": kind})
        if kind == "institutional":
            # 真公募：含社保/ETF/基金/年金，不含香港结算（外资单列但计入 public_count）
            public_count += 1

    total = sum(kinds[k] for k in kinds if k != "excluded") or 1.0
    inst_ratio = (kinds["institutional"] + kinds["industry"]) / total
    controller_ratio = kinds["controller"] / total

    if public_count >= CONFIG["public_fund_count_high"] and inst_ratio >= CONFIG["inst_ratio_high"]:
        score, note = 1.0, f"公募/社保/ETF/外资 {public_count} 家扎堆 + 机构占比 {inst_ratio:.0%}，机构定价"
    elif inst_ratio >= CONFIG["inst_ratio_high"]:
        score, note = 0.75, f"机构+产业占比 {inst_ratio:.0%}"
    elif inst_ratio >= CONFIG["inst_ratio_low"]:
        score, note = 0.5, f"机构+产业占比 {inst_ratio:.0%}，中性"
    else:
        score, note = 0.0, (f"机构占比仅 {inst_ratio:.0%}，控盘方 {controller_ratio:.0%}，"
                            f"自然人/私募主导")
    return {"score": score, "inst_ratio": round(inst_ratio, 3),
            "controller_ratio": round(controller_ratio, 3), "public_count": public_count,
            "detail": detail, "note": note}


# ---------------------------------------------------------------------------
# 3. 市值维度
# ---------------------------------------------------------------------------
def market_cap_score(circ_mcap: Optional[float]) -> Dict[str, Any]:
    """流通市值物理门槛。circ_mcap 单位：亿元。"""
    if circ_mcap is None:
        return {"score": 0.5, "note": "无市值数据，中性处理"}
    if circ_mcap >= CONFIG["mcap_institution"]:
        return {"score": 1.0, "note": f"流通市值 {circ_mcap:.0f}亿，单一资金控不动"}
    if circ_mcap >= CONFIG["mcap_manipulator"]:
        return {"score": 0.5, "note": f"流通市值 {circ_mcap:.0f}亿，介于两者之间"}
    return {"score": 0.0, "note": f"流通市值 {circ_mcap:.0f}亿，坐庄舒适区"}


# ---------------------------------------------------------------------------
# 4. 估值维度（含利润质量校验）
# ---------------------------------------------------------------------------
def valuation_score(pe: Optional[float], report_count: Optional[int] = None,
                    finance: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """估值锚：PE 有效 + 研报覆盖 = 有尺子。

    利润质量校验（v2 新增）：净利率>100% / 公允价值收益占比>50% / 营收降+净利暴增
    任一触发 → PE 不予采信，记 0 分（估值锚失效）。
    """
    finance = finance or {}
    flags: List[str] = []
    rev_yoy = finance.get("revenue_yoy")
    profit_yoy = finance.get("profit_yoy")
    net_margin = finance.get("net_margin")           # 净利率（%，可 >100）
    fv_ratio = finance.get("fv_ratio")               # 公允价值收益/净利（0~1+）

    if net_margin is not None and net_margin > CONFIG["net_margin_absurd"] * 100:
        flags.append(f"净利率 {net_margin:.0f}% 远超营收，利润非主营")
    if fv_ratio is not None and fv_ratio > CONFIG["fv_ratio_high"]:
        flags.append(f"公允价值收益/净利 {fv_ratio:.0%}，利润靠投资")
    if rev_yoy is not None and profit_yoy is not None \
            and rev_yoy < 0 and profit_yoy > CONFIG["profit_yoy_hype"]:
        flags.append(f"营收 {rev_yoy:.1f}% 但净利 {profit_yoy:.0f}%，非经常性驱动")

    if flags:
        return {"score": 0.0, "pe": pe, "anchor_invalid": True,
                "note": "估值锚失效：" + "；".join(flags)}
    if pe is None or pe <= 0:
        return {"score": 0.0, "pe": pe, "anchor_invalid": True, "note": "PE 为负/缺失，估值锚失效"}
    if pe > CONFIG["pe_max_valid"]:
        return {"score": 0.5, "pe": pe, "anchor_invalid": False,
                "note": f"PE {pe:.0f} 偏高，机构仍有分歧"}
    if report_count is not None and report_count >= 3:
        return {"score": 1.0, "pe": pe, "anchor_invalid": False,
                "note": f"PE {pe:.0f} 且研报覆盖 {report_count} 篇，估值锚清晰"}
    return {"score": 1.0, "pe": pe, "anchor_invalid": False, "note": f"PE {pe:.0f} 合理，有估值锚"}


# ---------------------------------------------------------------------------
# 5. 筹码结构维度（v2 新增，替换原席位+户数）
# ---------------------------------------------------------------------------
def chip_score(chip: Optional[Dict[str, Any]], chip_structure: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """筹码结构：获利盘 + 集中度 + 两阶段 VWAP 结构。

    高分 = 有资金主导痕迹（阶梯式建仓 + 集中度适中）；
    获利盘过高是"派发风险"而非"机构定价证据"，因此不额外加分。
    """
    chip = chip or {}
    chip_structure = chip_structure or {}
    profit_rate = chip.get("chipProfitRate")          # 获利盘 %
    conc90 = chip.get("chipConcentration90")          # 集中度90（越低越集中）
    structure = chip_structure.get("structure")       # 阶梯式 / 集中式
    vwap_ratio = chip_structure.get("vwap_ratio")

    if profit_rate is None and conc90 is None:
        return {"score": 0.5, "note": "无筹码数据，中性处理"}

    score = 0.5
    notes = []
    if structure == "阶梯式":
        score += 0.3
        notes.append(f"阶梯式建仓(VWAP比{vwap_ratio})，有资金主导痕迹")
    else:
        notes.append("成本集中式，无阶梯建仓痕迹")
    if conc90 is not None and conc90 <= 20:
        score += 0.2
        notes.append(f"集中度90={conc90}，筹码高度集中")
    if profit_rate is not None and profit_rate >= 95:
        notes.append(f"获利盘 {profit_rate:.1f}%，派发风险高（不加分）")
    return {"score": round(min(1.0, max(0.0, score)), 3),
            "profit_rate": profit_rate, "conc90": conc90, "structure": structure,
            "note": "；".join(notes)}


# ---------------------------------------------------------------------------
# 6. 两阶段 VWAP（工具函数，数据由调用方算好传入）
# ---------------------------------------------------------------------------
def calc_chip_structure(kline_phase1: List[Dict], kline_phase2: List[Dict],
                        chip_latest: Dict) -> Dict[str, Any]:
    """核算两阶段 VWAP 与筹码结构。

    kline 行: {"amount": 成交额元, "volume": 成交量股, "close": 收盘价}
    """
    def vwap(rows):
        amt = sum(float(r["amount"]) for r in rows)
        vol = sum(float(r["volume"]) for r in rows)
        return amt * 10 / vol if vol else 0.0

    c1, c2 = vwap(kline_phase1), vwap(kline_phase2)
    ratio = c2 / c1 if c1 else 0.0   # 阶段2/阶段1：>1.15 阶梯式，>1.3 接力盘悬空
    return {
        "phase1_vwap": round(c1, 2), "phase2_vwap": round(c2, 2),
        "vwap_ratio": round(ratio, 3),
        "structure": "阶梯式" if c2 > c1 * 1.15 else "集中式",
        "chip_avg_cost": chip_latest.get("chipAvgCost"),
        "profit_rate": chip_latest.get("chipProfitRate"),
        "concentration90": chip_latest.get("chipConcentration90"),
    }


# ---------------------------------------------------------------------------
# 7. 炒作理由推断（异动解读优先 + 新闻关键词兜底）
# ---------------------------------------------------------------------------
HYPE_RULES = [
    ("DeepSeek|深度求索|大模型|月之暗面", "AI/大模型影子股", "传闻/投资"),
    ("人形机器人|灵巧手|丝杠|电子皮肤|减速器", "人形机器人", "题材/产业"),
    ("算力|服务器|昇腾|智算|CPO|光模块", "算力", "公告/新闻"),
    ("光刻|半导体设备|国产替代|CMP", "半导体国产替代", "产业逻辑"),
    ("固态电池|光伏|胶膜", "新能源材料", "题材"),
    ("重组|收购|资产注入", "并购重组", "公告"),
    ("业绩预增|净利.*增|扭亏", "业绩驱动", "财报"),
    ("脑机|神经接口|创新药|医疗器械", "AI医疗/创新药", "题材"),
]


def infer_hype_reason(data: Dict[str, Any]) -> Dict[str, Any]:
    """基于异动解读（优先）+ 新闻标题（兜底）识别题材，并做利润质量校验。"""
    import re
    anomaly = data.get("anomaly") or {}
    anomaly_tag = anomaly.get("tag_name")
    anomaly_kw = anomaly.get("keyword_list") or []
    anomaly_content = str(anomaly.get("analysis_content") or "")

    text = " ".join(str(x) for x in (data.get("news_titles") or []))
    text += " " + " ".join(str(x) for x in anomaly_kw) + " " + anomaly_content
    tags = []
    for pattern, tag, grade in HYPE_RULES:
        if re.search(pattern, text, re.I):
            tags.append({"tag": tag, "grade": grade})
    if not tags:
        tags = [{"tag": "未识别到明确题材", "grade": "unknown"}]

    # 利润质量校验
    fin = data.get("finance") or {}
    rev_yoy, profit_yoy = fin.get("revenue_yoy"), fin.get("profit_yoy")
    quality_flag = None
    if rev_yoy is not None and profit_yoy is not None and rev_yoy < 0 and profit_yoy > 50:
        quality_flag = "营收降但净利暴增，警惕公允价值/非经常性损益驱动"

    # 公司自降温
    notice_flags = data.get("notice_flags") or []
    deny = any(("未发生重大变化" in str(x) or "不存在应披露" in str(x)
                or "未发现.*热点概念" in str(x) or "异常波动" in str(x))
               for x in notice_flags)
    return {
        "tags": tags,
        "anomaly_tag": anomaly_tag,
        "anomaly_keywords": anomaly_kw,
        "anomaly_content": anomaly_content,
        "profit_quality_flag": quality_flag,
        "company_denial": deny,
        "conclusion": ("题材+情绪驱动，业绩成色存疑" if quality_flag
                       else "题材+情绪驱动"),
    }


# ---------------------------------------------------------------------------
# 8. 主判定
# ---------------------------------------------------------------------------
def classify(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    输入数据契约（全部可选，缺字段自动降级为中性）:
      data = {
        "code": "sz002432",
        "quote": {"circulating_market_cap": 325.24, "pe_ratio": 5.54,
                  "turnover_rate": 13.67, "chg_5d": 15.44, "chg_20d": 44.26},
        "shareholder": {"top10": [{"name": "...", "holdPct": 25}, ...],
                        "controller_names": ["汪加胜"]},
        "finance": {"revenue_yoy": -24.67, "profit_yoy": 227.57,
                    "net_margin": 646.7, "fv_ratio": 1.21},
        "report_count": 5,
        "chip": {"chipProfitRate": 98.1, "chipConcentration90": 16.95, ...},
        "chip_structure": {"structure": "集中式", "vwap_ratio": 1.019, ...},
        "anomaly": {"tag_name": "涨停", "keyword_list": [...], "analysis_content": "..."},
        "news_titles": [...],
        "notice_flags": ["股票交易异常波动公告"],
      }
    输出:
      {"conclusion": {"base_framework", "current_regime", "score", "hype_reason", ...},
       "trace": {"dimension_scores", "shareholder_detail", "hype_evidence", ...}}
    """
    quote = data.get("quote") or {}
    sh = data.get("shareholder") or {}
    dims = {
        "shareholder": shareholder_score(sh.get("top10"), sh.get("controller_names")),
        "market_cap": market_cap_score(quote.get("circulating_market_cap")),
        "valuation": valuation_score(quote.get("pe_ratio"), data.get("report_count"),
                                     data.get("finance")),
        "chip": chip_score(data.get("chip"), data.get("chip_structure")),
    }
    score = sum(dims[k]["score"] * CONFIG["weights"][k] for k in dims)

    if score >= CONFIG["threshold_institution"]:
        base = "institution"
    elif score < CONFIG["threshold_manipulator"]:
        base = "manipulator"
    else:
        base = "hybrid"

    # 阶段属性：情绪接管
    hype_flags = []
    if (quote.get("chg_5d") or 0) >= CONFIG["hype_chg5d"]:
        hype_flags.append(f"近5日涨{quote['chg_5d']:.0f}%")
    if (quote.get("chg_20d") or 0) >= CONFIG["hype_chg20d"]:
        hype_flags.append(f"20日涨{quote['chg_20d']:.0f}%")
    if (quote.get("turnover_rate") or 0) >= CONFIG["hype_turnover"]:
        hype_flags.append(f"换手{quote['turnover_rate']:.0f}%")
    for f in data.get("notice_flags", []):
        if any(k in str(f) for k in ("异动", "异常波动", "炒作", "风险提示")):
            hype_flags.append(str(f))
    regime = "sentiment" if len(hype_flags) >= 2 else "normal"

    hype = infer_hype_reason(data)

    conclusion = {
        "code": data.get("code", "?"),
        "base_framework": base,
        "current_regime": regime,
        "score": round(score, 3),
        "hype_reason": hype["conclusion"],
        "hype_tags": [t["tag"] for t in hype["tags"]],
        "hype_flags": hype_flags,
    }
    trace = {
        "dimension_scores": [
            {"维度": k, "得分": dims[k]["score"], "权重": CONFIG["weights"][k],
             "加权": round(dims[k]["score"] * CONFIG["weights"][k], 3),
             "note": dims[k]["note"]}
            for k in dims
        ],
        "shareholder_detail": dims["shareholder"]["detail"],
        "shareholder_metrics": {
            "inst_ratio": dims["shareholder"].get("inst_ratio"),
            "controller_ratio": dims["shareholder"].get("controller_ratio"),
            "public_count": dims["shareholder"].get("public_count"),
        },
        "valuation_anchor_invalid": dims["valuation"].get("anchor_invalid", False),
        "hype_evidence": {
            "tag": hype["anomaly_tag"],
            "keywords": hype["anomaly_keywords"],
            "content": hype["anomaly_content"],
            "profit_quality_flag": hype["profit_quality_flag"],
            "company_denial": hype["company_denial"],
        },
    }
    return {"conclusion": conclusion, "trace": trace}


if __name__ == "__main__":
    import json
    demo = {
        "code": "sz002432",
        "quote": {"circulating_market_cap": 325, "pe_ratio": 5.54,
                  "turnover_rate": 13.67, "chg_5d": 15.44, "chg_20d": 44.26},
        "shareholder": {"top10": [{"name": "石河子三和股权投资合伙企业", "holdPct": 25},
                                  {"name": "全国社保基金一一一组合", "holdPct": 2.93},
                                  {"name": "华宝中证医疗ETF", "holdPct": 2.05}]},
        "finance": {"revenue_yoy": -24.67, "profit_yoy": 227.57,
                    "net_margin": 646.7, "fv_ratio": 1.21},
        "chip": {"chipProfitRate": 98.1, "chipConcentration90": 16.95},
        "chip_structure": {"structure": "集中式", "vwap_ratio": 1.019},
        "notice_flags": ["股票交易异常波动公告"],
    }
    print(json.dumps(classify(demo), ensure_ascii=False, indent=2))
