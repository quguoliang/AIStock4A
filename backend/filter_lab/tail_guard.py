"""独立分歧/炸板过滤对照账户（early-tail-v1 / post_zt_div）。

只改变一席埋伏的新买入许可：仅使用 <= 信号日收盘日线判断「当日炸板」或
「近3日有涨停且今日未封板并伴随放量/大振幅/长上影」。不依赖龙虎榜或财报，
与原组合及五维风险过滤仓完全独立存档与结算。
"""
from math import isfinite

from jobs.paper_dual import read, save_once
from risk_review.scoring import post_zt_divergence
from scheduler.calendar import is_trading_day, next_trading_day
from .comparison import compare
from .engine import CAPITAL, account, official, valid_time
from .runner import blocked_anyway, digest, project

START = "2026-12-25"
RULE = "early-tail-v1"


def initial(start=START):
    return dict(day=start, initial=True, cash=CAPITAL, equity=CAPITAL, peak=CAPITAL,
                count=0, dd=0, max_dd=0, total=0, exposure=0, closed=0, holdings={},
                orders=[], fills=[], candidates=[], stale=[], events=[], drawdown_stop=False, pause=0)


def valid_tail(evidence):
    if not isinstance(evidence, dict):
        return False
    if type(evidence.get("hit")) is not bool or type(evidence.get("zha")) is not bool:
        return False
    zt3 = evidence.get("zt3")
    if type(zt3) is not int or not 0 <= zt3 <= 3:
        return False
    for k in ("vr20", "amp", "upper_sh"):
        v = evidence.get(k)
        if type(v) not in (int, float) or not isfinite(v) or v < 0:
            return False
    tags = evidence.get("tags")
    return isinstance(tags, list) and all(isinstance(t, str) for t in tags)


def assess(candidate, evidence, origin, stamp):
    code, source = candidate["code"], candidate["source"]
    row = dict(code=code, source=source, origin=origin, stamp=stamp,
               veto=False, eligible=False, hit=None, zha=None, zt3=None,
               vr20=None, amp=None, upper_sh=None, reasons=[],
               missing=[] if origin == "late" else ["日线不足21日"])
    if not valid_tail(evidence):
        return row
    tags = [t[:50] for t in evidence["tags"] if t][:5]
    row.update(
        eligible=True,
        veto=bool(evidence["hit"]),
        hit=bool(evidence["hit"]),
        zha=bool(evidence["zha"]),
        zt3=evidence["zt3"],
        vr20=round(float(evidence["vr20"]), 2),
        amp=round(float(evidence["amp"]), 1),
        upper_sh=round(float(evidence["upper_sh"]), 1),
        reasons=tags,
        missing=[],
    )
    return row


def fetch_bars(day, codes):
    """直接按同花顺前复权日线补算 <= day 的涨停分歧特征，避免受龙虎榜或财报缺口影响。"""
    from datasource import hithink as ht
    if not codes or not ht.available():
        return {}
    return ht.stock_bars_batch(list(codes), limit=60, end=day, fq="qfq") or {}


def evaluate(candidates, row, risk_root, now, clock, fetch=fetch_bars):
    day = row["input"]["day"]
    late = (bool(row["backfill"]) or now.date().isoformat() != day
            or not valid_time(row.get("recorded"), day, now))
    eligible = [x for x in candidates if not x["block"] and x["ceiling"] > 0]
    if late or not eligible:
        return [assess(x, None, "late", None) for x in eligible], late

    report = None
    lookup = {}
    try:
        doc = read(risk_root / (day + ".json"))
        found = official(doc, day, now)
        if found is not None:
            report, lookup = doc, found
    except (OSError, ValueError):
        pass

    from_report = {}
    for x in eligible:
        code = x["code"]
        item = lookup.get(code)
        tr = item.get("tail_risk") if isinstance(item, dict) else None
        if valid_tail(tr):
            from_report[code] = tr

    needed = list(dict.fromkeys(x["code"] for x in eligible if x["code"] not in from_report))
    from_bars = {}
    if needed:
        try:
            bars_by_code = fetch(day, needed) or {}
        except Exception:
            # 行情异常不能变成拦截理由，且不暴露可能含凭据的异常细节。
            bars_by_code = {}
        for code in needed:
            rows = bars_by_code.get(code)
            if isinstance(rows, list):
                tr = post_zt_divergence(code, day, rows)
                if valid_tail(tr):
                    from_bars[code] = tr

    at = clock()
    if at.date().isoformat() != day:
        raise ValueError("盘后补评跨日")

    checks = []
    for x in eligible:
        code = x["code"]
        if code in from_report:
            checks.append(assess(x, from_report[code], "report", report["generated"]))
        elif code in from_bars:
            checks.append(assess(x, from_bars[code], "bars", at.isoformat()))
        else:
            checks.append(assess(x, None, "missing", None))
    return checks, False


