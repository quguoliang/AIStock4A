"""一席组合的浮盈保护研究。仅使用冻结行情，输出独立研究文件。"""
from dataclasses import dataclass
from datetime import date
from statistics import fmean, median

from jobs import extreme_risk_study as research
from jobs.filter_history import (
    BASE, BENCH, DAYS, END, IDX, LONG, MODES, REF, RULES, START,
    Plan, RiskTrace, Signal, read, simulate, write_csv,
)
from strategy_lab.exit_rules import RULES as EXITS, Rule
from strategy_lab.portfolio import Position, trim_once
from strategy_lab.robustness import log_path, resample_pair
from strategy_lab.signals import NO_SELL

OUT = BASE / "peak_exit_study"
DATES = [date.fromisoformat(d) for d in DAYS]
FIRST, LAST = "2026-03-01", "2026-07-31"
ACCOUNTS = {"base": "一席", "post_zt_div": "分歧过滤"}


@dataclass(frozen=True)
class Protect:
    label: str
    rule: Rule = EXITS["d20_trim"]
    mode: str = ""
    activate: float = 5.
    keep: float = .5

    def __call__(self, p, t, price, age, tape):
        # 先沿用原有退出顺序。p.peak 在当天判断完毕后才更新。
        reason = self.rule(p, t, price, age, tape)
        if reason or not self.mode:
            return reason
        rate = round((price / p.price - 1) * 100, 2)
        peak = p.peak
        if self.mode in ("cost", "stage") and peak >= 5 and rate <= 0:
            return "曾涨5%后退回成本"
        if self.mode in ("stage", "middle") and 8 < peak < 20 and rate <= peak - 5:
            return "中段回落5点"
        if self.mode == "high" and peak >= 20 and rate <= peak - 5:
            return "高段回落5点"
        if self.mode == "half" and peak >= self.activate and rate <= round(peak * self.keep, 6):
            return f"浮盈回落至峰值的{self.keep:.0%}"
        # 只提前使用唯一一次减半机会，避免第二次卖半或将零股当成交。
        if self.mode in ("partial", "partial_cost") and peak >= 5:
            if self.mode == "partial_cost" and rate <= 0:
                return "曾涨5%后退回成本"
            if rate <= peak * .5 and p.trim_day is None and p.trim_at is None:
                p.trim_at = t
        if self.mode == "pull" and peak >= 10 and rate <= peak - 3:
            if p.trim_day is None and p.trim_at is None:
                p.trim_at = t
        return ""


def simple(label, trail=8., take=10.):
    return Protect(label, Rule(label, days=20, trail=trail, take=take))


POLICIES = {
    "base": Protect("现行：回落8点，涨10%减半"),
    "tight5": simple("回落5点", 5),
    "tight4": simple("回落4点", 4),
    "tight6": simple("回落6点", 6),
    "cost": Protect("曾涨5%后回到成本就退出", mode="cost"),
    "middle": Protect("峰值超过8%且低于20%时回落5点", mode="middle"),
    "high": Protect("峰值达到20%后回落5点", mode="high"),
    "stage": Protect("曾涨5%回到成本退出，中段回落5点退出", mode="stage"),
    "half": Protect("涨5%后回吐一半浮盈或8点触发", mode="half"),
    "trim8": simple("涨8%减半", take=8),
    "trim15": simple("涨15%减半", take=15),
    "no_trim": simple("不减半", take=None),
    "pull": Protect("涨10%后回落3点再减半", EXITS["d20"], "pull"),
    "partial": Protect("涨5%后回吐一半只减半", mode="partial"),
    "partial_cost": Protect("涨5%后回吐一半减半，回到成本退出", mode="partial_cost"),
}

# 只检查相邻取值对结论的影响，不按收益排名挑选新参数。
NEIGHBORS = {
    "start4": Protect("4%启动", mode="half", activate=4),
    "start6": Protect("6%启动", mode="half", activate=6),
    "keep40": Protect("保留四成时触发", mode="half", keep=.4),
    "keep60": Protect("保留六成时触发", mode="half", keep=.6),
}


