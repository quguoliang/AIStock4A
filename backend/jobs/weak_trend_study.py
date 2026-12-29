"""弱仓的量价、行业、相对强弱与支撑研究。仅消费冻结的研究数据。"""
from array import array
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import json
from random import Random
from statistics import fmean, median

from jobs import weak_position_study as prior
from jobs.filter_history import BASE, BENCH, CACHE, DAYS, END, IDX, read, series, write_csv
from strategy_lab.allocation import Context, changes, correlation
from strategy_lab.robustness import log_path, resample_pair

pk = prior.pk
OUT = BASE / "weak_trend_study"
FACTOR = (1 - .0013) / (1 + .0008)
EXIT = "弱势信号退出"
CUT = "2025-01-01"


def pct(x, y):
    return (x / y - 1) * 100


def rnd(x):
    return round(x, 4) if x is not None else None


@dataclass(frozen=True)
class Evidence:
    down: float | None       # 下跌日均量 / 截至信号日的20日均量
    volume: float
    relative: float          # 开盘到当前收盘，个股扣除指数涨幅，百分点
    gap: float               # 相对信号日及此前共10根日线最低价
    prior_gap: float | None
    industry: str | None
    corr: float | None
    sector_5d: float | None
    rank_drop: float | None  # 近5日涨幅排名下滑的百分位数
    sector_excess: float | None
    signal_gap: float
    support_state: str
    ma_state: str

    @property
    def fade(self):
        if self.sector_5d is None or self.rank_drop is None:
            return None
        return self.sector_5d < 0 and self.rank_drop >= 25

    @property
    def flags(self):
        return dict(vol=None if self.down is None else self.down >= 1.2,
                    fade=self.fade, rs=self.relative <= -3, floor=self.gap < 0)

    def confirm(self, *, volume=1.2, weak=3., drop=25.):
        price = self.gap < 0 or self.relative <= -weak
        flows = ((self.down is not None and self.down >= volume)
                 or (self.rank_drop is not None and self.sector_5d is not None
                     and self.rank_drop >= drop and self.sector_5d < 0))
        return price and flows


def bar_stats(tape, s, i, t):
    """价格为同一复权口径，成交量保留原始单位。有效日天数与卖出引擎一致。"""
    prior_days = []
    for j in range(s, -1, -1):
        if tape.volume[j]:
            prior_days.append(j)
            if len(prior_days) == 20:
                break
    if len(prior_days) < 20 or not tape.close[s] or not tape.close[t]:
        raise ValueError("量价窗口不完整")
    avg = fmean(tape.volume[j] for j in prior_days)
    floor = min(tape.low[j] for j in prior_days[:10])
    if not floor or not avg:
        raise ValueError("缺少支撑价格或基准成交量")
    valid = [j for j in range(i, t+1) if tape.close[j]]
    if any(tape.volume[j] <= 0 for j in valid):
        raise ValueError("有效收盘日缺量")
    # 延迟买入时，首个下跌日也以紧邻它的前一有效收盘为准。
    prev = next(j for j in range(i-1, s-1, -1) if tape.close[j])
    down = []
    for j in valid:
        if tape.close[j] < tape.close[prev]:
            down.append(tape.volume[j])
        prev = j
    return (fmean(down)/avg if down else None, fmean(tape.volume[j] for j in valid)/avg,
            pct(tape.close[t], floor), pct(tape.close[valid[-2]], floor) if len(valid)>1 else None)


def support_state(gaps):
    if gaps[-1] < 0:
        return "仍在下方"
    return "破位后收回" if min(gaps) < 0 else "未破位"


