"""K 线图数据装配（图表 payload）

把「逐日指标序列 + 原始 K 线」压成前端 ECharts 直接可用的结构。
同时供两条路径使用：
    1. jobs/build_snapshot.py  —— 每日快照批量生成
    2. main.py /api/chart      —— 成分股按需现算（行业下钻时点开某只股票）

注意 series 会跳过 MA250 未成形的早期行，与 rows 不是 1:1 对齐，
所以 bars/volumes 必须按日期回取，不能用 len(rows)-len(tail) 的偏移量。
"""
from __future__ import annotations

from .stage import confirmed_sub


def price_limit(code: str) -> float:
    """A 股涨跌停幅度（仅用于识别「超涨跌停的跳空 = 除权」，不做交易用途）"""
    c = str(code or "").lower()
    if c.startswith(("sz30", "sh68")):
        return 0.20          # 创业板 / 科创板
    if c.startswith(("bj", "sz8", "sh4")):
        return 0.30          # 北交所
    return 0.10              # 主板（ST 更窄，用 10% 上限即可，只会更保守）


def fq_break_date(dates, bars, code: str = "", window: int = 8) -> str | None:
    """检测 K 线 payload 的复权口径断层，返回首个断层日期（无断层返回 None）。

    背景：腾讯 qfq 是「相对最新交易日」的前复权。除权除息发生后，上游会把
    全部历史价格按新因子重算；若本地缓存只在尾部追加新 bar、老 bar 仍是旧
    口径，就会在除权日出现「断崖式割裂」（例：仲景食品 2026-09-11 收 24.81
    → 09-14 开 17.00，一夜 -31.5%，而真实 qfq 这两天是 17.11 → 17.00）。

    四条判据缺一不可（按序收紧，避免把涨停/情绪跳空误判成断层）：
      1. 开盘与收盘同步跳空，且幅度超过该板块涨跌停上限 + 3% 容差
         —— 真除权是整根 K 线等比缩放，涨停最多跳到 ±10%/±20%；
      2. 开盘跳幅 ≈ 收盘跳幅（差 <5%）—— 排除「低开高走 / 高开低走」；
      3. 跳空前后各 window 根的中位数显著位移（≥8%）—— 排除单日噪声；
      4. 之后 window 根不回到原中枢 —— 排除短暂冲高/杀跌。

    只依赖 payload 自身的 dates/bars，不联网，可在缓存判活时零成本调用。
    """
    if not dates or not bars or len(bars) < window * 3 + 2:
        return None
    limit = price_limit(code) + 0.03
    n = len(bars)
    for i in range(window, n - window):
        prev_close, cur_open, cur_close = bars[i - 1][1], bars[i][0], bars[i][1]
        if not prev_close or not cur_open or not cur_close:
            continue
        gap_open, gap_close = cur_open / prev_close, cur_close / prev_close
        # ① 超过涨跌停上限才算复权导致（正常涨跌停不可能突破）
        if abs(gap_open - 1) < limit and abs(gap_close - 1) < limit:
            continue
        # ② 整根等比缩放：开盘跳幅 ≈ 收盘跳幅
        if abs(gap_open - gap_close) > 0.05 * abs(gap_close):
            continue
        before = [b[1] for b in bars[i - window:i] if b[1]]
        after = [b[1] for b in bars[i:i + window] if b[1]]
        if len(before) < 3 or len(after) < 3:
            continue
        mb = sorted(before)[len(before) // 2]
        ma = sorted(after)[len(after) // 2]
        # ③ 中枢永久位移
        if abs(ma / mb - 1) < 0.08:
            continue
        later = [b[1] for b in bars[i + window:i + window * 2] if b[1]]
        # ④ 不回归
        if later and abs(sorted(later)[len(later) // 2] / mb - 1) < 0.08:
            continue
        return dates[i]
    # 末段（最后 window 根）没有足够的「之后」数据验证不回归，
    # 但除权日当天就发生的等比跳空仍可直接由「超涨跌停 + 前窗位移」判定。
    for i in range(max(window, n - window), n):
        prev_close, cur_open, cur_close = bars[i - 1][1], bars[i][0], bars[i][1]
        if not prev_close or not cur_open or not cur_close:
            continue
        gap_open, gap_close = cur_open / prev_close, cur_close / prev_close
        if abs(gap_open - 1) < limit and abs(gap_close - 1) < limit:
            continue
        if abs(gap_open - gap_close) > 0.05 * abs(gap_close):
            continue
        before = [b[1] for b in bars[i - window:i] if b[1]]
        if len(before) < 3:
            continue
        mb = sorted(before)[len(before) // 2]
        if abs(cur_close / mb - 1) < 0.08:
            continue
        return dates[i]
    return None


def chart_payload(code, name, rows, series, pivots, signals, keep=250):
    tail = series[-keep:]
    by_date = {r["date"]: r for r in rows}
    bars = [by_date[d["date"]] for d in tail]

    bands, prev = [], None
    for i, d in enumerate(tail):
        if d["sub"] != prev:
            bands.append(dict(from_idx=i, sub=d["sub"], stage=d["stage"]))
            prev = d["sub"]

    sig = [s for s in signals if s["date"] >= tail[0]["date"]]
    pv = [p for p in pivots if p["date"] >= tail[0]["date"]]

    # 滚动关键点线：每个交易日的前 60 日最高收盘（利弗莫尔枢轴），供图表阶梯线
    pos = {r["date"]: i for i, r in enumerate(rows)}
    closes = [r["close"] for r in rows]
    pivot_line = []
    for d in tail:
        i = pos[d["date"]]
        pivot_line.append(round(max(closes[max(0, i - 60):i]), 2) if i >= 60 else None)

    return dict(
        code=code, name=name,
        dates=[d["date"] for d in tail],
        bars=[[round(b["open"], 2), round(b["close"], 2), round(b["low"], 2), round(b["high"], 2)] for b in bars],
        volumes=[b["volume"] for b in bars],
        # 换手率（%）：逐日原值，与 dates/bars 1:1 对齐。缺失留 None，
        # 前端 tooltip 遇到 None 就不显示这一项，不臆造。
        turnover=[b.get("turnover") for b in bars],
        pivot_line=pivot_line,
        ma30=[d["ma30"] for d in tail], ma60=[d["ma60"] for d in tail],
        ma120=[d["ma120"] for d in tail], ma250=[d["ma250"] for d in tail],
        bands=bands,
        pivots=pv[-40:], signals=sig[-40:],
        last=dict(close=tail[-1]["close"], sub=tail[-1]["sub"], stage=tail[-1]["stage"],
                  confirmed=confirmed_sub(series, 3), rs60=tail[-1]["rs60"],
                  dev30=tail[-1]["dev30"], dev250=tail[-1]["dev250"],
                  slope_5w=tail[-1]["slope_5w"], dist52=tail[-1]["dist52"]),
    )