def build(rows, risk_root, private, now, names, *, start=START, clock=None, fetch=fetch_bars):
    clock = clock or (lambda: now)
    if not rows:
        raise ValueError("缺少一席组合账本")
    seed = [r for r in rows if r["input"]["day"] < start]
    if seed:
        ref = seed[-1]["books"]["early_one"]
        if (seed[-1]["next"] != start or ref["cash"] != CAPITAL or ref["holdings"]
                or ref["candidates"] or ref["closed"] or ref["peak"] != CAPITAL):
            raise ValueError("原组合起点已变化，拒绝比较")
    records = rows[len(seed):]
    if records and records[0]["input"]["day"] != start:
        raise ValueError("缺少分歧过滤实验首日")
    source_days = [r["input"]["day"] for r in records]
    if source_days != sorted(set(source_days)):
        raise ValueError("分歧过滤交易日顺序异常")

    folder = private / "tail_sessions"
    files = sorted(folder.glob("*.json")) if folder.exists() else []
    if [p.stem for p in files] != source_days[:len(files)]:
        raise ValueError("原始记录回退或分歧过滤对照日缺口")

    sessions = [r["input"] for r in seed]
    ledger, checks = [], [[] for _ in seed]
    for row in records:
        s = row["input"]
        day = s["day"]
        if (day > now.date().isoformat() or (day == now.date().isoformat() and now.hour < 16)
                or not is_trading_day(day) or next_trading_day(day).isoformat() != row["next"]
                or (ledger and ledger[-1]["next"] != day)):
            raise ValueError("交易日不连续或未到盘后")
        sessions.append(s)
        path = folder / (day + ".json")
        frozen = dict(day=day, next=row["next"], source=digest(row), rule=RULE, capital=CAPITAL)
        if path.exists():
            saved = read(path)
            if any(saved.get(k) != v for k, v in frozen.items()):
                raise ValueError("分歧过滤规则或原始切片有变")
        else:
            probe, _ = account(sessions, checks + [[]], row["next"])
            today_checks, late = evaluate(probe["candidates"], row, risk_root, now, clock, fetch)
            book, _ = account(sessions, checks + [today_checks], row["next"])
            if not any(x["veto"] for x in today_checks) and probe != book:
                raise ValueError("未拦截却改变了分歧过滤账户")
            at = clock()
            if at.date() != now.date():
                raise ValueError("分歧过滤结算跨日")
            saved = dict(**frozen, checks=today_checks, late=late, book=book, recorded=at.isoformat(),
                         blocked_anyway=blocked_anyway(sessions, checks, book, row))
            if not any(x["veto"] for group in checks + [today_checks] for x in group):
                if book != row["books"]["early_one"]:
                    raise ValueError("首次拦截之前应与原组合逐项一致")
            save_once(path, saved)
        checks.append(saved["checks"])
        ledger.append(saved)

    if ledger:
        latest, curve = account(sessions, checks, ledger[-1]["next"])
        if latest != ledger[-1]["book"] or any(
                any(d["book"].get(k) != v for k, v in point.items())
                for d, point in zip(ledger, curve[len(seed):], strict=True)):
            raise ValueError("分歧过滤账本重放失败")
    else:
        latest = initial(start)

    codes = {code for s in sessions for code in s["quotes"]}
    days = [dict(day=r["day"], book=project(r["book"], r["checks"], r["late"]),
                 reference=ref["books"]["early_one"]["equity"])
            for r, ref in zip(ledger, records, strict=True)]
    return dict(start=start, rule=RULE, capital=CAPITAL,
                updated=clock().isoformat(timespec="seconds"), closed=rows[-1]["input"]["day"],
                current=latest, days=days, analysis=compare(records, ledger),
                names={k: names[k] for k in sorted(codes) if k in names})