class Features:
    def __init__(self, data):
        self.tapes = data[0].tapes
        # 使用原研究的行业匹配口径，但不改变账户使用的 Context。
        catalog = json.loads((CACHE / "sw_close/catalog.json").read_text())
        if catalog["end"] != END:
            raise ValueError("行业指数与研究截至日期不一致")
        self.ctx = Context(BENCH, self.tapes, catalog["series"])
        for code, rows in series(set(self.tapes)):
            q = self.tapes[code]
            q.low = array("d", [0.]) * len(DAYS)
            q.volume = array("d", [0.]) * len(DAYS)
            for row in rows:
                j = IDX[row["date"]]
                if q.close[j] and q.close[j] != row["close"]:
                    raise ValueError("成交量与价格未对齐")
                q.low[j], q.volume[j] = row["low"], row["volume"]

    @lru_cache(maxsize=4096)
    def ranks(self, t):
        if t < 5:
            return {}
        values = sorted((pct(p[t], p[t-5]), k) for k, p in self.ctx.sectors.items()
                        if p[t] and p[t-5])
        if len(values) < 110:
            return {}
        return {k: (change, 100 * i / (len(values)-1))
                for i, (change, k) in enumerate(reversed(values))}

    @lru_cache(maxsize=4096)
    def get(self, code, s, i, t):
        if not 0 < s < i <= t:
            raise ValueError("信号、开盘和观察时间错序")
        q = self.tapes[code]
        down, volume, gap, prior_gap = bar_stats(q, s, i, t)
        relative = (pct(q.close[t], q.opening[i]) -
                    pct(BENCH[DAYS[t]]["close"], BENCH[DAYS[i]]["open"]))
        # 以信号前一日为止的相关性锁定代理。绝不按回撤后的走势重选行业。
        k = self.ctx.industry(code, s-1)
        corr = sec = slip = excess = None
        if k:
            p = self.ctx.sectors[k]
            corr = correlation(changes(q.close, s-1), changes(p, s-1))
            a, b = self.ranks(s), self.ranks(t)
            if k in a and k in b:
                sec, rank = b[k]
                slip = rank - a[k][1]
                excess = pct(q.close[t], q.close[s]) - pct(p[t], p[s])
        days = [j for j in range(i,t+1) if q.close[j]]
        signal = [pct(q.close[j], q.low[s]) for j in days]
        ma = [pct(q.close[j], q.ma20[j]) for j in days]
        return Evidence(down, volume, relative, gap, prior_gap, k, corr, sec, slip, excess,
                        signal[-1], support_state(signal), support_state(ma))


# 主假设要求不同类型的信息共同确认，不按回测结果筛选阈值。
@dataclass(frozen=True)
class Test:
    label: str
    key: str
    day: int = 5
    trim: bool = False

    def matches(self, e):
        if self.key == "all":
            return True
        if self.key in e.flags:
            return e.flags[self.key] is True
        if self.key == "two":
            return sum(v is True for v in e.flags.values()) >= 2
        if self.key == "persist":
            return e.gap < 0 and e.prior_gap is not None and e.prior_gap < 0
        if self.key == "weak_sector":
            return e.sector_excess is not None and e.sector_excess <= -3
        if self.key == "signal":
            return e.support_state == "仍在下方"
        if self.key == "ma":
            return e.ma_state == "仍在下方"
        if self.key in ("joint_signal","joint_ma"):
            return e.confirm() and RULES[self.key.removeprefix("joint_")].matches(e)
        if self.key == "thin":
            return e.down is not None and e.down < .8
        if self.key == "mild":
            return e.confirm(volume=1.1, weak=2., drop=20.)
        if self.key == "strict":
            return e.confirm(volume=1.3, weak=4., drop=30.)
        if self.key == "joint":
            return e.confirm()
        raise ValueError(self.key)


RULES = {
    "all": Test("全部弱仓退出", "all"),
    "vol": Test("下跌放量", "vol"),
    "fade": Test("同行业代理退潮", "fade"),
    "rs": Test("跑输沪深300", "rs"),
    "floor": Test("跌破十日低点", "floor"),
    "persist": Test("连续两次破位", "persist"),
    "weak_sector": Test("跑输行业代理", "weak_sector"),
    "two": Test("四项任意两项", "two"),
    "joint": Test("量或行业与价格共同确认", "joint"),
    "trim": Test("共同确认后减半", "joint", trim=True),
    "early": Test("第3日共同确认", "joint", day=3),
    "late": Test("第7日共同确认", "joint", day=7),
    "mild": Test("放宽共同确认", "mild"),
    "strict": Test("收紧共同确认", "strict"),
    # 在看到首轮固定样本后加入。单列结果，不能视作验证样本。
    "signal": Test("补测·信号日低点失守", "signal"),
    "ma": Test("补测·二十日线失守", "ma"),
    "thin": Test("补测·缩量下跌", "thin"),
    "joint_signal": Test("探索·共同确认且信号低点失守", "joint_signal"),
    "joint_signal_trim": Test("探索·共同确认且信号低点失守减半", "joint_signal", trim=True),
    "joint_ma": Test("探索·共同确认且二十日线失守", "joint_ma"),
    "joint_ma_trim": Test("探索·共同确认且二十日线失守减半", "joint_ma", trim=True),
}


