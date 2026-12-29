"""独立检验前高和 MA60 两层限制。只读历史研究输入，输出到单独的目录。"""
import argparse
from dataclasses import replace
from math import expm1, fsum
from pathlib import Path
from random import Random
from statistics import fmean, median
from types import SimpleNamespace

from jobs.entry_position_signals import BASE, CAPS, EXTRA, FINE, GRID, M_BINS, OUT, WIDE, generate, label
from jobs.exit_study import inputs, read
from jobs.six_entry_signals import CACHE, END, LONG, START, REPORTS
from jobs.six_entry_study import Case, compare_trend, replay, scenarios, validate
from jobs.strategy_lab import write_csv
from strategy_lab.allocation import Context
from strategy_lab.combo import attribution
from strategy_lab.robustness import log_path, resample_pair
from strategy_lab.signals import Signal

AUX = (tuple(f"距离段{n}" for n in range(1,11))+
       tuple(f"D{n}偏离段{m or '以上'}" for n in (3,4) for m in M_BINS)+EXTRA)
RET, EFF = "累计收益", "每万元百日净收益"
MAIN = "主样本"
YEARS = range(2023,2027)
CHECKS = ("晚买一天","晚卖一天","成本翻倍","联合压力")
DATES = (MAIN,"长样本","近期")
CASES = tuple(c for c in scenarios() if c.group not in ("两年","邻近")) + tuple(
    Case(f"训练至{y-1}",LONG,f"{y}-01-01","训练") for y in YEARS)


def prepare(out):
    rows = read(out/"picks.csv")
    args = SimpleNamespace(cache=CACHE,end=END,reports=REPORTS)
    bench,tapes,groups,_ = inputs(args,extra_codes={r["code"] for r in rows})
    ctx = Context(bench,tapes,{})
    idx = {d:i for i,d in enumerate(bench)}
    picks = {("early",label(k)):[{} for _ in bench] for k in GRID+AUX+FINE}
    if set(r["rule"] for r in rows)!={key for _,key in picks}:
        raise ValueError("首选文件版本与本轮参数不一致")
    details = {}
    for r in rows:
        key,t = r["rule"],idx[r["day"]]
        if (key,t) in details:
            raise ValueError("每日只能有一个首选")
        details[key,t] = r
        picks["early",key][t]["early"] = Signal(r["code"],t,"early","缩量近前高",
                                                  float(r["rs"]),float(r["move"]))
    return SimpleNamespace(ctx=ctx,idx=idx,bench=bench,core=groups["trend"],picks=picks,details=details)


def simulate_key(data,k,c,omit=()):
    r = replay(data,"early",replace(c,variant=label(k)),omit)
    r.row["方案"] = label(k)
    return r


def adjacent(key):
    d,cap = key
    return [other for other in GRID
            if abs(other[0]-d)+abs(CAPS.index(other[1])-CAPS.index(cap))<=1]


def safe(row):
    return row["最大回撤"]<=15 and not row["停止开仓"]


def improvements(a,b):
    return a[RET]>b[RET] and a[EFF]>b[EFF]


def neighbor_stats(table,k):
    group = adjacent(k)
    return {m:round(median(table[g][m]-table[BASE][m] for g in group),4) for m in (RET,EFF)}


def choose(table,robust):
    """训练集单独传入。排除触及风险线的账户，可选邻域稳定性约束。"""
    choices = {}
    for k in GRID:
        if not safe(table[k]):
            continue
        if robust:
            local = neighbor_stats(table,k)
            if not improvements(table[k],table[BASE]) or min(local.values())<=0:
                continue
            choices[k] = (local[RET],table[k][RET])
        else:
            choices[k] = (table[k][RET],)
    return max(choices,key=choices.get,default=BASE)


