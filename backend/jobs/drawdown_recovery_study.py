"""离线研究回撤后的开仓预算。只读历史缓存，不连接交易、推送或模拟任务。"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from math import floor, log
from random import Random
from statistics import fmean, median

from jobs import account_link_study as previous
from jobs import harvest_study as h
from jobs.filter_history import BASE, DAYS, IDX, BULL, END, LONG, read, write_csv
from strategy_lab.allocation import value
from strategy_lab.signals import band

OUT = BASE / "drawdown_recovery_study"
PRIMARY = ("base", "sparse")
TOP = "top6"
STRONG = previous.REGIMES[0]


@dataclass(frozen=True)
class Rule:
    name: str
    mode: str
    confirm: int = 2
    step: float = 1.
    ramp: int = 5
    minimum: float = .125
    gap: float = .02
    splits: int = 0


RULES = {
    "old": Rule("原预算", "old"),
    "ramp": Rule("脱离6%后分档恢复", "ramp"),
    "stairs": Rule("净值回升分档恢复", "stairs"),
    "market": Rule("市场确认后恢复至50%", "market"),
    "joint": Rule("净值回升且市场确认", "joint"),
    "reserve": Rule("深回撤先保留风险额度", "reserve"),
    "early": Rule("回撤3%起提前收缩", "early"),
    "defend": Rule("保留额度加双确认", "defend"),
    # 以下两项是诊断。保留原最高净值、暂停、锁仓和本金约束。
    "full": Rule("取消预算减半", "full"),
    "room": Rule("深回撤双强时缩小跳空余量", "room", gap=.01),
}
# 主验证和压力测试在看到结果前划定范围。
FOCUS = ("old", "ramp", "stairs", "market", "joint", "reserve", "defend")
STRESS = ("old", "ramp", "joint", "reserve", "defend")
DEEP = {
    "spread2": Rule("回撤10%后单股最多用一半余量", "spread", splits=2),
    "spread3": Rule("回撤10%后单股最多用三分之一余量", "spread", splits=3),
    "spread4": Rule("回撤10%后单股最多用四分之一余量", "spread", splits=4),
    "depth": Rule("回撤10%至13%之间缩小新单", "depth"),
}
ALL = {**RULES, **DEEP}
SCENARIOS = {**previous.SCENARIOS, "2020年7月起": {"start": "2020-07-01"},
             "2021年1月起": {"start": "2021-01-01"}}


def get_market():
    rows = read(previous.OUT / "市场状态.csv")
    market = {}
    for x in rows:
        i = IDX[x["日期"]]
        assert x["指数高于六十日线"] == str(BULL[i])
        assert x["市场"] == previous.classify(BULL[i], float(x["上涨占比五日均值"]))
        assert int(x["样本"]) > 1000
        market[i] = x["市场"]
    start = next(i for i, d in enumerate(DAYS) if d >= LONG)
    assert sorted(market) == list(range(start - 1, IDX[END] + 1))
    return market


class Recovery:
    """每天开盘前只消费到前一收盘为止的净值与市场状态。"""
    def __init__(self, rule):
        self.rule = rule
        self.depths = deque(maxlen=20)
        self.strong_days = 0
        self.since = None

    def update(self, dd, strong):
        rule = self.rule
        self.strong_days = self.strong_days + 1 if strong else 0
        confirmed = self.strong_days >= rule.confirm
        dd = round(dd, 10)
        if dd >= 6:
            self.since = 0
            self.depths.append(dd)
        else:
            self.depths.clear()
            if self.since is not None:
                self.since += 1
        gain = max(self.depths, default=dd) - dd
        step = min(3, floor((gain + 1e-10) / rule.step))
        mode = rule.mode
        if dd < 6:
            if mode == "ramp" and self.since is not None:
                return min(.75, .50 + .125 * ((self.since - 1) // rule.ramp))
            if mode == "early" and dd > 3:
                return .75 - (dd - 3) * .125
            return .75
        if mode == "full":
            return .75
        if mode in ("reserve", "defend"):
            fraction = .375 - (.375 - rule.minimum) * min(1., (dd - 6) / 4)
            if mode == "defend" and confirmed and step and dd < 10:
                fraction = min(.375, fraction + .125)
            return fraction
        if dd < 10:
            if mode == "stairs" or (mode == "joint" and confirmed):
                return .375 + .125 * step
            if mode == "market" and confirmed:
                return .5
        return .375


class Controller(h.pk.research.GuardController):
    def __init__(self, data, rule, market, config, trace, activate=0):
        ctx, core, picks, _, _ = data
        super().__init__(h.pk.RULES["bound75"], ctx, config.get("capital", 1e6),
                         core, picks, ("early",), h.pk.MODES["one"], config.get("delay", 1))
        self.recovery = Recovery(rule)
        self.market = market
        self.trace = trace
        self.activate = activate
        self.records = []
        self.changed = self.increased = self.released = 0
        self.first = ""
        self.t = None
        self.omit_open = None
        self.intervened = set()

    def budget(self, t, equity, peak):
        original = super().budget(t, equity, peak)
        self.t = t
        state = self.market[t - 1]
        dd = 100 * (1 - equity / peak)
        self.dd = dd
        target = self.recovery.update(dd, state == STRONG)
        r = self.recovery.rule
        amount = equity * target if original else 0.
        if t < self.activate:
            amount = original
        elif r.mode == "old":
            assert abs(amount - original) < 1e-6
            amount = original
        if not original:
            assert not amount
        if abs(amount - original) > 1e-6:
            self.changed += 1
            self.increased += amount > original
            self.limits[-1] = round(100 * target, 4)
        before = self.room
        if (t >= self.activate and r.mode == "room" and original and dd >= 10 - 1e-10
                and self.recovery.strong_days >= r.confirm):
            line = max((.85 + r.gap) * peak, self.capital if peak / self.capital >= 1.1 else 0.)
            self.room = max(0., equity - line)
            self.released += self.room > before + 1e-6
        if not self.first and (abs(amount - original) > 1e-6 or self.room > before + 1e-6):
            self.first = DAYS[t]
        if self.trace:
            self.records.append(dict(日期=DAYS[t], 昨日市场=state, 昨日回撤=round(dd, 6),
                原预算=round(100 * original / equity, 4), 预算=round(100 * amount / equity, 4),
                风险余量元=round(self.room, 2), 组合压力可容仓位=round(100 * self.room / .08 / equity, 4),
                有效候选=0, 额度拒绝=0, 额度缩量=0, 不足手数=0, 预算不足=0, 其他限制=0))
        return amount

    def target(self, e, held, unit, limit, equity):
        r = self.recovery.rule
        if self.dd >= 10 - 1e-10 and self.t >= self.activate and self.t != self.omit_open:
            if r.mode == "spread":
                loss = 1 - (1 - band(e.code, DAYS[e.day])) ** 3
                if unit > self.room / (r.splits * loss):
                    self.intervened.add(self.t)
                unit = min(unit, self.room / (r.splits * loss))
            elif r.mode == "depth":
                unit *= min(1., max(1/3, (13 - self.dd) / 3))
        amount, reason = super().target(e, held, unit, limit, equity)
        if self.trace:
            day = self.records[-1]
            day["有效候选"] += 1
            if reason:
                day["额度拒绝" if reason == "headroom" else "其他限制"] += 1
            else:
                price = self.ctx.tapes[e.code].raw_open[self.t]
                qty = int(amount / price / 100) * 100
                if qty < (200 if e.code.startswith("sh68") else 100):
                    day["不足手数"] += 1
                elif sum(value(p) for p in held.values()) + qty * price > limit:
                    day["预算不足"] += 1
                # 对比同一时刻只保留单股压力限额时的金额，区分风险余量缩量。
                ideal = min(unit, equity * self.rule.shock /
                            (1 - (1 - band(e.code, DAYS[e.day])) ** 3))
                if reason == "" and amount + 1e-6 < ideal * self.decisions[e.day, e.code][1]:
                    day["额度缩量"] += 1
        return amount, reason


def replay(data, inputs, market, book, exit_key, k, *, trace=False, rule=None, activate=0,
           omit_open=None, **cfg):
    c = Controller(data, rule or ALL[k], market, cfg, trace, activate)
    c.omit_open = omit_open
    r = previous.replay(data, inputs, market, book, exit_key, controller=c, **cfg)
    r.update(changed=c.changed, increased=c.increased, released=c.released,
             first=c.first, records=c.records, intervened=c.intervened)
    if trace:
        counts = Counter(x["买入日"] for x in r["trades"])
        for row, point in zip(c.records, r["curve"], strict=True):
            assert row["日期"] == point["day"]
            row.update(收盘权益=point["equity"], 收盘回撤=-point["dd"], 实际仓位=point["exposure"],
                       开仓=counts[point["day"]])
    return r


def drawdown_spells(curve, threshold):
    """以第一次达到阈值开始，回到 6% 以内计恢复。期末未恢复只记已观察天数。"""
    start = None
    for i, p in enumerate(curve):
        if start is None and p["dd"] <= -threshold:
            start = i
        if start is not None and p["dd"] > -6:
            yield start, i
            start = None
    if start is not None:
        yield start, len(curve)


def metrics(book, ex, k, case, r, old):
    curve = r["curve"]
    troughs = list(drawdown_spells(curve, 10))
    closed = [x for x in r["trades"] if x["退出日"]]
    first_diff = next((x["day"] for x, y in zip(curve, old["curve"], strict=True)
                       if x["equity"] != y["equity"]), "")
    deep = [p for p in curve if p["dd"] <= -6]
    return dict(底仓=book, 卖法=ex, 方案=k, 情景=case,
        开始=curve[0]["day"], 结束=curve[-1]["day"], 累计收益=r["total"],
        相对原预算点=round(r["total"] - old["total"], 5),
        收益差元=round(r["end"] - old["end"], 2), 最大回撤=r["dd"],
        回撤变化点=round(r["dd"] - old["dd"], 5), 压力回撤=r["shock"],
        最低相对本金=r["floor"], 期末权益=r["end"],
        日均仓位=round(fmean(x["exposure"] for x in curve), 4),
        回撤六点期间仓位=round(fmean(x["exposure"] for x in deep), 4) if deep else None,
        回撤六点天数=len(deep), 比原少六点天数=sum(x["dd"] <= -6 for x in old["curve"]) - len(deep),
        最长六点天数=previous.longest(x["dd"] <= -6 for x in curve),
        未回前高最长=previous.longest(x["dd"] < 0 for x in curve),
        低仓深回撤日=sum(p["exposure"] < 10 for p in deep),
        回撤十点天数=sum(x["dd"] <= -10 for x in curve),
        首次十点=curve[troughs[0][0]]["day"] if troughs else "",
        十点回到六点天数=(troughs[0][1] - troughs[0][0]
                          if troughs and troughs[0][1] < len(curve) else None),
        末次十点仍未恢复=bool(troughs and troughs[-1][1] == len(curve)),
        首次调预算=r["first"], 首次权益改变=first_diff, 变更预算日=r["changed"],
        增加预算日=r["increased"], 释放余量日=r["released"], 暂停日=sum(p["paused"] for p in curve),
        永久停开仓=r["blocked"], 开仓=len(r["entries"]), 已平=len(closed),
        相比原新增=len(r["entries"] - old["entries"]), 相比原缺席=len(old["entries"] - r["entries"]),
        赚二十=sum(x["净收益"] >= 20 for x in closed), 亏八=sum(x["净收益"] <= -8 for x in closed),
        卖出决定日=len(r["sales"]), 提醒日=len(r["alerts"]), 风控记录=" / ".join(
            f"{day} {event}" for day, event, _ in r["risk_log"]))


def prior_check(row, past):
    for field in ("期末权益", "最大回撤", "压力回撤", "开仓", "卖出决定日", "提醒日"):
        assert float(row[field]) == float(past[field]), (row, field, past[field])


def month_plan():
    months = sorted({d[:7] for d in DAYS if d >= LONG})
    for start, bound in zip(months, months[24:]):
        d = next(x for x in DAYS if x[:7] == start)
        end = max(x for x in DAYS if x < bound)
        for case, cfg in (("月起两年", dict(end=end)), ("月起同终点", {}),
                          ("月起同终点双费", dict(costs=2)), ("月起同终点晚卖", dict(lag=1))):
            yield case, dict(start=d, **cfg)


def summarize(rows):
    parts = defaultdict(list)
    for x in rows:
        parts[x["底仓"], x["卖法"], x["方案"], x["情景"]].append(x)
    for (book, ex, k, case), group in parts.items():
        diffs = [x["相对原预算点"] for x in group]
        changed = [x for x in group if x["首次权益改变"]]
        yield dict(底仓=book, 卖法=ex, 方案=k, 情景=case, 总数=len(group),
            影响权益=len(changed), 跑赢=sum(x > 0 for x in diffs), 持平=diffs.count(0),
            落后=sum(x < 0 for x in diffs), 差值中位数=median(diffs),
            变化组中位数=median(x["相对原预算点"] for x in changed) if changed else None,
            变化组回撤降低=sum(x["回撤变化点"] < 0 for x in changed),
            变化组更快脱离六点=sum(x["比原少六点天数"] > 0 for x in changed),
            收益回撤都改善=sum(x["相对原预算点"] > 0 and x["回撤变化点"] < 0 for x in changed),
            最差变化=min(diffs), 最差开始=group[diffs.index(min(diffs))]["开始"], 最好变化=max(diffs),
            最大回撤=max(x["最大回撤"] for x in group), 超过十五=sum(x["最大回撤"] > 15 for x in group),
            最大压力回撤=max(x["压力回撤"] for x in group), 压力超标=sum(x["压力回撤"] > 15 for x in group))


def windows(data, inputs, market):
    past = {(x["底仓"], x["窗口"], x["开始"]): x
            for x in read(previous.OUT / "按月起跑.csv") if x["方案"] == TOP}
    rows = []
    for case, cfg in month_plan():
        for book in PRIMARY:
            keys = STRESS if case.endswith(("双费", "晚卖")) else FOCUS
            # 首轮后补充提前降仓和净值分档两组的压力测试。
            for k in dict.fromkeys((*keys, "early", "stairs")):
                r = replay(data, inputs, market, book, TOP, k, **cfg)
                if k == "old":
                    old = r
                row = metrics(book, TOP, k, case, r, old)
                if k == "old":
                    prior_check(row, past[book, case, cfg["start"]])
                rows.append(row)
    write_csv(OUT / "按月起跑.csv", rows)
    write_csv(OUT / "按月汇总.csv", list(summarize(rows)))


def by_year(book, ex, k, case, r, old):
    for y in h.annual(book, k, old, r):
        part = [x for x in r["records"] if x["日期"][:4] == y["年份"]]
        yield dict(卖法=ex, 情景=case, **y,
            平均仓位=round(fmean(x["实际仓位"] for x in part), 4),
            最大回撤相对历史峰值=max(x["收盘回撤"] for x in part),
            平均预算=round(fmean(x["预算"] for x in part), 4),
            平均风险余量元=round(fmean(x["风险余量元"] for x in part), 2),
            压力限制更紧=sum(x["组合压力可容仓位"] < x["预算"] for x in part),
            深回撤低仓日=sum(x["实际仓位"] < 10 and x["收盘回撤"] >= 6 for x in part),
            **{col: sum(x[col] for x in part) for col in
               ("有效候选", "额度拒绝", "额度缩量", "预算不足", "不足手数", "其他限制", "开仓")})


def regimes(book, ex, k, case, r, old):
    pairs = defaultdict(list)
    left = right = 1e6
    for x, y in zip(r["records"], old["records"], strict=True):
        assert x["日期"] == y["日期"]
        rate = 10000 * log(x["收盘权益"] / left)
        delta = rate - 10000 * log(y["收盘权益"] / right)
        left, right = x["收盘权益"], y["收盘权益"]
        for scope in ("所有日期", "原预算回撤至少6%"):
            if scope == "所有日期" or y["昨日回撤"] >= 6:
                pairs[scope, x["昨日市场"]].append((rate, delta, x["实际仓位"], y["实际仓位"]))
    for (scope, state), group in pairs.items():
        a, b, c, d = map(fmean, zip(*group))
        yield dict(底仓=book, 卖法=ex, 方案=k, 情景=case, 日期范围=scope, 昨日市场=state,
                   天数=len(group), 日均对数收益基点=round(a, 5), 比原预算基点=round(b, 5),
                   日均仓位=round(c, 4), 原日均仓位=round(d, 4))


def run_cases(data, inputs, market):
    past = {(x["底仓"], x["方案"], x["情景"]): x for x in read(previous.OUT / "账户回放.csv")}
    nav = defaultdict(list)
    for x in read(previous.OUT / "收盘路径.csv"):
        nav[x["底仓"], x["方案"], x["情景"]].append((x["日期"], float(x["权益"])))
    rows, annual, env, samples = [], [], [], []
    for book in PRIMARY:
        for ex in (TOP, "ref", "two3"):
            for case, cfg in SCENARIOS.items():
                detail = case in ("全期", "2020起")
                for k in (*RULES, "spread3"):
                    r = replay(data, inputs, market, book, ex, k, trace=detail, **cfg)
                    if k == "old":
                        old = r
                    row = metrics(book, ex, k, case, r, old)
                    if k == "old" and case in previous.SCENARIOS:
                        prior_check(row, past[book, ex, case])
                        if (book, ex, case) in nav:
                            assert nav[book, ex, case] == [(x["day"], x["equity"]) for x in r["curve"]]
                    rows.append(row)
                    if detail:
                        annual.extend(by_year(book, ex, k, case, r, old))
                        env.extend(regimes(book, ex, k, case, r, old))
                        if (ex == TOP or (book == "base" and ex == "two3")) and k in (
                                "old", "stairs", "joint", "ramp", "early", "reserve", "market", "room", "spread3"):
                            samples.extend(dict(底仓=book, 卖法=ex, 方案=k, 情景=case, **x) for x in r["records"])
    write_csv(OUT / "账户对照.csv", rows)
    write_csv(OUT / "年度拆解.csv", annual)
    write_csv(OUT / "市场拆解.csv", env)
    write_csv(OUT / "逐日预算.csv", samples)


def interventions(curve):
    """起点在触发条件已发生后。每个时点单独重跑，原有账户的峰值和资金不重置。"""
    i0 = IDX[curve[0]["day"]]
    length = 0
    for i, x in enumerate(curve):
        length = length + 1 if x["dd"] <= -6 else 0
        if length == 60:
            yield "连续60日回撤至少6%后", i0 + i + 1
            break
    for i, x in enumerate(curve):
        if x["dd"] <= -10:
            yield "首次十点暂停结束后", i0 + i + 11
            break
    for year in (2024, 2025):
        yield f"{year}年初", next(i for i, d in enumerate(DAYS) if d >= f"{year}-01-01")


def matched(data, inputs, market):
    rows = []
    for book, ex in (("base", "two3"), ("base", TOP), ("sparse", TOP), ("base", "ref")):
        old = replay(data, inputs, market, book, ex, "old", start=LONG)
        original = old["curve"]
        for event, t in interventions(original):
            i = t - IDX[original[0]["day"]]
            if not 0 < i < len(original):
                continue
            before = original[i - 1]
            for k in ALL:
                r = old if k == "old" else replay(data, inputs, market, book, ex, k, start=LONG, activate=t)
                assert original[:i] == r["curve"][:i], (event, k)
                assert {x for x in r["entries"] if x[1] < DAYS[t]} == {
                    x for x in old["entries"] if x[1] < DAYS[t]}
                part = r["curve"][i:]
                # 收盘低于6%的首次日期，只有切换前仍在回撤期才计算。
                days = next((j + 1 for j, x in enumerate(part) if x["dd"] > -6), None)
                rows.append(dict(底仓=book, 卖法=ex, 切换条件=event, 方案=k, 开始=DAYS[t],
                    原权益=before["equity"], 保留峰值=before["peak"], 切换前回撤=-before["dd"],
                    切换后收益=h.rate(r["end"], before["equity"]),
                    较原预算多赚点=round(100 * (r["end"] - old["end"]) / before["equity"], 5),
                    长样本累计收益=r["total"], 最大回撤=r["dd"], 压力回撤=r["shock"],
                    切换后最深回撤=-min(x["dd"] for x in part), 切换后回到六点天数=days if before["dd"] <= -6 else None,
                    切换后回撤六点天数=sum(x["dd"] <= -6 for x in part),
                    切换后平均仓位=round(fmean(x["exposure"] for x in part), 4),
                    切换后开仓=sum(x[1] >= DAYS[t] for x in r["entries"]),
                    首次权益差异=next((x["day"] for x, y in zip(part, original[i:], strict=True)
                                       if x["equity"] != y["equity"]), "")))
    write_csv(OUT / "相同持仓开始恢复.csv", rows)


def deep_cases(data, inputs, market):
    """事后诊断。只改深回撤时新单大小，未到阈值可逐日复用原回放。"""
    out = []
    for book, ex in (("base", TOP), ("sparse", TOP), ("base", "two3"), ("base", "ref")):
        for case, cfg in month_plan():
            if case == "月起两年":
                continue
            old = replay(data, inputs, market, book, ex, "old", **cfg)
            hit = old["dd"] >= 9.99999
            for k, rule in DEEP.items():
                r = replay(data, inputs, market, book, ex, k, rule=rule, **cfg) if hit else old
                row = metrics(book, ex, k, case, r, old)
                row.update(重跑=hit, 原累计收益=old["total"], 原最大回撤=old["dd"],
                           原回撤十点日=sum(x["dd"] <= -10 for x in old["curve"]))
                if row["首次权益改变"]:
                    assert row["首次权益改变"] > row["首次十点"]
                out.append(row)
    write_csv(OUT / "深回撤单笔手数.csv", out)
    write_csv(OUT / "深回撤比较.csv", list(summarize(out)))


def missed_scenarios(start, repeats=50):
    # 同一编号下所有账户错过相同的交易日，只延后卖出，不顺延所有新买点。
    days = [i for i, d in enumerate(DAYS) if d >= start]
    for seed in range(repeats):
        yield seed, frozenset(Random(21913 + seed).sample(days, round(len(days) / 10)))


def execution(data, inputs, market):
    rows = []
    for case, cfg in (("全期", {}), ("2020起", {"start": LONG})):
        for book in PRIMARY:
            punctual = {k: replay(data, inputs, market, book, TOP, k, **cfg)
                        for k in ("old", "stairs", "joint", "reserve", "early", "spread3")}
            for seed, missed in missed_scenarios(cfg.get("start", h.pk.START)):
                for k, reference in punctual.items():
                    if k == "old" or k == "early" or old["dd"] >= 5.99999:
                        r = replay(data, inputs, market, book, TOP, k, missed_sell_opens=missed, **cfg)
                    else:
                        r = old
                    if k == "old":
                        old = r
                    rows.append(dict(底仓=book, 情景=case, 方案=k, 编号=seed, 错过开盘日数=len(missed),
                        累计收益=r["total"], 最大回撤=r["dd"], 压力回撤=r["shock"],
                        相对按时点=round(r["total"] - reference["total"], 5),
                        相对同样迟卖的原预算点=round(r["total"] - old["total"], 5),
                        回撤六点天数=sum(x["dd"] <= -6 for x in r["curve"])))
    write_csv(OUT / "偶尔错过卖出.csv", rows)


def uncertainty(data, inputs, market):
    out = []
    for book in PRIMARY:
        old = replay(data, inputs, market, book, TOP, "old", start=LONG)
        for k in ("old", "ramp", "stairs", "joint", "reserve", "early", "spread3"):
            r = old if k == "old" else replay(data, inputs, market, book, TOP, k, start=LONG)
            out.extend(h.robust(book, k, old, r))
    write_csv(OUT / "成对区块重采样.csv", out)


def leave_one_out(data, inputs, market):
    rows = []
    for book, ex in (("base", "two3"), ("base", TOP), ("sparse", TOP), ("base", "ref")):
        old = replay(data, inputs, market, book, ex, "old", start=LONG)
        trial = replay(data, inputs, market, book, ex, "spread3", start=LONG)
        for t in sorted(trial["intervened"]):
            r = replay(data, inputs, market, book, ex, "spread3", start=LONG, omit_open=t)
            assert r["curve"][:t-IDX[LONG]] == trial["curve"][:t-IDX[LONG]]
            def orders(run):
                return "、".join(f'{x["名称"]}{x["原股数"]}股' for x in run["trades"] if x["买入日"] == DAYS[t])
            rows.append(dict(底仓=book, 卖法=ex, 取消单股新限额日=DAYS[t],
                完整方案开仓=orders(trial), 取消后开仓=orders(r), 取消后收益=r["total"],
                较完整方案点=round(r["total"]-trial["total"], 5),
                较原预算点=round(r["total"]-old["total"], 5),
                最大回撤=r["dd"], 压力回撤=r["shock"]))
    write_csv(OUT / "单日取消限额.csv", rows)


def validate():
    """对逐日记录重算净值和回撤，并校验不同批次中共同的账户。"""
    cases = {(x["底仓"], x["卖法"], x["方案"], x["情景"]): x for x in read(OUT / "账户对照.csv")}
    paths = defaultdict(list)
    for x in read(OUT / "逐日预算.csv"):
        paths[x["底仓"], x["卖法"], x["方案"], x["情景"]].append(x)
    market = get_market()
    for key, seq in paths.items():
        peak = equity = 1e6
        worst = 0.
        for x in seq:
            assert x["昨日市场"] == market[IDX[x["日期"]] - 1]
            assert abs(100 * (1 - equity / peak) - float(x["昨日回撤"])) < .00001
            equity = float(x["收盘权益"])
            peak = max(peak, equity)
            worst = max(worst, 100 * (1 - equity / peak))
            assert 0 <= float(x["预算"]) <= 75
            if not float(x["原预算"]):
                assert not float(x["预算"])
        assert abs(worst - float(cases[key]["最大回撤"])) < .00002
        assert equity == float(cases[key]["期末权益"])
    for name in ("按月起跑", "深回撤单笔手数"):
        for x in read(OUT / (name + ".csv")):
            if x["情景"] == "月起同终点" and x["开始"] == LONG and x["方案"] in (*RULES, "spread3"):
                prior_check(x, cases[x["底仓"], x["卖法"], x["方案"], "2020起"])
    print("独立复算路径", len(paths), "日记录", sum(map(len, paths.values())), flush=True)


def main():
    OUT.mkdir(exist_ok=True)
    market = get_market()
    data = h.pk.research.prepare_strategy_data()
    inputs = h.prev.Inputs(data)
    for study in (run_cases, windows, matched, deep_cases, uncertainty, execution, leave_one_out):
        study(data, inputs, market)
        print(study.__name__, "完成", flush=True)
    validate()


if __name__ == "__main__":
    main()
