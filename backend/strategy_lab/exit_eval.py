"""退出规则的逐笔反事实和有约束账户分别统计。"""
from collections import Counter
from datetime import date
from statistics import fmean, median

from .portfolio import Plan, Position, simulate, trim_once
from .signals import NO_SELL
from .timing import Trace, summary, resample


def run_account(key, policy, cases, data, bench, tapes, start, case):
    opts = cases[case][3].copy()
    lag = opts.pop("exit_lag",0)
    plan = Plan(key,"break",resize=True,**opts)
    trace = Trace()
    result, curve, tx = simulate(plan,tapes,data,bench,start,trace=trace,exit_lag=lag,exit_policy=policy)
    days = list(bench)
    begin = days.index(result["start"])
    s = summary(plan,result,curve,tx,trace,data,begin,len(days))
    s["blocked_exits"] = sum(r["waited"]>lag for r in tx)
    s["waited"] = sum(r["waited"]-lag for r in tx)
    s["time_pnl"] = result["exits"].get("时间退出",{}).get("pnl",0)
    s["trimmed"] = result["counts"].get("trimmed",0)
    s["reasons"] = {k:dict(n=r["n"],pnl=r["pnl"],avg=r["avg"]) for k,r in result["exits"].items()}
    winners = [r for r in tx if r["peak"]>8]
    s["winners"] = len(winners)
    s["reversed"] = sum(r["pct"]<=0 for r in winners)
    s["giveback"] = round(fmean(r["peak"]-r["pct"] for r in winners),3) if winners else None
    if case in ("full","stress","half","half_stress","sell_late"):
        s["quarters"] = resample(days[begin:],[r["equity"] for r in curve],plan.capital)
    return s,curve,tx,trace


def fixed_entry(policy, signal, tx, tape, entries, days, dates):
    """固定同一笔原始成交，隔离退出效果。新卖出日可改变持有期，不让新增资金影响结果。"""
    i = entries[tx["entry"]]
    amount = tape.raw_open[i]*tx["shares"]
    p = Position(signal,i,tape.opening[i],amount,amount*1.0008,tx["shares"],tape.opening[i])
    for t in range(i,len(days)):
        if tape.opening[t] and not tape.flags[t]&NO_SELL:
            if p.trigger is not None:
                proceeds = p.trim_cash+p.amount*tape.opening[t]/p.price*.9987
                return round(proceeds-p.debit,2),days[t],p.reason
            if p.trim_at is not None:
                trim_once(p,t,tape.opening[t],.0013)
                p.trim_at = None
        if not tape.close[t]:
            continue
        p.last = tape.close[t]
        if p.trigger is None:
            why = policy(p,t,p.last,(dates[t]-dates[i]).days,tape)
            if why:
                p.reason,p.trigger = why,t
        p.peak = max(p.peak,round((p.last/p.price-1)*100,2))
    return round(p.trim_cash+p.amount*p.last/p.price-p.debit,2),"","未平仓"


def fixed_comparison(key,policy,baseline,daily,tapes,days):
    dates = [date.fromisoformat(d) for d in days]
    idx = {d:i for i,d in enumerate(days)}
    rows = []
    for tx in baseline:
        code = tx["code"]
        e = next(e for e in daily[idx[tx["signal"]]]["break"] if e.code==code)
        pnl,end,reason = fixed_entry(policy,e,tx,tapes[code],idx,days,dates)
        if key=="base" and (pnl,end,reason)!=(tx["pnl"],tx["exit"],tx["reason"]):
            raise ValueError("固定入场与原始交易不符")
        extra = (idx[end] if end else len(days)-1)-idx[tx["exit"]]
        rows.append(dict(rule=key,code=code,signal=tx["signal"],entry=tx["entry"],base_exit=tx["exit"],
                         base_reason=tx["reason"],base_pnl=tx["pnl"],exit=end,reason=reason,pnl=pnl,
                         delta=round(pnl-tx["pnl"],2),extra=extra))
    timed = [r for r in rows if r["base_reason"]=="时间退出"]
    stats = dict(delta=round(sum(r["delta"] for r in rows),2),
                 time_delta=round(sum(r["delta"] for r in timed),2),time_n=len(timed),
                 time_better=sum(r["delta"]>0 for r in timed),time_worse=sum(r["delta"]<0 for r in timed),
                 time_more_days=sum(r["extra"] for r in timed),
                 time_median=round(median(r["delta"] for r in timed),2) if timed else None,
                 still_open=sum(not r["exit"] for r in rows))
    return stats,rows


def time_review(trades,tapes,days):
    idx = {d:i for i,d in enumerate(days)}
    records = []
    for tx in trades:
        if tx["reason"]!="时间退出":
            continue
        tape = tapes[tx["code"]]
        t,buy,sold = (idx[tx[k]] for k in ("trigger","entry","exit"))
        trigger = round(100*(tape.close[t]/tape.opening[buy]-1),2)
        records.append(dict(code=tx["code"],entry=tx["entry"],trigger=tx["trigger"],exit=tx["exit"],
                         pnl=tx["pnl"],pct=tx["pct"],trigger_pct=trigger,peak=tx["peak"],
                         age=(date.fromisoformat(tx["trigger"])-date.fromisoformat(tx["entry"])).days,
                         above=tape.close[t]>=tape.ma10[t],sold=sold))
        for n in (5,10,20):
            j = sold+n
            while j<len(days) and (not tape.opening[j] or tape.flags[j]&NO_SELL):
                j += 1
            diff = ""
            if j<len(days):
                diff = round(100*(tape.opening[j]/tape.opening[sold]-1),5)
            records[-1]["after"+str(n)] = diff
            records[-1]["day"+str(n)] = days[j] if j<len(days) else ""
    groups = dict(all=records,negative=[r for r in records if r["trigger_pct"]<0],
                  flat=[r for r in records if r["trigger_pct"]>=0],
                  above=[r for r in records if r["above"]],below=[r for r in records if not r["above"]])
    out = {}
    for key,rows in groups.items():
        out[key] = dict(n=len(rows), pnl=round(sum(r["pnl"] for r in rows),2),
                        wins=sum(r["pct"]>0 for r in rows),
                        avg=round(fmean(r["pct"] for r in rows),4) if rows else None)
        for n in (5,10,20):
            x = [r["after"+str(n)] for r in rows if r["after"+str(n)]!=""]
            out[key][str(n)] = dict(n=len(x),positive=sum(v>0 for v in x),
                avg=round(fmean(x),4) if x else None,median=round(median(x),4) if x else None,
                up8=sum(v>=8 for v in x),down8=sum(v<=-8 for v in x))
    return out,records


def displaced(base, trace, baseline, days):
    a,b = base.orders,trace.orders
    missed = {k for k,v in a.items() if v=="bought" and b.get(k)!="bought"}
    added = {k for k,v in b.items() if v=="bought" and a.get(k)!="bought"}
    why = Counter(b.get(k) for k in missed)
    missing = {(code,days[t]) for code,t,_ in missed}
    lost = [tx for tx in baseline if (tx["code"],tx["signal"]) in missing]
    return dict(skipped=len(missed),added=len(added),cap=why["full"]+why["capital"],
                locked=why["held"]+why["cooldown"],
                profitable_skipped=sum(t["pnl"]>0 for t in lost),
                forgone=round(sum(t["pnl"] for t in lost),2))
