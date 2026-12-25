"""独立模拟任务。冻结交易日和风险资料，不修改原模拟账本或评测服务。"""
from datetime import datetime
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path

from data_paths import DATA_PATH
from jobs.paper_dual import journal, read, save_once, version
from jobs.paper_market import atomic
from scheduler.calendar import CN_TZ, is_trading_day, next_trading_day
from .comparison import compare
from .engine import (START, RULE, CAPITAL, CUTOFF, COVERAGE, account, assess, initial,
                     official, valid_time)

SOURCE = Path("/var/lib/aistock4a-paper7/paper7")
REPORTS = Path("/var/lib/aistock4a-risk/public")
DEST = Path("/var/lib/aistock4a-filter")


def digest(obj):
    return sha256(json.dumps(obj,sort_keys=True,allow_nan=False,separators=(",",":")).encode()).hexdigest()


def supplement(private, day, codes):
    # 原关注与异动名单不一定覆盖组合候选。仅为缺失的候选取同日资料。
    from risk_review.sources import Collector
    targets = {c:dict(code=c,sources=["candidate"]) for c in codes}
    return Collector(private, day, False, budget=150).collect(targets, {})


def evaluate(candidates, row, risk_root, now, clock, fetch, private):
    day = row["input"]["day"]
    late = (bool(row["backfill"]) or now.date().isoformat() != day
            or not valid_time(row.get("recorded"),day,now))
    eligible = [x for x in candidates if not x["block"] and x["ceiling"]>0]
    if late or not eligible:
        return [assess(x,None,"late",None) for x in eligible], late
    try:
        report = read(risk_root/(day+".json"))
        lookup = official(report,day,now)
    except (OSError, ValueError):
        lookup = None
    if lookup is None:
        return [assess(x,None,"unavailable",None) for x in eligible], False

    needed = list(dict.fromkeys(x["code"] for x in eligible if x["code"] not in lookup))
    extra = {}
    if needed:
        try:
            extra = {r["code"]:r for r in fetch(private,day,needed) if r["code"] in needed}
        except Exception:
            # 行情异常不能变成拦截理由，不记录可能包含凭据的 HTTP 报错。
            extra = {}
    at = clock()
    if at.date().isoformat()!=day:
        raise ValueError("盘后补评跨日")
    checks = []
    for x in eligible:
        code = x["code"]
        if code in lookup:
            check = assess(x,lookup[code],"report",report["generated"])
        elif code in extra:
            check = assess(x,extra[code],"supplement",at.isoformat())
        else:
            check = assess(x,None,"missing",None)
        checks.append(check)
    return checks, False


def project(book, checks, late):
    item = {k:book[k] for k in ("equity","total","dd","exposure","count","orders","fills",
                                "candidates","stale","events","drawdown_stop","pause")}
    item["exits"] = [dict(code=k,action=h["action"],qty=h["qty"],reason=h["reason"])
                     for k,h in book["holdings"].items() if h["action"]]
    item.update(checks=checks,late=late)
    return item


def blocked_anyway(sessions, checks, book, row):
    """同日其他限制原样保留。只撤销这一笔拦截，核对资金、整手和总仓位。"""
    if not checks or not any(c["veto"] for c in checks[-1]):
        return []
    ref_buys = {(x["code"],x["source"]) for x in row["books"]["early_one"]["fills"]
                if x["action"] == "买入"}
    blocked = []
    for order in book["orders"]:
        key = order["code"],order["source"]
        if order["decision"] != "risk" or key not in ref_buys:
            continue
        amended = [c for c in checks[-1] if (c["code"],c["source"]) != key]
        shadow, _ = account(sessions,checks[:-1]+[amended,[]],row["next"])
        if not any(x["action"]=="买入" and (x["code"],x["source"])==key for x in shadow["fills"]):
            blocked.append(dict(code=key[0],source=key[1]))
    return blocked


