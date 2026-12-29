"""只改变一席埋伏的买入许可。执行、退出、仓位与费用沿用冻结的原引擎。"""
from datetime import datetime
from math import isfinite

from scheduler.calendar import CN_TZ
from strategy_lab import paper
from strategy_lab.allocation import RULES, RiskTrace, value
from strategy_lab.combo import MODES
from strategy_lab.exit_rules import RULES as EXITS
from strategy_lab.portfolio import Plan, simulate
from strategy_lab.timing import identity

START = "2026-12-22"
RULE = "early-filter-v1"
RISK_VERSION = "risk-1"
CAPITAL = paper.CAPITAL
CUTOFF = 60
COVERAGE = 80


def valid_time(stamp, day, now):
    try:
        dt = datetime.fromisoformat(stamp)
        if dt.tzinfo is None:
            return False
        dt = dt.astimezone(CN_TZ)
        return dt.date().isoformat() == day and dt.hour >= 16 and dt <= now
    except (TypeError, ValueError, OverflowError):
        return False


def official(report, day, now):
    if (not isinstance(report, dict) or report.get("preview") is not False
            or report.get("version") != RISK_VERSION or report.get("day") != day
            or not valid_time(report.get("generated"), day, now)
            or not isinstance(report.get("rows"), list)):
        return None
    rows = {}
    for row in report["rows"]:
        if not isinstance(row, dict) or not isinstance(row.get("code"), str) or row["code"] in rows:
            return None
        rows[row["code"]] = row
    return rows


def assess(candidate, evidence, origin, stamp):
    code, source = candidate["code"], candidate["source"]
    row = dict(code=code, source=source, origin=origin, stamp=stamp, score=None,
               coverage=None, veto=False, eligible=False, reasons=[], missing=[])
    if not evidence:
        return row
    score, coverage = evidence.get("score"), evidence.get("coverage")
    if any(type(z) not in (int, float) or not isfinite(z) or not 0 <= z <= 100
           for z in (score,coverage)):
        return row
    cats = evidence.get("categories") or []
    if (not isinstance(cats,list) or len(cats) != 5
            or not all(isinstance(c,dict) and isinstance(c.get("missing"),list) for c in cats)
            or [c.get("label") for c in cats] != ["筹码","情绪","基本面","事件","位置"]
            or any(type(c.get("score")) not in (int,float) or not 0 <= c["score"] <= 20
                   for c in cats if c.get("score") is not None)
            or sum(c.get("score") or 0 for c in cats) != score):
        return row
    complete = (coverage >= COVERAGE and evidence.get("enough") is True
                and all(c.get("score") is not None for c in cats) and not cats[3]["missing"])
    row.update(score=score, coverage=coverage, eligible=complete,
               veto=complete and score >= CUTOFF and evidence.get("level") == "high",
               reasons=[str(f["name"])[:50] for f in evidence.get("reasons", [])
                        if isinstance(f,dict) and f.get("name")][:5],
               missing=[str(k)[:40] for c in cats for k in c["missing"]])
    return row


class FilterDiary(paper.Diary):
    """原有候选排序、周名额和开盘限制先执行。拒绝后不临时换股。"""
    def target(self, event, held, unit, limit, equity):
        amount, why = super().target(event, held, unit, limit, equity)
        if not why and (event.day, event.code, event.kind) in self.vetoes:
            return 0., "risk"
        return amount, why


def account(sessions, decisions, next_day, *, exit_policy=EXITS["d20_trim"]):
    if not sessions or len(sessions) != len(decisions):
        raise ValueError("逐日评测和交易日不一致")
    bench, ctx, core, picks = paper.restore(sessions)
    t = len(sessions)-1
    day = ctx.days[t]
    ctrl = FilterDiary(RULES["bound75"],ctx,CAPITAL,core,picks,("early",),MODES["one"])
    ctrl.vetoes = {(i, r["code"], r["source"]) for i, checks in enumerate(decisions)
                   for r in checks if r["veto"]}
    trace = RiskTrace()
    stats, curve, trades = simulate(Plan("early_one","break",capital=CAPITAL,resize=True,budget=.75),
            ctx.tapes,ctrl.stream,bench,ctx.days[0],trace=trace,sizing=ctrl,exit_policy=exit_policy)
    held = ctrl.held
    if (abs(sum(r["pnl"] for r in trades+stats["open"])+CAPITAL-ctrl.equity)
            > .01*(len(trades)+len(held)+1)):
        raise ValueError("独立账户未核平")
    fills = []
    for k, p in held.items():
        if p.entry == t:
            fills.append(dict(code=k,action="买入",qty=p.shares,source=p.event.kind))
        if p.trim_day == t:
            fills.append(dict(code=k,action="减仓",qty=p.trim_shares,source=p.event.kind))
    for r in trades:
        if r["exit"] == day:
            fills.append(dict(code=r["code"],action="退出",qty=r["shares"]-r["trim_shares"],
                    source=ctrl.entries[r["code"],r["entry"]],pnl=r["pnl"],reason=r["reason"]))
    for f in fills:
        f["raw_open"] = ctx.tapes[f["code"]].raw_open[t]
    orders = [dict(code=e.code,source=e.kind,decision=trace.orders[identity(e)])
              for e in ctrl.stream[t-1]["break"]] if t else []
    book = dict(**curve[-1],cash=round(ctrl.equity-sum(map(value,held.values())),2),
                peak=round(ctrl.peak,2),max_dd=stats["dd"],total=stats["total"],closed=len(trades),
                drawdown_stop=ctrl.locked,pause=max(0,ctrl.pause_until-t),
                holdings=paper.positions(held,ctx.days),orders=orders,fills=fills,
                candidates=paper.proposals(ctrl,t,held,ctrl.equity,ctrl.peak,next_day),
                stale=[k for k in held if not ctx.tapes[k].close[t]],
                events=[e[1] for e in ctrl.events if e[0]==day])
    return book, curve


def initial():
    return dict(day=START, initial=True, cash=CAPITAL, equity=CAPITAL, peak=CAPITAL,
                count=0, dd=0, max_dd=0, total=0, exposure=0, closed=0, holdings={},
                orders=[], fills=[], candidates=[], stale=[], events=[], drawdown_stop=False, pause=0)