def account(data, book, policy, *, start=START, end=END, capital=1e6, costs=1., delay=1, lag=0):
    ctx, core, picks, feats, _ = data
    ctrl = research.GuardController(RULES["bound75"], ctx, capital, core, picks, ("early",), MODES["one"], delay)
    ctrl.rule_name, ctrl.feats, ctrl.decisions, ctrl.skip_keys = book, feats, {}, set()
    plan = Plan("early_one", "break", capital=capital, resize=True, budget=.75, costs=costs, delay=delay)
    trace = RiskTrace()
    period = {d: v for d, v in BENCH.items() if d <= end}
    requests = {}

    def recorded(p, t, price, age, tape):
        reason = policy(p, t, price, age, tape)
        if policy.mode == "partial" and not reason and p.trim_at == t and round((price / p.price - 1)*100, 2) < 10:
            requests.setdefault((p.event.code, p.entry), (t, p))
        return reason

    stats, curve, trades = simulate(plan, ctx.tapes, ctrl.stream, period, start, trace=trace,
                                    sizing=ctrl, exit_policy=recorded, exit_lag=lag)
    research.verify_nav_curve(curve, capital, stats)
    assert len(ctrl.entries) == len(trades) + len(stats["open"])
    assert abs(curve[-1]["equity"] - capital - sum(x["pnl"] for x in trades + stats["open"])) < .01 * (1 + len(ctrl.entries))
    audit = []
    for (code, i), (t, p) in requests.items():
        size = p.shares + p.trim_shares
        small = size < (400 if code.startswith("sh68") else 200)
        audit.append(dict(股票=code, 买入日=DAYS[i], 初始股数=size, 首次尝试日=DAYS[t],
                          股数不足=small, 减半日=DAYS[p.trim_day] if p.trim_day is not None else "",
                          减半股数=p.trim_shares))
    return dict(stats=stats, curve=curve, trades=trades, entries=set(ctrl.entries), audit=audit,
                brake=ctrl.counts["brake_days"],
                alerts=set(ctrl.alerts), shock=max(-trace.double, -trace.system), locked=ctrl.locked)


def fixed_trade(tape, trade, policy, end=END):
    """固定开仓日、股数和价格，独立复算卖出。收盘净值计入已减仓现金并预扣剩余卖费。"""
    code, shares = trade["code"], trade["shares"]
    i = IDX[trade["entry"]]
    amount = shares * tape.raw_open[i]
    op = tape.opening[i]
    e = Signal(code, IDX[trade["signal"]], "A", "", 0., 0.)
    p = Position(e, i, op, amount, amount * 1.0008, shares, op)
    best = p.debit
    peak_day, exit_day = "", ""
    trigger_val = None
    final = 0.
    for t in range(i, IDX[end] + 1):
        sellable = bool(tape.opening[t] and not (tape.flags[t] & NO_SELL))
        if p.trigger is not None and sellable:
            exit_day = DAYS[t]
            final = p.trim_cash + p.amount * tape.opening[t] / op * (1 - .0013)
            break
        if p.trigger is None and p.trim_at is not None and sellable:
            trim_once(p, t, tape.opening[t], .0013)
            p.trim_at = None
        price = tape.close[t]
        if not price:
            continue
        p.last = price
        final = p.trim_cash + p.amount * price / op * (1 - .0013)
        if final > best:
            best, peak_day = final, DAYS[t]
        if p.trigger is None:
            reason = policy(p, t, price, (DATES[t] - DATES[i]).days, tape)
            if reason:
                p.trigger, p.reason, trigger_val = t, reason, final
        p.peak = max(p.peak, round((price / op - 1) * 100, 2))

    def rate(value):
        return round((value / p.debit - 1) * 100, 4)

    return dict(减半日=DAYS[p.trim_day] if p.trim_day is not None else "", 减半股数=p.trim_shares,
                触发日=DAYS[p.trigger] if p.trigger is not None else "", 退出日=exit_day, 原因=p.reason,
                股价峰值=p.peak, 仓位净峰值=rate(best), 净峰值日=peak_day, 到手收益=rate(final),
                净回吐点=round(100 * max(0., best - final) / p.debit, 4),
                峰后少收=round(max(0., best - final), 2), 盈亏=round(final - p.debit, 2),
                信号至成交差点=round(100 * (final - trigger_val) / p.debit, 4) if trigger_val and exit_day else None)


