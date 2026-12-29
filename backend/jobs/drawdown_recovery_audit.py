"""补充离线复核。沿用回撤研究的信号、成交与持仓，每个起点重新计算整条路径。"""
from collections import Counter, defaultdict
from itertools import groupby
from statistics import fmean, median

from jobs import drawdown_recovery_study as study
from jobs.filter_history import BULL, DAYS, END, IDX, LONG, read, write_csv
from strategy_lab.allocation import value
from strategy_lab.signals import band

OUT = study.OUT
RULES = ("old", "ramp", "stairs", "market")
ACCOUNTS = (("base", "top6"), ("sparse", "top6"), ("base", "two3"), ("base", "ref"))
TIMING = {
    "按时": {},
    "仅预算上调晚一日": {"late_raise": True},
    "仅买入晚一日": {"delay": 2},
    "仅减仓晚一日": {"extra": 1},
    # 回放器的整笔退出等待 lag，部分减仓等待 lag + extra。两者都从次日开盘起算。
    "仅整笔退出晚一日": {"lag": 1, "extra": -1},
    "卖出晚一日": {"lag": 1},
    "买卖晚一日": {"delay": 2, "lag": 1},
}


class LateRaise(study.Controller):
    """只延后预算比例的上调。按今日盘前权益折算金额，降档、暂停和风控照常。"""
    previous_fraction = None

    def budget(self, t, equity, peak):
        cap = super().budget(t, equity, peak)
        prior = self.previous_fraction
        # 暂停不计入比例序列，结束后仍按原计划重启。
        self.previous_fraction = cap / equity if cap else None
        if t >= self.activate and cap and prior is not None and self.previous_fraction > prior + 1e-12:
            self.limits[-1] = round(100 * prior, 4)
            return equity * prior
        return cap


def binding_limit(held, code, day, unit, single_risk, room):
    """单独复算压力上限，与成交引擎逐笔核对。先检查原持仓是否已用尽两股额度。"""
    loss = 1 - (1 - band(code, day)) ** 3
    worst = sorted((value(p) * (1 - (1 - band(k, day)) ** 3)
                    for k, p in held.items()), reverse=True)
    if sum(worst[:2]) >= room:
        return 0., "两股"
    caps = {
        "均分": unit,
        "单股": single_risk / loss,
        "两股": (room - max(worst, default=0.)) / loss,
        "全仓": room / .08 - sum(map(value, held.values())),
    }
    key = min(caps, key=caps.get)
    return max(0., caps[key]), key


class Audit(study.Controller):
    """只记录进入定额环节的候选。返回原金额与原拒绝原因，成交仍由原引擎决定。"""

    def budget(self, t, equity, peak):
        cap = super().budget(t, equity, peak)
        group = self.stream[t-1]["break"] if t > IDX[LONG] else []
        self.records.append(dict(日期=DAYS[t], 昨日回撤=round(self.dd, 8),
            昨日指数强=BULL[t-1], 昨日市场=self.market[t-1], 预算=round(100 * cap / equity, 5),
            风险余量元=round(self.room, 2), 本金线更高=peak >= 1.1*self.capital and self.capital > .87*peak,
            信号=len(group), 进入定额=0, 暂停拦截=0, 其他过滤=0, 两股拒绝=0, 全仓拒绝=0,
            两股不足手=0, 全仓不足手=0, 其他不足手=0, 总预算不足=0,
            均分成交=0, 单股成交=0, 两股成交=0, 全仓成交=0, 压力导致不足手=0, 压力实减手数=0))
        return cap

    def target(self, e, held, unit, limit, equity):
        amount, reason = super().target(e, held, unit, limit, equity)
        row = self.records[-1]
        row["进入定额"] += 1
        if reason in ("risk", "sat_full", "paused"):
            row["暂停拦截" if reason == "paused" else "其他过滤"] += 1
        else:
            expected, key = binding_limit(held, e.code, DAYS[e.day], unit,
                                          equity * self.rule.shock, self.room)
            assert abs(expected - amount) < 1e-6 and (reason == "headroom") == (expected == 0)
            price = self.ctx.tapes[e.code].raw_open[self.t]
            lots = int(amount / price / 100)
            minimum = 2 if e.code.startswith("sh68") else 1
            unbounded = min(unit, equity * self.rule.shock / (1 - (1 - band(e.code, DAYS[e.day])) ** 3))
            before = int(unbounded / price / 100)
            if reason:
                row[key + "拒绝"] += 1
            elif lots < minimum:
                row[(key if key in ("两股", "全仓") else "其他") + "不足手"] += 1
                row["压力导致不足手"] += before >= minimum
            elif sum(map(value, held.values())) + price * (lots * 100) > limit:
                row["总预算不足"] += 1
            else:
                row[key + "成交"] += 1
                row["压力实减手数"] += before > lots
        return amount, reason