class Watch:
    mode = "weak_trend"

    def __init__(self, features, test, costs=1.):
        self.features = features
        self.test = test
        self.factor = (1 - .0013*costs) / (1 + .0008*costs)
        self.events = {}

    def __call__(self, p, t, price, age, tape):
        reason = pk.POLICIES["half"](p, t, price, age, tape)
        if reason:
            return reason
        n = p.weak_seen = getattr(p, "weak_seen", 0) + 1
        p.had_profit = getattr(p, "had_profit", False) or price*self.factor > p.price+1e-10
        if n != self.test.day or p.had_profit:
            return ""
        x = self.features.get(p.event.code, p.event.day, p.entry, t)
        if not self.test.matches(x):
            return ""
        self.events[p.event.code, p.entry] = (t, p)
        if self.test.trim:
            if p.trim_day is not None or p.trim_at is not None:
                raise ValueError("未盈利时不应已有减半计划")
            p.trim_at = t
            return ""
        return EXIT


def outcome(op, closes, rebound=0., horizon=10):
    """观察日之后才计算的标签。只能用于事后归因，不能作为卖出条件。"""
    valid = 0
    for close in closes:
        if not close:
            continue
        valid += 1
        if close <= op*.92:
            return "先触止损"
        if close*FACTOR >= op * (1 + rebound/100):
            return "先修复"
        if valid == horizon:
            return "区间震荡"
    return "未满窗口"


def yn(x):
    return "缺数据" if x is None else "是" if x else "否"


def paths(q, s, i, t):
    # 画图和事后路径仅在固定买点信号已生成后调用。允许展示原仓退出后的走势。
    window = [j for j in range(i, len(DAYS)) if q.close[j]][:15]
    pre = [j for j in range(s, -1, -1) if q.volume[j]][:20]
    mean = fmean(q.volume[j] for j in pre)
    return [[DAYS[j], rnd(pct(q.close[j], q.opening[i])),
             rnd(pct(BENCH[DAYS[j]]["close"], BENCH[DAYS[i]]["open"])),
             rnd(q.volume[j]/mean), j > t] for j in window]


