"""在已完成的主回放上定位预算和收益来源，不再增加策略。"""
import argparse
from pathlib import Path

from jobs.dynamic_entry import PRIMARY, Book
from jobs.dynamic_entry_study import ALL, MAIN, OUT, Case, prepare, write_csv
from jobs.exit_study import read


def delta(a,b):
    ca,cb = a.ctrl,b.ctrl
    def orders(r,kind):
        return {key:v for key,v in r.ledger.items() if r.ctrl.entries[key]==kind}
    def effect(kind):
        first,second = orders(a,kind),orders(b,kind)
        paired = first.keys() & second.keys()
        shared = sum(first[k]-second[k] for k in paired)
        diff = sum(first.values())-sum(second.values())
        return round(shared,2),round(diff-shared,2)
    core,displaced = effect("A")
    extra,changed = effect("early")
    days = [x["day"] for x in a.curve]
    low = [d for d,p,q in zip(days,ca.limits,cb.limits,strict=True) if p<q]
    high = [d for d,p,q in zip(days,ca.limits,cb.limits,strict=True) if p>q]
    total = round(a.info["pnl"]-b.info["pnl"],2)
    if abs(total-core-displaced-extra-changed)>1:
        raise ValueError("贡献未核平")
    return dict(原累计=a.info["total"],对比累计=b.info["total"],原减对比净利=total,
                同日同股趋势差=core,其他趋势差=displaced,同日同股埋伏差=extra,其他埋伏差=changed,
                原预算较高日数=len(high),原预算较低日数=len(low),
                首次预算较高=high[0] if high else "",首次预算较低=low[0] if low else "")


def run(out):
    data = prepare({ALL:set()})["原版",ALL].data
    changes = read(out/"逐次撤销.csv")
    rows = []
    for arm in PRIMARY:
        r = Book(data,Case(MAIN),arm).run()
        for name,kw in (("成本翻倍",{"costs":2}),("联合压力",{"delay":2,"lag":1,"costs":2})):
            prev = Book(data,Case(name,**kw),arm).run()
            rows.append(dict(方案=arm.name,对比=name,股票="",信号日="",**delta(r,prev)))
        sample = [x for x in changes if x["方案"]==arm.name]
        if not sample:
            continue
        event = max(sample,key=lambda x:abs(float(x["保留减撤销组合净利"])))
        prev = Book(data,Case(MAIN),arm,skip=(data.idx[event["信号日"]],)).run()
        values = delta(r,prev)
        if abs(float(event["保留减撤销组合净利"])-values["原减对比净利"])>.01:
            raise ValueError("取消动作复现不符")
        rows.append(dict(方案=arm.name,对比="取消单次影响最大的动作",
                         股票=event["股票"],信号日=event["信号日"],**values))
    write_csv(out/"预算差异归因.csv",rows)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=OUT)
    run(parser.parse_args().out)