def confirm(trade, fixed):
    for old, new in [("trigger", "触发日"), ("exit", "退出日"), ("trim_day", "减半日"),
                     ("trim_shares", "减半股数"), ("reason", "原因"), ("pnl", "盈亏"),
                     ("pct", "到手收益"), ("peak", "股价峰值")]:
        assert trade[old] == fixed[new], (trade, fixed, old)


def fixed_rows(data, reference, label):
    ctx, _, _, _, names = data
    output = []
    for tr in reference["trades"]:
        code = tr["code"]
        base = fixed_trade(ctx.tapes[code], tr, POLICIES["base"])
        confirm(tr, base)
        for key, policy in POLICIES.items():
            f = base if key == "base" else fixed_trade(ctx.tapes[code], tr, policy)
            diff = round(f["盈亏"] - base["盈亏"], 2)
            output.append(dict(账户=label, 规则=key, 名称=names.get(code, code), 股票=code, 买入日=tr["entry"],
                               买入股数=tr["shares"], 原退出日=tr["exit"], 原股价峰值=base["股价峰值"],
                               原仓位净峰值=base["仓位净峰值"], 原到手收益=base["到手收益"], 原盈亏=base["盈亏"],
                               **f, 盈亏差=diff))
    return output


def between(day):
    return FIRST <= day <= LAST


def summarize_fixed(rows, label):
    stats = []
    for period, match in [
        ("全期", lambda r: True), ("三至七月平仓", lambda r: between(r["原退出日"])),
        ("三至七月买入", lambda r: between(r["买入日"])),
        ("其余平仓", lambda r: not between(r["原退出日"])),
        ("历年三至七月平仓", lambda r: "03" <= r["原退出日"][5:7] <= "07"),
    ]:
        for key in POLICIES:
            sample = [r for r in rows if r["规则"] == key and match(r)]
            winners = [r for r in sample if r["原股价峰值"] >= 20]
            up = [r for r in sample if r["原股价峰值"] >= 5]
            delta = [r["盈亏差"] for r in sample]
            stats.append(dict(账户=label, 样本=period, 规则=key, 笔数=len(sample), 未平仓=sum(not r["退出日"] for r in sample),
                              盈亏=round(sum(r["盈亏"] for r in sample), 2), 盈亏差=round(sum(delta), 2),
                              改善=sum(d > 0 for d in delta), 变差=sum(d < 0 for d in delta),
                              去最大改善后=round(sum(delta) - max(delta), 2),
                              原峰值达五=len(up), 其中最终亏损=sum(r["盈亏"] < 0 for r in up),
                              其中平均回吐点=round(fmean(r["净回吐点"] for r in up), 3),
                              其中回吐中位点=round(median(r["净回吐点"] for r in up), 3),
                              原峰值达二十=len(winners), 大涨少赚笔数=sum(r["盈亏差"] < 0 for r in winners),
                              大涨盈亏差=round(sum(r["盈亏差"] for r in winners), 2)))
    return stats


def interval(curve):
    # 从 2 月最后一次收盘开始计量，保留已持有的股票和历次减仓。
    begin = [r["equity"] for r in curve if r["day"] < FIRST]
    values = [r["equity"] for r in curve if between(r["day"])]
    if not begin or not values:
        return None, None
    peak = begin[-1]
    dd = 0.
    for val in values:
        peak = max(peak, val)
        dd = max(dd, 100 * (1 - val / peak))
    return round(100 * (values[-1] / begin[-1] - 1), 4), round(dd, 4)


def report_account(label, test, key, policy, ref, run):
    s = run["stats"]
    a, b = interval(run["curve"])
    return dict(账户=label, 情景=test, 规则=key, 方案=policy.label,
                累计收益=s["total"], 增量点=round(s["total"] - ref["stats"]["total"], 4),
                最大回撤=-s["dd"], 最差压力回撤=round(run["shock"], 4),
                三至七月净值收益=a, 三至七月区间回撤=b, 买入=len(run["entries"]),
                新增买入=len(run["entries"] - ref["entries"]),
                缺席买入=len(ref["entries"] - run["entries"]),
                提示日期数=len(run["alerts"]), 回撤减仓日数=run["brake"], 平均仓位=round(s["exposure"], 4),
                触发停开仓=run["locked"], 最差单笔=s["worst"], 最低相对本金=s["min_principal"])