def fixed(data, features, base, day, *, earlier=False):
    """一笔持仓仅取一个固定观察点，复用原买点、原股数并重算次日可成交价格。"""
    end = "2021-12-31" if earlier else END
    source = "2020起" if earlier else "全期"
    test = Test("观察", "all", day=day)
    recall = {(x["股票"], x["买入日"]): x for x in read(prior.OUT/"弱仓逐笔.csv")
              if x["利润保护"] == "回吐退出" and x["情景"] == source and x["规则"] == f"d{day}"
              and x["原退出日"] <= end}
    rows, chart = [], []
    for tr in base["trades"]:
        code = tr["code"]
        q = data[0].tapes[code]
        s, i = IDX[tr["signal"]], IDX[tr["entry"]]
        pk.confirm(tr, pk.fixed_trade(q, tr, prior.respect_account(pk.POLICIES["half"], tr),end))
        policy = Watch(features, test)
        alt = pk.fixed_trade(q, tr, prior.respect_account(policy, tr),end)
        if not policy.events:
            pk.confirm(tr, alt)
            continue
        t, _ = policy.events[code, i]
        assert t < IDX[alt["退出日"]] <= IDX[tr["exit"]]
        e = features.get(code, s, i, t)
        old = recall.pop((code, tr["entry"]))
        diff = round(alt["盈亏"]-tr["pnl"], 2)
        assert (old["触发日"], old["弱仓成交日"], float(old["净改善"])) == (DAYS[t], alt["退出日"], diff)
        assert sum(bool(c) for c in q.close[i:t+1]) == day
        assert max(q.close[i:t+1])*FACTOR <= q.opening[i] + 1e-10
        net = pct(q.close[t] * FACTOR, q.opening[i])
        assert abs(net - float(old["触发收益"])) < .0001
        trim = Watch(features, Test("固定买点减半", "all", day=day, trim=True))
        reduced = pk.fixed_trade(q, tr, prior.respect_account(trim, tr),end)
        assert trim.events[code, i][0] == t and reduced["退出日"] == tr["exit"]
        early_trim = reduced["减半日"] == alt["退出日"]
        after = [v for v in q.close[t+1:IDX[end]+1] if v][:10]
        group = "2020–2021" if earlier else ("2022–2024" if DAYS[t] < CUT else "2025–2026")
        flags = e.flags
        row = dict(观察天数=day, 时段=group, 股票=code, 名称=old["名称"], 来源=old["来源"],
                   信号日=tr["signal"], 买入日=tr["entry"], 观察日=DAYS[t], 买入股数=tr["shares"],
                   观察净收益=rnd(net), 亏幅分组="不足3%" if net > -3 else "3%至不足5%" if net > -5 else "至少5%",
                   持有期量比=rnd(e.volume), 下跌日量比=rnd(e.down), 代理行业=e.industry,
                   事前相关系数=rnd(e.corr), 行业近五日涨幅=rnd(e.sector_5d), 行业名次下滑百分位=rnd(e.rank_drop),
                   超额对沪深300点=rnd(e.relative), 超额对行业点=rnd(e.sector_excess), 距支撑百分比=rnd(e.gap),
                   放量下跌=yn(flags["vol"]), 行业退潮=yn(flags["fade"]),
                   跑输指数=yn(flags["rs"]), 支撑破位=yn(flags["floor"]),
                   连续破位=yn(RULES["persist"].matches(e)),
                   信号日低点=e.support_state, 距信号低点百分比=rnd(e.signal_gap), 二十日线=e.ma_state,
                   跑输行业=yn(None if e.sector_excess is None else RULES["weak_sector"].matches(e)),
                   量能状态="无下跌日" if e.down is None else "缩量" if e.down < .8 else "放量" if e.down >= 1.2 else "常量",
                   已确认项数=sum(x is True for x in flags.values()),
                   联合确认=yn(e.confirm()), 两项或以上=yn(RULES["two"].matches(e)),
                   联合且失守信号低点=yn(RULES["joint_signal"].matches(e)),
                   联合且失守均线=yn(RULES["joint_ma"].matches(e)),
                   后续收盘数=len(after), 后十日判定=outcome(q.opening[i], after),
                   修复线提高到三=outcome(q.opening[i], after, 3.),
                   后十日持有涨幅=rnd(pct(after[-1], q.close[t])) if len(after)==10 else None,
                   原退出日=tr["exit"], 原收益=tr["pct"], 原盈亏=tr["pnl"], 原最高收盘涨幅=tr["peak"],
                   提前退出日=alt["退出日"], 提前收益=alt["到手收益"], 提前盈亏=alt["盈亏"], 提前净改善=diff,
                   提前减半成交=yn(early_trim), 减半后收益=reduced["到手收益"],
                   减半后盈亏=reduced["盈亏"], 减半净改善=round(reduced["盈亏"]-tr["pnl"],2))
        rows.append(row)
        if day == 5 and not earlier:
            chart.append(dict(stock=row["名称"], code=code, entry=tr["entry"], check=DAYS[t],
                              exit=tr["exit"], sell=alt["退出日"], net=rnd(net), pnl=tr["pct"],
                              alt=alt["到手收益"], trim=reduced["到手收益"], diff=diff, label=row["后十日判定"],
                              flags=[row[k] for k in ("放量下跌","行业退潮","跑输指数","支撑破位")],
                              match=e.confirm(), vol=rnd(e.down), sector=rnd(e.rank_drop), ma=e.ma_state,
                              support=e.support_state, level=rnd(pct(q.low[s],q.opening[i])),
                              sector5=rnd(e.sector_5d),
                              rs=rnd(e.relative), gap=rnd(e.gap), line=paths(q,s,i,t)))
    assert not recall
    return rows, chart


