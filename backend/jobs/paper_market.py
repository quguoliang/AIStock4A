"""模拟账户独立行情。冻结基准日历，拒绝缺日、陈旧或覆盖异常的输入。"""
from collections import Counter
from dataclasses import asdict
from datetime import date, datetime
import json
import os
from pathlib import Path
import shutil
from statistics import fmean
import subprocess
import sys

from jobs.strategy_lab import build
from scheduler.calendar import CN_TZ, next_trading_day
from strategy_lab.history import benchmark
from strategy_lab.signals import candidates
from strategy_lab.timing import enrich


def atomic(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp = path.with_suffix(path.suffix+".tmp")
    temp.write_text(json.dumps(obj,ensure_ascii=False,allow_nan=False),encoding="utf-8")
    temp.replace(path)


def merge_index(base,recent,day):
    store = {r["date"]:r for r in base}
    if not store or max(store)>day or not recent or recent[-1]["date"]!=day:
        raise ValueError("沪深300未覆盖目标收盘日或日期倒退")
    overlap = 0
    for r in recent:
        d = r["date"]
        if d in store:
            if any(abs(store[d][k]-r[k])>.011 for k in ("open","close")):
                raise ValueError(f"沪深300重叠价格变化 {d}")
            overlap += 1
        else:
            if d!=next_trading_day(max(store)).isoformat():
                raise ValueError(f"基准日期有缺口，拒绝跨日 {d}")
            store[d] = r
    if not overlap:
        raise ValueError("沪深300无重叠日")
    return list(store.values())


def download(day,cache,full=False):
    # 下载器的 DATA_DIR 仅在子进程中指向模拟缓存。禁止修改业务行情。
    env = dict(os.environ,ASTOCK_DATA_DIR=str(cache.resolve()))
    cmd = [sys.executable,"-B","-m","jobs.paper_market",day]
    if full:
        cmd.append("--full")
    subprocess.run(cmd,check=True,env=env,cwd=Path(__file__).resolve().parents[1],timeout=600)


def prepare(data,day,refresh):
    cache = data/"cache/paper7"
    seed = data/"cache/strategy_lab"
    folder = cache/"raw/market_dumps"
    folder.mkdir(exist_ok=True,parents=True)
    full = folder/"daily-k.parquet"
    if not full.exists():
        tmp = full.with_suffix(".tmp")
        shutil.copyfile(seed/"raw/market_dumps/daily-k.parquet",tmp)
        tmp.replace(full)
    if refresh:
        download(day,cache)
    path = cache/"bench.json"
    base = json.loads((path if path.exists() else seed/"bench.json").read_text())
    bars = merge_index(base,json.loads((cache/"recent.json").read_text()),day)
    import duckdb
    def dates(p):
        with duckdb.connect() as con:
            return set(x[0] for x in con.execute("""
                SELECT DISTINCT strftime(epoch_ms(date_ms::bigint)+interval '8 hour','%Y-%m-%d')
                FROM read_parquet(?)""",[str(p)]).fetchall())
    inc = dates(folder/"daily-k-10d.parquet")
    if not inc or max(inc)!=day:
        raise ValueError("全市场增量日线未到目标收盘日")
    expected = {b["date"] for b in bars}
    if expected-inc-dates(full):
        if refresh:
            download(day,cache,full=True)
        if expected-inc-dates(full):
            raise ValueError("全量行情与增量文件之间有缺口")
    atomic(path,bars)
    return cache,benchmark(path,day)


def compute(cache,bench,workers=4):
    audit,cash = Counter(),Counter()
    tapes = build(cache,bench,workers,audit,turnover=cash,enrich=enrich)
    days = list(bench)
    counts = audit["coverage"]
    if (audit["off_calendar"] or audit["missing_turnover"] or audit["invalid_bars"]
            or min(counts[d] for d in days[-20:])<1000
            or any(counts[b]<counts[a]*.95 for a,b in zip(days[-21:-1],days[-20:]))):
        raise ValueError("日线日期、成交额或最近覆盖数量异常")
    groups = candidates(tapes,len(days))
    close = [b["close"] for b in bench.values()]
    amounts = [cash[d] for d in days]
    if min(amounts[-20:])<=0:
        raise ValueError("成交额缺失")
    core,picks = [],[]
    for i,g in enumerate(groups):
        bull = i>=59 and close[i]>fmean(close[i-59:i+1])
        active = i>=19 and fmean(amounts[i-4:i+1])>fmean(amounts[i-19:i+1])
        core.append({"break":[e for e in g["focus"] if e.move<5] if bull else []})
        picks.append({"early":g["early"][0]} if active and g.get("early") else {})
    return tapes,core,picks,counts,amounts


def snapshot(bench,inputs,t,universe):
    tapes,core,picks,counts,amounts = inputs
    days = list(bench)
    d = days[t]
    events = [*core[t]["break"],*picks[t].values()]
    codes = set(universe).union(e.code for e in events)
    if not codes.issubset(tapes):
        raise ValueError("曾经入选的股票不在行情中，检查数据完整性")
    quotes = {k:[q.opening[t],q.raw_open[t],q.close[t],q.flags[t]]
              for k in sorted(codes) for q in [tapes[k]]}
    if any(not quotes[e.code][2] for e in events):
        raise ValueError("候选缺收盘价")
    return dict(day=d,bench=bench[d],coverage=counts[d],
                index60=fmean(bench[x]["close"] for x in days[t-59:t+1]),
                turnover=fmean(amounts[t-4:t+1])/fmean(amounts[t-19:t+1]),
                events=[{k:v for k,v in asdict(e).items() if k in
                         ("code","kind","rs","move","score","risk","sub")} for e in events],
                quotes=quotes)


if __name__=="__main__":
    import env_loader
    env_loader.load_env()
    from data_paths import DATA_PATH
    from datasource import hithink,market_dump
    if DATA_PATH.name!="paper7" or DATA_PATH.parent.name!="cache":
        raise SystemExit("仅可由模拟任务在独立缓存中运行")
    day = date.fromisoformat(sys.argv[1]).isoformat()
    if "--full" in sys.argv:
        kinds = ["daily-k"]
    else:
        recent = hithink.stock_bars("sh000300",limit=90,end=day)
        if not recent or recent[-1]["date"]!=day:
            raise SystemExit("指数尚未更新")
        atomic(DATA_PATH/"recent.json",recent)
        kinds = ["daily-k-10d","adjustment-factors"]
    for kind in kinds:
        if not market_dump.download(kind).get("ok"):
            raise SystemExit(f"行情下载失败 {kind}")
    atomic(DATA_PATH/("full_stamp.json" if "--full" in sys.argv else "stamp.json"),
           dict(day=day,retrieved=datetime.now(CN_TZ).isoformat()))