CASES = {
    "全期": {},
    "2020起": dict(start=LONG),
    "2020至2021": dict(start=LONG, end="2021-12-31"),
    "2022至2024": dict(end="2024-12-31"),
    "2025起": dict(start="2025-01-01"),
    "十万元": dict(capital=1e5),
    "双倍费用": dict(costs=2),
    "卖出晚一日": dict(lag=1),
    "买卖晚一日": dict(delay=2, lag=1),
    "晚一日且双倍费用": dict(delay=2, lag=1, costs=2),
}


def run_study():
    data = research.prepare_strategy_data()
    OUT.mkdir(parents=True, exist_ok=True)
    results, fixed, samples, bootstrap, years = [], [], [], [], []
    audit = []
    for book, label in ACCOUNTS.items():
        for case, kwargs in CASES.items():
            ref = account(data, book, POLICIES["base"], **kwargs)
            if case in ("全期", "2020起"):
                year = "2022" if case == "全期" else "2020"
                old = read(research.OUT / f"逐日净值{year}.csv")
                assert [(x["day"], x["equity"]) for x in ref["curve"]] == [(x["日期"], float(x[book])) for x in old]
            if case == "全期":
                if book == "base":
                    old = read(REF / "trades.csv")
                    assert [(x["code"], x["entry"], x["exit"], x["pnl"]) for x in ref["trades"]] == [
                        (x["code"], x["entry"], x["exit"], float(x["pnl"])) for x in old if x["rule"] == "early_one"]
                detail = fixed_rows(data, ref, label)
                fixed.extend(detail)
                samples.extend(summarize_fixed(detail, label))
                paths = [dict(日期=x["day"]) for x in ref["curve"]]
            for key, policy in (POLICIES | NEIGHBORS).items():
                r = account(data, book, policy, **kwargs) if key != "base" else ref
                results.append(report_account(label, case, key, policy, ref, r))
                if key == "partial" and case in ("全期", "十万元"):
                    audit.extend(dict(账户=label, 情景=case, **x) for x in r["audit"])
                if case != "全期":
                    continue
                for row, point in zip(paths, r["curve"], strict=True):
                    assert point["day"] == row["日期"]
                    row[key] = point["equity"]
                years.append(dict(账户=label, 规则=key, **r["stats"]["years"]))
                if key in ("half", "tight6", "high", "trim8", "partial", "partial_cost"):
                    for width in (20, 60):
                        ci = resample_pair(log_path([x[key] for x in paths], 1e6),
                                           log_path([x["base"] for x in paths], 1e6), width, 3000)
                        bootstrap.append(dict(账户=label, 规则=key, **ci))
            if case == "全期":
                write_csv(OUT / f"{label}净值.csv", paths)
            print(label, case, "ok", flush=True)
    focus = []
    for b, f in zip([r for r in fixed if r["规则"] == "base"],
                    [r for r in fixed if r["规则"] == "half"], strict=True):
        assert (b["账户"], b["股票"], b["买入日"]) == (f["账户"], f["股票"], f["买入日"])
        if between(b["退出日"]):
            focus.append(dict(账户=b["账户"], 名称=b["名称"], 股票=b["股票"], 买入日=b["买入日"],
                              原减半日=b["减半日"], 股价峰值=b["股价峰值"], 原仓位净峰值=b["仓位净峰值"],
                              原退出日=b["退出日"], 原收益=b["到手收益"], 原净回吐点=b["净回吐点"],
                              新退出日=f["退出日"], 新收益=f["到手收益"], 新净回吐点=f["净回吐点"],
                              原盈亏=b["盈亏"], 新盈亏=f["盈亏"], 盈亏差=f["盈亏差"], 新原因=f["原因"]))
    for file, rows in [("三至七月逐笔", focus), ("账户回放", results), ("年度收益", years), ("提前减半执行", audit),
                       ("固定买点统计", samples), ("逐笔对比", fixed), ("配对抽样", bootstrap)]:
        write_csv(OUT / f"{file}.csv", rows)


if __name__ == "__main__":
    run_study()