def stats(r,b):
    row = r.row.copy()
    ratio = b.row["平均仓位"]/row["平均仓位"] if row["平均仓位"] else 1.
    adj = attribution(r.curve,b.curve,row["本金"],ratio)
    row.update(收益差=round(row[RET]-b.row[RET],3),效率差=round(row[EFF]-b.row[EFF],2),
               同仓位折算=adj["equal"],收益效率均领先=improvements(row,b.row))
    return row


def entries(data,k,r):
    tx = {(x["code"],x["signal"]):x for x in r.sat}
    for e in r.buys:
        m = data.details[label(k),e.day]
        day = data.ctx.days[e.day]
        x = tx.get((e.code,day))
        if e.code!=m["code"] or (x and x["entry"]!=data.ctx.days[e.day+1]):
            raise ValueError("首选与成交错位")
        yield dict(方案=label(k),信号日=day,代码=e.code,成交日=data.ctx.days[e.day+1],
                   距前高=float(m["gap"]),高于均线=float(m["offset"]),相对强度=e.rs,
                   当日候选数=int(m["size"]),持有日=x["sessions"] if x else None,
                   最差浮动=x["worst_close"] if x else None,退出=x["reason"] if x else "期末持仓",
                   已实现损益=x["pnl"] if x else None)


def run_grid(data,out):
    records,fills,daily,attrib = [],[],[],[]
    table,paths = {},{}
    for c in CASES:
        rowset = table[c.name] = {}
        keys = GRID+AUX if c.name in DATES+CHECKS+("早期","前段") else GRID
        ref = simulate_key(data,BASE,c)
        if c.name==MAIN:
            validate("early",ref)
        for k in keys:
            r = ref if k==BASE else simulate_key(data,k,c)
            row = rowset[k] = stats(r,ref)
            records.append(row)
            if c.name!=MAIN:
                continue
            paths[k] = log_path([x["equity"] for x in r.curve],c.capital)
            if k==WIDE and row[RET]!=67.562:
                raise ValueError("上轮 4% 对照不符")
            fills.extend(entries(data,k,r))
            attrib.append(compare_trend(ref,r))
            daily.extend(dict(方案=label(k),日期=x["day"],净值=x["equity"],仓位=x["exposure"],
                              回撤=-x["dd"],持股数=x["count"],埋伏席位=r.ctrl.positions[x["day"]][0])
                         for x in r.curve)
        print(c.name,len(rowset),"组完成",flush=True)
        if c.name==MAIN:
            write_csv(out/"主样本逐笔埋伏.csv",fills)
            write_csv(out/"主样本逐日净值.csv",daily)
            write_csv(out/"趋势损益拆分.csv",attrib)
    write_csv(out/"账户回放.csv",records)
    return table,paths,fills


def aggregate(out,table,fills):
    rows = []
    for k in GRID+AUX:
        subset = [s[k] for s in table.values() if k in s]
        main = table[MAIN][k]
        trades = [r for r in fills if r["方案"]==label(k)]
        closed = [r for r in trades if r["已实现损益"] is not None]
        local = neighbor_stats(table[MAIN],k) if k in GRID else {}
        row = dict(方案=label(k),前高上限=k[0] if k in GRID else None,
                   偏离上限=(k[1] or "不限") if k in GRID else None,
                   **{x:main[x] for x in (RET,"最大回撤","平均仓位","空仓天数",EFF,"同仓位折算",
                        "埋伏成交","埋伏净收益","趋势净收益","回撤减半日","收益差","效率差")},
                   距前高中位=round(median(x["距前高"] for x in trades),3),
                   高于均线中位=round(median(x["高于均线"] for x in trades),3),
                   胜率=round(100*fmean(x["已实现损益"]>0 for x in closed),2),
                   邻域收益差=local.get(RET),邻域效率差=local.get(EFF),
                   三期双领先=all(table[s][k]["收益效率均领先"] for s in DATES),
                   压力双领先数=sum(table[s][k]["收益效率均领先"] for s in CHECKS),
                   情景数=len(subset),最差收盘回撤=max(s["最大回撤"] for s in subset),
                   最差静态冲击=max(s["静态压力回撤"] for s in subset),
                   停开次数=sum(s["停止开仓"] for s in subset),全部通过风控=all(map(safe,subset)))
        for s in ("早期","前段","近期","长样本")+CHECKS:
            row[s+"收益"] = table[s][k][RET]
        rows.append(row)
    write_csv(out/"参数对照.csv",rows)
    return rows