def describe(rows):
    n = len(rows)
    lost = [r for r in rows if r["原盈亏"] < 0]
    gained = [r for r in rows if r["原盈亏"] > 0]
    delta = [r["提前净改善"] for r in rows]
    later = [r["后十日持有涨幅"] for r in rows if r["后十日持有涨幅"] is not None]
    def count(field, v):
        return sum(r[field] == v for r in rows)
    return dict(笔数=n, 不同观察日=len({r["观察日"] for r in rows}),
                原亏损=len(lost), 亏损率=rnd(100*len(lost)/n), 原盈利=len(gained),
                原亏至少八=sum(r["原收益"]<=-8 for r in rows),
                原涨到二十=sum(r["原最高收盘涨幅"]>=20 for r in rows),
                先触止损=count("后十日判定","先触止损"), 先修复=count("后十日判定","先修复"),
                震荡=count("后十日判定","区间震荡"), 不足十日=count("后十日判定","未满窗口"),
                先修复至三=count("修复线提高到三","先修复"),
                十日后涨幅中位=rnd(median(later)) if later else None,
                原亏损单变化=round(sum(r["提前净改善"] for r in lost),2),
                原盈利单变化=round(sum(r["提前净改善"] for r in gained),2),
                盈转亏=sum(r["提前盈亏"]<0 for r in gained),
                提前减半成交=count("提前减半成交","是"),
                减半净改善=round(sum(r["减半净改善"] for r in rows),2),
                减半后亏至少八=sum(r["减半后收益"]<=-8 for r in rows),
                退出后亏至少八=sum(r["提前收益"]<=-8 for r in rows),
                提前更好=sum(v>0 for v in delta), 提前更差=sum(v<0 for v in delta),
                净改善=round(sum(delta),2), 去掉最有利一笔=round(sum(delta)-max(delta),2),
                去掉最不利一笔=round(sum(delta)-min(delta),2),
                中位改善=round(median(delta),2))


def partition(rows):
    groups = defaultdict(list)
    for row in rows:
        for period in ("全期", row["时段"]):
            key = (row["观察天数"], period)
            groups[key + ("全部", "全部")].append(row)
            for field in ("放量下跌","量能状态","行业退潮","跑输指数","跑输行业","支撑破位",
                          "连续破位","信号日低点","二十日线","已确认项数","联合确认","两项或以上","来源","亏幅分组",
                          "联合且失守信号低点","联合且失守均线"):
                groups[key + (field, row[field])].append(row)
            for control in ("亏幅分组","来源","信号日低点","二十日线"):
                groups[key + ("联合确认·"+row[control], row["联合确认"])].append(row)
    return [dict(观察天数=d, 时段=p, 条件=k, 分组=v, **describe(items))
            for (d,p,k,v),items in groups.items()]


def standardized(rows, period):
    """对比时把触发和未触发组按相同的第5日亏幅结构加权。无两组可比的档位剔除。"""
    output = []
    for field in ("联合确认","联合且失守信号低点","放量下跌","行业退潮","跑输指数","支撑破位"):
        parts = defaultdict(lambda: {"是":[], "否":[]})
        for r in rows:
            if r[field] in ("是","否") and r["后续收盘数"] == 10:
                parts[r["亏幅分组"]][r[field]].append(r)
        keep = [(band,p) for band,p in parts.items() if p["是"] and p["否"]]
        if not keep:
            continue
        weights = [len(p["是"])+len(p["否"]) for _,p in keep]
        for v in ("是","否"):
            subsets = [p[v] for _, p in keep]
            def average(indicator):
                return rnd(100*fmean([fmean(map(indicator,q)) for q in subsets],weights=weights))
            output.append(dict(时段=period, 观察条件=field, 命中=v,
                               可比亏幅=" / ".join(b for b,_ in keep),
                               组内样本数=" / ".join(str(len(q)) for q in subsets),
                               各档总笔数=" / ".join(map(str,weights)), 笔数=sum(map(len,subsets)),
                               先触止损率=average(lambda r:r["后十日判定"]=="先触止损"),
                               先修复率=average(lambda r:r["后十日判定"]=="先修复"),
                               最终亏损率=average(lambda r:r["原盈亏"]<0)))
    return output


