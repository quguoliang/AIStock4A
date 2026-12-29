"""独立运行，从旧收盘快照重建组合。事后标签只用于本模块的汇总核对。"""
import argparse
from pathlib import Path
from statistics import median

from jobs.capture_study import (ALL, EX, MAIN, POST, REPORTS, Case, capture_totals, crosscheck,
                                event_record, metrics, prepare, run_account, sat_result, scenarios,
                                tests, write_csv)
from jobs.dynamic_entry import BASE, CHECKS, PRIMARY, SPLIT, Arm, Book
from strategy_lab.robustness import log_path

OUT = REPORTS/"dynamic_entry_study"
HALF = Arm("单个半仓","half")


def match_previous(s,c,r):
    old = run_account(s.data,c,r.change)
    if (r.curve!=old.curve or r.orders!=old.orders or r.ctrl.entries!=old.ctrl.entries or
            [(x["code"],x["entry"],x["exit"],x["pnl"]) for x in old.tx]!=
            [(x["code"],x["entry"],x["exit"],x["pnl"]) for x in r.tx]):
        raise ValueError(("无法复现上轮",s.pool,s.scope,r.change.name,c.name))


def measures(s,r,base):
    m = metrics(s,r,base)
    for key in ("替换提名","替换买入","延退笔数"):
        del m[key]
    def trends(a):
        return {k:v for k,v in a.ledger.items() if a.ctrl.entries[k]=="A"}
    a,b = trends(r),trends(base)
    common = a.keys()&b.keys()
    unique_a,unique_b = a.keys()-common,b.keys()-common
    def sum_on(x,keys):
        return round(sum(x[j] for j in keys),2)
    m.update(原有趋势未成交数=len(unique_b),新增趋势笔数=len(unique_a),
             未成交趋势原净利=sum_on(b,unique_b),新增趋势净利=sum_on(a,unique_a),
             同股同日趋势损益差=round(sum_on(a,common)-sum_on(b,common),2),
             加仓信号=len(r.ctrl.pending),加仓成交=sum(v[2]=="bought" for v in r.adds.values()),
             配对次数=len(r.ctrl.pairs),减持让位次数=sum(x[1]>0 for x in r.shift.values()),
             转趋势数=len(r.ctrl.promoted),转后同时持有最多=max(r.ctrl.role_count.values()),
             原埋伏同时最多=max(r.ctrl.role_count[j]+r.ctrl.positions[r.days[j]][0]
                                  for j in range(r.begin,r.end)))
    return m


def all_entries(s,r,base):
    for t,e in r.bought.items():
        row = r.closed.get(t,{})
        lab = s.labs[t]
        signal,fill,result = r.adds.get(t,(None,None,""))
        when = r.ctrl.promoted.get(t)
        first = r.open_log[t,False]
        yield dict(候选=s.pool,范围=s.scope,方案=r.change.name,股票=e.code,信号日=r.days[t],
            买入日=r.days[t+r.case.delay],首笔金额=first["新增市值"],首笔上限=first["新增上限"],
            初始权重上限=round(r.ctrl.fraction[t],5),加仓确认日=r.days[signal] if signal is not None else "",
            尝试加仓日=r.days[fill] if fill is not None else "",加仓结果=result,
            加仓金额=r.open_log.get((t,True),{}).get("新增市值",0),
            转趋势日=r.days[when] if when is not None else "",
            卖出日=row.get("exit"),原因=row.get("reason","持仓"),持有日=row.get("sessions"),
            净收益率=row.get("pct"),净收益=sat_result(r,t),原版同日买入=int(t in base.bought),
            原版净收益=sat_result(base,t),窗口=lab["状态"],大涨=lab["大涨"],
            次开未破前高=lab["次开未破前高"],突破日=lab["突破日"],峰值涨幅=lab["峰值涨幅"])


def single_change(s,r):
    """每次只撤销一个动作，按原信号从头重算，后续资金影响不可相加。"""
    if r.change.kind=="add":
        times = [t for t,(_,_,status) in r.adds.items() if status=="bought"]
    elif r.change.kind=="move":
        times = r.ctrl.promoted
    elif r.change.kind=="pair":
        times = [t for t,pair in r.ctrl.pairs.items() if pair[-1]]
    else:
        return
    for key in times:
        alt = Book(s.data,r.case,r.change,skip=(key,)).run()
        t = key
        if r.change.kind=="move":
            t = r.ctrl.promoted[key]
        if r.change.kind=="add":
            t = r.adds[key][0]
        if r.curve[:t-r.begin+1]!=alt.curve[:t-r.begin+1]:
            raise ValueError("撤销前账户不匹配")
        code = s.data.picks[key]["early"].code
        yield dict(方案=r.change.name,股票=code,信号日=r.days[key],动作日=r.days[t],
            原当笔净利=sat_result(r,key),撤销后当笔净利=sat_result(alt,key),
            撤销后收益=alt.info["total"],撤销后回撤=-alt.info["dd"],
            原少于撤销笔数=len(alt.bought)-len(r.bought),
            保留减撤销组合净利=round(r.info["pnl"]-alt.info["pnl"],2),
            其中埋伏差额=round(r.sat_pnl-alt.sat_pnl,2),停止开仓=alt.ctrl.locked)


