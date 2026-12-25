"""全市场极端风险识别独立研究。仅读取冻结的历史研究缓存，不触碰线上服务、模拟账户或推送。"""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
from random import Random
from statistics import fmean, median, pstdev
import sys

import duckdb

from filter_lab.comparison import window
from jobs.filter_history import (
    BASE, BENCH, BULL, CACHE, DAYS, END, EXITS, HD, IDX, LONG, MODES, Plan, REF,
    RULES, RiskTrace, START, quotes, series, signals, simulate, write_csv,
)
from strategy_lab.allocation import Context, correlation
from strategy_lab.combo import Shared
from strategy_lab.robustness import log_path, resample_pair
from strategy_lab.signals import Signal, band

OUT = BASE / "extreme_risk"
KLD = "sh603665"
KLD_DAY = "2020-12-21"
HD_DAY = "2026-12-11"
ZHONGDI = (IDX["2026-05-06"], "sz000609")
HUITIAN = (IDX["2026-06-01"], "sz000692")


def is_limit_up(code: str, bar: dict, prev: dict) -> bool:
    lim = band(code, bar["date"])
    tol = 0.0051 / prev["raw_close"]
    return bar["close"] / prev["close"] - 1.0 >= lim - tol


def is_limit_down(code: str, bar: dict, prev: dict) -> bool:
    lim = band(code, bar["date"])
    tol = 0.0051 / prev["raw_close"]
    return bar["close"] / prev["close"] - 1.0 <= -(lim - tol)


def is_blowoff(code: str, bar: dict, prev: dict) -> bool:
    lim = band(code, bar["date"])
    tol = 0.0051 / prev["raw_close"]
    return (bar["high"] / prev["close"] - 1.0 >= lim - tol
            and bar["close"] / prev["close"] - 1.0 < lim - tol)


def extract_features(code: str, rs: list[dict], idx: int, bench_rets: dict[str, float] | None = None,
                     fin: dict | None = None) -> dict:
    """严格仅使用 rs[:idx+1] 与 <= t-1 基准相关性计算特征，禁止读取未来 K 线。"""
    if idx < 1 or idx >= len(rs):
        raise ValueError(f"索引越界: {idx}")
    cur, prev = rs[idx], rs[idx - 1]
    c, pc = cur["close"], prev["close"]
    o, h, l = cur["open"], cur["high"], cur["low"]

    def zt(k: int) -> bool:
        return k >= 1 and is_limit_up(code, rs[k], rs[k - 1])

    def dt(k: int) -> bool:
        return k >= 1 and is_limit_down(code, rs[k], rs[k - 1])

    rets = [rs[k]["close"] / rs[k - 1]["close"] - 1.0 for k in range(max(1, idx - 19), idx + 1)]
    hi60 = max(rs[k]["high"] for k in range(max(0, idx - 59), idx + 1))
    lo60 = min(rs[k]["low"] for k in range(max(0, idx - 59), idx + 1))
    v20 = fmean(rs[k]["volume"] for k in range(max(0, idx - 20), idx))
    v60 = fmean(rs[k]["volume"] for k in range(max(0, idx - 60), idx))

    corr_b60 = None
    if bench_rets is not None and idx >= 60:
        a_seq, b_seq = [], []
        for k in range(idx - 60, idx):
            dk = rs[k]["date"]
            br = bench_rets.get(dk)
            if br is not None and k >= 1:
                a_seq.append(rs[k]["close"] / rs[k - 1]["close"] - 1.0)
                b_seq.append(br)
        if len(a_seq) >= 50:
            corr_b60 = correlation(a_seq, b_seq)

    fin = fin or {}
    return dict(
        move=(c / pc - 1.0) * 100.0,
        chg5=(c / rs[idx - 5]["close"] - 1.0) * 100.0 if idx >= 5 else 0.0,
        chg10=(c / rs[idx - 10]["close"] - 1.0) * 100.0 if idx >= 10 else 0.0,
        chg20=(c / rs[idx - 20]["close"] - 1.0) * 100.0 if idx >= 20 else 0.0,
        chg60=(c / rs[idx - 60]["close"] - 1.0) * 100.0 if idx >= 60 else 0.0,
        chg120=(c / rs[idx - 120]["close"] - 1.0) * 100.0 if idx >= 120 else 0.0,
        pos60=(c - lo60) / (hi60 - lo60) if hi60 > lo60 else 0.5,
        amp=(h - l) / pc * 100.0,
        upper_sh=(h - max(o, c)) / pc * 100.0,
        amp20=fmean((rs[k]["high"] - rs[k]["low"]) / rs[k - 1]["close"] * 100.0
                    for k in range(max(1, idx - 19), idx + 1)),
        sd20=pstdev(rets) * 100.0 if len(rets) >= 2 else 0.0,
        vr20=cur["volume"] / v20 if v20 > 0 else 0.0,
        vr60=cur["volume"] / v60 if v60 > 0 else 0.0,
        zt2=sum(zt(k) for k in range(max(1, idx - 1), idx + 1)),
        zt3=sum(zt(k) for k in range(max(1, idx - 2), idx + 1)),
        zt5=sum(zt(k) for k in range(max(1, idx - 4), idx + 1)),
        zt20=sum(zt(k) for k in range(max(1, idx - 19), idx + 1)),
        dt20=sum(dt(k) for k in range(max(1, idx - 19), idx + 1)),
        zt_streak2_5d=any(zt(k) and zt(k - 1) for k in range(max(2, idx - 4), idx + 1)),
        is_zt=zt(idx),
        zha=is_blowoff(code, cur, prev),
        corr_b60=corr_b60,
        margin=fin.get("margin"),
        has_fin=bool(fin),
    )


