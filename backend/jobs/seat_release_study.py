"""足额一席的释放时点。启动主回放及检查，所有输出位于独立研究目录。"""
import argparse
from pathlib import Path
from statistics import median

from jobs.capture_study import (ALL,EX,MAIN,POST,REPORTS,Case,capture_totals,crosscheck,
                                event_record,prepare,sat_result,scenarios,tests,write_csv)
from jobs.dynamic_entry import BASE as OLD, Book
from jobs.dynamic_entry_study import measures
from jobs.dynamic_entry_audit import delta
from jobs.seat_release import ARMS,BASE,CHECKS,Replay
from strategy_lab.robustness import log_path

OUT = REPORTS/"seat_release_study"


def baseline(s,case):
    base = Replay(s.data,case,BASE).run()
    if case.group!="两年":
        old = Book(s.data,case,OLD).run()
        if (base.curve!=old.curve or base.orders!=old.orders or base.tx!=old.tx or
                base.ledger!=old.ledger):
            raise ValueError(("上轮基准不一致",s.pool,s.scope,case.name))
    if case.name==MAIN:
        crosscheck(s,base)
    return base


def winners(base):
    ranked = sorted((t for t,x in base.closed.items() if x["pnl"]>0),
                    key=lambda t:-base.closed[t]["pnl"])
    return {"前三":ranked[:3],"赚两成":[t for t in ranked if base.closed[t]["pct"]>=20],
            "盈利":ranked}


def retained(r,base):
    info = {}
    for title,signals in winners(base).items():
        prior = sum(base.closed[t]["pnl"] for t in signals)
        kept = [t for t in signals if t in r.bought]
        now = sum(sat_result(r,t) for t in kept)
        info.update({title+"原笔数":len(signals),title+"保留":len(kept),
                     title+"原利润":round(prior,2),title+"现利润":round(now,2),
                     title+"保留率":round(now/prior*100,3) if prior else None})
    return info


def label(s,r):
    return dict(候选=s.pool,范围=s.scope,方案=r.change.name)


def report(s,r,base):
    row = measures(s,r,base)
    for key in ("加仓信号","加仓成交","配对次数","减持让位次数","双席天数"):
        del row[key]
    common = set(r.bought)&set(base.bought)
    overlap = r.ctrl.overlap.keys() & r.bought.keys()
    row.update(retained(r,base),重叠时提名=len(r.ctrl.overlap),重叠提名成交=len(overlap),
        同日原埋伏=len(common),同日埋伏差=round(sum(sat_result(r,t)-sat_result(base,t) for t in common),2),
        新增埋伏净利=round(sum(sat_result(r,t) for t in r.bought.keys()-common),2),
        未再买入原净利=round(sum(sat_result(base,t) for t in base.bought.keys()-common),2),
        预算较低天数=sum(a<b for a,b in zip(r.ctrl.limits,base.ctrl.limits,strict=True)),
        预算较高天数=sum(a>b for a,b in zip(r.ctrl.limits,base.ctrl.limits,strict=True)))
    return row


def decision(r,t,code):
    d = r.days[t]
    return r.orders.get((d,code,"early"),r.ctrl.decisions.get(t,"未提名"))


def entry_rows(s,r,base):
    ranks = {t:i for i,t in enumerate(winners(base)["盈利"],1)}
    for t in sorted(r.bought.keys()|base.bought.keys()):
        e = s.data.picks[t]["early"]
        before,now = base.closed.get(t,{}),r.closed.get(t,{})
        b = s.labs[t]
        when = r.ctrl.promoted.get(t)
        gain,trim,qty = r.ctrl.released.get(t,(None,None,None))
        old = r.ctrl.overlap.get(t,())
        yield dict(**label(s,r),代码=e.code,信号日=r.days[t],原成交=int(t in base.bought),
            现成交=int(t in r.bought),原决策=decision(base,t,e.code),现决策=decision(r,t,e.code),
            原盈利排名=ranks.get(t),原金额=base.open_log.get((t,False),{}).get("新增市值"),
            现金额=r.open_log.get((t,False),{}).get("新增市值"),
            原净收益率=before.get("pct"),现净收益率=now.get("pct"),
            原净收益=sat_result(base,t),现净收益=sat_result(r,t),
            原卖出日=before.get("exit"),现卖出日=now.get("exit"),现退出=now.get("reason"),
            原持仓给出名额=" ".join(r.bought[j].code for j in old),
            买入日=r.days[t+1] if t in r.bought else "",
            释放日=r.days[when] if when is not None else "",释放时浮盈=gain,
            释放前已减半日=r.days[trim] if trim is not None else "",已减股数=qty,
            窗口=b["状态"],大涨=b["大涨"],次开未破前高=b["次开未破前高"],突破日=b["突破日"])


def trend_rows(s,r,base):
    def transactions(x):
        return {(k,d):v for (k,d),v in x.ledger.items() if x.ctrl.entries[k,d]=="A"}
    a,b = transactions(r),transactions(base)
    for k,d in sorted(a.keys()|b.keys(),key=lambda x:x[::-1]):
        day = r.days[s.data.idx[d]-1]
        yield dict(**label(s,r),股票=k,买入日=d,原决策=base.orders.get((day,k,"A"),""),
            现决策=r.orders.get((day,k,"A"),""),原净利=b.get((k,d)),现净利=a.get((k,d)),
            差额=round(a.get((k,d),0)-b.get((k,d),0),2))


