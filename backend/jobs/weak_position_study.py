"""分歧过滤、浮盈保护及弱仓退出。只读历史研究数据，不运行在线任务。"""
from dataclasses import dataclass
from collections import defaultdict
from statistics import fmean, median
from random import Random

from jobs import peak_exit_study as pk
from jobs.filter_history import BASE, BENCH, DAYS, IDX, read, write_csv
from strategy_lab.robustness import log_path, resample_pair

OUT = BASE / "weak_position_study"
BOOK = "post_zt_div"
PROFIT = {"base": "原卖出", "half": "回吐退出", "partial": "回吐减半"}


@dataclass(frozen=True)
class Weak:
    label: str
    wait: int = 0
    loss: float = 0.
    mode: str = "flat"


WEAK = {
    "off": Weak("不加弱仓规则"),
    "d5": Weak("5日未盈利", 5),
    "d5loss3": Weak("5日起未盈利且净亏≥3%", 5, 3),
    "d5trim": Weak("5日未盈利先减半", 5, 0, "trim"),
    "d3": Weak("3日未盈利", 3),
    "d7": Weak("7日未盈利", 7),
    "d10": Weak("10日未盈利", 10),
    "d3loss3": Weak("3日起未盈利且净亏≥3%", 3, 3),
    "d7loss3": Weak("7日起未盈利且净亏≥3%", 7, 3),
    "d5loss5": Weak("5日起未盈利且净亏≥5%", 5, 5),
    "d5gross": Weak("5日收盘未高过买入价", 5, 0, "gross"),
    "d5relative": Weak("5日起未盈利且跑输沪深300至少3点", 5, 0, "relative"),
    "d5anyloss": Weak("5日起净亏≥3%即退出，允许曾盈利", 5, 3, "loss"),
    # 单独标注在首轮之后研究的条件，检查对价格破位和波动的敏感性。
    "loss5": Weak("未盈利且首次净亏≥5%", 1, 5),
    "two_ma": Weak("未盈利且连续两次收盘低于20日线", 2, 0, "ma"),
    "floor10": Weak("未盈利且收盘跌破信号日及此前共10日收盘低点", 1, 0, "floor"),
    "atr2": Weak("未盈利且从买价跌去信号日两倍ATR", 1, 0, "atr"),
    "d5A": Weak("仅趋势5日未盈利", 5, 0, "A"),
    "d5early": Weak("仅埋伏5日未盈利", 5, 0, "early"),
}


class Policy:
    """先让原策略判断，原有的全额退出始终优先。每次新开仓独立统计。"""

    mode = "weak_study"

    def __init__(self, profit, weak, costs=1.):
        self.base = pk.POLICIES[profit]
        self.weak = WEAK[weak]
        self.label = PROFIT[profit] + " · " + self.weak.label
        self.factor = (1 - .0013 * costs) / (1 + .0008 * costs)
        self.events = {}

    def __call__(self, p, t, price, age, tape):
        reason = self.base(p, t, price, age, tape)
        w = self.weak
        if reason or not w.wait or (w.mode in ("A", "early") and p.event.kind != w.mode):
            return reason

        # 引擎只在有收盘价且尚未触发清仓时调用。以未减仓时的每股成本计盈亏。
        p.weak_count = getattr(p, "weak_count", 0) + 1
        p.weak_high = max(getattr(p, "weak_high", 0.), price)
        if w.mode == "ma":
            p.below_ma = getattr(p, "below_ma", 0) + 1 if price < tape.ma20[t] else 0
            if p.below_ma < 2:
                return ""
        if p.weak_count < w.wait or getattr(p, "weak_used", False):
            return ""
        factor = 1. if w.mode == "gross" else self.factor
        if w.mode != "loss" and p.weak_high * factor > p.price + 1e-10:
            return ""
        net = 100 * (price / p.price * factor - 1)
        if net > -w.loss + 1e-9:
            return ""
        s = p.event.day
        if w.mode == "floor" and (s < 9 or price >= min(tape.close[s-9:s+1])):
            return ""
        if w.mode == "atr" and (tape.atr[s] <= 0 or price > p.price - 2 * tape.atr[s]):
            return ""
        bench = 100 * (BENCH[DAYS[t]]["close"] / BENCH[DAYS[p.entry]]["open"] - 1)
        if w.mode == "relative" and net - bench > -3 + 1e-9:
            return ""
        if w.mode == "trim":
            if p.trim_day is not None or p.trim_at is not None:
                return ""
            p.trim_at = t
        p.weak_used = True
        self.events[p.event.code, p.entry] = dict(
            触发日=DAYS[t], 有效收盘数=p.weak_count, 触发收益=round(net, 4),
            截至当日最高收益=round(100 * (p.weak_high / p.price * factor - 1), 4),
            同期沪深300=round(bench, 4), 持仓=p)
        return "" if w.mode == "trim" else "弱仓提前退出"


