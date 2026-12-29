"""上一轮固定首选的离线成交跟踪与组合压力检验。"""
import argparse
from datetime import date, timedelta
from itertools import groupby
from math import fsum
from pathlib import Path
from random import Random
from statistics import median
from types import SimpleNamespace

from jobs.breakout_features import CACHE, CODES, END, OUT as PREV, REPORTS, START, load
from jobs.breakout_leaders import ALL, EX, H, MAIN, POST, concentration, outcome, spaced
from jobs.capture_rules import BASE, CHECKS, MAIN_ARMS, run_account
from jobs.exit_study import inputs, read
from jobs.six_entry_study import Case, scenarios, validate
from jobs.strategy_lab import write_csv
from strategy_lab.allocation import Context, value
from strategy_lab.combo import attribution
from strategy_lab.robustness import log_path, resample_pair
from strategy_lab.signals import Signal

OUT = REPORTS/"capture_study"
POOLS = ("原版","精选")


def prepare(exclusions=None):
    rows = load(PREV)
    # 仅使用前一轮无标签的信号日记录，沿用当日排序。
    candidates = {}
    banned = exclusions if exclusions is not None else {ALL:set(), EX:CODES}
    for pool in POOLS if exclusions is None else ("原版",):
        for scope,removed in banned.items():
            found = []
            for _,g in groupby(rows,key=lambda x:x["日期"]):
                first = next((x for x in g if x[pool] and x["代码"] not in removed),None)
                if first:
                    found.append(first)
            candidates[pool,scope] = found
    codes = {x["代码"] for items in candidates.values() for x in items}
    args = SimpleNamespace(cache=CACHE,end=END,reports=REPORTS)
    bench,tapes,groups,_ = inputs(args,extra_codes=codes)
    ctx = Context(bench,tapes,{})
    idx = {d:i for i,d in enumerate(bench)}
    sets = {}
    for (pool,scope),items in candidates.items():
        picks = [{} for _ in bench]
        pivots,gaps = {},{}
        for x in items:
            t,code = idx[x["日期"]],x["代码"]
            picks[t]["early"] = Signal(code,t,"early","缩量近前高",x["相对强度"],x["涨幅"])
            gaps[t] = x["距前高"]
            pivots[t] = tapes[code].close[t]/(1-gaps[t]/100)
        core = groups["trend"]
        if banned[scope]:
            core = [{"break":[e for e in g["break"] if e.code not in banned[scope]]} for g in core]
        replay = SimpleNamespace(bench=bench,ctx=ctx,idx=idx,picks=picks,core=core,pivots=pivots)
        # 交易控制器只能收到 replay。标签独立保存，供全部方案共用。
        labs = {t:outcome(tapes[picks[t]["early"].code],t,ctx.days,gap) for t,gap in gaps.items()}
        unique = [idx[x["日期"]] for x in spaced((r for r in items if r["日期"]>=START
                                                and r["代码"] not in CODES),idx)]
        anchors = [t for t in unique if labs[t]["大涨"]]
        sets[pool,scope] = SimpleNamespace(data=replay,labs=labs,anchors=anchors,
                                          pool=pool,scope=scope)
    return sets


def crosscheck(study,r):
    if study.pool=="原版" and study.scope==ALL:
        validate("early",r)
    prior = [x for x in read(PREV/"逐日净值.csv")
             if x["方案"]==study.pool and x["范围"]==study.scope]
    actual = [(x["day"],x["equity"],x["exposure"],x["count"],r.ctrl.positions[x["day"]][0])
              for x in r.curve]
    if actual!=[(x["日期"],float(x["净值"]),float(x["仓位"]),int(x["持股数"]),int(x["埋伏数"]))
               for x in prior] or len(actual)!=1202:
        raise ValueError("基准净值或持仓偏离")
    if study.scope==EX:
        archive = {(x["信号日"],x["代码"]):x["埋伏决策"] for x in read(PREV/"大涨首选去向.csv")
                   if x["方案"]==study.pool and x["区间"]==MAIN}
        now = {(study.data.ctx.days[t],study.data.picks[t]["early"].code):
               "埋伏买入" if t in r.bought else r.ctrl.decisions[t] for t in study.anchors}
        if now!=archive:
            raise ValueError("未匹配上阶段大涨首选清单")


def sat_result(r,t):
    if t in r.active:
        p = r.active[t]
        return round(value(p)+p.trim_cash-p.debit,2)
    return r.closed[t]["pnl"] if t in r.closed else None


