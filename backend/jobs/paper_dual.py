"""盘后模拟。一个交易日一份不可覆盖的本地记录，默认仅查看，--close 推进到今日。"""
import argparse
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from data_paths import DATA_PATH
from jobs.paper_market import atomic, compute, prepare, snapshot
from jobs.strategy_lab import write_csv
from scheduler.calendar import CN_TZ, is_trading_day, next_trading_day
from strategy_lab.paper import BOOKS, CAPITAL, accounts, preview


def version():
    base = Path(__file__).resolve().parents[1]
    h = sha256()
    for file in ("engines/stage","engines/pivot","strategy_lab/signals","strategy_lab/history",
                 "strategy_lab/allocation","strategy_lab/portfolio","strategy_lab/timing",
                 "strategy_lab/exit_rules","strategy_lab/combo","strategy_lab/paper","jobs/paper_market"):
        h.update((base/(file+".py")).read_bytes())
    return h.hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save_once(path,row):
    """同目录中完整写入后创建硬链接。重复执行或并发时不可替换已有的收盘记录。"""
    path.parent.mkdir(exist_ok=True,parents=True)
    with NamedTemporaryFile(dir=path.parent,delete=False) as f:
        temp = Path(f.name)
    try:
        temp.write_text(json.dumps(row,ensure_ascii=False,allow_nan=False),encoding="utf-8")
        os.link(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def journal(folder,rule):
    records = []
    for path in sorted((folder/"sessions").glob("*.json")):
        row = read(path)
        if row["rule"]!=rule or row["capital"]!=CAPITAL:
            raise ValueError("模拟规则或本金已改变，请先核对版本，旧账未覆盖")
        if path.stem!=row["input"]["day"] or (records and records[-1]["next"]!=path.stem):
            raise ValueError("模拟日历不连续或文件名与切片不符")
        records.append(row)
    if records and accounts([r["input"] for r in records],records[-1]["next"])!=records[-1]["books"]:
        raise ValueError("冻结切片重放与已记账结果不符")
    return records


def add(folder,records,rule,session,now,names):
    day = session["day"]
    today = now.date().isoformat()
    if day>today or (records and records[-1]["next"]!=day) or not is_trading_day(day):
        raise ValueError("交易日错误，不能跳过缺失日期")
    if day==today and now.hour<16:
        raise ValueError("尚未进入盘后确认时段")
    nxt = next_trading_day(day).isoformat()
    b = accounts([r["input"] for r in records]+[session],nxt)
    alert = preview(session,b,nxt,names,records[-1]["books"] if records else None)
    if day!=today:
        alert["would_notify"] = False
    row = dict(rule=rule,capital=CAPITAL,input=session,books=b,webhook=alert,next=nxt,
               recorded=now.isoformat(),backfill=day!=today)
    save_once(folder/"sessions"/(day+".json"),row)
    records.append(row)


def publish(folder,records):
    row = records[-1]
    s,b,alert = row["input"],row["books"],row["webhook"]
    body = alert["payload"]["markdown"].replace("回撤 -0.00%","回撤 0.00%")
    alert = dict(alert,payload=dict(alert["payload"],markdown=body))
    day = s["day"]
    gap = sum(r["backfill"] for r in records)
    history = []
    for record in records:
        trend,combo = (record["books"][key] for key in ("core","early_one"))
        history.append(dict(day=record["input"]["day"],backfill=record["backfill"],
                            core=trend["equity"],combo=combo["equity"],
                            delta=round(combo["equity"]-trend["equity"],2),
                            core_dd=trend["dd"],combo_dd=combo["dd"],
                            core_exposure=trend["exposure"],combo_exposure=combo["exposure"],
                            extra_fills=sum(x["source"]=="early" and x["action"]=="买入" for x in combo["fills"]),
                            preview=record["webhook"]["would_notify"]))
    tmp = folder/"equity.csv.tmp"
    write_csv(tmp,history)
    tmp.replace(folder/"equity.csv")
    lines = [f"# 双账户模拟 · {day} 收盘","",
             f"下一交易日 {row['next']}　｜　共 {len(records)} 个收盘记录，补记 {gap} 天　｜　仅模拟，未提交实盘订单","",
             "| 账户 | 净值 / 元 | 现金 / 元 | 仓位 | 累计收益 | 当前回撤 | 最大回撤 |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for key,name in BOOKS.items():
        r = b[key]
        lines.append(f"| {name} | {r['equity']:,.2f} | {r['cash']:,.2f} | {r['exposure']:.2f}% | "
                     f"{r['total']:+.3f}% | {abs(r['dd']):.2f}% | {abs(r['max_dd']):.2f}% |")
    lines.extend(["",f"组合与基准的净值差为 {history[-1]['delta']:+,.2f} 元，累计模拟埋伏买入 "
                  f"{sum(h['extra_fills'] for h in history)} 笔。[逐日对照](equity.csv)","",
                  f"沪深 300 收盘 {s['bench']['close']:.2f}，60 日均线 {s['index60']:.2f}。"
                  f"全市场 5 日与 20 日均成交额之比 {s['turnover']:.3f}，日线覆盖 {s['coverage']:,} 只。",
                  "","## 收盘消息预览","",alert["payload"]["markdown"],""])
    if gap:
        lines.extend(["区间包含事后补记，连续净值仅作模拟参考，补记日不计入及时决策记录。",""])
    for key,name in BOOKS.items():
        r = b[key]
        lines.extend(["## "+name,""])
        if not r["fills"] and not r["holdings"] and not r["candidates"]:
            lines.append("空仓，暂无新候选。")
        for f in r["fills"]:
            lines.append(f"- 模拟{f['action']} {f['code']}，{f['qty']} 股，开盘价 {f['raw_open']:.2f} 元")
        for code,p in r["holdings"].items():
            lines.append(f"- 持仓 {code}，{p['shares']} 股，成本以来 {p['change']:+.2f}%，{p['action'] or '继续跟踪'}")
        for x in r["candidates"]:
            note = "跳过 "+x["block"] if x["block"] else f"单笔预算上限 {x['ceiling']:,.0f} 元"
            lines.append(f"- {'趋势' if x['source']=='A' else '埋伏'}候选 {x['code']}，{note}")
        for x in r["orders"]:
            if x["decision"]!="bought":
                lines.append(f"- 当日未买入 {x['code']}，记录原因 {x['decision']}")
        lines.append("")
    lines.append("金额为独立单笔上界，不能直接相加。明日先处理退出和减仓，再按趋势优先顺序复核可用资金、整手和开盘限制。")
    atomic(folder/"latest.json",dict(row,webhook=alert))
    atomic(folder/"webhook.json",alert)
    tmp = folder/"today.md.tmp"
    tmp.write_text("\n".join(lines)+"\n",encoding="utf-8")
    tmp.replace(folder/"today.md")
    print(day,"模拟收盘记录",len(records),"补记",gap,"有待处理提醒",alert["would_notify"],
          "仅预览",[(k,r["equity"]) for k,r in b.items()])


def close(data,now,*,refresh=True,workers=4,market_reader=None):
    folder = data/"paper7"
    folder.mkdir(exist_ok=True,parents=True)
    day = now.date().isoformat()
    if not is_trading_day(day):
        print(day,"休市，不生成信号")
        return
    if now.hour<16:
        raise ValueError("北京时间 16 点前拒绝使用当日日线")
    rule = version()
    records = journal(folder,rule)
    if records and records[-1]["input"]["day"]==day:
        publish(folder,records)
        return
    if records and records[-1]["next"]>day:
        raise ValueError("模拟日期倒退")
    cache,bench = prepare(data,day,refresh)
    stamp = read(cache/"stamp.json")
    retrieved = datetime.fromisoformat(stamp["retrieved"]).astimezone(CN_TZ)
    if stamp["day"]!=day or retrieved.date()!=now.date() or retrieved.hour<16:
        raise ValueError("增量和复权同步未确认")
    first = records[-1]["next"] if records else day
    days = list(bench)
    start = days.index(first)
    inputs = (market_reader(cache,bench,start) if market_reader
              else compute(cache,bench,workers))
    seen = set(records[-1]["input"]["quotes"]) if records else set()
    if records:
        # 历史价格换算率有变时禁止把新价格直接拼在旧成本上。
        for k,q in records[-1]["input"]["quotes"].items():
            if k not in inputs[0] or abs(inputs[0][k].close[start-1]-q[2])>1e-6:
                raise ValueError(f"历史收盘发生变化 {k}，需核对复权或行情修订")
    path = data/"snapshot/stock_names.json"
    names = {r["code"]:r["name"] for r in read(path)["items"]} if path.exists() else {}
    for t in range(start,len(days)):
        session = snapshot(bench,inputs,t,seen)
        add(folder,records,rule,session,now,names)
        seen.update(session["quotes"])
    publish(folder,records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--close",action="store_true")
    parser.add_argument("--cached",action="store_true",help="仅使用同日已同步的盘后行情")
    parser.add_argument("--workers",type=int,default=4)
    args = parser.parse_args()
    folder = DATA_PATH/"paper7"
    if not args.close:
        print((folder/"today.md").read_text() if (folder/"today.md").exists() else "等待首次模拟收盘")
        return
    folder.mkdir(exist_ok=True,parents=True)
    from contextlib import ExitStack
    with ExitStack() as stack:
        lock = stack.enter_context((folder/"job.lock").open("a+b"))
        if os.name=="posix":
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        now = datetime.now(CN_TZ)
        try:
            close(DATA_PATH,now,refresh=not args.cached,workers=args.workers)
        except Exception as exc:
            atomic(folder/"status.json",dict(ok=False,as_of=now.isoformat(),error=type(exc).__name__))
            raise
        atomic(folder/"status.json",dict(ok=True,as_of=now.isoformat(),trading=is_trading_day(now)))


if __name__=="__main__":
    main()