def windows(rows):
    for pool in ("原版","精选"):
        for scope in (ALL,EX):
            tmp = [r for r in rows if r["候选"]==pool and r["范围"]==scope and r["分组"]=="两年"]
            ref = {r["情景"]:r for r in tmp if r["方案"]==BASE.name}
            for arm in PRIMARY[1:]:
                part = [r for r in tmp if r["方案"]==arm.name]
                diffs = [r["收益差"] for r in part]
                both = sum(r["收益差"]>0 and r["每万元百日净收益"]>ref[r["情景"]]["每万元百日净收益"]
                           for r in part)
                yield dict(候选=pool,范围=scope,方案=arm.name,窗口数=len(part),
                    收益领先=sum(x>0 for x in diffs),双领先=both,收益差中位=round(median(diffs),3),
                    最小收益差=min(diffs),最大收益差=max(diffs),最差回撤=max(x["最大回撤"] for x in part),
                    停开=sum(x["停止开仓"] for x in part))


def common_exclusion(out,entries):
    wins = [x for x in entries if x["范围"]==ALL and x["候选"]=="原版" and x["卖出日"] and x["净收益"]>0]
    omit = {}
    for n in (2,3):
        tickers = set()
        for arm in PRIMARY:
            ranked = sorted((x for x in wins if x["方案"]==arm.name),key=lambda x:-x["净收益"])
            tickers.update(x["股票"] for x in ranked[:n])
        omit[f"去各组前{n}并集"] = tickers
    table = []
    for (_,key),s in prepare(omit).items():
        for arm in PRIMARY:
            r = Book(s.data,Case(MAIN),arm).run()
            if arm==BASE:
                base = r
            if any(code in omit[key] for code,_ in r.ledger):
                raise ValueError("剔除股票仍有成交")
            table.append(dict(剔除股票=" ".join(sorted(omit[key])),**measures(s,r,base)))
    write_csv(out/"共同剔除.csv",table)


def run(out):
    out.mkdir(exist_ok=True,parents=True)
    rows,extra,entries,events,daily,opens,pairs,single,boot = [],[],[],[],[],[],[],[],[]
    cases = [c for c in scenarios() if c.group!="邻近"]+[Case("两例后",POST)]
    for key,s in prepare().items():
        paths = {}
        for c in cases:
            for arm in PRIMARY+(SPLIT,HALF):
                if arm in (HALF,SPLIT) and c.group=="两年":
                    continue
                r = Book(s.data,c,arm).run()
                if arm==BASE:
                    base = r
                    if c.name==MAIN:
                        crosscheck(s,r)
                if arm in (BASE,SPLIT) and c.group!="两年":
                    match_previous(s,c,r)
                dest = rows if arm in PRIMARY else extra
                dest.append(measures(s,r,base))
                if c.name!=MAIN:
                    continue
                entries.extend(all_entries(s,r,base))
                events.extend(event_record(s,r,base,t) for t in s.anchors)
                if arm not in PRIMARY:
                    continue
                if key==("原版",ALL):
                    single.extend(single_change(s,r))
                paths[arm.name] = log_path([x["equity"] for x in r.curve],c.capital)
                tag = dict(候选=s.pool,范围=s.scope,方案=arm.name)
                opens.extend(dict(**tag,**x) for x in r.audit)
                for t,(code,old,gap,strong) in r.ctrl.pairs.items():
                    when,qty,cash = r.shift.get(t,(None,0,0.))
                    e = s.data.picks[t]["early"]
                    pairs.append(dict(**tag,信号日=r.days[t],旧股=code,新股=e.code,
                        新股领先点数=round(gap,3) if gap is not None else None,新股优先=int(strong),
                        调减股数=qty,卖出净额=cash,新股决策=r.orders.get((r.days[t],e.code,"early")),
                        新股净收益=sat_result(r,t),旧股净收益=sat_result(r,old)))
                for j,x in enumerate(r.curve,r.begin):
                    daily.append(dict(**tag,日期=x["day"],净值=x["equity"],仓位=x["exposure"],
                        持股数=x["count"],埋伏数=r.ctrl.positions[x["day"]][0],
                        转入趋势数=r.ctrl.role_count[j],回撤=-x["dd"]))
            if c.name in (MAIN,"近期","长样本","联合压力","晚买一天","晚卖一天","10万本金"):
                for arm in CHECKS:
                    extra.append(measures(s,Book(s.data,c,arm).run(),base))
        print(key,len(rows),"条主回放完成",flush=True)
        for width in (20,60,120):
            boot.extend(dict(候选=s.pool,范围=s.scope,**x) for x in tests(paths,width))
    for name,items in (("账户回放",rows),("敏感性",extra),("埋伏成交",entries),("大涨首选去向",events),
                       ("捕获汇总",list(capture_totals(events))),("主样本净值",daily),("开仓预算核对",opens),
                       ("强弱配对",pairs),("逐次撤销",single),("配对重抽",boot),("两年窗口",list(windows(rows)))):
        write_csv(out/(name+".csv"),items)
    common_exclusion(out,entries)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=OUT)
    run(parser.parse_args().out)
