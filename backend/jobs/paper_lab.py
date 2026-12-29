"""为官网导出只读视图。独立于原有两个模拟账户，不发送通知，不访问实盘。"""
from datetime import datetime
import fcntl
import os
from pathlib import Path

from data_paths import DATA_PATH
from jobs.paper_cloud import action_plan, ref_close_price, sizing_hint
from jobs.paper_dual import journal, read, save_once, version
from jobs.paper_market import atomic
from scheduler.calendar import CN_TZ, is_trading_day, next_trading_day
from strategy_lab import follow
from strategy_lab.paper import CAPITAL

REPORT = Path("/var/lib/aistock4a-lab/report.json")


def receipt(folder, row):
    day = row["input"]["day"]
    if row["backfill"]:
        return "backfill", []
    allowed = []
    if not row["webhook"]["would_notify"] or not action_plan(row, {}, combo_orders=allowed):
        return "quiet", []
    path = folder/"delivery"/(day+"-feishu.json")
    if not path.exists():
        return "missing", []
    r = read(path)
    when = datetime.fromisoformat(r["time"])
    if (r.get("state") != "sent" or r.get("channel") != "feishu" or r.get("day") != day
            or when.tzinfo is None or when.astimezone(CN_TZ).date().isoformat() != day
            or when.astimezone(CN_TZ).hour < 16 or r.get("valid_for") != row["next"]
            or r.get("combo_orders") != allowed or row["next"] != next_trading_day(day).isoformat()):
        return "unconfirmed", []
    return "sent", allowed


def reconcile(folder, rows):
    """只追加独立收盘账本。对已经确认的历史不重写，也不以重试覆盖旧回执。"""
    sessions, selections, days = [], [], []
    previous = follow.initial()
    for row in rows:
        s = row["input"]
        day = s["day"]
        books = dict(row["books"])
        delivery, selected = receipt(folder, row)
        if day >= follow.START:
            sessions.append(s)
            selections.append(selected)
            path = folder/"follow"/(day+".json")
            frozen = dict(day=day, rule=row["rule"], capital=follow.CAPITAL, orders=selected,
                          delivery=delivery, valid_for=row["next"])
            if path.exists():
                saved = read(path)
                if any(saved[k] != v for k, v in frozen.items()):
                    raise ValueError("推送回执与已确认的跟随记录不符")
                previous = saved["book"]
            else:
                previous = follow.book(sessions, selections, row["next"])
                # 夜间首轮可能已记账但尚未投递，给同日第二轮留出确认回执的机会。
                if delivery != "missing" or row is not rows[-1]:
                    save_once(path, dict(**frozen, book=previous))
            books["follow"] = previous
        days.append(dict(day=day, next=row["next"], delivery=delivery, books=books,
                         market=dict(close=s["bench"]["close"], ma60=round(s["index60"],2),
                                     turnover=round(s["turnover"],3), coverage=s["coverage"])))
    return days, sessions, selections, previous


def enrich_candidates(book, session_quotes):
    """仅在只读报表投影上附加 10 万跟随仓建议股数/金额，不改写任何冻结账本。"""
    cands = []
    for x in book["candidates"]:
        item = dict(x)
        if not item["block"] and item["ceiling"] > 0:
            rp = ref_close_price(session_quotes, item["code"])
            est = sizing_hint(item["code"], item["ceiling"], rp, available_cash=book.get("cash"))
            if est:
                item["estimate"] = est
        cands.append(item)
    return dict(book, candidates=cands)


def build(folder, rows, now, names, snapshots):
    if not rows:
        raise ValueError("尚未建立模拟收盘账本")
    today = now.date().isoformat()
    days, sessions, selections, previous = reconcile(folder, rows)
    quotes_by_day = {r["input"]["day"]: r["input"].get("quotes") or {} for r in rows}
    current = dict(days[-1]["books"], follow=enrich_candidates(previous, quotes_by_day.get(days[-1]["day"], {})))
    phase = "initial" if previous.get("initial") else "close"
    stamp = None
    if (sessions and days[-1]["next"] == today and is_trading_day(today)
            and (now.hour,now.minute) >= (9,31)
            and (previous["candidates"] or any(h["action"] for h in previous["holdings"].values()))):
        path = folder/"open"/(today+".json")
        if not path.exists():
            provisional = follow.at_open(sessions, selections, today, previous, snapshots)
            if provisional:
                save_once(path, dict(time=now.isoformat(), book=provisional))
        if path.exists():
            opened = read(path)
            current["follow"] = opened["book"]
            stamp = opened["time"]
            phase = "open"
        else:
            phase = "waiting"
    symbols = set()
    for d in days:
        compact = {}
        day_quotes = quotes_by_day.get(d["day"], {})
        for key, b in d["books"].items():
            symbols.update(b["holdings"])
            for k in ("orders","fills","candidates"):
                symbols.update(x["code"] for x in b[k])
            src_book = enrich_candidates(b, day_quotes) if key == "follow" else b
            compact[key] = {k:src_book[k] for k in ("equity","total","dd","exposure","count","orders",
                            "fills","candidates","stale","events","drawdown_stop","pause")}
            compact[key]["exits"] = [dict(code=c,action=p["action"],qty=p["qty"],reason=p["reason"])
                                      for c,p in b["holdings"].items() if p["action"]]
        d["books"] = compact
        opened = folder/"open"/(d["day"]+".json")
        if "follow" in compact and opened.exists():
            prior = read(opened)["book"]
            if any(prior[k] != compact["follow"][k] for k in ("fills","orders")):
                d["revised"] = True
    path = folder/"status.json"
    status = read(path) if path.exists() else {}
    return dict(updated=now.isoformat(), closed=days[-1]["day"], next=days[-1]["next"],
                capitals=dict(core=CAPITAL, early_one=CAPITAL, follow=follow.CAPITAL),
                start=follow.START, current=current, days=days, phase=phase, opened=stamp,
                failed=status.get("accounting",status).get("ok") is False,
                names={k:names[k] for k in sorted(symbols) if k in names})


def publish(path, data):
    # 父目录由部署时设置 setgid。只把白名单投影授权给 Web 服务组。
    pending = path.with_suffix(".new")
    atomic(pending, data)
    pending.chmod(0o640)
    pending.replace(path)


def main():
    if DATA_PATH.resolve() != Path("/var/lib/aistock4a-paper7"):
        raise SystemExit("仅允许独立模拟环境")
    cred = Path(os.environ["CREDENTIALS_DIRECTORY"])
    os.environ["ASTOCK_CALENDAR"] = str(cred/"calendar")
    os.environ["HITHINK_FINANCE_API_KEY"] = (cred/"market").read_text().strip()
    from datasource.hithink import snapshots
    names = {x["code"]:x["name"] for x in read(cred/"names")["items"]}
    folder = DATA_PATH/"paper7"
    with (folder/"job.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = journal(folder,version())
        data = build(folder, rows, datetime.now(CN_TZ), names, snapshots)
        publish(REPORT, data)
        print("lab",data["closed"],data["phase"],len(data["days"]))


if __name__ == "__main__":
    main()
