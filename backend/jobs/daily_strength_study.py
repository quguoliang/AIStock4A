"""全持仓收盘强弱研究。仅离线使用冻结行情，沿用原账户的成交和资金管理引擎。"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from math import expm1, sqrt
from random import Random
from statistics import fmean, median

from jobs import weak_trend_study as old
from jobs.filter_history import BASE, BENCH, DAYS, END, IDX, read, write_csv
from strategy_lab.robustness import log_path, resample_pair, selection
from strategy_lab.signals import NO_SELL

pk = old.pk
BOOK = old.prior.BOOK
OUT = BASE / "daily_strength_study"
RISK_EXIT = "强弱转差退出"
TRIM, SELL, WAIT, RESUME = "提前减半", "提前退出", "暂缓原减半", "结束暂缓"
FACTORS = ("支撑失守", "相对偏弱", "放量下跌", "行业退潮")


@dataclass(frozen=True)
class Signal:
    signal_gap: float
    ma_gap: float
    rs: float | None
    vol: float
    falling: bool
    sector: str | None
    drop: float | None
    sector5: float | None
    above10: bool

    def flags(self, scale=1.):
        return (
            self.signal_gap < 0 or self.ma_gap < 0,
            self.rs is not None and self.rs <= -3 * scale,
            self.falling and self.vol >= 1 + .2 * scale,
            self.drop is not None and self.sector5 is not None and self.sector5 < 0
            and self.drop >= 25 * scale,
        )

    def strong(self, flags):
        return not any(flags) and self.rs is not None and self.rs > 0 and self.above10


class Inputs(old.Features):
    """所有特征仅依赖信号前、买入日开盘和本次收盘之前的可用日线。"""

    @lru_cache(maxsize=65536)
    def at(self, code, s, i, t):
        q = self.tapes[code]
        if not 0 < s < i <= t or not (q.low[s] and q.ma20[t] and q.ma10[t] and
                                      q.close[t] and q.opening[i] and q.volume[t]):
            raise ValueError("收盘日期或行情不完整")
        prior = []
        for j in range(t-1,-1,-1):
            if q.volume[j]:
                prior.append(j)
                if len(prior) == 20:
                    break
        if len(prior) < 20 or not q.close[prior[0]]:
            raise ValueError("历史交易量或前收盘缺失")
        cl = q.close[t]
        # 前五个持仓交易日以入场开盘为起点，其后只看最近五个交易日。
        if t-i < 5:
            asset, index = q.opening[i], BENCH[DAYS[i]]["open"]
        else:
            asset, index = q.close[t-5], BENCH[DAYS[t-5]]["close"]
        rs = old.pct(cl, asset)-old.pct(BENCH[DAYS[t]]["close"], index) if asset else None
        sector = self.ctx.industry(code,s-1)
        drop = sector5 = None
        if sector:
            first, last = self.ranks(max(s, t-5)), self.ranks(t)
            if sector in first and sector in last:
                sector5, rank = last[sector]
                drop = rank-first[sector][1]
        return Signal(old.pct(cl,q.low[s]), old.pct(cl,q.ma20[t]), rs,
                      q.volume[t]/fmean(q.volume[j] for j in prior),
                      cl < q.close[prior[0]], sector, drop, sector5, cl >= q.ma10[t])


@dataclass(frozen=True)
class Rule:
    label: str
    mode: str = "both"
    streak: int = 2
    delay_strong: bool = False
    require_support: bool = False
    scale: float = 1.
    region: str = "all"
    cap: float = 15.
    strict_days: str = ""


# 首先评估全仓分级及叠加强势暂缓。其余用于分解归因和敏感性检查。
RULES = {
    "base": Rule("现行动态止盈","off"),
    "old5": Rule("上轮第5日严格减半","off",strict_days="once"),
    "daily": Rule("每日分级"),
    "blend": Rule("每日分级＋强势暂缓",delay_strong=True),
    "strong": Rule("仅强势暂缓","off",delay_strong=True),
    "trim": Rule("只提前减半","trim"),
    "sell": Rule("只提前退出","sell"),
    "support": Rule("先确认支撑失守",require_support=True),
    "loss": Rule("仅对未回本仓分级",region="loss"),
    "profit": Rule("仅对浮盈仓分级",region="profit"),
    "fast": Rule("当日确认",streak=1),
    "slow": Rule("连续三日确认",streak=3),
    "loose": Rule("风险阈值放宽",scale=.8),
    "tight": Rule("风险阈值收紧",scale=1.2),
    "strong12": Rule("强势暂缓到12%","off",delay_strong=True,cap=12.),
    "strong18": Rule("强势暂缓到18%","off",delay_strong=True,cap=18.),
    # 首轮结果之后的探索。收窄提前干预范围，仍对每一笔每日评估。
    "break": Rule("逐日确认信号低点后减半","break"),
    "break_fast": Rule("信号低点单日确认后减半","break",streak=1),
    "protect": Rule("浮盈回吐三分之一且转弱","protect"),
    "protect_trim": Rule("浮盈回吐三分之一只减半","protect_trim"),
    "rolling": Rule("逐年估计提前卖出收益差","model"),
    # 看完全期表现后才组合，结果属于探索，不能充当独立验证。
    "after5": Rule("第5日起每日严格减半","off",strict_days="daily"),
    "sparse": Rule("仅第5日严格减半＋浮盈分级",region="profit",strict_days="once"),
    "window": Rule("第5日起每日严格减半＋浮盈分级",region="profit",strict_days="daily"),
}
PRIMARY = ("base","old5","daily","blend","strong","rolling","profit","after5","sparse","window")


def can_trim(p):
    return p.shares >= (400 if p.event.code.startswith("sh68") else 200)


@dataclass
class State:
    seen: int = 0
    weak: int = 0
    severe: int = 0
    below: int = 0
    deferred: bool = False
    had_profit: bool = False


class Policy:
    mode = "daily_strength"

    def __init__(self, inputs, rule, costs=1., detailed=False, omit=None):
        self.inputs, self.rule = inputs, rule
        self.omit = omit
        self.state = defaultdict(State)
        self.pos, self.events = {}, []
        self.days = {} if detailed else None
        self.net_factor = (1-.0013*costs)/(1+.0008*costs)

    def __call__(self,p,t,price,age,tape):
        code, i = key = (p.event.code,p.entry)
        self.pos[key] = p
        d, rule = self.state[key], self.rule
        d.seen += 1
        x = self.inputs.at(code,p.event.day,i,t)
        flags = x.flags(rule.scale)
        score = sum(flags)
        change = round(old.pct(price,p.price),2)
        net = old.pct(price*self.net_factor,p.price)
        d.had_profit |= net > 1e-9
        status = "当前盈利" if net>1e-9 else ("盈利后回落" if d.had_profit else "从未盈利")
        weak, severe = score>=2 and (flags[0] or not rule.require_support), score>=3 and flags[0]
        estimate = None
        if rule.mode == "model":
            model = self.inputs.models.get(DAYS[t][:4])
            if model:
                estimate = predict(model, vector(x,change,p.peak,t-i))
            weak = estimate is not None and estimate>=1.
            severe = estimate is not None and estimate>=2.
        d.weak = d.weak+1 if weak else 0
        d.severe = d.severe+1 if severe else 0
        d.below = d.below+1 if x.signal_gap<0 else 0
        retreat = p.peak>=5 and change<=p.peak*2/3 and score>=1
        # 收盘价止损、时间退出、原有动态止盈总是优先。
        reason = pk.POLICIES["half"](p,t,price,age,tape)
        event = ""
        eligible = rule.region=="all" or (net>1e-9)==(rule.region=="profit")
        if not reason and key != self.omit:
            check_strict = (rule.strict_days and not d.had_profit
                            and (d.seen==5 or (d.seen>5 and rule.strict_days=="daily"))
                            and can_trim(p) and p.trim_at is None and p.trim_day is None)
            if check_strict and old.RULES["joint_signal_trim"].matches(self.inputs.get(code,p.event.day,i,t)):
                p.trim_at, event = t, TRIM
            elif ((rule.mode in ("both","sell") and eligible and (score==4 or d.severe>=rule.streak))
                  or (rule.mode=="model" and d.severe>=rule.streak)
                  or (rule.mode=="protect" and retreat and score>=2)):
                reason,event = RISK_EXIT,SELL
            elif p.trim_day is None and can_trim(p):
                due = p.trim_at == t
                if rule.delay_strong and (d.deferred or due):
                    # 只延迟一次原减半意向，失去强势或到达上限即安排下一可卖开盘。
                    if x.strong(flags) and change < rule.cap:
                        if not d.deferred:
                            event = WAIT
                        d.deferred, p.trim_at = True, None
                    else:
                        if d.deferred:
                            event = RESUME
                        d.deferred, p.trim_at = False, t
                elif p.trim_at is None and (
                    (rule.mode in ("both","trim","model") and eligible and d.weak>=rule.streak)
                    or (rule.mode=="break" and d.below>=rule.streak and flags[1] and (flags[2] or flags[3]))
                    or (rule.mode in ("protect","protect_trim") and retreat)
                ):
                    p.trim_at, event = t, TRIM
        if event:
            self.events.append((key, t, event, status, score))
        if self.days is not None:
            self.days[key,t] = (status, event, d.weak, d.severe, d.deferred, p.trim_at, estimate)
        return reason


def run(data, inputs, k, cfg, *, detail=False):
    policy = Policy(inputs,RULES[k],cfg.get("costs",1.),detail)
    result = pk.account(data,BOOK,policy,**cfg)
    assert {(code,DAYS[i]) for code,i in policy.pos} == result["entries"]
    result["policy"] = policy
    return result


def index_trades(run):
    return {(tr["code"],IDX[tr["entry"]]):tr for tr in run["trades"]}


def fills(run):
    return {d for tr in run["trades"] for d in (tr["exit"],tr["trim_day"]) if d} | {
        DAYS[p.trim_day] for p in run["policy"].pos.values() if p.trim_day is not None}


def affected(k, case, run, cfg):
    """按持仓及触发日去重。暂缓不算成交，已发出的减半可能被清仓覆盖。"""
    tr = index_trades(run)
    policy = run["policy"]
    rows = []
    for key,t,event,phase,score in policy.events:
        code,i = key
        p = policy.pos[key]
        trade = tr.get(key)
        when = None
        if event == SELL:
            if trade:
                assert trade["reason"] == RISK_EXIT
                when = IDX[trade["exit"]]
        elif event in (TRIM,RESUME):
            when = p.trim_day
        if when is not None:
            assert when > t+cfg.get("lag",0)
            q = policy.inputs.tapes[code]
            assert q.opening[when] and not q.flags[when]&NO_SELL
        rows.append(dict(情景=case,规则=k,股票=code,买入日=DAYS[i],类型=p.event.kind,
                         收盘日=DAYS[t],当时状态=phase,风险项数=score,动作=event,
                         成交日=DAYS[when] if when is not None else "",
                         股数=(p.shares if event==SELL else p.trim_shares) if when is not None else 0,
                         整笔盈亏=trade["pnl"] if trade else None))
    return rows


def compare(k, case, ref, result, events):
    a,b = old.prior.close_pnl(ref),old.prior.close_pnl(result)
    same = sum(b[x]-a[x] for x in a.keys() & b.keys())
    extra = sum(b[x] for x in b.keys()-a.keys())
    missed = sum(a[x] for x in a.keys()-b.keys())
    floating = sum(x["pnl"] for x in result["stats"]["open"])-sum(x["pnl"] for x in ref["stats"]["open"])
    delta = result["curve"][-1]["equity"]-ref["curve"][-1]["equity"]
    assert abs(delta-same-extra+missed-floating)<1.
    s = result["stats"]
    row = pk.report_account("分歧过滤＋动态止盈",case,k,RULES[k],ref,result)
    counts = Counter(e["动作"] for e in events)
    done = Counter(e["动作"] for e in events if e["成交日"])
    return dict(**row, 期末资产=result["curve"][-1]["equity"],回撤低点日=s["trough"],
                触发持仓=len({(r["股票"],r["买入日"]) for r in events}),
                提前减半意向=counts[TRIM],提前减半成交=done[TRIM],提前退出意向=counts[SELL],
                提前退出成交=done[SELL],暂缓减半=counts[WAIT],暂缓后减半成交=done[RESUME],
                减半总成交=sum(p.trim_day is not None for p in result["policy"].pos.values()),
                卖出成交日期=len(fills(result)),新增卖出日期=len(fills(result)-fills(ref)),
                亏损至少八=sum(r["pct"]<=-8 for r in result["trades"]),
                盈利至少二十=sum(r["pct"]>=20 for r in result["trades"]),
                已平仓=len(result["trades"]),期末持有=len(s["open"]),胜率=s["win"],
                已平仓均持有交易日=s["days"],资产差元=round(delta,2),共同平仓变化=round(same,2),
                新增平仓贡献=round(extra,2),缺席原平仓盈亏=round(missed,2),持仓浮盈变化=round(floating,2),
                最大回撤达标=old.yn(-s["dd"]<=15),压力回撤达标=old.yn(result["shock"]<=15))


def audit(k, result, names):
    """还原逐笔逐日真实仓位。原引擎略过无报价和已挂起清仓，单独登记这两种状态。"""
    policy, trades = result["policy"], index_trades(result)
    last = IDX[result["curve"][-1]["day"]]
    rows, counts = [], Counter()
    for key, p in policy.pos.items():
        code, i = key
        trade, tape = trades.get(key), policy.inputs.tapes[code]
        end = IDX[trade["exit"]] if trade else last+1
        for t in range(i,end):
            counts[t]+=1
            quoted = bool(tape.close[t])
            pending = p.trigger is not None and p.trigger<t
            snapshot = policy.days.get((key,t))
            assert (snapshot is not None) == (quoted and not pending)
            phase,event,weak,severe,waiting,trim_at,estimate = snapshot or ("","",None,None,False,None,None)
            shares = p.shares+(p.trim_shares if p.trim_day is not None and p.trim_day>t else 0)
            if p.trigger is not None and p.trigger<=t:
                action, why = ("待退出" if pending else "退出"),p.reason
            elif not quoted:
                action, why = "暂停评估","无有效收盘"
            elif trim_at is not None and shares>=(400 if code.startswith("sh68") else 200):
                action, why = ("减半" if trim_at==t else "待减半"),event or "原减半条件或待成交"
                if event==TRIM and policy.rule.strict_days and phase=="从未盈利":
                    why="未盈利且严格条件成立"
            else:
                action, why = "持有",("强势暂缓" if waiting else "未新增操作")
            x = policy.inputs.at(code,p.event.day,i,t) if snapshot else None
            flags = x.flags(policy.rule.scale) if x else None
            rows.append(dict(规则=k,日期=DAYS[t],股票=code,名称=names.get(code,""),
                买入日=DAYS[i],来源=p.event.kind,剩余股数=shares,收盘动作=action,原因=why,规则变动=event,
                收盘涨幅=old.rnd(old.pct(tape.close[t],p.price)) if quoted else None,
                原始成本状态=phase,风险项数=sum(flags) if flags else None,
                触发项="、".join(f for f,yes in zip(FACTORS,flags) if yes) if flags else "",
                仍低于信号低点=old.yn(x.signal_gap<0) if x else None,
                距信号日低点百分比=old.rnd(x.signal_gap) if x else None,
                距二十日线百分比=old.rnd(x.ma_gap) if x else None,
                相对沪深300点=old.rnd(x.rs) if x else None,当日量比=old.rnd(x.vol) if x else None,
                收跌=old.yn(x.falling) if x else None,行业代理=x.sector if x else None,
                行业五日涨幅=old.rnd(x.sector5) if x else None,名次下滑百分位=old.rnd(x.drop) if x else None,
                连续走弱=weak,连续严重走弱=severe,逐年预估卖出优势点=old.rnd(estimate)))
    assert all(counts[IDX[c["day"]]]==c["count"] for c in result["curve"])
    return sorted(rows,key=lambda r:(r["日期"],r["股票"]))


def forward(rows, inputs):
    """仅复核基准仓。每笔在每一风险档首次进入且无原清仓计划时，观察固定5日价格路径。"""
    seen, observations = set(), []
    for r in rows:
        t, code, n = IDX[r["日期"]],r["股票"],r["风险项数"]
        if n is None or r["收盘动作"] in ("待退出","退出"):
            continue
        band = min(3,n)
        key = (code,r["买入日"],band)
        if key in seen:
            continue
        seen.add(key)
        q = inputs.tapes[code]
        value = None
        if (t+5<len(DAYS) and q.opening[t+1] and not q.flags[t+1]&NO_SELL and q.close[t+5]):
            value = old.pct(q.close[t+5],q.opening[t+1])
        observations.append(dict(股票=code,买入日=r["买入日"],观察日=r["日期"],档位=band,
                                 五日涨幅=old.rnd(value),当时状态=r["原始成本状态"]))
    summary=[]
    for period in ("全期","2022至2024","2025起"):
        for band in range(4):
            part = [r for r in observations if r["档位"]==band and
                    (period=="全期" or (period=="2025起")== (r["观察日"]>=old.CUT))]
            v=[r["五日涨幅"] for r in part if r["五日涨幅"] is not None]
            summary.append(dict(期间=period,档位=band,首次笔数=len(part),可测笔数=len(v),缺少价格或受限=len(part)-len(v),
                                平均涨幅=old.rnd(fmean(v)) if v else None,涨幅中位=old.rnd(median(v)) if v else None,
                                跌幅至少五=sum(f<=-5 for f in v),涨幅至少五=sum(f>=5 for f in v)))
    return summary,observations


# 下列标签只供已结束交易拟合，收盘策略不接触未来数据。
def vector(x, change, peak, held):
    return (x.signal_gap, x.ma_gap, x.rs or 0., x.vol*(-1 if x.falling else 1),
            x.sector5 or 0., x.drop or 0., float(x.drop is None),
            change, max(peak-change,0.), held)


def solve(a, b):
    """对角正则化后的正定正规方程，仅十个变量。"""
    m = [x[:]+[y] for x,y in zip(a,b,strict=True)]
    for i, row in enumerate(m):
        pivot = row[i]
        if pivot<=1.e-10:
            raise ValueError("无法稳定拟合")
        for j in range(i,len(row)):
            row[j] /= pivot
        for k, target in enumerate(m):
            if k!=i:
                v=target[i]
                for j in range(i,len(row)):
                    target[j] -= row[j]*v
    return tuple(row[-1] for row in m)


def fit(history, year):
    # 每笔交易总权重相等，避免长持仓因为收盘记录多而支配拟合。
    pool = [(d,seq) for d,seq in history if d[:4]<year and seq]
    if len(pool)<80:
        return None
    n=len(pool)
    pairs=[(x,y,1/len(seq)) for _,seq in pool for x,y in seq]
    width=len(pairs[0][0])
    mean=[sum(x[j]*w for x,_,w in pairs)/n for j in range(width)]
    sd=[max(1.e-6,sqrt(sum(w*(x[j]-mean[j])**2 for x,_,w in pairs)/n)) for j in range(width)]
    bias=sum(y*w for _,y,w in pairs)/n
    # 固定惩罚，不用测试年调节模型或决策阈值。
    a=[[25.*(i==j) for j in range(width)] for i in range(width)]
    b=[0.]*width
    for x,y,w in pairs:
        z=[(v-m)/s for v,m,s in zip(x,mean,sd,strict=True)]
        for i,u in enumerate(z):
            b[i]+=w*u*(y-bias)
            for j,v in enumerate(z):
                a[i][j]+=w*u*v
    return dict(last=max(d for d,_ in pool),n=n,days=len(pairs),mean=mean,sd=sd,
                coef=solve(a,b),bias=bias)


def predict(model, xs):
    return model["bias"]+sum((v-m)*c/s for v,m,s,c in
        zip(xs,model["mean"],model["sd"],model["coef"],strict=True))


def sell_advantage(tr, tape, t):
    """只计算 t 收盘后剩余份额的次一可卖开盘与原策略未来卖价差，按 t 估值折算。"""
    exit_day=IDX[tr["exit"]]
    nxt=next(j for j in range(t+1,exit_day+1) if tape.opening[j] and not tape.flags[j]&NO_SELL)
    original=tape.opening[exit_day]
    if tr["trim_day"] and IDX[tr["trim_day"]]>t:
        fraction=tr["trim_shares"]/tr["shares"]
        original+=fraction*(tape.opening[IDX[tr["trim_day"]]]-original)
    return 100*(tape.opening[nxt]-original)*(1-.0013)/tape.close[t]


def train(data, inputs):
    history=[]
    ref=pk.account(data,BOOK,pk.POLICIES["half"],start=pk.LONG)
    for tr in ref["trades"]:
        code=tr["code"]
        s,i=IDX[tr["signal"]],IDX[tr["entry"]]
        tape=inputs.tapes[code]
        seq=[]
        peak=0.
        for t in range(i,IDX[tr["trigger"]]):
            price=tape.close[t]
            if not price:
                continue
            change=round(old.pct(price,tape.opening[i]),2)
            x=vector(inputs.at(code,s,i,t),change,peak,t-i)
            seq.append((x,sell_advantage(tr,tape,t)))
            peak=max(peak,change)
        history.append((tr["exit"],seq))
    inputs.models={}
    for year in sorted({d[:4] for d in DAYS if d>=pk.START}):
        model=fit(history,year)
        if model:
            assert model["last"][:4]<year
            inputs.models[year]=model
    return [dict(决策年=y,末笔训练平仓=m["last"],已平交易数=m["n"],
                 训练收盘数=m["days"],均值点=old.rnd(m["bias"])) for y,m in inputs.models.items()]



def fixed(data, inputs, ref):
    """保持同一买点、相同股数，忽略被释放的现金，不更改后续订单。"""
    rows = []
    for tr in ref["trades"]:
        q = inputs.tapes[tr["code"]]

        def replay(policy):
            return pk.fixed_trade(q,tr,old.prior.respect_account(policy,tr))

        original = replay(pk.POLICIES["half"])
        pk.confirm(tr,original)
        for k,rule in RULES.items():
            if k=="base":
                continue
            policy = Policy(inputs,rule)
            alt = replay(policy)
            if not policy.events:
                assert alt==original
            changed = any(alt[f]!=original[f] for f in ("减半日","减半股数","退出日"))
            first = policy.events[0] if policy.events else None
            rows.append(dict(规则=k,股票=tr["code"],名称=data[4].get(tr["code"],""),
                买入日=tr["entry"],股数=tr["shares"],首次调整日=DAYS[first[1]] if first else "",
                首次调整=first[2] if first else "",当时状态=first[3] if first else "",
                改变成交=old.yn(changed),原减半日=tr["trim_day"],新减半日=alt["减半日"],
                原退出日=tr["exit"],新退出日=alt["退出日"],原原因=tr["reason"],新原因=alt["原因"],
                原峰值=tr["peak"],原收益=tr["pct"],新收益=alt["到手收益"],
                原盈亏=tr["pnl"],新盈亏=alt["盈亏"],变化元=round(alt["盈亏"]-tr["pnl"],2)))

    summary = []
    for k in list(RULES)[1:]:
        all_rows = [x for x in rows if x["规则"]==k]
        for phase in ("全部","从未盈利","盈利后回落","当前盈利"):
            sub = [x for x in all_rows if x["改变成交"]=="是" and
                   (phase=="全部" or x["当时状态"]==phase)]
            values = [x["变化元"] for x in sub]
            delta = round(sum(values),2)
            def change_if(condition):
                return round(sum(x["变化元"] for x in sub if condition(x)),2)
            summary.append(dict(规则=k,首次调整状态=phase,改变成交=len(sub),
                改善=sum(v>0 for v in values),变差=sum(v<0 for v in values),
                原盈利笔数=sum(x["原盈亏"]>0 for x in sub),
                原亏损变化元=change_if(lambda x:x["原盈亏"]<0),
                原盈利变化元=change_if(lambda x:x["原盈亏"]>0),
                原赚二十降档=sum(x["原收益"]>=20>x["新收益"] for x in sub),
                新赚二十升档=sum(x["原收益"]<20<=x["新收益"] for x in sub),
                原亏八缓解=sum(x["原收益"]<=-8<x["新收益"] for x in sub),
                新亏八恶化=sum(x["新收益"]<=-8<x["原收益"] for x in sub),
                变化元=delta,剔除最有利一笔=round(delta-max(values,default=0),2),
                剔除最不利一笔=round(delta-min(values,default=0),2)))
    return rows,summary


def resampled_drawdowns(returns, width, draws):
    """区块内回撤与跨区块回撤同时计算。随机起点和尾段与 resample_pair 一致。"""
    n = len(returns)
    if not 0 < width <= n:
        raise ValueError("无效交易日数")
    count, rem = divmod(n,width)
    extended = returns + returns

    def block(start,size):
        value = high = low = worst = 0.
        for daily in extended[start:start+size]:
            value += daily
            high,low = max(high,value),min(low,value)
            worst = min(worst,value-high)
        return value,high,low,worst

    full = [block(j,width) for j in range(n)]
    tail = [block(j,rem) for j in range(n)]
    rng = Random(70419+width)
    result=[]
    for _ in range(draws):
        gap = deepest = 0.
        for j in range(count+1):
            total,peak,trough,within = (tail if j==count else full)[rng.randrange(n)]
            deepest = min(deepest,gap+trough,within)
            gap = gap+total-max(0.,gap+peak)
        result.append(-100*expm1(deepest))
    return sorted(result)


def robustness(paths):
    """用同一组日期区块抽两条账户曲线，只测试相对收益对历史路径的敏感度。"""
    log_returns={k: log_path([r[k] for r in paths],1e6) for k in RULES}
    bands = []
    for k in RULES:
        for width in (20,60):
            p = resample_pair(log_returns[k],log_returns["base"],width,draws=3000)
            risk=resampled_drawdowns(log_returns[k],width,p["draws"])
            bands.append(dict(规则=k,区块长度=width,重复次数=p["draws"],收益差下限=p["low"],
                              收益差中位=p["median"],收益差上限=p["high"],未跑赢次数=p["nonpositive"],
                              回撤九十五分位=old.rnd(risk[int(.95*len(risk))-1]),
                              回撤超十五次数=sum(v>15 for v in risk)))
    splits=selection([p["日期"] for p in paths],log_returns)
    return bands,splits


def omit_one(data, inputs, ref, alt):
    """逐笔去掉候选方案的额外动作，其余决策照常重跑，观察资金再分配的放大效应。"""
    rows=[]
    end=alt["curve"][-1]["equity"]
    base=ref["curve"][-1]["equity"]
    for key in sorted({e[0] for e in alt["policy"].events},key=lambda p:(p[1],p[0])):
        code,i=key
        policy=Policy(inputs,RULES["sparse"],omit=key)
        test=pk.account(data,BOOK,policy)
        assert key in policy.pos and not any(ev[0]==key for ev in policy.events)
        equity=test["curve"][-1]["equity"]
        rows.append(dict(买入日=DAYS[i],股票=code,名称=data[4].get(code,""),
            取消后累计收益=test["stats"]["total"],取消后最大回撤=-test["stats"]["dd"],
            取消后较原仓多赚元=round(equity-base,2),原动作对账户的影响元=round(end-equity,2)))
    return rows


def coverage(records):
    summary=[]
    for k in PRIMARY:
        part=[r for r in records if r["规则"]==k]
        valid=[r for r in part if r["原始成本状态"]]
        decisions={r["日期"] for r in part if r["收盘动作"] in ("退出","减半")}
        if k=="base":
            reference=decisions
        counts=Counter(r["收盘动作"] for r in part)
        assert sum(counts.values())==len(part)
        assert len(valid)+counts["暂停评估"]+counts["待退出"]==len(part)
        summary.append(dict(规则=k,总持仓日=len(part),有效收盘评估=len(valid),
            持仓总笔数=len({(r["股票"],r["买入日"]) for r in part}),
            已评估持仓笔数=len({(r["股票"],r["买入日"]) for r in valid}),
            行业不可判=sum(r["名次下滑百分位"] is None for r in valid),
            持有=counts["持有"],减半=counts["减半"],退出=counts["退出"],
            暂停评估=counts["暂停评估"],待退出=counts["待退出"],待减半=counts["待减半"],
            有卖出决定的日期=len(decisions),新增日期=len(decisions-reference),
            取消日期=len(reference-decisions)))
    return summary


def accounts(data,inputs):
    prior = {(r["情景"],r["规则"]):r for r in read(old.OUT/"账户回放.csv")}
    prev = read(old.OUT/"逐日净值.csv")
    rows, paths, actions, close_days, years = [], [], [], [], []
    products = {}
    for case,cfg in pk.CASES.items():
        for k in RULES:
            result=run(data,inputs,k,cfg,detail=case=="全期" and k in PRIMARY)
            if k=="base":
                ref=result
            events=affected(k,case,result,cfg)
            row=compare(k,case,ref,result,events)
            if k in ("base","old5"):
                other="base" if k=="base" else "joint_signal_trim"
                known=prior[case,other]
                for field in ("累计收益","最大回撤","买入","最差压力回撤"):
                    assert row[field]==float(known[field]), (case,k,field)
            if case=="全期":
                if k=="base":
                    paths=[dict(日期=x["day"]) for x in ref["curve"]]
                    products["固定买点逐笔"],products["固定买点汇总"]=fixed(data,inputs,ref)
                if k=="sparse":
                    products["逐笔取消干预"]=omit_one(data,inputs,ref,result)
                for target,x,y in zip(paths,result["curve"],prev,strict=True):
                    assert target["日期"]==x["day"]==y["日期"]
                    target[k]=x["equity"]
                    if k in ("base","old5"):
                        assert target[k]==float(y[other])
                for year,rate in result["stats"]["years"].items():
                    years.append(dict(规则=k,年度=year,当年收益=rate,
                        买入=sum(day[:4]==str(year) for _,day in result["entries"]),
                        卖出日期=sum(d[:4]==str(year) for d in fills(result))))
                if k in PRIMARY:
                    records=audit(k,result,data[4])
                    close_days.extend(records)
                    if k=="base":
                        products["风险档验证"],products["五日路径"]=forward(records,inputs)
                actions.extend(events)
            rows.append(row)
        print("已核验",case,"共",len(rows),"组",flush=True)
    products.update(账户回放=rows,逐日净值=paths,年度收益=years,全期动作=actions,逐日评估=close_days)
    products["评估覆盖"]=coverage(close_days)
    products["配对抽样"],products["分段筛选"]=robustness(paths)
    return products


def main():
    data=pk.research.prepare_strategy_data()
    inputs=Inputs(data)
    history=train(data,inputs)
    results=accounts(data,inputs)
    results["逐年训练"]=history
    OUT.mkdir(exist_ok=True)
    for name,records in results.items():
        write_csv(OUT/(name+".csv"),records)
    print(OUT,flush=True)


if __name__=="__main__":
    main()
