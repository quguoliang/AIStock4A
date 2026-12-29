"""事后归因。固定四个方案，统一剔除相同的赢家，并追查单次换股对风险预算的影响。"""
import argparse
from pathlib import Path

from jobs.capture_study import (ALL, BASE, MAIN, MAIN_ARMS, OUT, Case, metrics, prepare,
                                read, run_account, write_csv)
from jobs.capture_rules import SWAP
from strategy_lab.allocation import value


def ledger(r):
    by_trade = {(x["code"],x["entry"]):x for x in r.tx}
    for code,p in r.ctrl.held.items():
        entry = r.ctrl.ctx.days[p.entry]
        by_trade[code,entry] = dict(pnl=round(value(p)+p.trim_cash-p.debit,2),
                                    amount=round(p.debit/(1+.0008*r.case.costs),2))
    return by_trade


def trace(s,t):
    main = run_account(s.data,Case(MAIN),SWAP)
    alt = run_account(s.data,Case(MAIN),SWAP,omit=(t,))
    if t not in main.ctrl.swaps or t in alt.bought:
        raise ValueError("取消的换股与原始动作不符")
    days = s.data.ctx.days
    dates = days[main.begin:main.end]
    trades = [ledger(r) for r in (main,alt)]
    nav = []
    for i,day in enumerate(dates):
        if day<days[t]:
            continue
        x,y = main.curve[i],alt.curve[i]
        nav.append(dict(日期=day,保留净值=x["equity"],取消净值=y["equity"],
                        净值差=round(x["equity"]-y["equity"],2),保留回撤=-x["dd"],取消回撤=-y["dd"],
                        保留预算=main.ctrl.limits[i],取消预算=alt.ctrl.limits[i],
                        保留持股=x["count"],取消持股=y["count"]))
    records = []
    for code,entry in sorted(set(trades[0])|set(trades[1]),key=lambda pair:pair[::-1]):
        a,b = (x.get((code,entry),{}) for x in trades)
        records.append(dict(股票=code,买入日=entry,保留来源=main.ctrl.entries.get((code,entry),""),
            取消来源=alt.ctrl.entries.get((code,entry),""),保留金额=a.get("amount"),取消金额=b.get("amount"),
            保留退出=a.get("exit"),取消退出=b.get("exit"),保留净利=a.get("pnl"),取消净利=b.get("pnl"),
            贡献差=round(a.get("pnl",0)-b.get("pnl",0),2)))
    if abs(sum(x["贡献差"] for x in records)-nav[-1]["净值差"])>1:
        raise ValueError("逐笔贡献差不符")
    return records,nav


def audit(out):
    def main(n):
        return [x for x in read(out/(n+".csv")) if x["候选"]=="原版" and x["范围"]==ALL]
    swaps = [x for x in main("逐次撤销") if x["方案"]==SWAP.name]
    event = max(swaps,key=lambda x:float(x["原方案减撤销净利"]))
    omitted = {ALL:set(),"共同去换股关键股":{event["股票"]}}
    closed = [x for x in main("埋伏成交") if x["卖出日"] and float(x["净收益"])>0]
    for k in (2,3):
        top = set()
        for change in MAIN_ARMS:
            wins = sorted((x for x in closed if x["方案"]==change.name),
                          key=lambda x:-float(x["净收益"]))
            top.update(x["代码"] for x in wins[:k])
        omitted[f"共同去各组前{k}并集"] = top
    pools = prepare(omitted)
    raw = pools["原版",ALL]
    diff,path = trace(raw,raw.data.idx[event["信号日"]])
    if abs(float(event["原方案减撤销净利"])-path[-1]["净值差"])>.01:
        raise ValueError("换股影响与主回放不匹配")
    rows = []
    for (_,name),s in pools.items():
        case = Case(MAIN)
        base = run_account(s.data,case,BASE)
        for arm in MAIN_ARMS:
            r = base if arm==BASE else run_account(s.data,case,arm)
            if any(code in omitted[name] for code,_ in r.ctrl.entries):
                raise ValueError("剔除股票有成交")
            rows.append(dict(统一剔除=" ".join(sorted(omitted[name])),**metrics(s,r,base)))
    write_csv(out/"统一剔除.csv",rows)
    write_csv(out/"换股贡献差.csv",diff)
    write_csv(out/"换股后净值.csv",path)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=OUT)
    audit(parser.parse_args().out)