def risk_flags(f: dict) -> dict[str, bool]:
    return dict(
        hot20=f["chg20"] >= 50.0,
        chg60_60=f["chg60"] >= 60.0,
        chg60_80=f["chg60"] >= 80.0,
        chg120_100=f["chg120"] >= 100.0,
        zt_heat=f["zt20"] >= 3 or f["zt5"] >= 2 or f["zha"],
        zt_strict=f["zt20"] >= 4 or f["zt_streak2_5d"] or f["zha"],
        post_zt_div=bool(
            f["zha"]
            or (f["zt3"] >= 1 and not f["is_zt"]
                and (f["vr20"] >= 2.0 or f["amp"] >= 8.0 or f["upper_sh"] >= 3.0))
        ),
        zt3_any=bool(f["zt3"] >= 1 and not f["is_zt"]),
        zt2_div=bool(
            f["zha"]
            or (f["zt2"] >= 1 and not f["is_zt"]
                and (f["vr20"] >= 2.0 or f["amp"] >= 8.0 or f["upper_sh"] >= 3.0))
        ),
        zt5_div=bool(
            f["zha"]
            or (f["zt5"] >= 1 and not f["is_zt"]
                and (f["vr20"] >= 2.0 or f["amp"] >= 8.0 or f["upper_sh"] >= 3.0))
        ),
        div_tight=bool(
            f["zha"]
            or (f["zt3"] >= 1 and not f["is_zt"]
                and (f["vr20"] >= 2.5 or f["amp"] >= 9.0 or f["upper_sh"] >= 3.5))
        ),
        div_loose=bool(
            f["zha"]
            or (f["zt3"] >= 1 and not f["is_zt"]
                and (f["vr20"] >= 1.5 or f["amp"] >= 7.0 or f["upper_sh"] >= 2.5))
        ),
        hi_exhaust=(f["pos60"] >= 0.8 and f["upper_sh"] >= 4.0) or f["amp"] >= 10.0,
        amp20_7=f["amp20"] >= 7.0,
        amp20_8=f["amp20"] >= 8.0,
        kld_indep=f["chg120"] >= 80.0 and f["corr_b60"] is not None and f["corr_b60"] < 0.20,
        vol_ext=f["vr20"] >= 5.0 or (f["chg20"] >= 20.0 and f["vr60"] >= 4.0),
        fin_loss=f["margin"] is not None and f["margin"] < 0.0,
    )


RULE_SPECS = {
    "base": "现行一席埋伏组合",
    "post_zt_div": "涨停后放量分歧或炸板·跳过",
    "post_zt_div_half": "涨停后放量分歧或炸板·减半",
    "only_zt3_any": "近3日涨停且今日未封板·跳过",
    "sens_tight": "分歧收紧阈值(2.5x/9%/3.5%)·跳过",
    "sens_loose": "分歧放宽阈值(1.5x/7%/2.5%)·跳过",
    "sens_zt5_div": "近5日涨停后分歧或炸板·跳过",
    "zt_heat": "连板或近20日>=3涨停或炸板·跳过",
    "zt_div_or_heat": "分歧或涨停过热·跳过",
    "zt_div_tier": "分级(分歧跳过/过热减半)",
    "hot20": "第四阶段对照(20日涨幅>=50%)·跳过",
    "chg60_60": "60日涨幅>=60%·跳过",
    "chg60_80": "60日涨幅>=80%·跳过",
    "chg120_100": "120日涨幅>=100%·跳过",
    "hi_exhaust": "高位长上影或振幅>=10%·跳过",
    "amp20_7": "20日均振幅>=7%·跳过",
    "amp20_8": "20日均振幅>=8%·跳过",
    "kld_indep": "高位低相关慢涨(康隆达类)·跳过",
    "vol_ext": "极端放量(5倍量或高位4倍60日量)·跳过",
    "fin_loss": "最新已披露财报亏损(净利率<0)·跳过",
    "guard_core_skip": "60日>=60%或涨停过热·跳过",
    "guard_core_kld_half": "中期暴涨/涨停过热/康隆达类·减半",
}


def classify_risk(rule_name: str, f: dict) -> float:
    """返回目标资金比例: 0.0=跳过, 0.5=减半, 1.0=正常。"""
    fl = risk_flags(f)
    if rule_name == "base":
        return 1.0
    if rule_name == "post_zt_div":
        return 0.0 if fl["post_zt_div"] else 1.0
    if rule_name == "post_zt_div_half":
        return 0.5 if fl["post_zt_div"] else 1.0
    if rule_name == "only_zt3_any":
        return 0.0 if fl["zt3_any"] else 1.0
    if rule_name == "sens_tight":
        return 0.0 if fl["div_tight"] else 1.0
    if rule_name == "sens_loose":
        return 0.0 if fl["div_loose"] else 1.0
    if rule_name == "sens_zt5_div":
        return 0.0 if fl["zt5_div"] else 1.0
    if rule_name == "zt_heat":
        return 0.0 if fl["zt_heat"] else 1.0
    if rule_name == "zt_div_or_heat":
        return 0.0 if (fl["post_zt_div"] or fl["zt_heat"]) else 1.0
    if rule_name == "zt_div_tier":
        if fl["post_zt_div"]:
            return 0.0
        if fl["zt_heat"] or fl["hot20"]:
            return 0.5
        return 1.0
    if rule_name == "hot20":
        return 0.0 if fl["hot20"] else 1.0
    if rule_name == "chg60_60":
        return 0.0 if fl["chg60_60"] else 1.0
    if rule_name == "chg60_80":
        return 0.0 if fl["chg60_80"] else 1.0
    if rule_name == "chg120_100":
        return 0.0 if fl["chg120_100"] else 1.0
    if rule_name == "hi_exhaust":
        return 0.0 if fl["hi_exhaust"] else 1.0
    if rule_name == "amp20_7":
        return 0.0 if fl["amp20_7"] else 1.0
    if rule_name == "amp20_8":
        return 0.0 if fl["amp20_8"] else 1.0
    if rule_name == "kld_indep":
        return 0.0 if fl["kld_indep"] else 1.0
    if rule_name == "vol_ext":
        return 0.0 if fl["vol_ext"] else 1.0
    if rule_name == "fin_loss":
        return 0.0 if fl["fin_loss"] else 1.0
    if rule_name == "guard_core_skip":
        return 0.0 if (fl["chg60_60"] or fl["zt_heat"]) else 1.0
    if rule_name == "guard_core_kld_half":
        return 0.5 if (fl["chg60_60"] or fl["zt_heat"] or fl["kld_indep"]) else 1.0
    raise ValueError(f"未知规则: {rule_name}")