def replay(data, profit, weak, cfg):
    policy = Policy(profit, weak, cfg.get("costs", 1.))
    run = pk.account(data, BOOK, policy, **cfg)
    run["events"] = policy.events
    # 原始候选池保留了优先级。买入当日只能有一个同代码信号进入账户。
    run["sources"] = {(r["code"], r["entry"]): ("early" if r["sub"] == "缩量埋伏" else "A")
                      for r in run["trades"]}
    return run


def close_pnl(run):
    return {(v["code"], v["entry"]): v["pnl"] for v in run["trades"]}


def summarize(case, profit, weak, ref, pivot, run):
    row = pk.report_account("分歧过滤", case, weak, WEAK[weak], ref, run)
    old, new = close_pnl(pivot), close_pnl(run)
    common = old.keys() & new.keys()
    ex = sum(x["持仓"].trim_day is not None for x in run["events"].values()) if weak == "d5trim" else sum(
        tr["reason"] == "弱仓提前退出" for tr in run["trades"])
    delta = round(run["curve"][-1]["equity"] - pivot["curve"][-1]["equity"], 2)
    return dict(利润保护=PROFIT[profit], **row,
                相对仅利润保护点=round(run["stats"]["total"] - pivot["stats"]["total"], 4),
                弱仓触发=len(run["events"]), 弱仓执行=ex, 相对仅利润保护元=delta,
                弱仓后新增买点=len(run["entries"] - pivot["entries"]),
                弱仓后缺席买点=len(pivot["entries"] - run["entries"]),
                共同平仓差=round(sum(new[k]-old[k] for k in common), 2),
                新增平仓盈亏=round(sum(new[k] for k in new.keys()-common), 2),
                缺席平仓原盈亏=round(sum(old[k] for k in old.keys()-common), 2),
                浮盈变化=round(sum(x["pnl"] for x in run["stats"]["open"]) -
                              sum(x["pnl"] for x in pivot["stats"]["open"]), 2))


def grids(data):
    OUT.mkdir(exist_ok=True)
    checks = {(r["情景"], r["规则"]): r for r in read(pk.OUT / "账户回放.csv") if r["账户"] == "分歧过滤"}
    old_curves = read(pk.OUT / "分歧过滤净值.csv")
    paths, rows, annual = [], [], []
    for case, cfg in pk.CASES.items():
        ref = replay(data, "base", "off", cfg)
        if case == "全期":
            paths = [dict(日期=r["day"]) for r in ref["curve"]]
        for profit in PROFIT:
            pivot = ref if profit == "base" else replay(data, profit, "off", cfg)
            check = checks[case, profit]
            assert float(check["累计收益"]) == pivot["stats"]["total"]
            assert float(check["最大回撤"]) == -pivot["stats"]["dd"]
            assert int(check["买入"]) == len(pivot["entries"])
            if case == "全期":
                assert [float(x[profit]) for x in old_curves] == [r["equity"] for r in pivot["curve"]]
            for weak in WEAK:
                run = pivot if weak == "off" else replay(data, profit, weak, cfg)
                row = summarize(case, profit, weak, ref, pivot, run)
                assert abs(row["相对仅利润保护元"] - row["共同平仓差"] - row["新增平仓盈亏"]
                           + row["缺席平仓原盈亏"] - row["浮盈变化"]) < 1
                rows.append(row)
                if case == "全期":
                    annual.append(dict(利润保护=PROFIT[profit], 规则=weak, **run["stats"]["years"]))
                    for x, y in zip(paths, run["curve"], strict=True):
                        assert x["日期"] == y["day"]
                        x[profit + "_" + weak] = y["equity"]
                    print(profit, weak, row["累计收益"], row["最大回撤"], row["弱仓执行"], flush=True)
        print(case, "ok", flush=True)
    write_csv(OUT / "账户回放.csv", rows)
    write_csv(OUT / "逐日净值.csv", paths)
    write_csv(OUT / "年度收益.csv", annual)