def metrics(s,r,base):
    c,ctrl,i = r.case,r.ctrl,r.info
    if s.scope==EX and any(code in CODES for code,d in ctrl.entries):
        raise ValueError("两案例股未剔除")
    hits = {e.code for t,e in r.bought.items() if e.code not in CODES
            and t+H<r.end and s.labs[t]["大涨"]}
    gains = {x["code"] for x in r.sat if x["code"] not in CODES and x["pct"]>=50}
    positive = concentration(r.sat)
    n = sum(x["extra"]!="" for x in ctrl.alerts.values())
    weeks = {(date.fromisoformat(d)-timedelta(days=c.week)).isocalendar()[:2]
             for d,x in ctrl.alerts.items() if x["extra"]}
    if len(weeks)!=n:
        raise ValueError("同周重复提名")
    other = concentration(r.tx)
    ratio = base.info["exposure"]/i["exposure"] if i["exposure"] else 1.
    equal = attribution(r.curve,base.curve,c.capital,ratio)["equal"]
    return dict(候选=s.pool,范围=s.scope,方案=r.change.name,情景=c.name,分组=c.group,
        本金=c.capital,开始=i["start"],结束=i["end"],交易日=i["sessions"],
        累计收益=i["total"],收益差=round(i["total"]-base.info["total"],3),
        年化=i["cagr"],最大回撤=-i["dd"],谷底=i["trough"],平均仓位=i["exposure"],
        等仓位收益=equal,每万元百日净收益=i["efficiency"],净收益=i["pnl"],埋伏净收益=r.sat_pnl,
        趋势净收益=round(i["pnl"]-r.sat_pnl,2),最高预算=max(ctrl.limits),埋伏最高席数=ctrl.max_extra,
        持股数峰值=max(x["count"] for x in r.curve),埋伏提名=n,埋伏成交=len(r.bought),
        埋伏平仓=len(r.sat),趋势成交=len(ctrl.entries)-len(r.bought),
        其他大涨股数=len(hits),其他兑现五成数=len(gains),其他大涨代码=" ".join(sorted(hits)),
        替换提名=len(ctrl.swaps),替换买入=len(ctrl.swaps.keys() & r.bought.keys()),
        双席天数=ctrl.double_days,延退笔数=len(ctrl.postponed),
        埋伏前二占比=positive["前二占比"],去前二埋伏平仓净利=positive["去前二平仓净利"],
        组合前二占比=other["前二占比"],组合前三占比=round(100*i["top3_pnl"]/other["正利润总额"],3)
        if other["正利润总额"] else None,
        静态压力回撤=round(-min(i["dd"],r.trace.double,r.trace.system),4),
        暂停次数=sum(msg=="回撤10%暂停" for _,msg,_ in ctrl.events),停止开仓=ctrl.locked)


def event_record(s,r,base,t):
    """按原首选代码和信号日匹配。另查去重窗口内的重复信号、趋势仓和最终平仓。"""
    d = s.data
    dates = d.ctx.days
    e = d.picks[t]["early"]
    code = e.code
    b = s.labs[t]
    x = r.closed.get(t,{})
    entry = t+r.case.delay
    future = [j for j in range(entry,min(t+H+1,r.end)) if (code,dates[j]) in r.ctrl.entries]
    later = future[0] if future else None
    first = next(j for j in range(t+1,t+H+1)
                 if d.ctx.tapes[code].close[j] >= d.ctx.tapes[code].opening[t+1]*(1.5-1e-11))
    signal = dates[t]
    exit_day = x.get("exit")
    base_decision = "已成交" if t in base.bought else base.ctrl.decisions[t]
    order = r.orders.get((signal,code,"early"),"")
    def held_at(day):
        if code in r.ctrl.held and r.ctrl.held[code].entry<=day:
            return r.ctrl.held[code].event.kind
        return next((r.ctrl.entries[code,q["entry"]] for q in r.tx if q["code"]==code
                     and q["entry"]<=dates[day]<q["exit"]),"")
    return dict(候选=s.pool,范围=s.scope,方案=r.change.name,代码=code,信号日=signal,
        基准决策=base_decision,当日决策=r.ctrl.decisions[t],下单结果=order,当次买入=int(t in r.bought),
        新增=int(t not in base.bought and t in r.bought),丢失=int(t in base.bought and t not in r.bought),
        次开未破前高=b["次开未破前高"],突破日=b["突破日"],达到五成日=dates[first],
        峰值涨幅=b["峰值涨幅"],当次持至五成收盘=int(t in r.bought and (not exit_day or exit_day>dates[first])),
        当次净收益率=x.get("pct"),当次净收益=sat_result(r,t),卖出日=exit_day,退出=x.get("reason"),
        窗口首次开仓日=dates[later] if later is not None else "",
        窗口开仓来源=r.ctrl.entries[code,dates[later]] if later is not None else "",
        五成前开仓=int(later is not None and later<=first),信号时已有=held_at(t),达到五成时持有=held_at(first))