def run_full_market_scan() -> tuple[list[dict], list[dict]]:
    """使用冻结全市场 Parquet + 除权表 + 申万二级行业缓存，执行全市场 IS/OOS 极端风险扫描。"""
    dump = CACHE / "raw/market_dumps"
    daily = str(dump / "daily-k.parquet")
    inc = str(dump / "daily-k-10d.parquet")
    factors = str(dump / "adjustment-factors.parquet")

    con = duckdb.connect(config={"threads": 4, "memory_limit": "3GB"})
    try:
        bench_rows = json.loads((CACHE / "bench.json").read_text(encoding="utf-8"))
        con.execute("CREATE TEMP TABLE bench_ret (d VARCHAR, bret DOUBLE)")
        con.executemany(
            "INSERT INTO bench_ret VALUES (?, ?)",
            [(bench_rows[i]["date"], bench_rows[i]["close"] / bench_rows[i - 1]["close"] - 1.0)
             for i in range(1, len(bench_rows))],
        )

        con.execute(f"""
        CREATE TEMP TABLE raw_bars AS
        WITH unioned AS (
            SELECT thscode, strftime(epoch_ms(date_ms::bigint)+interval '8 hour','%Y-%m-%d') AS d,
                   open_price, high_price, low_price, close_price, volume, turnover, 0 AS prio
            FROM read_parquet('{daily}')
            UNION ALL
            SELECT thscode, strftime(epoch_ms(date_ms::bigint)+interval '8 hour','%Y-%m-%d') AS d,
                   open_price, high_price, low_price, close_price, volume, turnover, 1 AS prio
            FROM read_parquet('{inc}')
        ),
        dedup AS (
            SELECT *, row_number() OVER (PARTITION BY thscode, d ORDER BY prio DESC) AS rn
            FROM unioned
            WHERE regexp_matches(thscode, '^([036]\\d{{5}}\\.S[HZ]|[489]\\d{{5}}\\.BJ)$')
              AND open_price > 0 AND high_price > 0 AND low_price > 0 AND close_price > 0 AND volume > 0
              AND low_price <= least(open_price, close_price)
              AND greatest(open_price, close_price) <= high_price
              AND d <= '{END}'
        )
        SELECT thscode, d, open_price AS ro, high_price AS rh, low_price AS rl, close_price AS rc,
               volume / 100.0 AS vol, coalesce(turnover, 0.0) AS amt,
               row_number() OVER (PARTITION BY thscode ORDER BY d) AS seq
        FROM dedup WHERE rn = 1;

        CREATE TEMP TABLE adj_bars AS
        WITH acts AS (
            SELECT thscode, strftime(epoch_ms(ex_date_ms::bigint)+interval '8 hour','%Y-%m-%d') AS ex_d,
                   coalesce(dividend_per_share, 0.0) AS div_s,
                   coalesce(per_share_bonus, 0.0) + coalesce(allotment_ratio, 0.0) AS extra_s,
                   coalesce(allotment_ratio, 0.0) * coalesce(allotment_price, 0.0) AS cost_s
            FROM read_parquet('{factors}') WHERE ex_date_ms IS NOT NULL
        ),
        bp AS (
            SELECT *, lag(d) OVER (PARTITION BY thscode ORDER BY seq) AS pd,
                   lag(rc) OVER (PARTITION BY thscode ORDER BY seq) AS prc
            FROM raw_bars
        ),
        ma AS (
            SELECT b.thscode, b.seq, sum(a.div_s) div_s, sum(a.extra_s) extra_s, sum(a.cost_s) cost_s
            FROM bp b JOIN acts a
              ON a.thscode = b.thscode AND b.seq > 1 AND a.ex_d > b.pd AND a.ex_d <= b.d
            GROUP BY b.thscode, b.seq
        ),
        mu AS (
            SELECT b.*,
                   CASE WHEN m.seq IS NOT NULL AND (b.prc - m.div_s + m.cost_s) / (1.0 + m.extra_s) > 0
                        THEN ln(b.prc / ((b.prc - m.div_s + m.cost_s) / (1.0 + m.extra_s)))
                        ELSE 0.0 END AS lns
            FROM bp b LEFT JOIN ma m ON b.thscode = m.thscode AND b.seq = m.seq
        ),
        cu AS (
            SELECT *, exp(sum(lns) OVER (PARTITION BY thscode ORDER BY seq
                          ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)) AS mult
            FROM mu
        )
        SELECT thscode, d, seq, ro, rc, ro * mult AS o, rh * mult AS h, rl * mult AS l, rc * mult AS c,
               vol, amt,
               CASE WHEN thscode LIKE '30%.SZ' AND d < '2020-08-24' THEN 0.10
                    WHEN thscode LIKE '30%.SZ' OR thscode LIKE '68%.SH' THEN 0.20
                    WHEN thscode LIKE '%.BJ' THEN 0.30 ELSE 0.10 END AS lim
        FROM cu;

        CREATE TEMP TABLE feat AS
        WITH b1 AS (
            SELECT a.*, br.bret, lag(a.c) OVER w AS pc, lag(a.rc) OVER w AS prc
            FROM adj_bars a LEFT JOIN bench_ret br ON a.d = br.d
            WINDOW w AS (PARTITION BY a.thscode ORDER BY a.seq)
        ),
        b2 AS (
            SELECT *,
                   (c / pc - 1.0) AS ret,
                   (h - l) / pc * 100.0 AS amp,
                   (h - greatest(o, c)) / pc * 100.0 AS ush,
                   CASE WHEN prc > 0 AND (c / pc - 1.0) >= lim - 0.0051 / prc THEN 1 ELSE 0 END AS is_zt,
                   CASE WHEN prc > 0 AND (c / pc - 1.0) <= -(lim - 0.0051 / prc) THEN 1 ELSE 0 END AS is_dt,
                   CASE WHEN prc > 0 AND (h / pc - 1.0) >= lim - 0.0051 / prc
                         AND (c / pc - 1.0) < lim - 0.0051 / prc THEN 1 ELSE 0 END AS is_zha,
                   CASE WHEN ro > 0 AND abs(o / pc - 1.0) >= lim - 0.0051 / ro * (o / pc) THEN 1 ELSE 0 END AS no_buy,
                   CASE WHEN ro > 0 AND (o / pc - 1.0) <= -(lim - 0.0051 / ro * (o / pc)) THEN 1 ELSE 0 END AS no_sell
            FROM b1 WHERE pc IS NOT NULL
        ),
        b3 AS (
            SELECT *,
                   CASE WHEN is_zt = 1 AND lag(is_zt) OVER w = 1 THEN 1 ELSE 0 END AS pair_zt,
                   CASE WHEN no_sell = 1 AND lead(no_sell, 1) OVER w = 1 THEN 1 ELSE 0 END AS pair_lock,
                   CASE WHEN is_dt = 1 AND lead(is_dt, 1) OVER w = 1 THEN 1 ELSE 0 END AS pair_dt,
                   lag(is_zt, 1) OVER w AS zt_m1, lag(is_zt, 2) OVER w AS zt_m2,
                   lag(is_zt, 3) OVER w AS zt_m3, lag(is_zt, 4) OVER w AS zt_m4
            FROM b2 WINDOW w AS (PARTITION BY thscode ORDER BY seq)
        )
        SELECT thscode, d, seq, ro, rc, o, h, l, c, vol, amt, lim, ret, amp, ush,
               is_zt, is_dt, is_zha, no_buy, no_sell, zt_m1, zt_m2, zt_m3, zt_m4,
               (c / lag(c, 20) OVER w - 1.0) * 100.0 AS chg20,
               (c / lag(c, 60) OVER w - 1.0) * 100.0 AS chg60,
               (c / lag(c, 120) OVER w - 1.0) * 100.0 AS chg120,
               avg(c) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20,
               avg(amp) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amp20,
               avg(vol) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING) AS v20,
               avg(vol) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 60 PRECEDING AND 1 PRECEDING) AS v60,
               avg(amt) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amt20,
               sum(is_zt) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 2 PRECEDING AND CURRENT ROW) AS zt3,
               sum(is_zt) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) AS zt5,
               sum(is_zt) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS zt20,
               sum(is_dt) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS dt20,
               max(pair_zt) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 4 PRECEDING AND CURRENT ROW) AS zt_streak2_5d,
               max(h) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS hi60,
               min(l) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS lo60,
               corr(ret, bret) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 60 PRECEDING AND 1 PRECEDING) AS corr_b60,
               lead(o, 1) OVER w AS buy_o, lead(no_buy, 1) OVER w AS buy_nb,
               lead(d, 20) OVER w AS d20, lead(c, 20) OVER w AS c20,
               min(c) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 1 FOLLOWING AND 20 FOLLOWING) AS min20,
               max(c) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 1 FOLLOWING AND 20 FOLLOWING) AS max20,
               min(c) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 1 FOLLOWING AND 5 FOLLOWING) AS min5,
               max(pair_lock) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 1 FOLLOWING AND 19 FOLLOWING) AS flock2,
               max(pair_dt) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 1 FOLLOWING AND 19 FOLLOWING) AS fdt2,
               sum(no_sell) OVER (PARTITION BY thscode ORDER BY seq ROWS BETWEEN 1 FOLLOWING AND 20 FOLLOWING) AS fnosell
        FROM b3 WINDOW w AS (PARTITION BY thscode ORDER BY seq);

        CREATE TEMP TABLE mkt AS
        WITH prev_zt AS (
            SELECT d, ret, is_zt, is_dt, is_zha, lag(is_zt) OVER (PARTITION BY thscode ORDER BY seq) AS was_zt
            FROM feat
        )
        SELECT d, sum(is_dt) AS mkt_dt,
               CASE WHEN sum(is_zt) + sum(is_zha) > 0
                    THEN 100.0 * sum(is_zha) / (sum(is_zt) + sum(is_zha)) ELSE 0.0 END AS mkt_zha_rate,
               avg(CASE WHEN was_zt = 1 THEN ret * 100.0 END) AS mkt_prev_zt_ret
        FROM prev_zt GROUP BY d;

        CREATE TEMP TABLE ev AS
        SELECT f.*, m.mkt_dt, m.mkt_zha_rate, m.mkt_prev_zt_ret,
               CASE WHEN f.d < '2023-01-01' THEN 'IS_18_22' ELSE 'OOS_23_26' END AS split,
               (f.c20 / f.buy_o - 1.0) * 100.0 AS ret20,
               CASE WHEN (f.min20 / f.buy_o - 1.0) * 100.0 <= -15.0 OR f.flock2 = 1 THEN 1 ELSE 0 END AS severe,
               CASE WHEN f.flock2 = 1 OR f.fdt2 = 1 THEN 1 ELSE 0 END AS crash_ld2,
               CASE WHEN f.fnosell >= 1 THEN 1 ELSE 0 END AS nosell1,
               CASE WHEN (f.min5 / f.buy_o - 1.0) * 100.0 <= -15.0 THEN 1 ELSE 0 END AS drop5_15,
               CASE WHEN (f.max20 / f.buy_o - 1.0) * 100.0 >= 20.0 THEN 1 ELSE 0 END AS winner,
               CASE WHEN f.v20 > 0 THEN f.vol / f.v20 ELSE 0.0 END AS vr20,
               CASE WHEN f.v60 > 0 THEN f.vol / f.v60 ELSE 0.0 END AS vr60,
               CASE WHEN f.hi60 > f.lo60 THEN (f.c - f.lo60) / (f.hi60 - f.lo60) ELSE 0.5 END AS pos60,
               CASE WHEN f.ret >= -0.03 AND f.ret < 0.05 AND f.c > f.ma20 THEN 1 ELSE 0 END AS up_mild
        FROM feat f JOIN mkt m ON f.d = m.d
        WHERE f.d >= '2018-01-02' AND f.d <= '2026-11-20'
          AND f.seq >= 251 AND f.buy_o IS NOT NULL AND f.buy_nb = 0 AND f.d20 IS NOT NULL
          AND NOT (f.thscode LIKE '%.BJ' AND f.d < '2021-11-15');
        """)

        specs = [
            ("策略同构(UP_MILD)", "up_mild=1", "基准全样本", "1=1"),
            ("策略同构(UP_MILD)", "up_mild=1", "20日涨幅>=50%", "chg20>=50"),
            ("策略同构(UP_MILD)", "up_mild=1", "60日涨幅>=60%", "chg60>=60"),
            ("策略同构(UP_MILD)", "up_mild=1", "60日涨幅>=80%", "chg60>=80"),
            ("策略同构(UP_MILD)", "up_mild=1", "120日涨幅>=80%", "chg120>=80"),
            ("策略同构(UP_MILD)", "up_mild=1", "近5日>=2涨停", "zt5>=2"),
            ("策略同构(UP_MILD)", "up_mild=1", "近5日连板", "zt_streak2_5d=1"),
            ("策略同构(UP_MILD)", "up_mild=1", "近20日>=3涨停", "zt20>=3"),
            ("策略同构(UP_MILD)", "up_mild=1", "近20日>=4涨停", "zt20>=4"),
            ("策略同构(UP_MILD)", "up_mild=1", "今日炸板", "is_zha=1"),
            ("策略同构(UP_MILD)", "up_mild=1", "近3日涨停后放量分歧或炸板(主规则)",
             "is_zha=1 OR (zt3>=1 AND is_zt=0 AND (vr20>=2 OR amp>=8 OR ush>=3))"),
            ("策略同构(UP_MILD)", "up_mild=1", "近5日涨停后放量分歧或炸板",
             "is_zha=1 OR (zt5>=1 AND is_zt=0 AND (vr20>=2 OR amp>=8 OR ush>=3))"),
            ("策略同构(UP_MILD)", "up_mild=1", "昨日涨停+今日分歧(t-1)", "is_zt=0 AND zt_m1=1 AND (vr20>=2 OR amp>=8 OR ush>=3)"),
            ("策略同构(UP_MILD)", "up_mild=1", "前日涨停+今日分歧(t-2)", "is_zt=0 AND zt_m2=1 AND (vr20>=2 OR amp>=8 OR ush>=3)"),
            ("策略同构(UP_MILD)", "up_mild=1", "3日前涨停+今日分歧(t-3)", "is_zt=0 AND zt_m3=1 AND (vr20>=2 OR amp>=8 OR ush>=3)"),
            ("策略同构(UP_MILD)", "up_mild=1", "4日前涨停+今日分歧(t-4)", "is_zt=0 AND zt_m4=1 AND (vr20>=2 OR amp>=8 OR ush>=3)"),
            ("策略同构(UP_MILD)", "up_mild=1", "高位长上影(pos60>=0.8 & 上影>=4%)", "pos60>=0.8 AND ush>=4"),
            ("策略同构(UP_MILD)", "up_mild=1", "今日高振幅(>=10%)", "amp>=10"),
            ("策略同构(UP_MILD)", "up_mild=1", "20日均振幅>=8%", "amp20>=8"),
            ("策略同构(UP_MILD)", "up_mild=1", "极端放量(5倍20日均量)", "vr20>=5"),
            ("策略同构(UP_MILD)", "up_mild=1", "近20日有跌停(证伪对照)", "dt20>=1"),
            ("策略同构(UP_MILD)", "up_mild=1", "日均成交<5000万(证伪对照)", "amt20<5e7"),
            ("策略同构(UP_MILD)", "up_mild=1", "低价股<3元(证伪对照)", "rc<3"),
            ("策略同构(UP_MILD)", "up_mild=1", "全市场跌停>=50家(证伪对照)", "mkt_dt>=50"),
            ("策略同构(UP_MILD)", "up_mild=1", "昨涨停今日均跌", "mkt_prev_zt_ret<0"),
            ("盲区(UP_MILD且20d<50%)", "up_mild=1 AND chg20<50 AND d>='2019-04-01'", "盲区基准", "1=1"),
            ("盲区(UP_MILD且20d<50%)", "up_mild=1 AND chg20<50 AND d>='2019-04-01'", "60日涨幅>=60%", "chg60>=60"),
            ("盲区(UP_MILD且20d<50%)", "up_mild=1 AND chg20<50 AND d>='2019-04-01'", "近3日涨停后放量分歧或炸板(主规则)",
             "is_zha=1 OR (zt3>=1 AND is_zt=0 AND (vr20>=2 OR amp>=8 OR ush>=3))"),
            ("盲区(UP_MILD且20d<50%)", "up_mild=1 AND chg20<50 AND d>='2019-04-01'", "今日炸板", "is_zha=1"),
            ("盲区(UP_MILD且20d<50%)", "up_mild=1 AND chg20<50 AND d>='2019-04-01'", "近20日>=3涨停", "zt20>=3"),
            ("盲区(UP_MILD且20d<50%)", "up_mild=1 AND chg20<50 AND d>='2019-04-01'", "康隆达类(120d>=80%且相关<0.2)",
             "chg120>=80 AND corr_b60<0.20"),
            ("盲区(UP_MILD且20d<50%)", "up_mild=1 AND chg20<50 AND d>='2019-04-01'", "高位长上影(pos60>=0.8 & 上影>=4%)",
             "pos60>=0.8 AND ush>=4"),
            ("全市场可买样本", "1=1", "全市场基准", "1=1"),
            ("全市场可买样本", "1=1", "近3日涨停后放量分歧或炸板(主规则)",
             "is_zha=1 OR (zt3>=1 AND is_zt=0 AND (vr20>=2 OR amp>=8 OR ush>=3))"),
            ("全市场可买样本", "1=1", "60日涨幅>=60%", "chg60>=60"),
            ("全市场可买样本", "1=1", "近20日>=4涨停", "zt20>=4"),
        ]

        tots = {}
        market_rows = []
        for univ, ucond, label, fcond in specs:
            if univ not in tots:
                tots[univ] = dict(con.execute(
                    f"SELECT split, count(*) FROM ev WHERE ({ucond}) GROUP BY split"
                ).fetchall())
            for sp, n, sev, ld2, ns1, d5, win, m20, p05 in con.execute(f"""
                SELECT split, count(*),
                       100.0 * avg(severe), 100.0 * avg(crash_ld2), 100.0 * avg(nosell1),
                       100.0 * avg(drop5_15), 100.0 * avg(winner),
                       avg(ret20), quantile_cont(ret20, 0.05)
                FROM ev WHERE ({ucond}) AND ({fcond})
                GROUP BY split ORDER BY split
            """).fetchall():
                market_rows.append(dict(
                    样本域=univ, 因子=label, 区间="探索期2018-2022" if sp == "IS_18_22" else "样本外2023-2026",
                    样本数=n, 占比=round(100.0 * n / tots[univ][sp], 3),
                    重挫率=round(sev, 2), 连跌停率=round(ld2, 2), 开盘锁跌停率=round(ns1, 2),
                    五日急杀率=round(d5, 2), 大涨率=round(win, 2),
                    二十日均收益=round(m20, 2), 最差5分位收益=round(p05, 2),
                    危环比=round(sev / win, 2) if win > 0 else None,
                ))

        # 申万二级板块退潮抽样验证（严格用前 3 个月相关性映射到当月，零未来信息）
        sw = json.loads((CACHE / "sw_close/catalog.json").read_text(encoding="utf-8"))["series"]
        sw_rows = []
        for sec, dmap in sw.items():
            ds = sorted(dmap)
            cs = [dmap[d] for d in ds]
            for i in range(20, len(ds)):
                if not cs[i - 1] or not cs[i - 5] or not cs[i - 20]:
                    continue
                hi10 = max(cs[i - 9:i + 1])
                sw_rows.append((
                    sec, ds[i], cs[i] / cs[i - 1] - 1.0,
                    (cs[i] / cs[i - 5] - 1.0) * 100.0,
                    (cs[i] / cs[i - 20] - 1.0) * 100.0,
                    (cs[i] / hi10 - 1.0) * 100.0 if hi10 else 0.0,
                    (max(cs[i - 19:i + 1]) / cs[i - 20] - 1.0) * 100.0,
                ))
        con.execute("CREATE TEMP TABLE sw_sec (sec VARCHAR, d VARCHAR, sret DOUBLE, sr5 DOUBLE, sr20 DOUBLE, sdd10 DOUBLE, spk20 DOUBLE)")
        con.executemany("INSERT INTO sw_sec VALUES (?,?,?,?,?,?,?)", sw_rows)
        con.execute("""
        CREATE TEMP TABLE sample_codes AS
        WITH s AS (SELECT DISTINCT thscode FROM ev WHERE up_mild = 1 ORDER BY thscode),
        n AS (SELECT thscode, row_number() OVER (ORDER BY thscode) AS rn FROM s)
        SELECT thscode FROM n WHERE rn % 13 = 0;

        CREATE TEMP TABLE sample_ret AS
        SELECT f.thscode, f.d, substr(f.d, 1, 7) AS ym, f.ret
        FROM feat f JOIN sample_codes sc ON f.thscode = sc.thscode
        WHERE f.d >= '2019-01-03' AND f.d <= '2026-11-20';

        CREATE TEMP TABLE sec_map AS
        WITH months AS (SELECT DISTINCT ym FROM sample_ret WHERE ym >= '2019-04'),
        pairs AS (
            SELECT m.ym, r.thscode, s.sec, corr(r.ret, s.sret) AS cr
            FROM months m
            JOIN sample_ret r
              ON r.d < (m.ym || '-01')
             AND r.d >= strftime(strptime(m.ym || '-01', '%Y-%m-%d') - interval '95 day', '%Y-%m-%d')
            JOIN sw_sec s ON s.d = r.d
            GROUP BY m.ym, r.thscode, s.sec HAVING count(*) >= 45
        ),
        rk AS (SELECT *, row_number() OVER (PARTITION BY ym, thscode ORDER BY cr DESC) AS r FROM pairs)
        SELECT ym, thscode, sec, cr FROM rk WHERE r = 1 AND cr >= 0.35;

        CREATE TEMP TABLE ev_sec AS
        SELECT e.*, s.sr5, s.sr20, s.sdd10, s.spk20
        FROM ev e
        JOIN sec_map sm ON e.thscode = sm.thscode AND substr(e.d, 1, 7) = sm.ym
        JOIN sw_sec s ON s.sec = sm.sec AND s.d = e.d
        WHERE e.up_mild = 1 AND e.d >= '2019-04-01';
        """)

        sec_tot = dict(con.execute("SELECT split, count(*) FROM ev_sec GROUP BY split").fetchall())
        sec_rows = []
        for label, cond in [
            ("已匹配行业基准", "1=1"),
            ("板块高位(20日>=15%)", "sr20>=15"),
            ("板块冲高退潮(20日曾涨>=15%且10日回撤>=5%)", "spk20>=15 AND sdd10<=-5"),
            ("板块短期急跌(5日<=-5%)", "sr5<=-5"),
            ("板块过热叠加个股多涨停(sr20>=15%且zt20>=2)", "sr20>=15 AND zt20>=2"),
        ]:
            for sp, n, sev, ld2, win, m20 in con.execute(f"""
                SELECT split, count(*), 100.0*avg(severe), 100.0*avg(crash_ld2), 100.0*avg(winner), avg(ret20)
                FROM ev_sec WHERE ({cond}) GROUP BY split ORDER BY split
            """).fetchall():
                sec_rows.append(dict(
                    板块因子=label, 区间="探索期2019-2022" if sp == "IS_18_22" else "样本外2023-2026",
                    样本数=n, 占比=round(100.0 * n / sec_tot[sp], 2),
                    重挫率=round(sev, 2), 连跌停率=round(ld2, 2), 大涨率=round(win, 2),
                    二十日均收益=round(m20, 2), 危环比=round(sev / win, 2) if win > 0 else None,
                ))
        return market_rows, sec_rows
    finally:
        con.close()