def boundary_check(rows, period):
    """只检查结论对支撑位定义的依赖，不把偏移后的交易选入账户。"""
    out = []
    for offset in (-1., -.5, 0., .5, 1.):
        sample = [r for r in rows if r["联合确认"] == "是" and
                  (r["距信号低点百分比"] < offset if offset else r["信号日低点"]=="仍在下方")]
        if sample:
            out.append(dict(时段=period, 相对低点阈值百分比=offset, **describe(sample)))
    return out


def account_rows(data, features, fifth):
    checks = {(r["情景"], r["规则"]): r for r in read(prior.OUT/"账户回放.csv")
              if r["利润保护"] == "回吐退出"}
    old = read(prior.OUT/"逐日净值.csv")
    results, paths, executions = [], [], []
    for case, cfg in pk.CASES.items():
        base = pk.account(data, prior.BOOK, pk.POLICIES["half"], **cfg)
        if case == "全期":
            paths = [dict(日期=d["day"], base=d["equity"]) for d in base["curve"]]
            assert [(row["日期"], float(row["half_off"])) for row in old] == [
                (row["日期"], row["base"]) for row in paths]
        for k, rule in [("base", None), *RULES.items()]:
            watch = Watch(features, rule, cfg.get("costs", 1.)) if rule else None
            alt = pk.account(data, prior.BOOK, watch, **cfg) if watch else base
            stats = alt["stats"]
            if k in ("all","base"):
                known = checks[case, "off" if k=="base" else "d5"]
                assert stats["total"] == float(known["累计收益"]) and -stats["dd"] == float(known["最大回撤"])
            if case == "全期":
                for row, point in zip(paths,alt["curve"],strict=True):
                    assert row["日期"] == point["day"]
                    row[k] = point["equity"]
                if k == "all":
                    assert [row[k] for row in paths] == [float(x["half_d5"]) for x in old]
            events = watch.events if watch else {}
            sold = {(r["code"], IDX[r["entry"]]): r for r in alt["trades"]}
            count = 0
            for pair, (t,p) in events.items():
                tr = sold.get(pair)
                when = p.trim_day if rule.trim else IDX[tr["exit"]] if tr and tr["reason"]==EXIT else None
                if when is not None:
                    assert when > t + cfg.get("lag",0)
                    count += 1
                if case == "全期":
                    code, i = pair
                    executions.append(dict(规则=k, 股票=code, 名称=data[4].get(code,code), 买入日=DAYS[i],
                                           判断日=DAYS[t], 弱仓成交日=DAYS[when] if when is not None else "",
                                           动作="减半" if rule.trim else "退出",
                                           原仓有同一买点=yn((code,DAYS[i]) in base["entries"]),
                                           整笔盈亏=tr["pnl"] if tr else None))
            a,b = prior.close_pnl(base), prior.close_pnl(alt)
            same = round(sum(b[x]-a[x] for x in a.keys() & b.keys()), 2)
            extra = round(sum(b[x] for x in b.keys()-a.keys()), 2)
            removed = round(sum(a[x] for x in a.keys()-b.keys()), 2)
            mark = round(sum(r["pnl"] for r in stats["open"]) -
                         sum(r["pnl"] for r in base["stats"]["open"]), 2)
            delta = round(alt["curve"][-1]["equity"]-base["curve"][-1]["equity"], 2)
            assert abs(delta - same - extra + removed - mark) < 1.
            r = pk.report_account("分歧过滤＋动态止盈",case,k,rule or pk.POLICIES["half"],base,alt)
            if not rule:
                r["方案"] = "维持原仓"
            results.append(dict(**r, 触发=len(events), 执行=count, 亏至少八=sum(x["pct"]<=-8 for x in alt["trades"]),
                                资产增量=delta, 共同平仓变化=same, 新增平仓贡献=extra, 缺席原平仓盈亏=removed,
                                持仓浮盈变化=mark, 净增加提示日=len(alt["alerts"])-len(base["alerts"]),
                                新增提示日=len(alt["alerts"]-base["alerts"]),
                                回撤合规=yn(-stats["dd"]<=15), 压力回撤合规=yn(alt["shock"]<=15)))
        print(case,"完成",flush=True)
    # 保留原有买点和股数，与完整账户并行核对；不将两类增量相加。
    before = {(r["股票"],r["买入日"]) for r in fifth if r["联合确认"]=="是"}
    after = {(r["股票"],r["买入日"]) for r in executions if r["规则"]=="joint"}
    return results, paths, executions, dict(共同触发=len(before & after), 仅固定=len(before-after),
                                            仅完整=len(after-before))


