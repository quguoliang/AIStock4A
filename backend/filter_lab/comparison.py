"""入场时冻结过滤决定。收盘后单独做归因，结果没有返回决策层的路径。"""
from strategy_lab.signals import NO_SELL

WINDOW = 20
SEVERE = -15
WINNER = 20


def window(inputs, i, code):
    base = inputs[i]["quotes"][code][0]
    if not base:
        raise ValueError("已买入但缺少开盘价")
    part = inputs[i:i+WINDOW]
    worst = best = 0.
    locked = run = missing = 0
    for d in part:
        _, _, close, flags = d["quotes"][code]
        if not close:
            missing += 1
            run = 0
            continue
        change = (close/base-1)*100
        best = max(best,change)
        worst = min(worst,change)
        run = run + 1 if flags & NO_SELL else 0
        locked = max(locked,run)
    ready = len(part) == WINDOW and not missing
    return dict(days=len(part), missing=missing, ready=ready, peak=round(best,3), low=round(worst,3),
                locked=locked, severe=ready and (worst <= SEVERE+1e-9 or locked >= 2),
                winner=ready and best >= WINNER-1e-9)


def performance(books):
    losses = streak = worst = 0
    pnls = []
    for b in books:
        for x in b["fills"]:
            if x["action"] == "退出":
                pnl = x["pnl"]
                pnls.append(pnl)
                losses += int(pnl < 0)
                streak = streak+1 if pnl < 0 else 0
                worst = max(streak,worst)
    return dict(trades=len(pnls), losses=losses, streak=worst, worst=min(pnls,default=None))


def compare(records, ledger):
    if len(records) != len(ledger):
        raise ValueError("收盘日未对齐")
    inputs = [r["input"] for r in records]
    refs = [r["books"]["early_one"] for r in records]
    books = [r["book"] for r in ledger]
    cases, observations = [], []
    closed, pending = {}, {}
    for b in refs:
        for f in b["fills"]:
            code = f["code"]
            if f["action"] == "买入":
                pending[code] = b["day"]
            if f["action"] == "退出":
                closed[pending.pop(code),code] = dict(exit=b["day"],pnl=f["pnl"])
    for i, record in enumerate(ledger):
        checks = {(c["code"],c["source"]):c for c in record["checks"]}
        next_index = i+1
        actual = next_index < len(inputs)
        fills = {(f["code"],f["source"]) for f in refs[next_index]["fills"]
                 if f["action"] == "买入"} if actual else set()
        orders = {(e["code"],e["source"]):e["decision"] for e in books[next_index]["orders"]} if actual else {}
        for key, c in checks.items():
            if not c["veto"]:
                continue
            if not actual:
                status = "waiting"
            elif key not in fills:
                status = "no_fill"
            elif orders.get(key) != "risk" or any((x["code"],x["source"])==key
                    for x in ledger[next_index]["blocked_anyway"]):
                status = "other"
            else:
                status = "matched"
            case = dict(signal=record["day"], date=record["next"], status=status, **c)
            if status == "matched":
                case.update(window(inputs,next_index,c["code"]))
                case.update(closed.get((record["next"],c["code"]),{}))
            cases.append(case)
        if record["late"]:
            continue
        for code, source in fills:
            check = checks.get((code,source),{})
            observations.append(dict(**window(inputs,next_index,code),
                                     covered=bool(check.get("eligible"))))
    matched = [x for x in cases if x["status"] == "matched"]
    realized = [x["pnl"] for x in matched if x.get("exit")]
    def stats(rows):
        return dict(total=len(rows), ready=sum(x["ready"] for x in rows),
                    severe=sum(x["severe"] for x in rows), winners=sum(x["winner"] for x in rows),
                    incomplete=sum(bool(x["missing"]) for x in rows))
    return dict(window=WINDOW, loss=SEVERE, rise=WINNER, cases=cases[::-1],
                late=sum(r["late"] for r in ledger),
                checked=sum(len(r["checks"]) for r in ledger),
                eligible=sum(c["eligible"] for r in ledger for c in r["checks"]),
                covered=sum(x["covered"] for x in observations),
                original=stats(observations), skipped=stats(matched),
                realized=len(realized), avoided=round(-sum(p for p in realized if p < 0),2),
                missed=round(sum(p for p in realized if p > 0),2),
                ref=performance(refs), filtered=performance(books),
                difference=round(books[-1]["total"]-refs[-1]["total"],3) if books else None,
                saved_dd=round(books[-1]["max_dd"]-refs[-1]["max_dd"],4) if books else None)