def walk(data,out,table):
    tests,paths = [],[]
    for method in ("原版","训练最高","邻域筛选"):
        by_year = {}
        for y in YEARS:
            train = table[f"训练至{y-1}"]
            k = BASE if method=="原版" else choose(train,method=="邻域筛选")
            by_year[y] = label(k)
            x = table[str(y)][k]
            tests.append(dict(方法=method,测试年=y,训练截止=train[k]["结束"],选择=label(k),
                              训练收益差=train[k]["收益差"],测试收益=x[RET],测试收益差=x["收益差"],
                              测试效率=x[EFF],测试效率差=x["效率差"],最大回撤=x["最大回撤"],
                              与原版相比双领先=x["收益效率均领先"]))
        # 跨年只切换新信号。待成交、持仓、风控峰值、周名额和现金原样承接。
        data.picks["early",method] = [data.picks["early",by_year.get(int(day[:4]),label(BASE))][i]
                                     for i,day in enumerate(data.bench)]
        for name,opts in [("常规",{}),("联合压力",dict(delay=2,lag=1,costs=2))]:
            paths.append(simulate_key(data,method,Case(name,"2023-01-01",**opts)).row)
    write_csv(out/"逐年选参.csv",tests)
    write_csv(out/"连续前推.csv",paths)


def reality(paths,width,draws=5000):
    """成对循环区块最大值检验。79 组相对原版日对数收益分别去均值，同步抽区块。"""
    base = paths[BASE]
    n = len(base)
    steps,tail = divmod(n,width)
    totals,blocks = [],[]
    for k in GRID:
        if k==BASE:
            continue
        excess = [a-b for a,b in zip(paths[k],base,strict=True)]
        totals.append(fsum(excess))
        mean = totals[-1]/n
        cs = [0.]
        for x in excess*2:
            cs.append(cs[-1]+x-mean)
        blocks.append(([cs[i+width]-cs[i] for i in range(n)],
                       [cs[i+tail]-cs[i] for i in range(n)]))
    rng = Random(45290+width)
    observed = max(totals)
    maxima = []
    for _ in range(draws):
        index = [rng.randrange(n) for _ in range(steps)]
        end = rng.randrange(n)
        maxima.append(max(sum(full[i] for i in index)+last[end] for full,last in blocks))
    count = sum(m>=observed for m in maxima)
    return dict(区块日数=width,次数=draws,比较数=len(blocks),最好组相对净值增幅=round(100*expm1(observed),3),
                达到观测值次数=count,单侧校正值=round((1+count)/(draws+1),5))


def diagnostics(data,out,table,paths):
    peak = choose(table[MAIN],False)
    train = choose(table["训练至2024"],True)
    focus = list(dict.fromkeys((BASE,WIDE,(3,20),(4,20),peak,train,(1,None),(1,25),
                               choose(table[MAIN],True))))
    rolls,deleted,intervals = [],[],[]
    for c in scenarios():
        if c.group!="两年":
            continue
        base = simulate_key(data,BASE,c)
        for k in focus:
            r = base if k==BASE else simulate_key(data,k,c)
            rolls.append(stats(r,base))
    for k in focus:
        ref = simulate_key(data,k,Case(MAIN))
        winners = sorted((x for x in ref.sat if x["pnl"]>0),key=lambda x:-x["pnl"])
        for n in (1,2,3):
            skip = {data.idx[x["signal"]] for x in winners[:n]}
            r = simulate_key(data,k,Case(MAIN),skip)
            deleted.append(dict(方案=label(k),删除数=n,原收益=ref.row[RET],重放收益=r.row[RET],
                                重放回撤=r.row["最大回撤"],重放效率=r.row[EFF],停止开仓=r.row["停止开仓"],
                                删除日期=" ".join(data.ctx.days[t] for t in sorted(skip))))
        if k!=BASE:
            for width in (20,60,120):
                s = resample_pair(paths[k],paths[BASE],width)
                intervals.append(dict(方案=label(k),区块日数=width,次数=s["draws"],收益差=table[MAIN][k]["收益差"],
                                      下界=s["low"],中位=s["median"],上界=s["high"]))
    write_csv(out/"两年起跑.csv",rolls)
    write_csv(out/"去赢家重放.csv",deleted)
    write_csv(out/"配对区间.csv",intervals)
    write_csv(out/"多重比较.csv",[reality(paths,width) for width in (20,60,120)])


