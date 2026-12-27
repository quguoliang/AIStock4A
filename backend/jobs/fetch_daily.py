"""每日自动抓取（替代手工调 MCP + ingest_raw）

流程：
    1. 先抓 5 个指数 → 用最新交易日作为本次 target_date（自动跳过周末/节假日）
    2. 全量标的（指数 + 124 行业 + 自选 + 持仓 + 信号池）逐批抓取
       · 库里没有的 → 全量 500 根
       · 已有但落后 → 增量 60 根
       · 已是最新 → 核验末根，分红除权后校验相同日期的历史价格
    3. 按日期并集合并进 data/raw/klines.json（分段/增量抓取必需，不能整体覆盖）
    4. 抓市场情绪 → data/raw/sentiment.json

用法：
    python -m jobs.fetch_daily                 # 正常每日增量
    python -m jobs.fetch_daily --force         # 忽略最新判断，全部重抓最近 60 根
    python -m jobs.fetch_daily --only sh000001,sh000688
    python -m jobs.fetch_daily --limit 500 --no-sentiment
    python -m jobs.fetch_daily --sentiment-only
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from statistics import median

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import universe
from datasource import get_source

from data_paths import DATA_DIR
import integrity
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(DATA_DIR, "raw")
KLINE_FILE = os.path.join(RAW, "klines.json")
SENTIMENT_FILE = os.path.join(RAW, "sentiment.json")
LOG_DIR = os.path.join(DATA_DIR, "logs")

FULL_LIMIT = 500   # 新标的：一次拿够 276+ 根计算窗口
INC_LIMIT = 60     # 已有标的：只补最近缺口


def log(msg, fh=None):
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    if fh:
        fh.write(line + "\n")
        fh.flush()


def load_store() -> dict[str, list[dict]]:
    """读取现有 K 线，并就地做一次格式迁移（旧数据字段是 last，新格式是 close）"""
    if not os.path.exists(KLINE_FILE):
        return {}
    from datasource.base import normalize_nodes
    try:
        raw = json.load(open(KLINE_FILE, encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("行情缓存损坏，禁止覆盖") from exc
    store = {}
    for code, v in raw.items():
        nodes = v.get("nodes") if isinstance(v, dict) else v
        bars = normalize_nodes(nodes or [])
        if bars:
            store[code] = bars
    return store


def basis_changed(old, incoming):
    """相同日期的历史收盘价系统性偏移时不能仅替换尾段。单根盘中价不触发。"""
    if not old or not incoming or old[0]["date"] >= incoming[0]["date"]:
        return False
    old_price = {b["date"]: b["close"] for b in old if b.get("close")}
    ratios = [b["close"] / old_price[b["date"]] for b in incoming[:-1]
              if b["date"] in old_price]
    return len(ratios) >= 5 and abs(median(ratios) - 1) > .002


def merge(store: dict, incoming: dict) -> int:
    """按日期并集合并，返回新增或更新的标的数"""
    changed = 0
    for code, bars in incoming.items():
        if not integrity.valid_bars(bars):
            continue
        if code not in store:
            store[code] = bars
            changed += 1
            continue
        byd = {b["date"]: b for b in store[code]}
        dirty = False
        for b in bars:
            old = byd.get(b["date"], {})
            updated = dict(old, **{k: v for k, v in b.items() if v is not None})
            dirty |= updated != old
            byd[b["date"]] = updated
        if dirty:
            store[code] = [byd[d] for d in sorted(byd)]
            changed += 1
    return changed


def save_store(store: dict):
    os.makedirs(RAW, exist_ok=True)
    payload = {c: {"nodes": bars} for c, bars in store.items()}
    integrity.publish(KLINE_FILE, payload)


def fetch_sentiment_with_retry(src, market_date, fh):
    """每次都先用本地完整性规则核验，不发布过期或不平的统计。"""
    for attempt in range(1, 4):
        try:
            s = src.fetch_sentiment()
            s["fetched_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            # 叠加同花顺封板率与炸板家数（无 Key 自动跳过）
            if s.get("source") != "hithink":
                try:
                    from datasource import hithink as _ht
                    if _ht.available():
                        st_ht = _ht.limit_up_statistics(market_date or s.get("date")) or {}
                        if st_ht.get("seal_rate") is not None:
                            s["seal_rate"] = round(float(st_ht["seal_rate"]) * 100, 1)
                            s["limit_break"] = int(st_ht.get("open_stock_count") or 0)
                            s["touched_limit_up"] = int(st_ht.get("touched_limit_up_stock_count") or 0)
                            s["board_stats"] = st_ht.get("page_boards") or []
                except Exception:
                    pass
            if integrity.sentiment(s, market_date)["status"] != "ok":
                raise ValueError("市场情绪日期或涨跌家数不一致")
            integrity.publish(SENTIMENT_FILE, s)
            log(f"   上涨 {s['up']} / 下跌 {s['down']} / 涨停 {s['limit_up']} / "
                f"跌停 {s['limit_down']} → {SENTIMENT_FILE}", fh)
            return True
        except Exception as e:
            log(f"   [warn] 情绪抓取第 {attempt}/3 次失败：{e}", fh)
            if attempt < 3:
                time.sleep(2)
    return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="每日行情抓取")
    ap.add_argument("--force", action="store_true", help="忽略最新判断，全部重抓")
    ap.add_argument("--only", default="", help="只抓指定代码，逗号分隔")
    ap.add_argument("--limit", type=int, default=0, help="覆盖抓取根数")
    ap.add_argument("--no-sentiment", action="store_true", help="跳过市场情绪")
    ap.add_argument("--sentiment-only", action="store_true", help="仅补抓最近收盘日的市场情绪")
    ap.add_argument("--no-pool", action="store_true", help="不含历史信号股池")
    args = ap.parse_args(argv)

    os.makedirs(LOG_DIR, exist_ok=True)
    log_path = os.path.join(LOG_DIR, f"fetch-{datetime.now():%Y-%m-%d}.log")
    fh = open(log_path, "a", encoding="utf-8")
    t0 = time.time()

    log("=" * 66, fh)
    log("每日抓取开始", fh)

    store = load_store()
    log(f"本地已有 {len(store)} 个标的", fh)

    if args.sentiment_only:
        day = integrity.expected_day()
        with fh:
            if integrity.sentiment(integrity.read(SENTIMENT_FILE), day)["status"] == "ok":
                return 0
            with get_source() as src:
                return 0 if fetch_sentiment_with_retry(src, day, fh) else 1

    codes = [c.strip() for c in args.only.split(",") if c.strip()] if args.only \
        else universe.all_codes(include_pool=not args.no_pool)
    # 双保险：即便调用方显式 --only 传了 pt 板块，也不许走腾讯源写进 klines.json。
    # 板块 K 线只由 fetch_sector_klines 从东财 BK 源更新，避免量纲断层复发。
    pt_codes = [c for c in codes if str(c).lower().startswith("pt")]
    if pt_codes:
        log(f"  跳过 {len(pt_codes)} 个 pt 板块（仅允许东财 BK 源更新）", fh)
        codes = [c for c in codes if c not in pt_codes]
    log(f"本次待更新标的 {len(codes)} 个", fh)

    src = get_source()
    try:
        # ---- 第一步：先抓指数，确定最新交易日
        index_codes = list(universe.INDEX_META)
        log("① 抓取指数确定最新交易日 …", fh)
        # 阶段计算依赖 MA250（250 根）+ slope 回看，至少需要 276 根。
        # 全新安装时本地指数为空或只有 60 根，若仍按增量抓 60，compute_series
        # 永远算不出序列，build_snapshot 会把四大指数整块丢弃。
        # 因此对历史不足的指数改抓全量 500 根，够窗口的才走增量。
        need_full = [c for c in index_codes if len(store.get(c) or []) < 276]
        if need_full:
            log(f"   指数历史不足（{len(need_full)} 个），全量抓 {FULL_LIMIT} 根…", fh)
        idx_data = {}
        if need_full:
            idx_data.update(src.fetch_kline(need_full, limit=FULL_LIMIT) or {})
        rest = [c for c in index_codes if c not in need_full]
        if rest:
            idx_data.update(src.fetch_kline(rest, limit=INC_LIMIT) or {})
        idx_data = {k: v for k, v in idx_data.items() if integrity.valid_bars(v)}
        if "sh000300" not in idx_data:
            log("[FAIL] 上游未返回有效指数，不能用本地缓存冒充同步成功", fh)
            return 1
        expected = integrity.expected_day()
        market_date = idx_data["sh000300"][-1]["date"]
        if market_date != expected:
            log(f"[FAIL] 沪深300日线为 {market_date}，应为 {expected}，暂停写入盘后行情", fh)
            return 1
        missing = [f"{universe.INDEX_META[c]} {idx_data[c][-1]['date'] if idx_data.get(c) else '缺失'}"
                   for c in index_codes if not idx_data.get(c) or idx_data[c][-1]["date"] != market_date]
        if missing:
            log(f"[FAIL] 指数日线未对齐 {market_date}，{'、'.join(missing)}，暂停写入", fh)
            return 1
        merge(store, idx_data)
        log(f"   最新交易日 = {market_date}", fh)

        # ---- 第二步：其余标的按需更新
        todo_full, todo_inc = [], []
        for c in codes:
            if c in index_codes:
                continue
            bars = store.get(c)
            if args.force or not bars or len(bars) < 276:
                todo_full.append(c)
            else:
                # 同日缓存可能来自盘中，收盘后必须从上游重新取得最后一根。
                todo_inc.append(c)
        log(f"② 待抓取：新标的 {len(todo_full)} · 增量 {len(todo_inc)} · 同日重新核验", fh)

        new_count = len(idx_data)
        required = set(universe.hold_codes()).intersection(codes)
        refreshed = set()

        def apply_quotes(incoming):
            current = {c: rows for c, rows in incoming.items()
                       if rows and rows[-1]["date"] == market_date and integrity.valid_bars(rows)}
            for code, rows in list(current.items()):
                old = store.get(code)
                if not basis_changed(old, rows):
                    continue
                from datasource.base import clean_qfq_bars
                # 用完整同源历史覆盖旧因子。若另一端只提供短历史，保留原库等待重试。
                full, source = clean_qfq_bars(code, max(FULL_LIMIT, len(old) + 5), src.fetch_kline)
                if (source == "unclean" or not integrity.valid_bars(full)
                        or full[-1]["date"] != market_date or full[0]["date"] > old[0]["date"]):
                    del current[code]
                    log(f"   [warn] {code} 复权基准变化，完整历史不可用，跳过拼接", fh)
                    continue
                current[code] = full
                log(f"   {code} 复权基准变化，重抓 {len(full)} 根日线", fh)
            refreshed.update(current)
            return merge(store, current)

        # 可选加速：若已同步同花顺全市场 Parquet 且装有 duckdb/pyarrow，优先本地读取
        try:
            from datasource import market_dump as _md
            req_limit = args.limit or FULL_LIMIT
            if _md.has_data() and market_date < integrity.today():
                dump_got: dict = {}
                if todo_full and _md.has_full():
                    dump_got.update(_md.read_bars(todo_full, limit=req_limit, fq="qfq", require_full=True))
                if todo_inc:
                    inc_got = _md.read_bars(todo_inc, limit=req_limit, fq="qfq", require_full=False)
                    if not _md.has_full():
                        inc_got = {c: rs for c, rs in inc_got.items()
                                   if rs and store.get(c) and rs[0]["date"] <= store[c][-1]["date"]}
                    dump_got.update(inc_got)
                if dump_got:
                    new_count += apply_quotes(dump_got)
                    todo_full = [c for c in todo_full if c not in refreshed]
                    todo_inc = [c for c in todo_inc if c not in refreshed]
                    log(f"   本地 market_dump 命中 {len(dump_got)} 只，剩余待抓 全量 {len(todo_full)} / 增量 {len(todo_inc)}", fh)
        except Exception as e:
            log(f"   [warn] 本地 market_dump 读取跳过：{type(e).__name__}: {e}", fh)

        if todo_full:
            log(f"   全量抓取 {len(todo_full)} 个（{FULL_LIMIT} 根）…", fh)
            got = src.fetch_kline(todo_full, limit=args.limit or FULL_LIMIT) or {}
            new_count += apply_quotes(got)
            log(f"   成功 {len(got)}/{len(todo_full)}", fh)
            missing = [c for c in todo_full if c not in got]
            if missing:
                log(f"   [warn] 未拿到：{','.join(missing[:12])}"
                    f"{' …共%d个' % len(missing) if len(missing) > 12 else ''}", fh)

        if todo_inc:
            log(f"   增量抓取 {len(todo_inc)} 个（{args.limit or INC_LIMIT} 根）…", fh)
            got = src.fetch_kline(todo_inc, limit=args.limit or INC_LIMIT) or {}
            new_count += apply_quotes(got)
            log(f"   成功 {len(got)}/{len(todo_inc)}", fh)
            missing = [c for c in todo_inc if c not in got]
            if missing:
                log(f"   [warn] 未拿到：{','.join(missing[:12])}"
                    f"{' …共%d个' % len(missing) if len(missing) > 12 else ''}", fh)

        missing = required - refreshed
        if missing:
            log(f"[FAIL] 未取得 {len(missing)} 只持仓的当日收盘行情，保留旧批次", fh)
            return 1

        # ---- 换手率增量（2026-11-28）：一次 clist 请求补当日 f8 到最新K线 ----
        # 腾讯源没有换手率字段，图表 tooltip 的换手率靠这份数据。
        # 失败只记日志、不中断 EOD；缺的那天前端会自动跳过不显示。
        try:
            from jobs import backfill_turnover as bt
            tr = bt.update_today(store, latest_date=market_date)
            log(f"   换手率增量：一次 clist 取回 {tr['fetched']} 只，写入 {tr['filled']} 根", fh)
        except Exception as e:
            log(f"   [warn] 换手率增量失败：{type(e).__name__}: {e}（不影响主流程）", fh)

        save_store(store)
        usable = sum(1 for v in store.values() if len(v) >= 276)
        log(f"③ 已写入 {KLINE_FILE}（{os.path.getsize(KLINE_FILE)/1048576:.1f} MB）"
            f" 标的 {len(store)} · 可用(≥276根) {usable} · 本次变更 {new_count}", fh)

        # ---- 第三步：市场情绪
        sentiment_ok = False
        if not args.no_sentiment:
            log("④ 抓取市场情绪 …", fh)
            sentiment_ok = fetch_sentiment_with_retry(src, market_date, fh)

        cost = time.time() - t0
        log(f"完成，耗时 {cost:.1f}s · 接口调用 {src.client.call_count if hasattr(src, 'client') else '-'} 次", fh)
        return 0 if args.no_sentiment or sentiment_ok else 1
    finally:
        src.close()
        fh.close()


if __name__ == "__main__":
    sys.exit(main())
