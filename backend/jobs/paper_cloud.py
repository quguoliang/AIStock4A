"""云端独立模拟。只有已记账的当日可执行动作才允许投递至既有飞书通道。"""
import argparse
from datetime import datetime
from math import isfinite
import os
from pathlib import Path

import notify
from data_paths import DATA_PATH
from jobs.paper_dual import close, journal, read, save_once, version
from jobs.paper_market import atomic, download, prepare, snapshot
from jobs.paper_stream import extend_cache, stream
from scheduler.calendar import CN_TZ, is_trading_day, next_trading_day
from strategy_lab.history import adjust
from strategy_lab.signals import band


def ref_close_price(session_quotes, code):
    """从冻结收盘切片反算当日原始收盘价（raw_open * adj_close / adj_open），严格 <= day。"""
    q = (session_quotes or {}).get(code)
    if not q or len(q) < 3:
        return None
    op, raw_op, cl = q[0], q[1], q[2]
    if not all(isfinite(v) and v > 0 for v in (op, raw_op, cl)):
        return None
    return raw_op * cl / op


def sizing_hint(code, ceiling, ref_price, available_cash=None):
    """按现行整手与费用口径估算建议股数、预估金额及不足整手原因（仅供展示，不改成交引擎）。"""
    if not ref_price or not isfinite(ref_price) or ref_price <= 0 or ceiling is None or ceiling <= 0:
        return None
    min_lot = 200 if code.startswith("sh68") else 100
    raw_shares = int(ceiling / ref_price / 100) * 100
    shares = raw_shares
    short_reason = ""
    if raw_shares < min_lot:
        shares = 0
        short_reason = "ceiling"
    elif available_cash is not None and shares * ref_price * 1.0008 > available_cash:
        capped = int(max(0.0, available_cash) / 1.0008 / ref_price / 100) * 100
        if capped < min_lot:
            shares = 0
            short_reason = "cash"
        else:
            shares = capped
    return dict(
        ref_price=round(ref_price, 2),
        min_lot=min_lot,
        shares=shares,
        amount=round(shares * ref_price, 2),
        min_cost=round(min_lot * ref_price, 2),
        short_lot=shares < min_lot,
        short_reason=short_reason,
    )