DAY_TYPES = ("暂停", "没有信号", "未进定额", "有开仓", "压力限制未开", "其他未开")


def day_type(row):
    if not row["预算"]:
        return "暂停"
    if not row["信号"]:
        return "没有信号"
    if not row["进入定额"]:
        return "未进定额"
    if row["开仓"]:
        return "有开仓"
    if any(row[k] for k in ("两股拒绝", "全仓拒绝", "两股不足手", "全仓不足手")):
        return "压力限制未开"
    return "其他未开"


RESULTS = ("暂停拦截", "其他过滤", "两股拒绝", "全仓拒绝", "两股不足手", "全仓不足手",
           "其他不足手", "总预算不足", "均分成交", "单股成交", "两股成交", "全仓成交")
COUNTS = ("信号", "进入定额", *RESULTS, "开仓", "压力导致不足手", "压力实减手数")


def low(d):
    return d["昨日回撤"] >= 6 and d["收盘仓位"] < 10


def diagnose(data, inputs, market, past):
    daily, summary = [], []
    for book, ex in ACCOUNTS:
        for k in RULES:
            c = Audit(data, study.ALL[k], market, {}, False)
            r = study.previous.replay(data, inputs, market, book, ex, start=LONG, controller=c)
            check(r, past[book, ex, k, "2020起"])
            fills = Counter(day for _, day in r["entries"])
            label = dict(底仓=book, 卖法=ex, 方案=k)
            for d, p in zip(c.records, r["curve"], strict=True):
                assert d["日期"] == p["day"] and d["信号"] >= d["进入定额"]
                d.update(收盘权益=p["equity"], 收盘回撤=-p["dd"], 收盘仓位=p["exposure"], 开仓=fills[p["day"]])
                assert d["开仓"] == sum(d[col] for col in COUNTS if col.endswith("成交"))
                assert d["进入定额"] == sum(d[col] for col in RESULTS)
                d["当日情况"] = day_type(d)
                daily.append(dict(**label, **d))
            down = [d for d in c.records if d["昨日回撤"] >= 6]
            longest = max((list(g) for flag, g in groupby(c.records, low) if flag), key=len, default=[])
            for scope, part in (("全部", c.records), ("前收回撤至少6%", down),
                                ("前收回撤至少10%", [d for d in down if d["昨日回撤"] >= 10]),
                                ("前收回撤至少6%且收盘仓位不足10%", [d for d in down if low(d)]),
                                ("最长连续低仓回撤段", longest),
                                ("2025年", [d for d in c.records if d["日期"][:4] == "2025"])):
                if not part:
                    continue
                counts = Counter(d["当日情况"] for d in part)
                assert sum(counts[t] for t in DAY_TYPES) == len(part)
                summary.append(dict(**label, 范围=scope, 天数=len(part), 首日=part[0]["日期"], 末日=part[-1]["日期"],
                    平均仓位=round(fmean(d["收盘仓位"] for d in part), 4),
                    平均风险余量元=round(fmean(d["风险余量元"] for d in part), 2),
                    本金线更高日=sum(d["本金线更高"] for d in part),
                    指数弱无信号日=sum(not d["昨日指数强"] and d["当日情况"] == "没有信号" for d in part),
                    **{t+"日": counts[t] for t in DAY_TYPES},
                    **{col+"笔": sum(d[col] for d in part) for col in COUNTS}))
    write_csv(OUT / "低仓归因.csv", summary)
    write_csv(OUT / "低仓逐日.csv", daily)


def check(r, past):
    for field, key in (("期末权益", "end"), ("累计收益", "total"), ("最大回撤", "dd"), ("压力回撤", "shock")):
        assert r[key] == float(past[field]), (field, r[key], past)
    assert len(r["entries"]) == int(past["开仓"])


def exposure_wait(curve, days=5):
    """事后统计连续达标的最后一个收盘，未达标留空。"""
    streak = 0
    for i, x in enumerate(curve, 1):
        streak = streak + 1 if x["exposure"] >= 10 else 0
        if streak >= days:
            return i
    return None


