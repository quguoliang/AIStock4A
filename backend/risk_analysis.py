"""风险分析模块 risk_analysis v1.0（AStock-V2 内置版）

用途：对一只股票输出独立的风险评估，与 framework.py 的"底子框架"解耦。
      五类信号（筹码/情绪/基本面/事件/位置）加权评分，输出 risk_level / risk_score / flags。

设计原则：
  1. 纯函数：输入普通 dict，不依赖任何数据源；数据由调用方喂入。
  2. 与底子框架分离：底子是长期属性（机构 or 庄股），风险是当前状态（高位 or 安全），
     两者可同时成立（如九安：机构底子 + 高风险状态）。
  3. 阈值集中 CONFIG；每条信号带"当前值/告警阈值/是否触发/等级/来源"，供用户核对。

输入数据契约见 analyze_risk() docstring。输出：dict（JSON 可序列化）。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

CONFIG = {
    # 筹码风险
    "profit_rate_high": 80,        # 获利盘 > 80% 高危
    "premium_high": 1.2,           # 现价/平均成本 > 1.2 高危
    "conc90_low": 15,              # 集中度90 < 15 高度控盘
    "vwap_ratio_step": 1.3,        # 两阶段VWAP比 > 1.3 接力盘悬空
    # 情绪风险
    "turnover_high": 10,
    "chg5d_high": 30,
    "chg20d_high": 50,
    "chg60d_high": 60,
    # 基本面风险
    "revenue_drop": 0,
    "profit_drop": -20,
    "profit_yoy_hype": 50,
    "net_margin_absurd": 100,
    # 位置风险
    "dist_high_near": 0.05,        # 距52周高 < 5% 高位
    "dist_high_mid": 0.20,
    # 每类满分
    "cat_max": 20,
    # 评分权重与等级阈值
    "weight_high": 10,
    "weight_mid": 5,
    "weight_low": 2,
    "level_high": 60,
    "level_mid": 30,
}


def _flag(name: str, value: Any, threshold: str, hit: bool, level: str,
          source: str, detail: str = "") -> Dict[str, Any]:
    return {"信号": name, "当前值": value, "告警阈值": threshold, "触发": hit,
            "等级": level, "来源": source, "说明": detail}


def analyze_risk(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    输入数据契约（全部可选）:
      data = {
        "code": "sz002432",
        "quote": {"price": 69.85, "turnover_rate": 13.67, "chg_5d": 15.44,
                  "chg_20d": 44.26, "chg_60d": 12.44, "high_52week": 93.46},
        "chip": {"chipProfitRate": 98.1, "chipAvgCost": 58.21, "chipConcentration90": 16.95},
        "chip_structure": {"structure": "集中式", "vwap_ratio": 1.019},
        "finance": {"revenue_yoy": -24.67, "profit_yoy": 227.57, "net_margin": 646.7,
                    "fv_ratio": 1.21, "profit_ttm": -22972604},
        "notice_flags": ["股票交易异常波动公告"],
        "lhb": {"has_hotmoney": True, "hotmoney_names": ["作手新一"],
                "has_institution": False, "has_northbound": False},
      }
    输出:
      {"risk_level": "high|mid|low", "risk_score": 0-100,
       "flags": [...], "by_category": {...}}
    """
    quote = data.get("quote") or {}
    chip = data.get("chip") or {}
    cs = data.get("chip_structure") or {}
    fin = data.get("finance") or {}
    lhb = data.get("lhb") or {}
    flags: List[Dict[str, Any]] = []

    # ---------- 1. 筹码风险 ----------
    profit_rate = chip.get("chipProfitRate")
    avg_cost = chip.get("chipAvgCost")
    conc90 = chip.get("chipConcentration90")
    price = quote.get("price")
    vwap_ratio = cs.get("vwap_ratio")

    if profit_rate is not None and profit_rate >= CONFIG["profit_rate_high"]:
        flags.append(_flag("获利盘过高", f"{profit_rate:.2f}%", ">80%", True, "high",
                           "data_chip", "获利盘高，抛压随时可能释放"))
    if price is not None and avg_cost:
        premium = price / avg_cost
        if premium >= CONFIG["premium_high"]:
            flags.append(_flag("现价溢价过高", f"{premium:.2f}倍", ">1.2倍", True, "high",
                               "data_chip", "现价高于平均成本过多"))
    if conc90 is not None and conc90 < CONFIG["conc90_low"]:
        flags.append(_flag("集中度极端", f"{conc90}", f"<{CONFIG['conc90_low']}", True, "mid",
                           "data_chip", "筹码过度集中，波动风险大"))
    if vwap_ratio is not None and vwap_ratio >= CONFIG["vwap_ratio_step"]:
        flags.append(_flag("接力盘悬空", f"{vwap_ratio}", f">{CONFIG['vwap_ratio_step']}", True, "mid",
                           "同花顺K线", "两阶段VWAP差距大，接力盘成本高"))

    # ---------- 2. 情绪风险 ----------
    turnover = quote.get("turnover_rate")
    chg5d = quote.get("chg_5d")
    chg20d = quote.get("chg_20d")
    chg60d = quote.get("chg_60d")
    if turnover is not None and turnover >= CONFIG["turnover_high"]:
        flags.append(_flag("换手率过高", f"{turnover:.2f}%", ">10%", True, "high",
                           "data_quote", "情绪接管"))
    if chg5d is not None and chg5d >= CONFIG["chg5d_high"]:
        flags.append(_flag("5日涨幅过大", f"+{chg5d:.2f}%", ">30%", True, "high",
                           "data_quote", "短期情绪过热"))
    if chg20d is not None and chg20d >= CONFIG["chg20d_high"]:
        flags.append(_flag("20日涨幅过大", f"+{chg20d:.2f}%", ">50%", True, "high",
                           "data_quote", "中期涨幅过大"))
    if chg60d is not None and chg60d >= CONFIG["chg60d_high"]:
        flags.append(_flag("60日涨幅过大", f"+{chg60d:.2f}%", ">60%", True, "mid",
                           "data_quote", "累积涨幅高"))

    # ---------- 3. 基本面风险 ----------
    rev_yoy = fin.get("revenue_yoy")
    profit_yoy = fin.get("profit_yoy")
    net_margin = fin.get("net_margin")
    fv_ratio = fin.get("fv_ratio")
    profit_ttm = fin.get("profit_ttm")
    if rev_yoy is not None and profit_yoy is not None \
            and rev_yoy < CONFIG["revenue_drop"] and profit_yoy < CONFIG["profit_drop"]:
        flags.append(_flag("营收净利双降", f"营收{rev_yoy:.1f}%/净利{profit_yoy:.1f}%",
                           "营收<0且净利<-20%", True, "high", "data_finance", "业绩下滑"))
    if rev_yoy is not None and profit_yoy is not None \
            and rev_yoy < 0 and profit_yoy > CONFIG["profit_yoy_hype"]:
        flags.append(_flag("业绩背离", f"营收{rev_yoy:.1f}%/净利+{profit_yoy:.0f}%",
                           "营收<0且净利>50%", True, "high", "data_finance",
                           "营收降但净利暴增，警惕非经常性损益"))
    if net_margin is not None and net_margin > CONFIG["net_margin_absurd"]:
        flags.append(_flag("利润质量存疑", f"净利率{net_margin:.0f}%", ">100%", True, "high",
                           "data_finance", "净利远超营收，利润非主营"))
    if fv_ratio is not None and fv_ratio > 0.5:
        flags.append(_flag("公允价值依赖", f"{fv_ratio:.0%}", ">50%", True, "high",
                           "data_finance", "利润靠投资收益"))
    if profit_ttm is not None and profit_ttm < 0 and profit_yoy and profit_yoy > 0:
        flags.append(_flag("单季扭亏全年亏", f"TTM净利{profit_ttm/1e8:.2f}亿", "TTM<0", True, "mid",
                           "data_finance", "单季改善但全年仍亏"))

    # ---------- 4. 事件风险 ----------
    notice_flags = data.get("notice_flags") or []
    for f in notice_flags:
        if "异常波动" in str(f) or "异动" in str(f):
            flags.append(_flag("公司自降温", str(f)[:30], "有→告警", True, "high",
                               "data_notice", "公司发布异动公告"))
    if lhb.get("has_hotmoney"):
        names = lhb.get("hotmoney_names") or []
        flags.append(_flag("龙虎榜游资", "/".join(names) if names else "有游资席位",
                           "有→告警", True, "high", "data_lhb", "游资主导，波动大"))
    if lhb.get("has_institution") and lhb.get("has_hotmoney"):
        flags.append(_flag("机构游资混战", "机构+游资同榜", "混战→告警", True, "mid",
                           "data_lhb", "分歧大"))

    # ---------- 5. 位置风险 ----------
    high52 = quote.get("high_52week")
    if price is not None and high52:
        dist = (high52 - price) / high52
        if dist < CONFIG["dist_high_near"]:
            flags.append(_flag("位置过高", f"{price} vs 高{high52}（距{dist:.0%}）",
                               "距高点<5%", True, "high", "data_quote", "接近52周高"))
        elif dist < CONFIG["dist_high_mid"]:
            flags.append(_flag("位置偏高", f"{price} vs 高{high52}（距{dist:.0%}）",
                               "距高点<20%", True, "mid", "data_quote", "接近高位"))
    chg_ytd = quote.get("chg_ytd")
    if chg_ytd is not None and chg20d is not None and chg_ytd < 0 and chg20d > 40:
        flags.append(_flag("年内跌但短期暴涨", f"年内{chg_ytd:.0f}%/20日+{chg20d:.0f}%",
                           "背离→告警", True, "mid", "data_quote", "反弹到位风险"))

    # ---------- 评分：五类各 20 分 ----------
    cat_score = {"筹码": 0, "情绪": 0, "基本面": 0, "事件": 0, "位置": 0}
    level_weight = {"high": CONFIG["weight_high"], "mid": CONFIG["weight_mid"],
                    "low": CONFIG["weight_low"]}
    cat_of = {
        "获利盘过高": "筹码", "现价溢价过高": "筹码", "集中度极端": "筹码", "接力盘悬空": "筹码",
        "换手率过高": "情绪", "5日涨幅过大": "情绪", "20日涨幅过大": "情绪", "60日涨幅过大": "情绪",
        "营收净利双降": "基本面", "业绩背离": "基本面", "利润质量存疑": "基本面",
        "公允价值依赖": "基本面", "单季扭亏全年亏": "基本面",
        "公司自降温": "事件", "龙虎榜游资": "事件", "机构游资混战": "事件",
        "位置过高": "位置", "位置偏高": "位置", "年内跌但短期暴涨": "位置",
    }
    for f in flags:
        cat = cat_of.get(f["信号"])
        if cat:
            cat_score[cat] += level_weight.get(f["等级"], 1)
    for cat in cat_score:
        cat_score[cat] = min(CONFIG["cat_max"], cat_score[cat])

    total = sum(cat_score.values())
    if total >= CONFIG["level_high"]:
        level = "high"
    elif total >= CONFIG["level_mid"]:
        level = "mid"
    else:
        level = "low"

    return {
        "risk_level": level,
        "risk_score": total,
        "flags": flags,
        "by_category": cat_score,
    }


if __name__ == "__main__":
    import json
    demo = {
        "code": "sz002432",
        "quote": {"price": 69.85, "turnover_rate": 13.67, "chg_5d": 15.44,
                  "chg_20d": 44.26, "chg_60d": 12.44, "high_52week": 93.46},
        "chip": {"chipProfitRate": 98.1, "chipAvgCost": 58.21, "chipConcentration90": 16.95},
        "chip_structure": {"structure": "集中式", "vwap_ratio": 1.019},
        "finance": {"revenue_yoy": -24.67, "profit_yoy": 227.57, "net_margin": 646.7,
                    "fv_ratio": 1.21, "profit_ttm": -22972604},
        "notice_flags": ["股票交易异常波动公告"],
        "lhb": {"has_hotmoney": True, "hotmoney_names": ["拉萨天团"],
                "has_institution": True, "has_northbound": True},
    }
    print(json.dumps(analyze_risk(demo), ensure_ascii=False, indent=2))