def cache_tail_risks(cache, day, codes):
    """只读本地独立 Parquet 缓存，为候选计算近 3 日涨停后放量分歧 / 炸板警示（失败不阻塞投递）。"""
    codes = sorted({c for c in codes if c})
    if not codes:
        return {}
    folder = Path(cache) / "raw" / "market_dumps"
    daily, inc, factors = (folder / f"{n}.parquet" for n in ("daily-k", "daily-k-10d", "adjustment-factors"))
    if not daily.is_file():
        return {}
    try:
        import duckdb
        from datasource.hithink import code_to_ths
        tickers = {code_to_ths(c): c for c in codes}
        ths_list = sorted(tickers)
        sources = [daily] + ([inc] if inc.is_file() else [])
        day_expr = "strftime(epoch_ms(date_ms::bigint) + interval '8 hour', '%Y-%m-%d')"
        ex_expr = day_expr.replace("date_ms", "ex_date_ms")
        out = {}
        with duckdb.connect(config={"threads": 2, "memory_limit": "512MB"}) as con:
            acts = {t: [] for t in ths_list}
            if factors.is_file():
                for ths, exd, div, bon, allot, ap in con.execute(f"""
                    SELECT thscode, {ex_expr}, dividend_per_share, per_share_bonus,
                           allotment_ratio, allotment_price
                    FROM read_parquet(?)
                    WHERE thscode IN (SELECT unnest(?)) AND ex_date_ms IS NOT NULL
                """, [str(factors), ths_list]).fetchall():
                    acts[ths].append((exd, *(float(v or 0) for v in (div, bon, allot, ap))))
            sql = " UNION ALL ".join(f"""
                SELECT thscode, {day_expr} AS d, open_price, high_price, low_price, close_price,
                       volume, {prio} AS prio
                FROM read_parquet(?)
                WHERE thscode IN (SELECT unnest(?)) AND {day_expr} <= ?
            """ for prio in range(len(sources)))
            params = []
            for src in sources:
                params.extend([str(src), ths_list, day])
            rows = con.execute(f"""
                SELECT thscode, d, open_price, high_price, low_price, close_price, volume FROM (
                    SELECT *, row_number() OVER (PARTITION BY thscode, d ORDER BY prio DESC) AS rn
                    FROM ({sql})
                ) WHERE rn = 1 ORDER BY thscode, d
            """, params).fetchall()
        by_code = {c: [] for c in codes}
        for ths, d, o, h, l, c, v in rows:
            if all(x is not None and isfinite(x) and x > 0 for x in (o, h, l, c, v)):
                by_code[tickers[ths]].append(dict(date=d, open=float(o), high=float(h),
                                                  low=float(l), close=float(c), volume=float(v) / 100.0))
        for code, bars in by_code.items():
            if len(bars) < 21 or bars[-1]["date"] != day:
                continue
            adj = adjust(bars, acts[code_to_ths(code)])
            idx = len(adj) - 1

            def is_zt(k):
                tol = 0.0051 / adj[k - 1]["raw_close"]
                return adj[k]["close"] / adj[k - 1]["close"] - 1.0 >= band(code, adj[k]["date"]) - tol

            cur, prev = adj[idx], adj[idx - 1]
            pc, lim, tol = prev["close"], band(code, day), 0.0051 / prev["raw_close"]
            zha = cur["high"] / pc - 1.0 >= lim - tol and cur["close"] / pc - 1.0 < lim - tol
            zt_today = is_zt(idx)
            zt3 = sum(is_zt(k) for k in range(idx - 2, idx + 1))
            v20 = sum(b["volume"] for b in adj[idx - 20:idx]) / 20.0
            vr20 = cur["volume"] / v20 if v20 > 0 else 0.0
            amp = (cur["high"] - cur["low"]) / pc * 100.0
            ush = (cur["high"] - max(cur["open"], cur["close"])) / pc * 100.0
            hit = bool(zha or (zt3 >= 1 and not zt_today and (vr20 >= 2.0 or amp >= 8.0 or ush >= 3.0)))
            tags = []
            if hit:
                if zha:
                    tags.append("当日炸板")
                if zt3 >= 1 and not zt_today:
                    tags.append("近3日涨停")
                    if vr20 >= 2.0:
                        tags.append(f"放量{vr20:.1f}倍")
                    if amp >= 8.0:
                        tags.append(f"振幅{amp:.1f}%")
                    if ush >= 3.0:
                        tags.append(f"上影{ush:.1f}%")
            out[code] = dict(hit=hit, tags=tags)
        return out
    except Exception:
        return {}


def configure():
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    os.environ["ASTOCK_CALENDAR"] = str(credentials/"calendar")
    os.environ["HITHINK_FINANCE_API_KEY"] = (credentials/"market").read_text().strip()


def action_plan(row,names,*,combo_orders=None,tail_risks=None,follow_equity=None):
    """合并同股、同动作、同金额的两账户计划，并排除无可用仓位的买入。"""
    exits,buys,summary = {},{},[]
    day = row["input"]["day"]
    for key,label in (("core","基准"),("early_one","组合")):
        b = row["books"][key]
        summary.append(f"{label} {b['count']}只 · 仓位 {b['exposure']:.1f}% · 回撤 {abs(b['dd']):.2f}%")
        pending = False
        for code,h in b["holdings"].items():
            if not h["action"]:
                continue
            pending = True
            action = (h["action"],code,h["qty"],h["reason"],h["since"]<day)
            exits.setdefault(action,[]).append(label)
        limit = b["equity"]*(.375 if b["dd"]<=-6 else .75)
        available = min(b["cash"],limit-(b["equity"]-b["cash"]))
        if b["drawdown_stop"] or b["pause"] or b["dd"]<=-15:
            continue
        if not pending and (b["count"]>=12 or available<=0):
            continue
        for x in b["candidates"]:
            if not x["block"] and x["ceiling"]>0:
                buys.setdefault((x["source"],x["code"],int(x["ceiling"])),[]).append(label)
    if not exits and not buys:
        return None
    def stock(k):
        return (names.get(k,"")+" "+k).strip()
    def who(labels):
        return "基准及组合各" if len(labels)==2 else labels[0]
    lines = []
    for (action,k,qty,reason,waiting),labels in sorted(exits.items(),key=lambda x:x[0][0]!="退出"):
        prefix = "仍待成交 · " if waiting else ""
        lines.append(f"{prefix}{who(labels)} {action} {stock(k)} {qty}股 · {reason}")
    if buys:
        lines.append("**次日模拟候选 · 先处理退出，再复核现金和整手**")
        ordered = sorted(buys.items(),key=lambda x:x[0][0]!="A")
        combo_eq = row["books"]["early_one"]["equity"]
        scale = (follow_equity / combo_eq) if (follow_equity and combo_eq > 0) else 0.1
        session_quotes = row["input"].get("quotes") or {}
        for (source,k,amount),labels in ordered[:3]:
            style = "埋伏" if source=="early" else "趋势"
            line = f"{who(labels)} {style} {stock(k)} · 单笔上限 {amount:,}元"
            if "组合" in labels:
                rp = ref_close_price(session_quotes, k)
                hint = sizing_hint(k, amount * scale, rp)
                if hint:
                    if hint["short_lot"]:
                        line += f"（10万按昨收¥{hint['ref_price']:.2f}不足{hint['min_lot']}股，起买约{hint['min_cost']:,.0f}元）"
                    else:
                        line += f"（10万参考约{hint['shares']}股/约{hint['amount']:,.0f}元）"
            tr = (tail_risks or {}).get(k)
            if tr and tr.get("hit"):
                tags = "/".join(tr.get("tags") or [])
                line += f" · ⚠️涨停分歧/炸板{('(' + tags + ')') if tags else ''}"
            lines.append(line)
            # 只记录消息中实际列出且属于组合的买点，不能跟随省略项或基准独有项。
            if combo_orders is not None and "组合" in labels:
                combo_orders.append(dict(code=k,source=source))
        if len(buys)>3:
            lines.append(f"另有 {len(buys)-3} 条候选，仅列前三条。")
    lines.extend(summary)
    lines.append("两个模拟账户独立记账，额度不可相加。未执行实盘交易。")
    return dict(title=f"【模拟账户】{day} 收盘 · {row['next']} 计划",
                markdown="\n\n".join(lines),level="warn" if exits else "info")