def matched(data, inputs, market):
    """从原规则已经发生的回撤出发。和全程换规则、从现金重启分开报告。"""
    rows = []
    past = {(x["底仓"], x["卖法"], x["方案"], x["切换条件"]): x
            for x in read(OUT / "相同持仓开始恢复.csv")}
    for book, ex in ACCOUNTS:
        old = study.replay(data, inputs, market, book, ex, "old", start=LONG)
        for event, t in study.interventions(old["curve"]):
            i = t - IDX[LONG]
            if not 0 < i < len(old["curve"]):
                continue
            before = old["curve"][i-1]
            if before["dd"] > -6:
                continue
            for k in RULES:
                for cls in (study.Controller, LateRaise):
                    c = cls(data, study.ALL[k], market, {}, False, activate=t)
                    r = study.previous.replay(data, inputs, market, book, ex, start=LONG, controller=c)
                    assert old["curve"][:i] == r["curve"][:i]
                    assert {e for e in r["entries"] if e[1] < DAYS[t]} == {
                        e for e in old["entries"] if e[1] < DAYS[t]}
                    part = r["curve"][i:]
                    ret = study.h.rate(r["end"], before["equity"])
                    ref = past[book, ex, k, event]
                    if cls is study.Controller:
                        assert ret == float(ref["切换后收益"])
                    rows.append(dict(底仓=book, 卖法=ex, 切换条件=event, 开始=DAYS[t], 方案=k,
                        执行="按时" if cls is study.Controller else "仅预算上调晚一日",
                        原权益=before["equity"], 保留峰值=before["peak"], 切换前回撤=-before["dd"],
                        切换后收益=ret, 比按时点=round(ret - float(ref["切换后收益"]), 5),
                        最深回撤=-min(p["dd"] for p in part),
                        首次仓位达一成日数=exposure_wait(part, 1), 连续五日仓位达一成日数=exposure_wait(part),
                        回到六点以内日数=next((j for j, p in enumerate(part, 1) if p["dd"] > -6), None),
                        前六十日平均仓位=round(fmean(p["exposure"] for p in part[:60]), 4),
                        前六十日收益=study.h.rate(part[59]["equity"], before["equity"]) if len(part) >= 60 else None,
                        切换后平均仓位=round(fmean(p["exposure"] for p in part), 4)))
    write_csv(OUT / "同起点恢复速度.csv", rows)


def paired_summary(rows):
    groups = defaultdict(list)
    for x in rows:
        groups[x["窗口"], x["底仓"], x["卖法"], x["方案"], x["执行"]].append(x)
    for (window, book, ex, k, case), group in groups.items():
        diffs = [x["相对按时点"] for x in group]
        old = [x["相对同执行原规则点"] for x in group]
        yield dict(窗口=window, 底仓=book, 卖法=ex, 方案=k, 执行=case, 起点数=len(group),
            比按时好=sum(d > 0 for d in diffs), 同按时=diffs.count(0), 比按时差=sum(d < 0 for d in diffs),
            相对按时收益差中位点=round(median(diffs), 5),
            相对按时回撤变化中位点=round(median(x["比按时回撤变化点"] for x in group), 5),
            比按时回撤扩大=sum(x["比按时回撤变化点"] > 0 for x in group),
            相对按时最小点=min(diffs), 对应开始=group[diffs.index(min(diffs))]["开始"],
            相对按时最大点=max(diffs), 比同执行原规则好=sum(d > 0 for d in old),
            同原规则=old.count(0), 比同执行原规则差=sum(d < 0 for d in old),
            同执行收益回撤均改善=sum(x["相对同执行原规则点"] > 0 and x["比同执行原规则回撤变化点"] < 0 for x in group),
            最大回撤=max(x["最大回撤"] for x in group), 压力回撤=max(x["压力回撤"] for x in group))