def detail(s,r,base):
    days = s.data.ctx.days
    for t,e in r.bought.items():
        x = r.closed.get(t,{})
        old = base.closed.get(t,{})
        unit,used,target = r.ctrl.open_limits[t]
        lab = s.labs[t]
        yield dict(候选=s.pool,范围=s.scope,方案=r.change.name,代码=e.code,信号日=days[t],
            买入日=days[t+r.case.delay],原版同日买入=int(t in base.bought),单份预算=round(unit,2),
            原埋伏占用=round(used,2),新增上限=round(target,2),
            实际金额=x.get("amount",round(r.active[t].debit/1.0008,2) if t in r.active else None),
            持有日=x.get("sessions"),卖出日=x.get("exit"),退出=x.get("reason","持仓中"),
            延退日=" ".join(days[u] for u in r.ctrl.postponed.get(t,[])),
            交易净收益率=x.get("pct"),净收益=sat_result(r,t),原版净收益=sat_result(base,t),
            原版卖出日=old.get("exit"),原版净收益率=old.get("pct"),
            窗口=lab["状态"],次开未破前高=lab["次开未破前高"],大涨=lab["大涨"],峰值涨幅=lab["峰值涨幅"])


def counterfactuals(s,r):
    """逐次撤销一项动作，从头重放。重叠的影响不能相加。"""
    ctrl = r.ctrl
    if r.change.kind=="swap":
        triggers = ctrl.swaps
    elif r.change.kind=="hold":
        triggers = ctrl.postponed
    elif r.change.kind=="split":
        triggers = [t for t in r.bought if ctrl.open_limits[t][1]>0]
    else:
        return
    d = s.data
    for t in sorted(triggers):
        delay = r.change.kind=="hold"
        alt = run_account(d,r.case,r.change,normal_exits=(t,) if delay else (),
                          omit=() if delay else (t,))
        action = ctrl.postponed[t][0] if delay else t
        if r.curve[:action-r.begin+1]!=alt.curve[:action-r.begin+1]:
            raise ValueError("撤销动作之前净值不符")
        old,code,gap = ctrl.swaps.get(t,(None,"",None))
        e = d.picks[t]["early"]
        yield dict(候选=s.pool,范围=s.scope,方案=r.change.name,信号日=d.ctx.days[t],股票=e.code,
            动作日=d.ctx.days[action],原持仓=code,强度差=gap,成交=int(t in r.bought),
            原持仓净利=sat_result(r,old),撤销后原持仓净利=sat_result(alt,old),
            当笔净利=sat_result(r,t),取消后当笔净利=sat_result(alt,t),
            撤销后收益=alt.info["total"],撤销后最大回撤=-alt.info["dd"],
            原方案减撤销净利=round(r.info["pnl"]-alt.info["pnl"],2),
            其中埋伏净利差=round(r.sat_pnl-alt.sat_pnl,2),停止开仓=alt.ctrl.locked)


def omit_best(s,r):
    d = s.data
    wins = sorted((x for x in r.sat if x["pnl"]>0),key=lambda x:-x["pnl"])
    for n in (1,2,3):
        skip = [d.idx[x["signal"]] for x in wins[:n]]
        alt = run_account(d,r.case,r.change,omit=skip)
        yield dict(候选=s.pool,范围=s.scope,方案=r.change.name,去掉笔数=len(skip),
                   原收益=r.info["total"],重放收益=alt.info["total"],重放回撤=-alt.info["dd"],
                   重放埋伏净收益=alt.sat_pnl,重放效率=alt.info["efficiency"],
                   停止开仓=alt.ctrl.locked,剔除=" ".join(x["code"]+"@"+x["signal"] for x in wins[:n]))


def tests(paths,width,draws=3000):
    """整组共用循环区块，比较三个累计收益差，并以最大中心化对数优势作单侧校正。"""
    ref = paths[BASE.name]
    n = len(ref)
    blocks,observed = {},{}
    q,tail = divmod(n,width)
    for name,p in paths.items():
        if name==BASE.name:
            continue
        diff = [x-y for x,y in zip(p,ref,strict=True)]
        observed[name] = fsum(diff)
        avg = observed[name]/n
        sums = [0.]
        for v in diff*2:
            sums.append(sums[-1]+v-avg)
        blocks[name] = tuple([sums[j+w]-sums[j] for j in range(n)] for w in (width,tail))
    rng = Random(15519+width)
    maxima = []
    for _ in range(draws):
        ids = [rng.randrange(n) for _ in range(q)]
        i = rng.randrange(n)
        maxima.append(max(sum(a[j] for j in ids)+b[i] for a,b in blocks.values()))
    for name,adv in observed.items():
        pair = resample_pair(paths[name],ref,width,draws)
        yield dict(方案=name,区块长度=width,次数=draws,下界=pair["low"],中位=pair["median"],
                   上界=pair["high"],单侧三组校正值=round((1+sum(v>=adv for v in maxima))/(1+draws),5))


