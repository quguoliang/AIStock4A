"""事后核查预设的减仓后一日对照。不再搜索入场规则。"""
import argparse
from pathlib import Path

from jobs.capture_study import tests,read
from jobs.seat_release_study import (ALL, MAIN, BASE, ARMS, CHECKS, Case, Replay, prepare,
                                     entry_rows, event_record, influence, report, scenarios,
                                     log_path, write_csv, OUT)


def run(out):
    wait = next(x for x in CHECKS if x.wait==1)
    data = prepare({ALL:set()})["原版",ALL]
    base = Replay(data.data,Case(MAIN),BASE).run()
    r = Replay(data.data,Case(MAIN),wait).run()
    expected = next(x for x in read(out/"敏感性.csv") if x["情景"]==MAIN and x["候选"]=="原版"
                    and x["范围"]==ALL and x["方案"]==wait.name)
    if r.info["total"]!=float(expected["累计收益"]):
        raise ValueError("敏感性结果未复现")
    paths = {}
    for arm in ARMS+CHECKS:
        account = Replay(data.data,Case(MAIN),arm).run()
        paths[arm.name] = log_path([x["equity"] for x in account.curve],account.case.capital)
    sample = []
    for width in (20,60,120):
        for x in tests(paths,width):
            x["九组单侧校正值"] = x.pop("单侧三组校正值")
            sample.append(x)
    write_csv(out/"九组校正.csv",sample)
    write_csv(out/"次日释放首选.csv",[event_record(data,r,base,t) for t in data.anchors])
    write_csv(out/"次日释放流水.csv",list(entry_rows(data,r,base)))
    write_csv(out/"次日释放撤销.csv",list(influence(data,r)))
    extra = set(r.bought)-set(base.bought)
    chosen = max((t for t in extra if t in r.closed),key=lambda t:r.closed[t]["pnl"])
    signal = data.data.ctx.days[chosen]
    code = r.bought[chosen].code
    print("次日释放最大新增盈利",code,signal,flush=True)
    excluded = prepare({"去最大新增股":{code}})["原版","去最大新增股"]
    rows = []
    for s in (data,excluded):
        for c in scenarios():
            if c.group=="邻近":
                continue
            b = Replay(s.data,c,BASE).run()
            for arm in (*ARMS,wait):
                replay = b if arm==BASE else Replay(s.data,c,arm).run()
                if s is excluded and any(k==code for k,day in replay.ledger):
                    raise ValueError("剔除无效")
                rows.append(dict(新增股=code,对应信号=signal,**report(s,replay,b)))
    write_csv(out/"次日释放复核.csv",rows)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,default=OUT)
    run(parser.parse_args().out)