class GuardController(Shared):
    def target(self, e, held, unit, limit, equity):
        amount, reason = super().target(e, held, unit, limit, equity)
        if reason:
            return amount, reason
        key = (e.day, e.code)
        if key in self.skip_keys:
            return 0.0, "risk"
        part = classify_risk(self.rule_name, self.feats[key])
        self.decisions[key] = (amount, part)
        return (amount * part, "") if part else (0.0, "risk")


def prepare_strategy_data():
    core, picks, codes = signals()
    bars_map = {c: rs for c, rs in series(codes)}
    tapes = {c: quotes(c, rs, IDX, BULL) for c, rs in bars_map.items()}
    ctx = Context(BENCH, tapes, {})
    bench_closes = [BENCH[d]["close"] for d in DAYS]
    bench_rets = {DAYS[i]: bench_closes[i] / bench_closes[i - 1] - 1.0 for i in range(1, len(DAYS))}
    fin_raw = json.loads((BASE / "filter_history/finance.json").read_text(encoding="utf-8"))
    names = {r["code"]: r["name"] for r in json.loads(
        (BASE.parent / "snapshot/stock_names.json").read_text(encoding="utf-8"))["items"]}

    wanted = defaultdict(set)
    for i, g in enumerate(core):
        for e in g["break"] + list(picks[i].values()):
            wanted[e.code].add(DAYS[i])
    wanted[HD].add(HD_DAY)

    feats = {}
    for code, sig_days in wanted.items():
        rs = bars_map[code]
        pos = {r["date"]: idx for idx, r in enumerate(rs)}
        for day in sig_days:
            feats[IDX[day], code] = extract_features(
                code, rs, pos[day], bench_rets=bench_rets, fin=fin_raw.get(f"{day}_{code}"),
            )
    return ctx, core, picks, feats, names