def boundary(data,out):
    """事后边界检查。同步去掉同一只股票同一信号日的补充首选，保持趋势仓不变。"""
    fine,skips,closed = [],[],[]
    for c in CASES:
        if c.name not in DATES+CHECKS+("10万本金","10万联合压力","前段"):
            continue
        ref = simulate_key(data,BASE,c)
        for k in FINE+((1,15),(1,20),(1,25),(1,None)):
            r = simulate_key(data,k,c)
            fine.append(stats(r,ref))
    ref = simulate_key(data,(1,20),Case(MAIN))
    biggest = sorted(ref.sat,key=lambda x:-x["pnl"])[:2]
    omit = {(x["code"],data.idx[x["signal"]]) for x in biggest}
    for k in (BASE,(1,None),(1,15),(1,20),(1,25),WIDE):
        key = label(k)
        blocked = {t for code,t in omit if data.details.get((key,t),{}).get("code")==code}
        for c in CASES:
            if c.name not in (MAIN,"联合压力"):
                continue
            r = simulate_key(data,k,c)
            dropped = simulate_key(data,k,c,blocked)
            skips.append(dict(方案=key,情景=c.name,原收益=r.row[RET],共同排除后收益=dropped.row[RET],
                         共同排除后回撤=dropped.row["最大回撤"],共同排除后效率=dropped.row[EFF],
                         匹配首选数=len(blocked)))
            closed.extend(dict(方案=key,情景=c.name,**x) for x in r.sat)
    write_csv(out/"追加边界回放.csv",fine)
    write_csv(out/"统一排除两次信号.csv",skips)
    write_csv(out/"重点组埋伏平仓.csv",closed)
    window_exclusions(data,out,omit)


def window_exclusions(data,out,omit=None):
    """事后压力测试。对所有起点固定排除同一对股票和日期，不能据此选股。"""
    if omit is None:
        ref = simulate_key(data,(1,20),Case(MAIN))
        omit = {(x["code"],data.idx[x["signal"]]) for x in
                sorted(ref.sat,key=lambda x:-x["pnl"])[:2]}
    rows = []
    for c in scenarios():
        if c.group!="两年":
            continue
        for k in (BASE,(1,20),(1,None)):
            blocked = {t for code,t in omit if data.details.get((label(k),t),{}).get("code")==code}
            before = simulate_key(data,k,c)
            after = simulate_key(data,k,c,blocked)
            if k==BASE:
                base = after
            row = stats(after,base)
            row.update(原收益=before.row[RET],原成交匹配笔数=sum((e.code,e.day) in omit for e in before.buys))
            rows.append(row)
    write_csv(out/"两年窗口排除同两笔.csv",rows)


def run(out):
    data = prepare(out)
    table,paths,fills = run_grid(data,out)
    aggregate(out,table,fills)
    walk(data,out,table)
    diagnostics(data,out,table,paths)
    boundary(data,out)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers",type=int,default=5)
    parser.add_argument("--out",type=Path,default=OUT)
    parser.add_argument("--reuse-signals",action="store_true",help="限同一快照、同一版本的首选文件")
    args = parser.parse_args()
    if not args.reuse_signals:
        generate(args.out,args.workers)
    run(args.out)