def build(rows, risk_root, private, now, names, *, clock=None, fetch=supplement):
    clock = clock or (lambda: now)
    if not rows:
        raise ValueError("缺少一席组合账本")
    # 从共同的空仓起点开始，不复用旧资产、回执或补记此前交易。
    seed = [r for r in rows if r["input"]["day"] < START]
    if seed:
        ref = seed[-1]["books"]["early_one"]
        if (seed[-1]["next"] != START or ref["cash"] != CAPITAL or ref["holdings"]
                or ref["candidates"] or ref["closed"] or ref["peak"] != CAPITAL):
            raise ValueError("原组合起点已变化，拒绝比较")
    records = rows[len(seed):]
    if records and records[0]["input"]["day"] != START:
        raise ValueError("缺少实验首日")
    source_days = [r["input"]["day"] for r in records]
    if source_days != sorted(set(source_days)):
        raise ValueError("对照交易日顺序异常")
    folder = private/"sessions"
    files = sorted(folder.glob("*.json"))
    if [p.stem for p in files] != source_days[:len(files)]:
        raise ValueError("原始记录回退或已有对照日缺口")
    sessions = [r["input"] for r in seed]
    ledger, checks = [], [[] for _ in seed]
    for i,row in enumerate(records):
        s = row["input"]
        day = s["day"]
        if (day > now.date().isoformat() or (day==now.date().isoformat() and now.hour < 16)
                or not is_trading_day(day) or next_trading_day(day).isoformat() != row["next"]
                or (ledger and ledger[-1]["next"] != day)):
            raise ValueError("交易日不连续或未到盘后")
        sessions.append(s)
        path = folder/(day+".json")
        frozen = dict(day=day, next=row["next"], source=digest(row), rule=RULE, capital=CAPITAL)
        if path.exists():
            saved = read(path)
            if any(saved.get(k)!=v for k,v in frozen.items()):
                raise ValueError("模拟规则或原始切片有变")
        else:
            # 只重放截至此刻的切片。没有下一日的行情或成交结果参与筛选。
            probe, _ = account(sessions, checks+[[]], row["next"])
            today_checks, late = evaluate(probe["candidates"],row,risk_root,now,clock,fetch,private)
            book, _ = account(sessions, checks+[today_checks], row["next"])
            if not any(x["veto"] for x in today_checks) and probe != book:
                raise ValueError("未拦截却改变了账户")
            at = clock()
            if at.date() != now.date():
                raise ValueError("对照结算跨日")
            saved = dict(**frozen, checks=today_checks, late=late, book=book, recorded=at.isoformat(),
                         blocked_anyway=blocked_anyway(sessions,checks,book,row))
            if not any(x["veto"] for group in checks+[today_checks] for x in group):
                if book != row["books"]["early_one"]:
                    raise ValueError("首次拦截之前应与原组合逐项一致")
            save_once(path, saved)
        checks.append(saved["checks"])
        ledger.append(saved)
    if ledger:
        latest, curve = account(sessions,checks,ledger[-1]["next"])
        if latest!=ledger[-1]["book"] or any(
                any(d["book"].get(k)!=v for k,v in point.items())
                for d,point in zip(ledger,curve[len(seed):],strict=True)):
            raise ValueError("对照账本重放失败")
    else:
        latest = initial()
    codes = {code for s in sessions for code in s["quotes"]}
    days = [dict(day=r["day"],book=project(r["book"],r["checks"],r["late"]),
                 reference=ref["books"]["early_one"]["equity"]) for r,ref in zip(ledger,records,strict=True)]
    return dict(start=START, rule=RULE, cutoff=CUTOFF, coverage=COVERAGE, capital=CAPITAL,
                updated=clock().isoformat(timespec="seconds"), closed=rows[-1]["input"]["day"],
                current=latest, days=days, analysis=compare(records,ledger),
                names={k:names[k] for k in sorted(codes) if k in names})


def build_bundle(rows, risk_root, private, now, names, *, clock=None, fetch=supplement,
                 tail_start=None, tail_fetch=None):
    from . import tail_guard
    result = build(rows, risk_root, private, now, names, clock=clock, fetch=fetch)
    kwargs = dict(clock=clock)
    if tail_start is not None:
        kwargs["start"] = tail_start
    if tail_fetch is not None:
        kwargs["fetch"] = tail_fetch
    result["tail_guard"] = tail_guard.build(rows, risk_root, private, now, names, **kwargs)
    return result


def publish(public, report):
    pending = public/"comparison.new"
    atomic(pending,report)
    pending.chmod(0o640)
    pending.replace(public/"comparison.json")


def main():
    if DATA_PATH.resolve() != DEST/"private":
        raise SystemExit("请使用独立的风险过滤目录")
    cred = Path(os.environ["CREDENTIALS_DIRECTORY"])
    os.environ["ASTOCK_CALENDAR"] = str(cred/"calendar")
    now = lambda: datetime.now(CN_TZ)
    names = {r["code"]: r["name"] for r in read(cred/"names")["items"]}
    with (DATA_PATH/"writer.lock").open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows = journal(SOURCE,version())
        if rows and rows[-1]["input"]["day"]>=START:
            os.environ["HITHINK_FINANCE_API_KEY"] = (cred/"market").read_text().strip()
        result = build_bundle(rows,REPORTS,DATA_PATH,now(),names,clock=now)
        publish(DEST/"public",result)
        tg = result["tail_guard"]
        print("filtered",result["closed"],len(result["days"]),result["analysis"]["checked"],
              len(result["analysis"]["cases"]),
              "tail_guard",len(tg["days"]),tg["analysis"]["checked"],
              len(tg["analysis"]["cases"]),flush=True)


if __name__ == "__main__":
    main()