def dispatch(folder,row,now,send,names=None,*,tail_risks=None,follow_equity=None):
    day = now.date().isoformat()
    msg = row["webhook"]
    if (now.hour<16 or row["backfill"] or row["input"]["day"]!=day
            or not is_trading_day(day) or msg["as_of"]!=day or msg["id"]!="paper7-"+day
            or row["next"]!=next_trading_day(day).isoformat() or msg["valid_for"]!=row["next"]
            or any(b["day"]!=day for b in row["books"].values())):
        raise ValueError("非当日有效模拟计划，拒绝投递")
    combo_orders = []
    payload = action_plan(row,names or {},combo_orders=combo_orders,
                          tail_risks=tail_risks,follow_equity=follow_equity)
    if not msg["would_notify"] or not payload:
        return "quiet"
    receipt = folder/"delivery"/(day+"-feishu.json")
    record = dict(day=day,channel="feishu",state="attempted",time=now.isoformat(),
                  valid_for=row["next"],combo_orders=combo_orders)
    # 先独占登记再发送。网络结果未知时保留记录，不能由补跑重复发送。
    try:
        save_once(receipt,record)
    except FileExistsError:
        if read(receipt)["state"]=="sent":
            return "duplicate"
        raise RuntimeError("已有未确认投递，需先核实回执")
    try:
        result = send(**payload,channels=["feishu"],timeout=12)
        ok = result["feishu"]["ok"] is True
    except Exception:
        ok = False
    record["state"] = "sent" if ok else "unconfirmed"
    atomic(receipt,record)
    if not ok:
        raise RuntimeError("飞书投递未确认，不自动重发")
    return "sent"


def audit(data,day,records):
    """只读对照已完成的首日；独立重新取数，绝不向消息通道投递。"""
    cache = data/"cache/paper7"
    if not (cache/"raw/market_dumps/daily-k.parquet").exists():
        download(day,cache,full=True)
    cache,bench = prepare(data,day,True)
    if not records or records[-1]["input"]["day"]!=day:
        raise ValueError("审计须与最近已冻结收盘同日")
    t = len(bench)-1
    inputs = stream(cache,bench,t)
    stored = records[-1]["input"]
    fresh = snapshot(bench,inputs,t,stored["quotes"])
    if any(fresh[k]!=stored[k] for k in ("events","quotes","coverage")) or any(
            abs(fresh[k]-stored[k])>1e-7 for k in ("turnover","index60")) or any(
            fresh["bench"][k]!=stored["bench"][k] for k in ("open","close")):
        raise ValueError("云端行情或选股和冻结账本不一致")
    print("audit matched",day,fresh["coverage"],len(fresh["events"]),flush=True)