def respect_account(policy, tr):
    # 仅隔离卖出时复用原账户实际发出的强制离场，完整账户仍动态计算。
    if tr["reason"] not in ("回撤10%暂停", "触及15%回撤线", "盈利后触及本金线"):
        return policy

    def forced(p, t, price, age, tape):
        if DAYS[t] == tr["trigger"]:
            return tr["reason"]
        return policy(p, t, price, age, tape)

    return forced


def measure_pair(data, case, profit, weak, pivot):
    ctx, _, _, _, names = data
    rows = []
    for tr in pivot["trades"]:
        code = tr["code"]
        q = ctx.tapes[code]
        baseline = pk.fixed_trade(q, tr, respect_account(pk.POLICIES[profit], tr))
        pk.confirm(tr, baseline)
        policy = Policy(profit, weak)
        source = pivot["sources"][code, tr["entry"]]
        # 上阶段单股引擎用 A 占位。还原原交易信号类型，供按来源分组的规则判断。
        def original_source(p, t, price, age, tape):
            p.event.kind = source
            return policy(p, t, price, age, tape)
        alt = pk.fixed_trade(q, tr, respect_account(original_source, tr))
        event = policy.events.get((code, IDX[tr["entry"]]))
        if not event:
            assert alt == baseline
            continue
        p = event.pop("持仓")
        assert alt["退出日"]
        sold = p.trim_day if weak == "d5trim" else IDX[alt["退出日"]]
        if sold is not None:
            assert sold > IDX[event["触发日"]]
        if WEAK[weak].mode != "loss":
            assert event["截至当日最高收益"] <= 0.
        old, new = tr["pnl"], alt["盈亏"]
        rows.append(dict(情景=case, 利润保护=PROFIT[profit], 规则=weak, 来源=source, 名称=names.get(code, code),
                         股票=code, 买入日=tr["entry"], 买入股数=tr["shares"], **event,
                         弱仓成交日=DAYS[sold] if sold is not None else "",
                         原退出日=tr["exit"], 原退出原因=tr["reason"], 原股价峰值=tr["peak"],
                         原收益=tr["pct"], 原盈亏=old, 改后退出日=alt["退出日"],
                         改后收益=alt["到手收益"], 改后盈亏=new, 净改善=round(new-old, 2),
                         提早交易日=IDX[tr["exit"]] - IDX[alt["退出日"]]))
    return rows


def fixed_summary(rows, group):
    diff = [r["净改善"] for r in rows]
    wins = [r for r in rows if r["原盈亏"] > 0]
    return dict(期间=group, 样本=len(rows), 已执行=sum(bool(r["弱仓成交日"]) for r in rows),
                原盈利=len(wins), 原亏损=sum(r["原盈亏"] < 0 for r in rows),
                原盈利改亏=sum(r["改后盈亏"] < 0 for r in wins),
                原亏损改盈=sum(r["原盈亏"] < 0 < r["改后盈亏"] for r in rows),
                原后续涨二十=sum(r["原股价峰值"] >= 20 for r in rows),
                原亏损至少八=sum(r["原收益"] <= -8 for r in rows),
                改后亏损至少八=sum(r["改后收益"] <= -8 for r in rows),
                原盈亏=round(sum(r["原盈亏"] for r in rows), 2),
                改后盈亏=round(sum(r["改后盈亏"] for r in rows), 2),
                改善=sum(d > 0 for d in diff), 变差=sum(d < 0 for d in diff),
                避免损失或多赚=round(sum(d for d in diff if d > 0), 2),
                少赚或多亏=round(-sum(d for d in diff if d < 0), 2),
                净改善=round(sum(diff), 2), 去掉最大代价=round(sum(diff) - min(diff, default=0.), 2),
                去掉最佳改善=round(sum(diff) - max(diff, default=0.), 2),
                中位改善=round(median(diff), 2) if diff else None,
                提前日数=sum(r["提早交易日"] for r in rows))


