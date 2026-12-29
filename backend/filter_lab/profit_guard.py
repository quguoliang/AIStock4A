"""分歧过滤＋动态止盈。独立目录、独立进程，只读原组合切片和分歧仓证据。"""
from datetime import datetime
import fcntl
import os
from pathlib import Path

from data_paths import DATA_PATH
from jobs.paper_dual import journal, read, save_once, version
from jobs.paper_market import atomic
from scheduler.calendar import CN_TZ, is_trading_day, next_trading_day
from strategy_lab.exit_rules import RULES

from . import tail_guard
from .engine import CAPITAL, account
from .runner import DEST as FILTER, REPORTS, SOURCE, digest, project

START = "2026-12-28"
RULE = "early-tail-profit-v1"
DEST = Path("/var/lib/aistock4a-profit")
REASON = "浮盈回落至峰值的50%"
ACTIVATE = 5.


def dynamic_exit(p, t, price, age, tape):
    """仅用此前的最高收盘涨幅和当日收盘。清仓优先于未执行的减半。"""
    reason = RULES["d20_trim"](p, t, price, age, tape)
    if reason:
        return reason
    change = round(100 * (price / p.price - 1), 2)
    if p.peak >= ACTIVATE and change <= round(p.peak / 2, 6):
        return REASON
    return ""


def checks_for(candidates, row, peer, risk_root, now, clock, fetch):
    # 两仓同时可买的标的严格复用同日冻结判断。卖出不同可能产生独有候选。
    available = {(x["code"], x["source"]): x for x in peer["checks"]}
    choices = [x for x in candidates if not x["block"] and x["ceiling"] > 0]
    keys = [(x["code"], x["source"]) for x in choices]
    missing = [x for k, x in zip(keys, choices, strict=True) if k not in available]
    late = peer["late"]
    if missing:
        extra, late_extra = tail_guard.evaluate(missing, row, risk_root, now, clock, fetch)
        available.update({(x["code"], x["source"]): x for x in extra})
        late = late or late_extra
    return [available[k] for k in keys], late


def build(rows, tail_folder, private, risk_root, now, names, *, start=START, clock=None,
          fetch=tail_guard.fetch_bars):
    clock = clock or (lambda: now)
    if not rows:
        raise ValueError("缺少模拟收盘记录")
    records = [r for r in rows if r["input"]["day"] >= start]
    prior = rows[:len(rows) - len(records)]
    if prior and prior[-1]["next"] != start:
        raise ValueError("开户日与前一收盘未对齐")
    if prior:
        last = read(tail_folder / (prior[-1]["input"]["day"] + ".json"))
        b = last["book"]
        if (last["rule"] != tail_guard.RULE or last["source"] != digest(prior[-1])
                or last["next"] != start or b["cash"] != CAPITAL or b["peak"] != CAPITAL
                or b["holdings"] or b["candidates"] or b["closed"]):
            raise ValueError("同本金空仓起点未核对通过")
    folder = private / "profit_sessions"
    days = [r["input"]["day"] for r in records]
    existing = sorted(p.stem for p in folder.glob("*.json"))
    if (days and days[0] != start) or days != sorted(set(days)) or existing != days[:len(existing)]:
        raise ValueError("动态止盈账本存在缺日或回退")
    sessions, decisions, ledger, peers = [], [], [], []
    for row in records:
        s = row["input"]
        day = s["day"]
        if (day > now.date().isoformat() or (day == now.date().isoformat() and now.hour < 16)
                or not is_trading_day(day) or next_trading_day(day).isoformat() != row["next"]
                or (ledger and ledger[-1]["next"] != day)):
            raise ValueError("动态止盈交易日未对齐或尚未收盘")
        peer = read(tail_folder / (day + ".json"))
        source = digest(row)
        if (peer["day"] != day or peer["next"] != row["next"] or peer["source"] != source
                or peer["rule"] != tail_guard.RULE or peer["capital"] != CAPITAL
                or peer["book"]["day"] != day):
            raise ValueError("分歧过滤账本与原始切片不一致")
        peers.append(peer["book"])
        sessions.append(s)
        path = folder / (day + ".json")
        frozen = dict(day=day, next=row["next"], source=source, reference=digest(peer),
                      rule=RULE, capital=CAPITAL)
        if path.exists():
            saved = read(path)
            if any(saved.get(k) != v for k, v in frozen.items()):
                raise ValueError("动态止盈历史来源或规则已改变")
        else:
            probe, _ = account(sessions, decisions + [[]], row["next"], exit_policy=dynamic_exit)
            checks, late = checks_for(probe["candidates"], row, peer, risk_root, now, clock, fetch)
            book, _ = account(sessions, decisions + [checks], row["next"], exit_policy=dynamic_exit)
            at = clock()
            if at.date() != now.date():
                raise ValueError("动态止盈结算跨日")
            saved = dict(**frozen, checks=checks, late=late, book=book, recorded=at.isoformat())
            save_once(path, saved)
        decisions.append(saved["checks"])
        ledger.append(saved)


    latest = tail_guard.initial(start)
    analysis = dict(difference=None, saved_dd=None, exits=0, pending=0, armed=0)
    if ledger:
        latest, curve = account(sessions, decisions, ledger[-1]["next"], exit_policy=dynamic_exit)
        if latest != ledger[-1]["book"] or any(
                any(r["book"].get(k) != v for k, v in point.items())
                for r, point in zip(ledger, curve, strict=True)):
            raise ValueError("动态止盈账本复核不通过")
        holds = list(latest["holdings"].values())
        analysis.update(
            difference=round(latest["total"] - peers[-1]["total"], 4),
            saved_dd=round(latest["max_dd"] - peers[-1]["max_dd"], 4),
            exits=sum(x.get("reason") == REASON for r in ledger for x in r["book"]["fills"]),
            pending=sum(h["reason"] == REASON for h in holds),
            armed=sum(h["peak"] >= ACTIVATE and h["action"] != "退出" for h in holds))
    symbols = {code for s in sessions for code in s["quotes"]}
    return dict(start=start, rule=RULE, capital=CAPITAL, updated=clock().isoformat(timespec="seconds"),
                closed=rows[-1]["input"]["day"], current=latest, analysis=analysis,
                days=[dict(day=r["day"], book=project(r["book"], r["checks"], r["late"]),
                           reference=b["equity"]) for r, b in zip(ledger, peers, strict=True)],
                names={k: names[k] for k in sorted(symbols) if k in names})


def main():
    if DATA_PATH.resolve() != DEST / "private":
        raise SystemExit("只允许写入独立动态止盈目录")
    cred = Path(os.environ["CREDENTIALS_DIRECTORY"])
    os.environ["ASTOCK_CALENDAR"] = str(cred / "calendar")
    os.environ["HITHINK_FINANCE_API_KEY"] = (cred / "market").read_text().strip()
    names = {r["code"]: r["name"] for r in read(cred / "names")["items"]}
    with (DATA_PATH / "writer.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows = journal(SOURCE, version())
        now = lambda: datetime.now(CN_TZ)
        report = build(rows, FILTER / "private/tail_sessions", DATA_PATH, REPORTS,
                       now(), names, clock=now)
        path = DEST / "public/profit.json"
        pending = path.with_suffix(".new")
        atomic(pending, report)
        pending.chmod(0o640)
        pending.replace(path)
        print(RULE, report["closed"], len(report["days"]), report["analysis"]["exits"], flush=True)


if __name__ == "__main__":
    main()