def replay(data, rule_name: str, start=START, end=END, capital=1e6, costs=1.0,
           delay=1, lag=0, skip_keys=()):
    ctx, core, picks, feats, _ = data
    plan = Plan("early_one", "break", capital=capital, resize=True, budget=0.75, costs=costs, delay=delay)
    ctrl = GuardController(RULES["bound75"], ctx, capital, core, picks, ("early",), MODES["one"], delay)
    ctrl.rule_name, ctrl.feats, ctrl.decisions, ctrl.skip_keys = rule_name, feats, {}, set(skip_keys)
    trace = RiskTrace()
    period = {d: v for d, v in BENCH.items() if d <= end}
    a, curve, tx = simulate(plan, ctx.tapes, ctrl.stream, period, start, trace=trace, sizing=ctrl,
                            exit_policy=EXITS["d20_trim"], exit_lag=lag)
    trades = {(IDX[r["signal"]], r["code"]): r for r in tx}
    entries = {(IDX[day] - delay, c) for c, day in ctrl.entries}
    assert len(entries) == len(tx) + len(a["open"]) and set(trades) <= entries
    assert abs(curve[-1]["equity"] - capital - sum(r["pnl"] for r in tx + a["open"])) < 0.01 * (len(entries) + 1)
    return dict(stats=a, curve=curve, entries=entries, trades=trades, orders=ctrl.decisions,
                shock=min(trace.double, trace.system))