def timing(data, inputs, market, past):
    rows, locked = [], []
    recent = next(d for d in DAYS if d >= study.h.pk.START)
    windows = [(name, cfg["start"], cfg.get("end", END)) for name, cfg in study.month_plan()
               if name in ("月起同终点", "月起两年")]
    windows.extend(item for item in study.previous.windows() if item[0] == "完整自然年")
    control = [("月起同终点", start, END) for start in (LONG, recent)]
    assert all(item in windows for item in control)
    for book, ex in ACCOUNTS:
        for window, start, end in windows if ex == study.TOP else control:
            punctual = {}
            for case, opts in TIMING.items():
                cfg = {key: val for key, val in opts.items() if key != "late_raise"}
                cls = LateRaise if opts.get("late_raise") else study.Controller
                for k in RULES:
                    # 同一执行方式下，没有进入降档的路径在四种方案间完全相同。
                    if k != "old" and original["dd"] < 5.99999:
                        r = original
                    else:
                        c = cls(data, study.ALL[k], market, cfg, False)
                        r = study.previous.replay(data, inputs, market, book, ex, start=start, end=end,
                                                  controller=c, **cfg)
                    if k == "old":
                        original = r
                    if case == "按时":
                        punctual[k] = r
                    if (window == "月起同终点" and start in (LONG, recent) and
                            case in ("按时", "仅减仓晚一日", "卖出晚一日", "买卖晚一日")):
                        ref = ("2020起" if start == LONG else "全期") if case == "按时" else (
                            "长样本·" if start == LONG else "") + case
                        check(r, past[book, ex, k, ref])
                    curve = r["curve"]
                    if r["blocked"]:
                        events = {d: event for d, event, _ in r["risk_log"]}
                        locked.extend(dict(窗口=window, 底仓=book, 卖法=ex, 方案=k, 开始=curve[0]["day"],
                            执行=case, 日期=p["day"], 权益=p["equity"], 峰值=p["peak"], 回撤=-p["dd"],
                            开仓预算元=p["cap"], 风险余量元=p["room"], 仓位=p["exposure"],
                            暂停=p["paused"], 风控事件=events.get(p["day"], "")) for p in curve)
                    rows.append(dict(窗口=window, 底仓=book, 卖法=ex, 方案=k, 开始=curve[0]["day"], 结束=end, 执行=case,
                        累计收益=r["total"], 最大回撤=r["dd"], 压力回撤=r["shock"],
                        相对按时点=round(r["total"] - punctual[k]["total"], 5),
                        比按时回撤变化点=round(r["dd"] - punctual[k]["dd"], 5),
                        相对同执行原规则点=round(r["total"] - original["total"], 5),
                        比同执行原规则回撤变化点=round(r["dd"] - original["dd"], 5),
                        回撤六点天数=sum(x["dd"] <= -6 for x in curve),
                        平均仓位=round(fmean(x["exposure"] for x in curve), 4),
                        开仓=len(r["entries"]), 永久停开仓=r["blocked"]))
        print("执行对照", book, ex, flush=True)
    write_csv(OUT / "执行对照.csv", rows)
    write_csv(OUT / "执行汇总.csv", list(paired_summary([x for x in rows if x["卖法"] == study.TOP])))
    write_csv(OUT / "永久停开仓路径.csv", locked)


class OmitMarketRaise(study.Controller):
    """取消单日上调。仍观察当天市场，次日按完整历史独立决策。"""
    omit = None

    def budget(self, t, equity, peak):
        amount = super().budget(t, equity, peak)
        if t == self.omit:
            assert self.limits[-1] == 50.
            self.limits[-1] = 37.5
            return .375 * equity
        return amount


def market_sensitivity(data, inputs, market):
    # 市场方案长样本极端分化后的诊断。全部上调日都做，不按事后损益筛选日期。
    rows, intervals = [], []
    for book in study.PRIMARY:
        old = study.replay(data, inputs, market, book, study.TOP, "old", start=LONG)
        trial = study.replay(data, inputs, market, book, study.TOP, "market", start=LONG, trace=True)
        intervals.extend(study.h.robust(book, "market", old, trial))
        for i, x in enumerate(trial["records"]):
            if x["预算"] != 50.:
                continue
            c = OmitMarketRaise(data, study.ALL["market"], market, {}, False)
            c.omit = IDX[x["日期"]]
            r = study.previous.replay(data, inputs, market, book, study.TOP, start=LONG, controller=c)
            assert r["curve"][:i] == trial["curve"][:i]
            rows.append(dict(底仓=book, 取消上调日=x["日期"], 当日开仓=x["开仓"],
                完整方案收益=trial["total"], 取消后收益=r["total"], 取消后最大回撤=r["dd"],
                相对完整方案点=round(r["total"]-trial["total"], 5),
                相对原规则点=round(r["total"]-old["total"], 5),
                取消后回撤六点天数=sum(p["dd"] <= -6 for p in r["curve"]),
                首次暂停=next((d for d, reason, _ in r["risk_log"] if reason == "回撤10%暂停"), "")))
    write_csv(OUT / "逐日撤销市场上调.csv", rows)
    write_csv(OUT / "市场方案区块重采样.csv", intervals)


def main():
    past = {(x["底仓"], x["卖法"], x["方案"], x["情景"]): x for x in read(OUT / "账户对照.csv")}
    market = study.get_market()
    data = study.h.pk.research.prepare_strategy_data()
    inputs = study.h.prev.Inputs(data)
    diagnose(data, inputs, market, past)
    print("逐笔定额复核完成", flush=True)
    matched(data, inputs, market)
    market_sensitivity(data, inputs, market)
    timing(data, inputs, market, past)


if __name__ == "__main__":
    main()