def bootstrap(paths, width=20, draws=3000):
    """同一抽样路径上比较每日收益。只量化历史敏感性，不重新生成买点。"""
    names = ("base","joint","trim","all","vol","fade","rs","floor","signal","ma","thin",
             "joint_signal","joint_signal_trim","joint_ma","joint_ma_trim")
    samples = []
    nav = {k:[x[k] for x in paths] for k in names}
    log_base = log_path(nav["base"], 1e6)
    for k, values in nav.items():
        ci = resample_pair(log_path(values,1e6),log_base,width,draws)
        # 与 resample_pair 复用起点和抽样顺序，包括零长度尾段。
        rng = Random(70419+width)
        n = len(values)
        ratios = [v/u for v,u in zip(values,[1e6]+values[:-1],strict=True)]
        changes = ratios+ratios
        blocks = []
        for size in (width,n%width):
            table = []
            for a in range(n):
                val = high = low = 1.
                worst = 0.
                for f in changes[a:a+size]:
                    val *= f
                    high,low = max(high,val), min(low,val)
                    worst = max(worst,1-val/high)
                table.append((val,high,low,worst))
            blocks.append(table)
        mdds = []
        for _ in range(draws):
            nav_ratio = 1.
            drawdown = 0.
            for j in range(n//width + 1):
                v, high, low, worst = blocks[int(j == n//width)][rng.randrange(n)]
                drawdown = max(drawdown,1-nav_ratio*low,worst)
                nav_ratio = nav_ratio*v / max(1.,nav_ratio*high)
            mdds.append(drawdown*100)
        mdds.sort()
        samples.append(dict(规则=k, 区块长度=width, 次数=draws, 收益差下限=ci["low"], 收益差中位=ci["median"],
                            收益差上限=ci["high"], 未优于原仓次数=ci["nonpositive"],
                            回撤九十五分位=rnd(mdds[int(.95*draws)-1]), 回撤超十五次数=sum(d>15 for d in mdds)))
    return samples


def main():
    data = pk.research.prepare_strategy_data()
    features = Features(data)
    base = prior.replay(data, "half", "off", {})
    print("主账户已平仓",len(base["trades"]),"期末持有",len(base["stats"]["open"]),flush=True)
    rows = []
    for day in (5,3,7):
        daily, chart = fixed(data,features,base,day)
        if day == 5:
            fifth, chart_data = daily, chart
        rows.extend(daily)
    early = prior.replay(data, "half", "off", pk.CASES["2020至2021"])
    earlier, _ = fixed(data,features,early,5,earlier=True)
    summary = partition(rows) + [r for r in partition(earlier) if r["时段"]=="2020–2021"]
    products = {"原买点逐笔":rows, "信号分组":summary, "早期样本":earlier,
                "同亏幅对照":standardized(fifth,"2022–2026")+standardized(earlier,"2020–2021"),
                "支撑敏感性":boundary_check(fifth,"2022–2026")+boundary_check(earlier,"2020–2021")}
    results, paths, execution, common = account_rows(data, features, fifth)
    products.update(账户回放=results, 逐日净值=paths, 弱仓执行=execution,
                    配对抽样=bootstrap(paths)+bootstrap(paths,60))
    print("固定与完整",common,flush=True)
    OUT.mkdir(exist_ok=True)
    for name, body in products.items():
        write_csv(OUT/(name+".csv"),body)
    (OUT/"paths.json").write_text(json.dumps(chart_data,ensure_ascii=False,allow_nan=False,
                                             separators=(",",":")),encoding="utf-8")
    print(OUT)


if __name__=="__main__":
    main()
