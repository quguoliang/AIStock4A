"""小内存模拟任务。按代码有序分片，原样复用冻结的复权、选股与排序实现。"""
from collections import Counter
from pathlib import Path
from statistics import fmean
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from strategy_lab.history import read_market
from strategy_lab.signals import candidates, make_tape
from strategy_lab.timing import enrich


def shards(cache,work,size=32):
    import duckdb
    files = ["daily-k","daily-k-10d","adjustment-factors"]
    root = cache/"raw/market_dumps"
    with duckdb.connect(config={"threads":1,"memory_limit":"160MB",
                                "preserve_insertion_order":False}) as con:
        con.execute("SET temp_directory = ?",[str(work/"spill")])
        con.execute(f"""CREATE TEMP TABLE mapping AS
                     SELECT thscode,ntile({int(size)}) OVER (ORDER BY thscode) AS part
                     FROM (SELECT DISTINCT thscode FROM read_parquet(?))""",
                    [[str(root/(f+".parquet")) for f in files[:2]]])
        for f in files:
            con.execute("""COPY (SELECT x.*, m.part FROM read_parquet(?) x JOIN mapping m USING(thscode))
                        TO ? (FORMAT PARQUET, PARTITION_BY (part), ROW_GROUP_SIZE 8192)""",
                        [str(root/(f+".parquet")),str(work/f)])
    for n in range(1,size+1):
        part = work/str(n)
        target = part/"raw/market_dumps"
        target.mkdir(parents=True)
        for f in files:
            src = list((work/f/("part="+str(n))).glob("*.parquet"))
            if len(src)==1:
                (target/(f+".parquet")).hardlink_to(src[0])
            elif f=="daily-k-10d" and not src:
                continue
            elif f=="adjustment-factors" and not src:
                (target/(f+".parquet")).hardlink_to(root/(f+".parquet"))
            else:
                raise ValueError(f"行情分片异常 {f} {n}")
        yield part


class Tail:
    def __init__(self,seq,start):
        self.data = seq[start:]
        self.start = start

    def __getitem__(self,t):
        if t<self.start:
            raise IndexError("不允许读取保留窗口外的数据")
        return self.data[t-self.start]


def stream(cache,bench,start):
    if not 1<=start<len(bench):
        raise ValueError("缺少历史对照日或目标日")
    days = list(bench)
    idx = {d:i for i,d in enumerate(days)}
    prices = {d:b["close"] for d,b in bench.items()}
    cash,counts,tapes = Counter(),Counter(),{}
    with TemporaryDirectory(dir=cache,prefix="shards-") as tmp:
        for folder in shards(cache,Path(tmp)):
            audit = Counter()
            for code,rows in read_market(folder,bench,audit,turnover=cash):
                tape = make_tape(code,rows,idx,prices)
                enrich(tape,code,rows,idx,prices)
                if code in tapes:
                    raise ValueError("重复股票")
                # 关注池只依赖近十天的最后一个动作，价格另保留前收核对。
                events = [e for e in tape.events if e.day>=start-9 and e.kind in ("A","B","cancel","early")]
                tapes[code] = SimpleNamespace(events=events,active=tape.active,**{
                    k:Tail(getattr(tape,k),start-1) for k in ("opening","raw_open","close","flags")})
            if audit["off_calendar"] or audit["missing_turnover"] or audit["invalid_bars"]:
                raise ValueError("分片行情日期或数值异常")
            counts.update(audit["coverage"])
    amounts = [cash[d] for d in days]
    if (min(counts[d] for d in days)<1000 or min(amounts)<=0 or
            any(counts[b]<counts[a]*.95 for a,b in zip(days[start-1:],days[start:]))):
        raise ValueError("股票覆盖或成交额异常")
    groups = candidates(tapes,len(days))
    close = list(prices.values())
    core = [{"break":[]} for _ in days]
    picks = [{} for _ in days]
    for t in range(start,len(days)):
        g = groups[t]
        if close[t]>fmean(close[t-59:t+1]):
            core[t]["break"] = [e for e in g["focus"] if e.move<5]
        if g.get("early") and fmean(amounts[t-4:t+1])>fmean(amounts[t-19:t+1]):
            picks[t]["early"] = g["early"][0]
    return tapes,core,picks,counts,amounts


def extend_cache(cache,day):
    """每新增五个交易日把核对过的增量追加到独立全量缓存，保留旧行和完整校验。"""
    root = cache/"raw/market_dumps"
    full,inc = (root/(k+".parquet") for k in ("daily-k","daily-k-10d"))
    with TemporaryDirectory(dir=root,prefix="merge-") as work:
        temp = Path(work)/full.name
        if not _merge_cache(full,inc,temp,day):
            return False
        temp.replace(full)
    return True


def _merge_cache(full,inc,temp,day):
    import duckdb
    from scheduler.calendar import next_trading_day
    with duckdb.connect(config={"threads":1,"memory_limit":"128MB"}) as con:
        # 上游单个行组可达数百万行。禁用整组预取，流式读取并按小行组写出。
        con.execute("SET disable_parquet_prefetching = true")
        con.execute("SET temp_directory = ?",[str(temp.parent/"spill")])

        def stats(path):
            return con.execute("SELECT count(*),max(date_ms) FROM read_parquet(?)",[str(path)]).fetchone()

        def date_of(stamp):
            return con.execute("SELECT strftime(epoch_ms(?::bigint)+interval '8 hour','%Y-%m-%d')",
                               [stamp]).fetchone()[0]

        def delta(path,last):
            return con.execute("""SELECT date_ms,count(*),count(DISTINCT thscode) FROM read_parquet(?)
                                WHERE date_ms>? GROUP BY date_ms ORDER BY date_ms""",[str(path),last]).fetchall()

        n,last = stats(full)
        more = delta(inc,last)
        if len(more)<5:
            return False
        prev = date_of(last)
        for stamp,total,distinct in more:
            d = date_of(stamp)
            if d!=next_trading_day(prev).isoformat() or total!=distinct or total<1000:
                raise ValueError("增量缓存存在缺口或重复")
            prev = d
        if prev!=day:
            raise ValueError("增量日期不符")
        # 单个扫描按文件顺序处理，避免两个 UNION 分支的末批数据交错。
        con.execute("""COPY (SELECT * EXCLUDE (filename)
                    FROM read_parquet(?, union_by_name=true, filename=true)
                    WHERE filename=? OR date_ms>?)
                    TO ? (FORMAT PARQUET, ROW_GROUP_SIZE 8192, COMPRESSION ZSTD)""",
                    [[str(full),str(inc)],str(full),last,str(temp)])
        if stats(temp)!=(n+sum(x[1] for x in more),more[-1][0]) or delta(temp,last)!=more:
            raise ValueError("增量合并后日期、行数或代码数不符")
        first = con.execute("""SELECT min(file_row_number) FROM read_parquet(?,file_row_number=true)
                             WHERE date_ms>?""",[str(temp),last]).fetchone()[0]
        if first!=n:
            raise ValueError("增量未按顺序追加到历史之后")
    return True