def rollups(rows):
    for pool in POOLS:
        for scope in (ALL,EX):
            data = [x for x in rows if x["候选"]==pool and x["范围"]==scope and x["分组"]=="两年"]
            ref = {x["情景"]:x for x in data if x["方案"]==BASE.name}
            for change in MAIN_ARMS[1:]:
                sub = [x for x in data if x["方案"]==change.name]
                diffs = [x["收益差"] for x in sub]
                both = sum(x["收益差"]>0 and x["每万元百日净收益"]>ref[x["情景"]]["每万元百日净收益"]
                           for x in sub)
                yield dict(候选=pool,范围=scope,方案=change.name,窗口数=len(sub),
                    收益领先=sum(v>0 for v in diffs),收益相同=diffs.count(0),双领先=both,
                    收益差中位=round(median(diffs),3),最差收益差=min(diffs),最佳收益差=max(diffs),
                    最大回撤=max(x["最大回撤"] for x in sub),停开=sum(x["停止开仓"] for x in sub))


def capture_totals(records):
    for key,it in groupby(records,key=lambda x:(x["候选"],x["范围"],x["方案"])):
        sub = list(it)
        hits = [x for x in sub if x["当次买入"]]
        yield dict(候选=key[0],范围=key[1],方案=key[2],大涨首选=len(sub),当次成交=len(hits),
            新增=sum(x["新增"] for x in sub),丢失=sum(x["丢失"] for x in sub),
            次开未破成交=sum(x["次开未破前高"] for x in hits),
            首次成交持至五成=sum(x["当次持至五成收盘"] for x in hits),
            新增净利=round(sum(x["当次净收益"] for x in hits if x["新增"]),2),
            当次净利=round(sum(x["当次净收益"] for x in hits),2),
            五成前任一路径开仓=sum(x["五成前开仓"] for x in sub),
            五成收盘任一路径持有=sum(bool(x["达到五成时持有"]) for x in sub))


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    sets = prepare()
    results,changes,trades,events,drop,nav,boot,extras = [],[],[],[],[],[],[],[]
    cases = [c for c in scenarios() if c.group!="邻近"]+[Case("两例后",POST)]
    for key,s in sets.items():
        paths = {}
        for c in cases:
            base = run_account(s.data,c,BASE)
            if c.name==MAIN:
                crosscheck(s,base)
            for arm in MAIN_ARMS:
                r = base if arm==BASE else run_account(s.data,c,arm)
                results.append(metrics(s,r,base))
                if c.name!=MAIN:
                    continue
                trades.extend(detail(s,r,base))
                events.extend(event_record(s,r,base,t) for t in s.anchors)
                changes.extend(counterfactuals(s,r))
                drop.extend(omit_best(s,r))
                nav.extend(dict(候选=s.pool,范围=s.scope,方案=arm.name,日期=x["day"],净值=x["equity"],
                    仓位=x["exposure"],持股数=x["count"],埋伏数=r.ctrl.positions[x["day"]][0],
                    回撤=-x["dd"]) for x in r.curve)
                paths[arm.name] = log_path([x["equity"] for x in r.curve],c.capital)
            if c.name in (MAIN,"近期","长样本","联合压力","晚卖一天","10万本金"):
                for arm in CHECKS:
                    extras.append(metrics(s,run_account(s.data,c,arm),base))
        print(key,len(results),"条回放，完成逐次撤销和窗口检查",flush=True)
        for width in (20,60,120):
            boot.extend(dict(候选=s.pool,范围=s.scope,**x) for x in tests(paths,width))
    for name,rows in (("账户回放",results),("大涨首选去向",events),("捕获汇总",list(capture_totals(events))),
                      ("埋伏成交",trades),("逐次撤销",changes),("去赢家重放",drop),("主样本净值",nav),
                      ("敏感性",extras),("两年窗口",list(rollups(results))),("配对重抽",boot)):
        write_csv(out/(name+".csv"),rows)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=OUT)
    run(parser.parse_args().out)