def observe(ctx, k):
    i, code = k
    tape = ctx.tapes[code]
    rows = [dict(quotes={code: [tape.opening[j], tape.raw_open[j], tape.close[j], tape.flags[j]]})
            for j in range(i + 1, min(i + 21, len(DAYS)))]
    return window(rows, 0, code)


def single_trade_pnl(ctx, k, trade: dict, amount: float, part: float) -> tuple[int, float]:
    """冻结原买卖日与原预算，重算整手、减仓与费用后的净盈亏。"""
    _, c = k
    tape = ctx.tapes[c]
    entry = IDX[trade["entry"]]
    price = tape.raw_open[entry]
    shares = int(amount * part / price / 100) * 100
    minimum = 200 if c.startswith("sh68") else 100
    if shares < minimum:
        return 0, 0.0
    trim = shares // 200 * 100 if trade["trim_day"] else 0
    if trim < minimum:
        trim = 0
    proceeds = (shares - trim) * tape.opening[IDX[trade["exit"]]]
    if trim:
        proceeds += trim * tape.opening[IDX[trade["trim_day"]]]
    pnl = price * (proceeds / tape.opening[entry] * (1.0 - 0.0013) - shares * (1.0 + 0.0008))
    return shares, round(pnl, 2)


def huadong_sim(data, rule_name: str, capital: float) -> dict:
    ctx, _, _, feats, _ = data
    i = IDX[HD_DAY]
    core = [{"break": []} for _ in DAYS]
    core[i]["break"] = [Signal(HD, i, "A", "情景", 0.0, 4.28)]
    test_data = (ctx, core, [{} for _ in DAYS], feats, {})
    r = replay(test_data, rule_name, start=DAYS[i], capital=capital)
    t = r["trades"].get((i, HD), {})
    return dict(
        案例="华东重机(2026-12-11)", 本金=int(capital), 规则=rule_name, 方案=RULE_SPECS[rule_name],
        股数=t.get("shares", 0), 含费亏损=round(-t.get("pnl", 0.0), 2),
        账户损失百分比=round(-100.0 * t.get("pnl", 0.0) / capital, 4),
    )