def matched(data):
    OUT.mkdir(exist_ok=True)
    details, stats = [], []
    for case in ("全期", "2020起"):
        for profit in PROFIT:
            pivot = replay(data, profit, "off", pk.CASES[case])
            for weak in WEAK:
                if weak == "off":
                    continue
                edits = measure_pair(data, case, profit, weak, pivot)
                details.extend(edits)
                parts = {"全期": edits}
                if case == "全期":
                    parts["2026三至七月"] = [r for r in edits if pk.between(r["原退出日"])]
                    parts["2022至2024"] = [r for r in edits if r["原退出日"] < "2025"]
                    parts["2025起"] = [r for r in edits if r["原退出日"] >= "2025"]
                for period, sample in parts.items():
                    stats.append(dict(情景=case, 利润保护=PROFIT[profit], 规则=weak,
                                      **fixed_summary(sample, period)))
            print(case, profit, len(pivot["trades"]), flush=True)
    write_csv(OUT / "固定买点.csv", stats)
    write_csv(OUT / "弱仓逐笔.csv", details)


def observations(data):
    """事后统计只针对已经完成退出、检查日仍未发出退出信号的持仓。"""
    out = []
    fixed = read(OUT / "弱仓逐笔.csv")
    for profit in PROFIT:
        pivot = replay(data, profit, "off", {})
        buckets = defaultdict(list)
        for tr in pivot["trades"]:
            q = data[0].tapes[tr["code"]]
            i = IDX[tr["entry"]]
            high, n = 0., 0
            for t in range(i, IDX[tr["trigger"]]):
                if not q.close[t]:
                    continue
                n += 1
                high = max(high, q.close[t])
                if n not in (3, 5, 7, 10):
                    continue
                factor = (1 - .0013) / (1 + .0008)
                if high * factor <= q.opening[i] + 1e-10:
                    state = "从未收盘盈利"
                elif q.close[t] * factor <= q.opening[i] + 1e-10:
                    state = "曾盈利现回落"
                else:
                    state = "当前收盘盈利"
                buckets[n, state].append(tr)
                if n == 10:
                    break
        for (n, state), trades in sorted(buckets.items()):
            if state == "从未收盘盈利":
                affected = [r for r in fixed if r["情景"] == "全期" and r["利润保护"] == PROFIT[profit]
                            and r["规则"] == "d" + str(n)]
                assert {(r["股票"], r["买入日"]) for r in affected} == {(r["code"], r["entry"]) for r in trades}
            loss = sum(r["pnl"] < 0 for r in trades)
            out.append(dict(利润保护=PROFIT[profit], 第几个收盘=n, 当时状态=state,
                            笔数=len(trades), 最终亏损=loss, 最终亏损比例=round(loss*100 / len(trades), 3),
                            最终亏八以上=sum(r["pct"] <= -8 for r in trades),
                            最终平均收益=round(fmean(r["pct"] for r in trades), 4),
                            最终中位收益=round(median(r["pct"] for r in trades), 4)))
    write_csv(OUT / "收盘观察.csv", out)


def bootstrap():
    rows = read(OUT / "逐日净值.csv")
    navs = {key: [float(r[key]) for r in rows] for key in rows[0] if key != "日期"}
    samples, n, draws = [], len(rows), 3000
    for key in ("base_off", "partial_off", "half_off", "half_d5", "half_d5trim", "half_d10",
                "half_d5A", "half_d5early"):
        target = "base_off" if key.endswith("_off") else "half_off"
        values = navs[key]
        ratios = [v / p for v, p in zip(values, [1e6] + values[:-1], strict=True)]
        for width in (20, 60):
            ci = resample_pair(log_path(values, 1e6), log_path(navs[target], 1e6), width, draws)
            # 在同一段内取同样的日序列，区块之间不重新发出任何交易决策。
            rng = Random(70419 + width)
            mdds = []
            for _ in range(draws):
                value = peak = 1.
                dd = 0.
                for j in range(0, n+1, width):
                    start = rng.randrange(n)
                    for k in range(min(n-j, width)):
                        value *= ratios[(start+k) % n]
                        if value > peak:
                            peak = value
                        elif 1-value/peak > dd:
                            dd = 1-value/peak
                mdds.append(dd * 100)
            mdds.sort()
            samples.append(dict(组合=key, 对照=target, **ci, 回撤中位数=round(median(mdds), 4),
                                回撤百分之九十五分位=round(mdds[int(draws*.95)-1], 4),
                                回撤超十五次数=sum(dd > 15 for dd in mdds)))
    write_csv(OUT / "配对抽样.csv", samples)


def main():
    data = pk.research.prepare_strategy_data()
    grids(data)
    matched(data)
    observations(data)
    bootstrap()


if __name__ == "__main__":
    main()