def deliver(data,day,last):
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    notify.SECRET_FILE = str(credentials/"notify")
    cfg = notify.load_config()["feishu"]
    if not notify.validate_url("feishu",cfg["webhook"]):
        raise ValueError("未找到可用飞书通道")
    folder = data/"paper7"
    names = {}
    names_file = credentials/"names"
    if names_file.exists():
        names = {x["code"]:x["name"] for x in read(names_file)["items"]}
    cand_codes = {x["code"] for b in last["books"].values() for x in b["candidates"]
                  if not x["block"] and x["ceiling"] > 0}
    tail_risks = cache_tail_risks(data/"cache/paper7", day, cand_codes) if cand_codes else {}
    follow_files = sorted((folder/"follow").glob("*.json")) if (folder/"follow").is_dir() else []
    follow_eq = None
    if follow_files:
        try:
            follow_eq = read(follow_files[-1])["book"]["equity"]
        except Exception:
            follow_eq = None
    return dispatch(folder,last,datetime.now(CN_TZ),notify.send,names,
                    tail_risks=tail_risks,follow_equity=follow_eq)


def _status(data,now,audit_only):
    folder = data/"paper7"
    day = now.date().isoformat()
    status = dict(ok=True,as_of=now.isoformat(),day=day)
    if not audit_only:
        for stage in ("accounting","delivery","cache"):
            status[stage] = dict(ok=None,state="skipped")
    try:
        configure()
        if not is_trading_day(day):
            return dict(status,state="holiday")
        if not 16<=now.hour<=23:
            raise ValueError("未到收盘确认时间")
        if audit_only:
            audit(data,day,journal(folder,version()))
            return dict(status,state="audit_only")
        existing = (folder/"sessions"/(day+".json")).exists()
        close(data,now,market_reader=stream)
        # 只消费冻结记录，不能从可修改的日报、预览或历史补记发送。
        last = journal(folder,version())[-1]
        if last["input"]["day"]!=day:
            raise ValueError("未核实当日收盘记录")
        status["accounting"] = dict(ok=True,state="verified" if existing else "recorded")
    except Exception as exc:
        failure = dict(ok=False,state="failed",error=type(exc).__name__)
        if not audit_only:
            status["accounting"] = failure
        return dict(status,**failure)

    try:
        state = deliver(data,day,last)
        status["delivery"] = dict(ok=True,state=state)
        status["state"] = state
    except Exception as exc:
        failure = dict(ok=False,state="failed",error=type(exc).__name__)
        status.update(failure)
        status["delivery"] = failure
        try:
            receipt = read(folder/"delivery"/(day+"-feishu.json"))
            if receipt["state"] in ("attempted","unconfirmed"):
                failure["state"] = receipt["state"]
        except (OSError,ValueError,KeyError,TypeError):
            pass

    # 缓存维护不改变已经核实的收盘与投递结果，也不触发任何重试。
    try:
        merged = extend_cache(data/"cache/paper7",day)
        status["cache"] = dict(ok=True,state="merged" if merged else "not_due")
    except Exception as exc:
        status["cache"] = dict(ok=False,state="failed",error=type(exc).__name__)
    return status


def run(data,now,audit_only=False):
    import fcntl
    folder = data/"paper7"
    with (folder/"job.lock").open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        status = _status(data,now,audit_only)
        # status.json 会触发下游报表，持锁期间只发布一次完整结果。
        atomic(folder/("audit.json" if audit_only else "status.json"),status)
        return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--audit",action="store_true")
    mode.add_argument("--deliver",action="store_true")
    args = parser.parse_args()
    if DATA_PATH.resolve()!=Path("/var/lib/aistock4a-paper7"):
        raise SystemExit("云端任务只能写入指定模拟目录")
    now = datetime.now(CN_TZ)
    try:
        status = run(DATA_PATH,now,args.audit)
    except Exception as exc:
        # 锁冲突或写入失败时保留原状态。日志不得携带 HTTP 令牌和签名。
        raise SystemExit("模拟任务未完成 "+type(exc).__name__) from None
    if not args.audit:
        print("paper7",now.date(),*(k+"="+status[k]["state"] for k in ("accounting","delivery","cache")),
              flush=True)
        if status["cache"]["ok"] is False:
            print("paper7 缓存维护告警",status["cache"]["error"],flush=True)
    if not status["ok"]:
        raise SystemExit("模拟任务未完成 "+status["error"])
    if args.audit:
        print("paper7",now.date(),status["state"])


if __name__=="__main__":
    main()