def influence(s,r):
    for t,when in sorted(r.ctrl.promoted.items()):
        alt = Replay(s.data,r.case,r.change,skip=(t,)).run()
        if r.curve[:when-r.begin+1]!=alt.curve[:when-r.begin+1]:
            raise ValueError("撤销前净值出现差异")
        extra = r.bought.keys()-alt.bought.keys()
        lost = alt.bought.keys()-r.bought.keys()
        yield dict(方案=r.change.name,代码=r.bought[t].code,信号日=r.days[t],释放日=r.days[when],
            原交易利润=sat_result(r,t),取消后原交易利润=sat_result(alt,t),新增埋伏=len(extra),
            少买埋伏=len(lost),取消后回撤=-alt.info["dd"],停止开仓=alt.ctrl.locked,**delta(r,alt))


def rollup(rows):
    for pool in sorted({x["候选"] for x in rows}):
        for scope in sorted({x["范围"] for x in rows if x["候选"]==pool}):
            sample = [r for r in rows if r["候选"]==pool and r["范围"]==scope and r["分组"]=="两年"]
            baseline = {x["情景"]:x for x in sample if x["方案"]==BASE.name}
            if not baseline:
                continue
            for arm in ARMS[1:]:
                part = [r for r in sample if r["方案"]==arm.name]
                diff = [r["收益差"] for r in part]
                both = sum(r["收益差"]>0 and r["每万元百日净收益"]>baseline[r["情景"]]["每万元百日净收益"]
                           for r in part)
                yield dict(候选=pool,范围=scope,方案=arm.name,窗口数=len(part),收益领先=sum(x>0 for x in diff),
                           收益相同=diff.count(0),双领先=both,收益差中位=round(median(diff),3),
                           最差差额=min(diff),最好差额=max(diff),最差回撤=max(r["最大回撤"] for r in part),
                           停开=sum(r["停止开仓"] for r in part))


def collect(out):
    sets = prepare()
    rows,checks,nav,orders,events,entries,trend,undo,resampled = [],[],[],[],[],[],[],[],[]
    cases = [c for c in scenarios() if c.group!="邻近"]+[Case("两例后",POST)]
    for key,s in sets.items():
        paths = {}
        for case in cases:
            base = baseline(s,case)
            for arm in ARMS:
                r = base if arm==BASE else Replay(s.data,case,arm).run()
                rows.append(report(s,r,base))
                if case.name!=MAIN:
                    continue
                meta = label(s,r)
                paths[arm.name] = log_path([x["equity"] for x in r.curve],case.capital)
                entries.extend(entry_rows(s,r,base))
                trend.extend(trend_rows(s,r,base))
                events.extend(event_record(s,r,base,t) for t in s.anchors)
                orders.extend(dict(**meta,**x) for x in r.audit)
                for i,x in enumerate(r.curve):
                    nav.append(dict(**meta,日期=x["day"],净值=x["equity"],仓位=x["exposure"],
                        持股数=x["count"],埋伏数=r.ctrl.positions[x["day"]][0],
                        已释放持仓=r.ctrl.role_count[i+r.begin],回撤=-x["dd"],
                        当天预算=r.ctrl.limits[i],原版预算=base.ctrl.limits[i],
                        净值差=round(x["equity"]-base.curve[i]["equity"],2)))
                if key==("原版",ALL):
                    undo.extend(influence(s,r))
            if case.name in (MAIN,"近期","长样本","联合压力","晚买一天","晚卖一天","10万本金"):
                for arm in CHECKS:
                    checks.append(report(s,Replay(s.data,case,arm).run(),base))
        print(key,len(rows),"条主情景",flush=True)
        for width in (20,60,120):
            resampled.extend(dict(候选=s.pool,范围=s.scope,**x) for x in tests(paths,width))
    for name,data in (("账户回放",rows),("敏感性",checks),("主样本净值",nav),("预算核对",orders),
                      ("首选去向",events),("捕获汇总",list(capture_totals(events))),("埋伏对照",entries),
                      ("趋势对照",trend),("逐次撤销",undo),("配对重抽",resampled),
                      ("两年窗口",list(rollup(rows)))):
        write_csv(out/(name+".csv"),data)
    return entries


def exclusions(out,entries):
    wins = [x for x in entries if x["候选"]=="原版" and x["范围"]==ALL and x["现卖出日"]
            and x["现净收益"]>0]
    omit = {}
    for k in (2,3):
        codes = set()
        for arm in ARMS:
            ordered = sorted((x for x in wins if x["方案"]==arm.name),key=lambda x:-x["现净收益"])
            codes.update(x["代码"] for x in ordered[:k])
        omit[f"去各组前{k}并集"] = codes
    table = []
    for (_,name),s in prepare(omit).items():
        for case in scenarios():
            if case.group!="两年" and case.name not in (MAIN,"近期","长样本","联合压力"):
                continue
            base = Replay(s.data,case,BASE).run()
            for arm in ARMS:
                r = base if arm==BASE else Replay(s.data,case,arm).run()
                if any(code in omit[name] for code,_ in r.ledger):
                    raise ValueError("仍有剔除股票交易")
                table.append(dict(剔除股票=" ".join(sorted(omit[name])),**report(s,r,base)))
        print(name,len(table),flush=True)
    write_csv(out/"共同剔除.csv",table)
    write_csv(out/"剔除后窗口.csv",list(rollup(table)))


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    entries = collect(out)
    exclusions(out,entries)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=OUT)
    run(parser.parse_args().out)