def verify_nav_curve(curve: list[dict], capital: float, stats: dict) -> None:
    vals = [r["equity"] for r in curve]
    ret = (vals[-1] / capital - 1.0) * 100.0
    peak, mdd = capital, 0.0
    for v in vals:
        if v > peak:
            peak = v
        mdd = max(mdd, (peak - v) / peak * 100.0)
    assert abs(ret - stats["total"]) < 0.01, (ret, stats["total"])
    assert abs(mdd - abs(stats["dd"])) < 0.01, (mdd, stats["dd"])


def run(strategy_only: bool = False):
    OUT.mkdir(parents=True, exist_ok=True)
    if not strategy_only:
        print("1/4 全市场因子与板块退潮扫描...", flush=True)
        market_rows, sec_rows = run_full_market_scan()
        write_csv(OUT / "全市场因子.csv", market_rows)
        write_csv(OUT / "板块退潮.csv", sec_rows)

    print("2/4 回放原策略并核对基准...", flush=True)
    data = prepare_strategy_data()
    ctx, _, _, feats, names = data
    ref_json = json.loads((REF / "study.json").read_text(encoding="utf-8"))
    b22 = replay(data, "base", START)
    b20 = replay(data, "base", LONG)
    assert [v["equity"] for v in b22["curve"]] == ref_json["equity"]["early_one"]["full"]
    assert len(b22["entries"]) == 329 and len(b20["entries"]) == 487

    rule_rows, hit_rows, nav22, nav20 = [], [], {}, {}
    hd_f = feats[IDX[HD_DAY], HD]
    kld_f = feats[IDX[KLD_DAY], KLD]

    for start_label, start, base_run, nav_box in [
        ("2022起", START, b22, nav22),
        ("2020起", LONG, b20, nav20),
    ]:
        obs = {k: observe(ctx, k) for k in base_run["entries"]}
        for rn, label in RULE_SPECS.items():
            r = base_run if rn == "base" else replay(data, rn, start)
            verify_nav_curve(r["curve"], 1e6, r["stats"])
            nav_box[rn] = [x["equity"] for x in r["curve"]]
            hit_cnt = avoid_sev = kill_win = 0
            saved_loss = missed_gain = 0.0
            for k in sorted(base_run["entries"]):
                if k not in base_run["trades"]:
                    continue
                part = classify_risk(rn, feats[k])
                if part < 1.0:
                    hit_cnt += 1
                    tr = base_run["trades"][k]
                    amt = base_run["orders"][k][0]
                    q_full, p_full = single_trade_pnl(ctx, k, tr, amt, 1.0)
                    assert q_full == tr["shares"] and abs(p_full - tr["pnl"]) <= 0.02, (q_full, tr["shares"], p_full, tr["pnl"])
                    qty, npnl = single_trade_pnl(ctx, k, tr, amt, part)
                    delta = npnl - tr["pnl"]
                    if tr["pnl"] < 0:
                        saved_loss += delta
                    else:
                        missed_gain += -delta
                    if part == 0.0:
                        avoid_sev += int(obs[k]["severe"])
                        kill_win += int(obs[k]["winner"])
                    if start_label == "2020起" and rn in ("post_zt_div", "zt_heat", "kld_indep"):
                        f = feats[k]
                        hit_rows.append(dict(
                            规则=rn, 方案=label, 信号日=DAYS[k[0]], 代码=k[1], 名称=names.get(k[1], k[1]),
                            属于2022起=k in b22["entries"], 原净盈亏=tr["pnl"], 原收益率=tr["pct"],
                            二十日低点=obs[k]["low"], 二十日高点=obs[k]["peak"],
                            开盘受限天数=obs[k]["locked"], 重挫=obs[k]["severe"], 大涨=obs[k]["winner"],
                            二十日涨幅=round(f["chg20"], 2), 六十日涨幅=round(f["chg60"], 2),
                            一百二十日涨幅=round(f["chg120"], 2), 近三日涨停=f["zt3"], 近二十日涨停=f["zt20"],
                            今日炸板=f["zha"], 放量倍数20=round(f["vr20"], 2),
                            当日振幅=round(f["amp"], 2), 上影线=round(f["upper_sh"], 2),
                            大盘60日相关=round(f["corr_b60"], 3) if f["corr_b60"] is not None else None,
                            新股数=qty, 固定同日差额=round(delta, 2),
                        ))
            a = r["stats"]
            rule_rows.append(dict(
                起点=start_label, 规则=rn, 方案=label,
                累计收益=a["total"], 收益差=round(a["total"] - base_run["stats"]["total"], 3),
                最大回撤=abs(a["dd"]), 最差压力回撤=round(abs(r["shock"]), 4),
                期末资产差=round(r["curve"][-1]["equity"] - base_run["curve"][-1]["equity"], 2),
                买入笔数=len(r["entries"]), 平均仓位=round(a["exposure"], 3),
                原买点命中=hit_cnt, 避开原重挫=avoid_sev, 误杀原大涨=kill_win,
                固定少亏=round(saved_loss, 2), 固定少赚=round(missed_gain, 2),
                固定净差=round(saved_loss - missed_gain, 2),
                命中康隆达=classify_risk(rn, kld_f) < 1.0, 命中华东重机=classify_risk(rn, hd_f) < 1.0,
            ))

    write_csv(OUT / "策略规则对比.csv", rule_rows)
    write_csv(OUT / "逐笔命中.csv", hit_rows)
    write_csv(OUT / "逐日净值2022.csv", [
        dict(日期=r["day"], **{k: v[i] for k, v in nav22.items()})
        for i, r in enumerate(b22["curve"])
    ])
    write_csv(OUT / "逐日净值2020.csv", [
        dict(日期=r["day"], **{k: v[i] for k, v in nav20.items()})
        for i, r in enumerate(b20["curve"])
    ])

    print("3/4 14 种压力情景测试...", flush=True)
    stress_cases = [
        ("2022全期", START, END, {}),
        ("2020全期", LONG, END, {}),
        ("探索段2020-2022", LONG, "2022-12-31", {}),
        ("样本外段2023-2026", "2023-01-01", END, {}),
        ("2022十万元", START, END, dict(capital=1e5)),
        ("2020十万元", LONG, END, dict(capital=1e5)),
        ("2022买卖晚一日", START, END, dict(delay=2, lag=1)),
        ("2020买卖晚一日", LONG, END, dict(delay=2, lag=1)),
        ("2022双倍费用", START, END, dict(costs=2.0)),
        ("2020双倍费用", LONG, END, dict(costs=2.0)),
        ("2022晚一日双倍费", START, END, dict(delay=2, lag=1, costs=2.0)),
        ("2020晚一日双倍费", LONG, END, dict(delay=2, lag=1, costs=2.0)),
        ("2022剔除中迪", START, END, dict(skip_keys=[ZHONGDI])),
        ("2022剔除最大单笔惠天热电", START, END, dict(skip_keys=[HUITIAN])),
    ]
    focus_rules = [
        "base", "post_zt_div", "post_zt_div_half", "only_zt3_any",
        "sens_tight", "sens_loose", "sens_zt5_div", "zt_div_or_heat", "zt_div_tier",
    ]
    stress_rows = []
    for cname, st, en, cfg in stress_cases:
        cap = cfg.get("capital", 1e6)
        b = replay(data, "base", st, en, **cfg)
        for rn in focus_rules:
            r = b if rn == "base" else replay(data, rn, st, en, **cfg)
            verify_nav_curve(r["curve"], cap, r["stats"])
            a = r["stats"]
            stress_rows.append(dict(
                情景=cname, 规则=rn, 方案=RULE_SPECS[rn],
                累计收益=a["total"], 收益差=round(a["total"] - b["stats"]["total"], 3),
                最大回撤=abs(a["dd"]), 最差压力回撤=round(abs(r["shock"]), 4),
                期末资产差=round(r["curve"][-1]["equity"] - b["curve"][-1]["equity"], 2),
                买入笔数=len(r["entries"]),
            ))
    write_csv(OUT / "压力测试.csv", stress_rows)

    print("4/4 区块抽样(3000次)、随机剔除对照(250次)与案例模拟...", flush=True)
    boot_rows, placebo_rows = [], []
    for start_label, start, base_run, nav_box in [
        ("2022起", START, b22, nav22),
        ("2020起", LONG, b20, nav20),
    ]:
        for rn in ("post_zt_div", "post_zt_div_half", "only_zt3_any", "sens_zt5_div", "zt_div_or_heat", "zt_div_tier"):
            ci = resample_pair(log_path(nav_box[rn], 1e6), log_path(nav_box["base"], 1e6), 20, draws=3000)
            boot_rows.append(dict(
                起点=start_label, 规则=rn, 方案=RULE_SPECS[rn],
                下界95=ci["low"], 中位数=ci["median"], 上界95=ci["high"],
                非正次数=ci["nonpositive"], 抽样总数=3000,
            ))
        hit_keys = [k for k in sorted(base_run["entries"]) if classify_risk("post_zt_div", feats[k]) == 0.0]
        m = len(hit_keys)
        all_entries = sorted(base_run["entries"])
        rng = Random(20261225)
        obs_tot = replay(data, "post_zt_div", start)["stats"]["total"]
        obs_fix = round(sum(-base_run["trades"][k]["pnl"] for k in hit_keys if k in base_run["trades"]), 2)
        p_tots, p_fixs = [], []
        for _ in range(250):
            take = rng.sample(all_entries, m)
            rr = replay(data, "base", start, skip_keys=take)
            p_tots.append(rr["stats"]["total"])
            p_fixs.append(sum(-base_run["trades"][k]["pnl"] for k in take if k in base_run["trades"]))
        placebo_rows.append(dict(
            起点=start_label, 规则="post_zt_div", 方案=RULE_SPECS["post_zt_div"],
            剔除笔数=m, 抽样总数=250,
            观测累计收益=obs_tot, 随机中位收益=round(median(p_tots), 3),
            随机最低收益=round(min(p_tots), 3), 随机最高收益=round(max(p_tots), 3),
            收益跑赢次数=sum(obs_tot > x for x in p_tots),
            观测固定净差=obs_fix, 随机固定净差中位数=round(median(p_fixs), 2),
            固定净差跑赢次数=sum(obs_fix > x for x in p_fixs),
        ))
    write_csv(OUT / "区块抽样.csv", boot_rows)
    write_csv(OUT / "随机对照.csv", placebo_rows)

    cases_sim = [
        huadong_sim(data, rn, cap)
        for cap in (1e6, 1e5)
        for rn in ("base", "post_zt_div", "post_zt_div_half")
    ]
    write_csv(OUT / "华东重机模拟.csv", cases_sim)
    print("完成，结果已写入", OUT)


if __name__ == "__main__":
    run(strategy_only="--strategy-only" in sys.argv[1:])
