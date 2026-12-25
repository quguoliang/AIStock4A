"""独立的盘后风险观察。不可从这里启动 EOD、下单、记账或调用模拟账户。"""
import argparse
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile

import integrity
from scheduler.calendar import CN_TZ, is_trading_day, prev_trading_day
from .sources import Collector, closing_quote

CODE = re.compile(r"(?:sh|sz|bj)\d{6}")
VERSION = "risk-1"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def inputs(root, day):
    market = load(root/"snapshot/market.json")
    focus = load(root/"snapshot/focus_pool.json")
    moves = load(root/"screener"/(day+".json"))
    held = load(root/"portfolio/holdings.json")
    if (not market.get("batch_id") or focus.get("batch_id") != market["batch_id"]
            or any(x.get("date") != day for x in (market, focus, moves))
            or focus.get("signals_as_of") != day or not isinstance(held, list)):
        raise ValueError("收盘行情、关注池与异动批次尚未对齐")
    targets, quotes = {}, {}

    def add(row, source):
        code = row.get("code", "")
        if not CODE.fullmatch(code):
            raise ValueError("标的代码无效")
        item = targets.setdefault(code, dict(code=code, name=str(row.get("name") or code)[:32], sources=[]))
        if source not in item["sources"]:
            item["sources"].append(source)
        if source == "focus":
            item["signal_date"] = row.get("date")
            item["grade"] = row.get("grade")
        if source == "move":
            quotes[code] = closing_quote(row, day)

    for r in held:
        add(r, "held")
    for r in focus["items"]:
        if r.get("type") == "buy":
            if r.get("last_date") != day or not r.get("date") or r["date"] > day:
                raise ValueError("关注池日期未对齐")
            add(r, "focus")
    for r in moves["items"]:
        if r.get("quote_date") != day:
            raise ValueError("异动快照日期未对齐")
        add(r, "move")
    return market["batch_id"], targets, quotes


def atomic(path, obj, frozen=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        tmp = Path(f.name)
        try:
            json.dump(obj, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            f.flush()
            os.fchmod(f.fileno(), 0o640)
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        if frozen:
            os.link(tmp, path)
        else:
            tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def archive(public):
    return sorted([p.stem for p in public.glob("????-??-??.json")
                   if re.fullmatch(r"\d{4}-\d\d-\d\d", p.stem)], reverse=True)


def summary(rows, previous):
    lines = []
    for r in rows:
        if "held" not in r["sources"] or r["level"] != "high" or not r["enough"]:
            continue
        old = previous.get(r["code"])
        if old and "held" in old["sources"] and old["level"] == "high" and old["enough"]:
            continue
        labels = "、".join(x["name"] for x in r["reasons"][:3])
        lines.append(f"{r['name']} {r['code']} · {r['score']} 分 · 完整度 {r['coverage']}% · {labels}")
    return lines


def deliver(report, folder, now, send):
    """仅在显式启用时调用。每个正式收盘日最多一次，未知回执不重发。"""
    day = report["day"]
    if (report["preview"] or not report["digest"] or day != now.date().isoformat()
            or now.hour < 16 or not is_trading_day(day)):
        return "quiet"
    path = folder / ("alert-" + day + ".json")
    try:
        atomic(path, {"status":"attempted"}, frozen=True)
    except FileExistsError:
        return "duplicate"
    result = send(f"【风险观察】{day} 持仓新进入高风险区间",
                  "\n\n".join(report["digest"][:8] + ["请核对公告与行情。仅供复核，不产生交易指令。"]),
                  level="warn", channels=["feishu"])
    status = "sent" if result.get("feishu", {}).get("ok") else "unconfirmed"
    atomic(path, {"status":status})
    return status


def run(root, base, now, *, preview=False, collect=Collector, clock=None, send=None):
    if base.resolve().is_relative_to(root.resolve()) or root.resolve().is_relative_to(base.resolve()):
        raise ValueError("评测目录必须独立")
    public, private = base/"public", base/"private"
    public.mkdir(exist_ok=True, parents=True)
    private.mkdir(mode=0o700, exist_ok=True, parents=True)
    today = now.date().isoformat()
    if not preview and (now.hour < 16 or not is_trading_day(today)):
        return "skip"
    day = load(root/"snapshot/market.json")["date"] if preview else today
    if preview and day != prev_trading_day(today).isoformat():
        raise ValueError("首期预览只允许上一交易日快照")
    with (private/"writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        days = archive(public)
        if (preview and days) or (days and days[0] > day):
            return "skip"
        path = public/("preview.json" if preview else day+".json")
        if path.exists():
            report = load(path)
        else:
            batch, targets, quotes = inputs(root, day)
            source = collect(root, day, preview)
            rows = source.collect(targets, quotes)
            if (len(rows) != len(targets) or {r["code"] for r in rows} != set(targets)
                    or sum(bool(r["close"]) for r in rows) < .8 * len(rows)):
                raise ValueError("行情覆盖不足，保留上一期")
            end = clock() if clock else now
            if end.date() != now.date() or inputs(root, day) != (batch, targets, quotes):
                raise ValueError("评测跨日或输入快照变化，等待重试")
            last = days[0] if days else None
            old = load(public/(last+".json"))["rows"] if last else []
            previous = {r["code"]:r for r in old}
            for r in rows:
                prior = previous.get(r["code"])
                if prior:
                    r["prior"] = dict(day=last, score=prior["score"], coverage=prior["coverage"])
            report = dict(day=day, version=VERSION, generated=end.isoformat(timespec="seconds"),
                          preview=preview, rows=rows, gaps=dict(source.failures),
                          digest=[] if preview else summary(rows, previous))
            atomic(path, report, frozen=True)
        days = archive(public)
        # 预览不加入正式历史。持仓趋势只从已冻结的历史报告读取。
        held = {r["code"]:[] for r in report["rows"] if "held" in r["sources"]}
        for key in days[:20]:
            for r in load(public/(key+".json"))["rows"]:
                if r["code"] in held and "held" in r["sources"]:
                    held[r["code"]].append([key, r["score"], r["coverage"]])
        atomic(public/"index.json", dict(days=days, held=held, latest=path.stem,
                                         delivery=bool(send) and not preview))
        counts = {g:sum(g in r["sources"] for r in report["rows"]) for g in ("held","focus","move")}
        print("评测", day, "预览" if preview else "正式", len(report["rows"]), counts,
              "缺失来源", report["gaps"], flush=True)
        if send and not preview:
            print("摘要", deliver(report, private, clock() if clock else now, send))
        return "ok"


def main():
    from data_paths import DATA_DIR
    from env_loader import load_env
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    root = Path(os.environ["RISK_INPUT"]).resolve()
    base = Path(os.environ["RISK_OUTPUT"]).resolve()
    if Path(DATA_DIR).resolve() != base/"private":
        raise ValueError("网络缓存未隔离")
    load_env()
    os.environ["ASTOCK_CALENDAR"] = str(root/"calendar/holidays.json")
    clock = lambda: datetime.now(CN_TZ)
    now = clock()
    calendar = load(root/"calendar/holidays.json")
    start, end = calendar["coverage"]
    if not start <= now.date().isoformat() <= end:
        raise ValueError("交易日历未覆盖当前日期")
    send = None
    if os.environ.get("RISK_FEISHU") == "1" and not args.preview:
        import notify
        notify.SECRET_FILE = str(root/".secrets/notify.json")
        send = notify.send
    run(root, base, now, preview=args.preview, clock=clock, send=send)


if __name__ == "__main__":
    main()

