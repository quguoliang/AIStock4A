"""账户状态与分批止盈的离线试验。运行方式见本次研究报告。"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import expm1, log
from statistics import fmean, median, stdev

from engines.stage import SLOPE_LOOKBACK, YEAR_LINE
from jobs import harvest_study as h
from jobs.filter_history import BASE, BENCH, BULL, CACHE, DAYS, END, IDX, LONG, read, write_csv
from strategy_lab.history import read_market

OUT = BASE / "account_link_study"
REGIMES = ("指数强·广度强", "指数强·广度弱", "指数弱·广度强", "指数弱·广度弱")


def classify(strong, up5):
    return REGIMES[2 * (not strong) + (up5 <= 50)]


def breadth():
    """按历史广度口径计算。只需两日收盘价，不必为全市场重建所有选股信号。"""
    n, up = [0] * len(DAYS), [0] * len(DAYS)
    audit = Counter()
    for code, bars in read_market(CACHE, BENCH, audit):
        # 第一根可用日线需满足年线与斜率预热，向后再取一根计算当日涨跌。
        for j in range(YEAR_LINE + SLOPE_LOOKBACK, len(bars)):
            a, b = bars[j - 1], bars[j]
            t = IDX[b["date"]]
            if a["date"] != DAYS[t - 1] or (code.startswith("bj") and a["date"] < "2021-11-15"):
                continue
            n[t] += 1
            up[t] += b["close"] / a["close"] - 1 > 1e-8
    start = next(i for i, d in enumerate(DAYS) if d >= LONG) - 1
    if audit["off_calendar"] or min(n[start-4:]) < 1000:
        raise ValueError("市场广度覆盖不足")
    out = {}
    for i in range(start, len(DAYS)):
        avg = fmean(100 * up[t] / n[t] for t in range(i - 4, i + 1))
        out[i] = dict(日期=DAYS[i],样本=n[i],上涨=up[i],上涨占比五日均值=avg,
                      指数高于六十日线=BULL[i],市场=classify(BULL[i], avg))
    return out


def check_market(out):
    old = read(BASE / "market_effect" / "market.csv")
    assert len(old) == sum(d >= h.pk.START for d in DAYS)
    for x in old:
        r = out[IDX[x["day"]]]
        assert int(x["stocks"]) == r["样本"], (x["day"], x["stocks"], r)
        assert abs(float(x["up5"]) - r["上涨占比五日均值"]) < 1e-8, x["day"]
        assert str(r["指数高于六十日线"]) == x["pass_trend"]
    return {t: x["市场"] for t, x in out.items()}


@dataclass(frozen=True)
class Link:
    label: str
    limit: float = 6.
    warning: float | None = None
    mode: str = "both"
    recover: float | None = None
    top_up: bool = False


# 6% 沿用原账户降档线。对照、单因素、主试验和相邻参数分别列出，不按收益挑参数。
RULES = {
    "ref": Link("原来涨10%减半"),
    "two3": Link("固定两档各三分之一"),
    "dd6": Link("回撤6%改减半"),
    "joint": Link("回撤6%或3%且指数和广度都弱", warning=3),
    "dd3": Link("单看回撤3%", limit=3),
    "market": Link("只看指数和广度都弱", limit=100, warning=0),
    "loose": Link("回撤6%或3%且指数或广度弱", warning=3, mode="either"),
    "profit": Link("回撤6%或峰值盈利10%后回撤3%", warning=3, mode="profit"),
    "hold": Link("回撤6%降档到回撤小于3%才恢复", recover=3),
    "dd5": Link("回撤5%", limit=5),
    "dd7": Link("回撤7%", limit=7),
    "warn2": Link("预警改2%", warning=2),
    "warn4": Link("预警改4%", warning=4),
    # 看过首次锁定试验后追加。已分批的持仓也可以在降档后补卖，保留第二档。
    "top6": Link("回撤6%补卖至一半，保留第二档", top_up=True),
    "top_joint": Link("加入双弱预警补卖，保留第二档", warning=3, top_up=True),
}
MAIN = ("ref", "two3", "dd6", "joint", "top6", "top_joint")
SCENARIOS = {**h.CASES, "2020年5月起": {"start": "2020-05-01"}, **{
    "长样本·" + k: dict(start=LONG, **v)
    for k, v in h.CASES.items() if v and not ({"start", "end"} & v.keys())
}}
HALF = "账户降档减半"


class Gate:
    """一个账户一个实例。收盘后定档，首次触发止盈时锁定该笔卖法，原风控始终优先。"""
    def __init__(self, rule, market, skip=()):
        self.rule, self.market, self.skip = rule, market, skip
        self.on = False

    def __call__(self, t, capital, equity, peak):
        r = self.rule
        dd = (1 - equity / peak) * 100 + 1e-10
        limit = r.recover if self.on and r.recover is not None else r.limit
        self.on = dd >= limit
        if r.warning is not None and dd >= r.warning:
            if r.mode == "profit":
                weak = peak >= 1.1 * capital - 1e-8
            elif r.mode == "either":
                weak = self.market[t] != REGIMES[0]
            else:
                weak = self.market[t] == REGIMES[3]
            self.on = self.on or weak
        return self.on and t not in self.skip


def replay(data, inputs, market, book, key, skip=(), **config):
    if key in ("ref", "two3"):
        return h.replay(data, inputs, book, key, **config)
    return h.replay(data, inputs, book, "brake_half",
                    state_rule=Gate(RULES[key], market, skip), top_up=RULES[key].top_up, **config)


def longest(flags):
    run = result = 0
    for flag in flags:
        run = run + 1 if flag else 0
        result = max(run, result)
    return result


def switches(r):
    return [x for x in r["orders"] if x["原因"] == HALF]


def metrics(book, key, case, runs):
    r, ref, fixed = runs[key], runs["ref"], runs["two3"]
    proxy = key if key in ("ref", "two3") else "brake_half"
    summary = h.stats(book, proxy, case, ref, r)
    curve = r["curve"]
    summary.update(方案=key, 试验=RULES[key].label,
                   相对固定分批点=round(r["total"] - fixed["total"], 5),
                   相对六点联动点=round(r["total"] - runs["dd6"]["total"], 5),
                   比固定回撤变化点=round(r["dd"] - fixed["dd"], 5),
                   联动减半成交=len(switches(r)),
                   最长水下日=longest(x["dd"] < 0 for x in curve),
                   最长六点回撤日=longest(x["dd"] <= -6 for x in curve),
                   空仓天数=sum(x["exposure"] == 0 for x in curve),
                   收益回撤均改善=r["total"] > ref["total"] and r["dd"] < ref["dd"])
    return summary


def check_prior(book, key, case, row, r, past, nav):
    oldkey = "brake_half" if key == "dd6" else key
    old = past[book, oldkey, case]
    for field in ("期末权益", "最大回撤", "压力回撤", "开仓", "已平仓", "减仓成交", "降档天数", "提醒日"):
        assert float(row[field]) == float(old[field]), (book, key, case, field)
    if case == "全期":
        assert len(nav) == len(r["curve"])
        for x in r["curve"]:
            assert x["equity"] == float(nav[x["day"]][book + "_" + oldkey])


def windows():
    # 每季新开仓，分别固定期限、固定终点。另用不重叠的整年检查。
    for year in range(int(LONG[:4]), int(END[:4]) + 1):
        if str(year) + "-01-01" >= LONG and str(year) + "-12-31" <= END:
            yield "完整自然年", f"{year}-01-01", max(d for d in DAYS if d[:4] == str(year))
        for month in (1, 4, 7, 10):
            start, stop = f"{year}-{month:02d}-01", f"{year + 2}-{month:02d}-01"
            if start < LONG or stop > END:
                continue
            yield "两年滚动", start, max(d for d in DAYS if d < stop)
            yield "同终点", start, END


def window_study(data, inputs, market):
    rows = []
    for kind, start, end in windows():
        for book in h.BOOKS:
            runs = {k: replay(data, inputs, market, book, k, start=start, end=end) for k in RULES}
            for k, r in runs.items():
                rows.append(dict(窗口=kind, 开始=r["curve"][0]["day"], 结束=end,
                                 **metrics(book, k, start, runs)))
    return rows


def window_summary(rows):
    groups = defaultdict(list)
    for r in rows:
        groups[r["窗口"], r["底仓"], r["方案"]].append(r)
    for (kind, book, key), group in groups.items():
        for target, col in (("ref", "相较对照点"), ("two3", "相对固定分批点"), ("dd6", "相对六点联动点")):
            diffs = [x[col] for x in group]
            worst = min(group, key=lambda x: x[col])
            yield dict(窗口=kind, 底仓=book, 方案=key, 比较对象=target, 窗口数=len(group),
                       跑赢=sum(x > 0 for x in diffs), 持平=diffs.count(0), 落后=sum(x < 0 for x in diffs),
                       超额中位点=median(diffs), 最差超额点=min(diffs), 最差开始=worst["开始"],
                       最大回撤=max(x["最大回撤"] for x in group),
                       超标数=sum(not x["回撤合规"] for x in group),
                       联动成交窗口=sum(x["联动减半成交"] > 0 for x in group))


def run_windows(data, inputs, market):
    rows = window_study(data, inputs, market)
    write_csv(OUT / "窗口回放.csv", rows)
    write_csv(OUT / "窗口比较.csv", list(window_summary(rows)))


def by_market(book, key, case, runs, market):
    # t 日收盘标签只对应下一段收盘到收盘。它包含隔夜、旧持仓和先前交易的资金影响。
    r = runs[key]
    groups = defaultdict(list)
    paths = [runs[k]["curve"] for k in (key, "ref", "two3", "dd6")]
    last = [1e6] * len(paths)
    for bars in zip(*paths, strict=True):
        assert len({x["day"] for x in bars}) == 1
        t = IDX[bars[0]["day"]]
        changes = [log(x["equity"] / p) for x, p in zip(bars, last, strict=True)]
        groups[market[t - 1]].append((changes, bars[0]["exposure"]))
        last = [x["equity"] for x in bars]
    # 指令和成交数量按决定当日归类。相同标的多次成交分别记一笔。
    regimes = Counter(market[IDX[x["决定日"]]] for x in switches(r))
    assert abs(100 * expm1(sum(y[0][0] for g in groups.values() for y in g)) - r["total"]) < .0001
    for state in REGIMES:
        sample = groups[state]
        if not sample:
            continue
        changes = [10000 * fmean(xs) for xs in zip(*(x[0] for x in sample), strict=True)]
        diffs = [round(changes[0] - other, 5) for other in changes[1:]]
        yield dict(底仓=book, 方案=key, 情景=case, 市场=state, 天数=len(sample),
                   平均仓位=round(fmean(x[1] for x in sample), 4), 联动减半成交=regimes[state],
                   日均对数收益基点=round(changes[0], 5), 相对原卖法基点=diffs[0],
                   相对固定分批基点=diffs[1], 相对六点联动基点=diffs[2],
                   最差单日=round(100 * expm1(min(x[0][0] for x in sample)), 5))


def attribution(data, inputs, book, key, case, runs, market):
    """固定试验账户的买入、仓位和强平。每笔改回固定分批，隔离卖出差异，不再投资。"""
    r = runs[key]
    ref = dict(nav={IDX[x["day"]]: (x["equity"], x["peak"]) for x in r["curve"]},
               events=r["events"], forced=r["forced"])
    policy = h.prev.Policy(inputs, h.prev.RULES[book])
    actions = {(x["股票"], x["买入日"]): x for x in switches(r)}
    for x in r["trades"]:
        y = h.fixed_trade(inputs, policy, h.RULES["two3"], x, ref, data[4])
        if key == "two3":
            assert x == y, (book, case, x, y)
        if x["减仓记录"] == y["减仓记录"] and x["退出日"] == y["退出日"]:
            assert x["净盈亏"] == y["净盈亏"]
            continue
        order = actions.get((x["股票"], x["买入日"]))
        d = order["决定日"] if order else ""
        yield dict(底仓=book, 方案=key, 情景=case, 股票=x["股票"], 名称=x["名称"],
                   买入日=x["买入日"], 决定日=d, 市场=market[IDX[d]] if d else "",
                   账户回撤=round((1 - ref["nav"][IDX[d]][0] / ref["nav"][IDX[d]][1]) * 100, 4) if d else "",
                   退出日=x["退出日"], 固定分批=y["减仓记录"], 试验减仓=x["减仓记录"],
                   固定净收益=y["净收益"], 试验净收益=x["净收益"],
                   直接变化元=round(x["净盈亏"] - y["净盈亏"], 2))


def annual(book, key, case, runs):
    r = runs[key]
    for row in h.annual(book, key, runs["ref"], r):
        part = [x for x in r["curve"] if x["day"][:4] == row["年份"]]
        yield dict(情景=case, **row, 平均仓位=round(fmean(x["exposure"] for x in part), 3),
                   当年最低相对历史峰值=min(x["dd"] for x in part),
                   六点以上回撤日=sum(x["dd"] <= -6 for x in part),
                   下单前平均风险余量元=round(fmean(x["room"] for x in part), 2),
                   开仓=sum(x["买入日"][:4] == row["年份"] for x in r["trades"]),
                   联动减半成交=sum(x["决定日"][:4] == row["年份"] for x in switches(r)))


def add_detail(rows, data, inputs, book, case, runs, market):
    for key, r in runs.items():
        rows["环境拆解"].extend(by_market(book, key, case, runs, market))
        rows["分年表现"].extend(annual(book, key, case, runs))
        if key not in MAIN:
            continue
        for x in r["curve"]:
            rows["收盘路径"].append(dict(底仓=book, 方案=key, 情景=case,
                日期=x["day"], 权益=x["equity"], 回撤=x["dd"], 盘前预算=x["cap"],
                开仓前风险余量=x["room"], 仓位=x["exposure"], 收盘联动=x["guard"],
                收盘市场=market[IDX[x["day"]]], 前日市场=market[IDX[x["day"]] - 1]))
        rows["减仓成交"].extend(dict(底仓=book, 方案=key, 情景=case, **x,
                                   决定日市场=market[IDX[x["决定日"]]]) for x in r["orders"])
        if key == "ref":
            continue
        impact = list(attribution(data, inputs, book, key, case, runs, market))
        rows["卖法影响"].extend(impact)
        direct = round(sum(x["直接变化元"] for x in impact), 2)
        delta = round(r["end"] - runs["two3"]["end"], 2)
        rows["差异来源"].append(dict(底仓=book, 方案=key, 情景=case, 变动笔数=len(impact),
            增益笔数=sum(x["直接变化元"] > 0 for x in impact), 直接变化元=direct,
            较固定变化元=delta, 其余资金与交易路径元=round(delta - direct, 2)))


def run_cases(data, inputs, market):
    past = {(x["底仓"], x["方案"], x["情景"]): x for x in read(h.OUT / "账户回放.csv")}
    nav = {x["日期"]: x for x in read(h.OUT / "逐日净值.csv")}
    rows = defaultdict(list)
    for book in h.BOOKS:
        for case, cfg in SCENARIOS.items():
            runs = {k: replay(data, inputs, market, book, k, **cfg) for k in RULES}
            for key, r in runs.items():
                row = metrics(book, key, case, runs)
                if case in h.CASES and key in ("ref", "two3", "dd6"):
                    check_prior(book, key, case, row, r, past, nav)
                rows["账户回放"].append(row)
            if case in ("全期", "2020起", "2020年5月起"):
                add_detail(rows, data, inputs, book, case, runs, market)
    for name, block in rows.items():
        write_csv(OUT / (name + ".csv"), block)


def monthly(data, inputs, market):
    # 追加起点敏感性，覆盖所有仍有足够完整24个月的月份，含季度起点。
    rows = []
    starts = sorted({d[:7] for d in DAYS if d >= LONG})
    for ym, stop in zip(starts, starts[24:]):
        start, bound = ym + "-01", stop + "-01"
        end = max(d for d in DAYS if d < bound)
        for kind, cfg in (("月起两年", dict(end=end)), ("月起同终点", {}),
                          ("月起同终点双费", dict(costs=2)), ("月起同终点晚卖", dict(lag=1))):
            for book in h.BOOKS:
                runs = {k: replay(data, inputs, market, book, k, start=start, **cfg) for k in MAIN}
                for k, r in runs.items():
                    rows.append(dict(窗口=kind, 开始=r["curve"][0]["day"], 结束=cfg.get("end", END),
                                     **metrics(book, k, start, runs)))
    write_csv(OUT / "按月起跑.csv", rows)
    write_csv(OUT / "按月比较.csv", list(window_summary(rows)))


def robust(data, inputs, market):
    rows, removed, annualized = [], [], []
    for book in h.BOOKS:
        for case in ("全期", "2020起"):
            cfg = h.CASES[case]
            runs = {k: replay(data, inputs, market, book, k, **cfg) for k in MAIN}
            for k, r in runs.items():
                ret = h.log_path([x["equity"] for x in r["curve"]], 1e6)
                annualized.append(dict(底仓=book, 情景=case, 方案=k,
                    年化复合收益=round(100 * expm1(fmean(ret) * 242), 4),
                    年化对数波动率=round(stdev(ret) * 100 * 242**.5, 4),
                    回撤平方均值根=round(fmean(x["dd"]**2 for x in r["curve"])**.5, 4)))
                for target in ("ref", "two3"):
                    if target == k and k != "ref":
                        continue
                    rows.extend(dict(情景=case, 比较对象=target, **x)
                                for x in h.robust(book, k, runs[target], r))
                if k not in ("dd6", "joint", "top6", "top_joint"):
                    continue
                # 一次只取消一个实际发生过联动成交的决策日，全部后续买卖重算。
                for d in sorted({x["决定日"] for x in switches(r)}):
                    alt = replay(data, inputs, market, book, k, skip={IDX[d]}, **cfg)
                    removed.append(dict(底仓=book, 情景=case, 方案=k, 取消联动日=d,
                        股票="、".join(x["名称"] for x in switches(r) if x["决定日"] == d),
                        累计收益=alt["total"], 最大回撤=alt["dd"], 降档天数=alt["brake"],
                        相对完整试验点=round(alt["total"] - r["total"], 5),
                        相对固定分批点=round(alt["total"] - runs["two3"]["total"], 5),
                        相对原卖法点=round(alt["total"] - runs["ref"]["total"], 5)))
    write_csv(OUT / "成对区块重采样.csv", rows)
    write_csv(OUT / "收益与波动.csv", annualized)
    write_csv(OUT / "逐日撤销联动.csv", removed)



def neighbours(data, inputs, market):
    """事后检查补卖线附近的稳定性。仅改变卖法的阈值，账户开仓预算仍在 6% 降档。"""
    rows = []
    starts = sorted({d[:7] for d in DAYS if d >= LONG})[:-24]
    for book in h.BOOKS:
        for month in starts:
            for level in (5, 6, 7):
                rule = Link("补卖", limit=level, top_up=True)
                r = h.replay(data, inputs, book, "brake_half", start=month + "-01",
                             state_rule=Gate(rule, market), top_up=True)
                rows.append(dict(底仓=book, 开始=r["curve"][0]["day"], 结束=END, 补卖线=level,
                    累计收益=r["total"], 最大回撤=r["dd"], 压力回撤=r["shock"],
                    降档天数=r["brake"], 联动减半成交=len(switches(r))))
    write_csv(OUT / "补卖阈值.csv", rows)


def isolate(data, inputs, market):
    """保留第二档，禁用中途补卖。用完全相同的月度起点分解两项改动。"""
    monthly_runs = read(OUT / "按月起跑.csv")
    original = {(x["底仓"], x["窗口"], x["开始"], x["方案"]): x for x in monthly_runs}
    output = []
    for x in monthly_runs:
        if x["方案"] != "top6":
            continue
        book, kind, start = x["底仓"], x["窗口"], x["开始"]
        r = replay(data, inputs, market, book, "top6", first_only=True, start=start, end=x["结束"],
                   lag=int(kind == "月起同终点晚卖"), costs=2 if kind == "月起同终点双费" else 1)
        ref, fixed, half = (float(original[book, kind, start, k]["累计收益"]) for k in MAIN[:3])
        output.append(dict(底仓=book, 窗口=kind, 开始=start, 结束=x["结束"], 原卖法=ref,
            固定分批=fixed, 降档只减半=half, 保留二档不补卖=r["total"], 保留二档并补卖=x["累计收益"],
            不补卖最大回撤=r["dd"], 不补卖压力回撤=r["shock"], 补卖最大回撤=x["最大回撤"],
            保留二档变化点=round(r["total"] - half, 5),
            中途补卖变化点=round(float(x["累计收益"]) - r["total"], 5),
            不补卖相对固定点=round(r["total"] - fixed, 5),
            不补卖相对原卖法点=round(r["total"] - ref, 5),
            不补卖卖出决定日=len(r["sales"]), 补卖卖出决定日=x["卖出决定日"]))
    write_csv(OUT / "保留二档与中途补卖.csv", output)


def main():
    OUT.mkdir(exist_ok=True)
    out = breadth()
    market = check_market(out)
    write_csv(OUT / "市场状态.csv", list(out.values()))
    print("市场广度核对完成", flush=True)
    data = h.pk.research.prepare_strategy_data()
    inputs = h.prev.Inputs(data)
    for study in (run_cases, run_windows, robust, monthly, neighbours, isolate):
        study(data, inputs, market)
        print(study.__name__, "完成", flush=True)


if __name__ == "__main__":
    main()
