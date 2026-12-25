"""补齐行业日 K，以沪深300末日为目标。

  · 只缺当日一根可取收盘快照。多日缺口走历史接口。
  · 东财与申万分别维护完整历史，不混拼静态种子。
  · 落后 > ALERT_LAG_DAYS 天时打印 [WARN]，防止再次「悄悄停更」（11-25 事故）。
  · 连续失败 STREAK_LIMIT 次才暂停，成功即清零，支持断点续跑。
  · 全程原子写 klines.json；任一步异常都不会损坏现有文件。

用法（在 backend/ 目录）：
  python -m jobs.fetch_sector_klines                 # 每日增量（落后1~7天轻量抓12根，落后更多全量）
  python -m jobs.fetch_sector_klines --source clist  # 只用 clist 批量快照补当日（1 次请求）
  python -m jobs.fetch_sector_klines --source legacy # 强制旧行为（逐板块抓 kline）
  python -m jobs.fetch_sector_klines --shadow        # 影子比对：两路都抓，不写 klines.json
  python -m jobs.fetch_sector_klines --no-seed       # 兼容旧命令，静态 K 线种子已停用
  python -m jobs.fetch_sector_klines --dry-run       # 只报告待补清单，不抓不写
  python -m jobs.fetch_sector_klines --force         # 忽略新鲜度，全量重抓全部板块
  python -m jobs.fetch_sector_klines --min 60        # 自定义历史充足阈值
  python -m jobs.fetch_sector_klines --only pt01801039   # 单板块（如重抓非金属材料Ⅱ）
  python -m jobs.fetch_sector_klines --only pt01801039 --force --no-seed

2026-11-27 改造：clist 批量快照（124 次 → 1 次）
  · `--source auto`（默认，可用 ASTOCK_SECTOR_KLINE_SOURCE 覆盖）：轻量增量优先用
    `sectorflow.sector_snapshot()` 一次取回全部板块的当日 OHLCV + 资金流；
  · 只有当「板块末日为市场末日的前一交易日」（即只差今天这一根）才走 clist，落后多天仍逐板块补历史；
  · **15:05 前不写库**：盘中 clist 返回的是未收盘的半根 K，写进 klines.json 会污染历史；
  · 九成板块涨跌幅为 0 时判定休市，同样拒写（节假日手动跑的防护）；
  · `--shadow` 让两路同时抓、只落差异报告，用于解封后验证 clist 口径与 kline 一致。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime

from data_paths import DATA_DIR, DEFAULT_DATA_DIR
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

RAW = os.path.join(DATA_DIR, "raw")
KLINE_FILE = os.path.join(RAW, "klines.json")
META_FILE = os.path.join(RAW, "sectors_meta.json")
# pt→BK 映射是随代码入仓的静态种子（全实例共用），可能存在默认目录而非实例目录。
# 优先实例目录（运维若手动刷新过），否则回落默认入仓目录。
MAP_FILE = os.path.join(RAW, "sector_bk_map.json")
MAP_FILE_FALLBACK = os.path.join(DEFAULT_DATA_DIR, "raw", "sector_bk_map.json")
LOG_DIR = os.path.join(DATA_DIR, "logs")

MIN_BARS = 60           # 少于此根数视为历史不足，需要补齐
FULL_LIMIT = 500        # 全量抓取根数（覆盖 276 根计算窗口）
LIGHT_LIMIT = 12        # 落后几天的轻量增量：只抓最近 12 根合并
STALE_DAYS = 7          # 落后超过 7 天转全量补齐（历史可能大段缺失）
ALERT_LAG_DAYS = 1      # 板块末日期落后市场超过 1 天即告警，防悄悄停更
REQ_SLEEP = 0.3         # 东财串行请求间隔（限流优化：不再并发猛打）

# 板块 K 线的取数源：auto = clist 优先、失败回落 legacy
SOURCE_DEFAULT = (os.environ.get("ASTOCK_SECTOR_KLINE_SOURCE") or "auto").strip().lower()


def log(msg, fh=None):
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    if fh:
        fh.write(line + "\n")
        fh.flush()


def _read(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def load_store() -> dict[str, list[dict]]:
    """读 klines.json → {code: [bar,...]}（已是标准节点格式）；不存在返回空。"""
    from datasource.base import normalize_nodes
    raw = _read(KLINE_FILE, {} if not os.path.exists(KLINE_FILE) else None)
    if not isinstance(raw, dict):
        raise RuntimeError("行情缓存损坏，禁止覆盖")
    store = {}
    for code, v in raw.items():
        nodes = v.get("nodes") if isinstance(v, dict) else v
        bars = normalize_nodes(nodes or [])
        if bars:
            store[code] = bars
    return store


def save_store(store: dict, changed=None, original_stat=None) -> None:
    if original_stat is None:
        original_stat = os.stat(KLINE_FILE)
    if changed is None:  # 兼容 slow_backfill_sector_klines 只更新行业的旧调用
        changed = [code for code in store if code.startswith("pt")]
    # 只更新本轮核验成功的板块，保留其它标的、未知字段以及旧格式数据。
    payload = _read(KLINE_FILE)
    if not isinstance(payload, dict):
        raise RuntimeError("行情缓存损坏，禁止覆盖")
    for code in changed:
        old = payload.get(code)
        payload[code] = dict(old if isinstance(old, dict) else {}, nodes=store[code])
    current = os.stat(KLINE_FILE)
    if (current.st_ino, current.st_mtime_ns, current.st_size) != (
            original_stat.st_ino, original_stat.st_mtime_ns, original_stat.st_size):
        raise RuntimeError("补数期间行情缓存已变更，取消写入")
    import integrity
    integrity.publish(KLINE_FILE, payload)


def merge_bars(old: list[dict] | None, incoming: list[dict]) -> list[dict]:
    """按日期并集合并：新数据覆盖同日旧数据，保留本地独有的历史。"""
    byd = {b["date"]: b for b in (old or [])}
    for b in incoming:
        byd[b["date"]] = b
    return [byd[d] for d in sorted(byd)]


def market_date(store: dict) -> str | None:
    """用非板块标的（指数/个股）的末日期作为市场基准；无则退回全部标的。"""
    idx = [v[-1]["date"] for c, v in store.items()
           if not c.startswith("pt") and v]
    if idx:
        return max(idx)
    return max((v[-1]["date"] for v in store.values() if v), default=None)


def _days_between(a: str, b: str) -> int:
    try:
        from datetime import date
        ya, ma, da = (int(x) for x in a.split("-")[:3])
        yb, mb, db = (int(x) for x in b.split("-")[:3])
        return (date(yb, mb, db) - date(ya, ma, da)).days
    except Exception:
        return 10 ** 6


def _trading_gap(a: str, b: str) -> int:
    """a→b 之间隔了几个工作日（近似交易日，不含节假日）。

    用途：判断「板块只差今天这一根」。clist 只能补当日一根，
    若 a→b 之间隔了 2 个以上工作日，说明中间还有缺口，必须逐板块抓历史，
    否则 clist 会把「倒数第二根」永久跳过（11-26 封禁后就是这种场景）。
    """
    try:
        from datetime import date, timedelta
        d0 = date(*(int(x) for x in a.split("-")[:3]))
        d1 = date(*(int(x) for x in b.split("-")[:3]))
    except Exception:
        return 99
    n, d = 0, d0
    while d < d1 and n <= 10:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def checked_merge(old, incoming, days):
    """只接受当日完整、口径一致且足以计算相对强度的序列。"""
    import integrity
    from datasource import shenwan
    if not days or not integrity.valid_bars(incoming) or incoming[-1]["date"] != days[-1]:
        return None
    prior = {b["date"]: b["close"] for b in old}
    if old and old[-1]["date"] > days[-1]:
        return None
    if old and incoming[0]["date"] > old[-1]["date"]:
        if not integrity.positive(old[-1]["close"]):
            return None
        if not 0.8 <= incoming[0]["close"] / old[-1]["close"] <= 1.25:
            return None
    for bar in incoming:
        ref = prior.get(bar["date"])
        if ref and not 0.8 <= bar["close"] / ref <= 1.25:
            return None
    merged = merge_bars(old, incoming)
    return merged if shenwan.aligned(merged, days) else None


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(description="补齐申万二级板块日K（东财BK源）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-seed", action="store_true", help="兼容旧命令，静态 K 线种子已停用")
    ap.add_argument("--min", type=int, default=MIN_BARS)
    ap.add_argument("--limit", type=int, default=FULL_LIMIT)
    ap.add_argument("--only", default="")
    ap.add_argument("--source", choices=("auto", "clist", "legacy"), default=SOURCE_DEFAULT,
                    help="板块 K 线取数源：auto=clist 优先/失败回落 legacy（默认）")
    ap.add_argument("--shadow", action="store_true",
                    help="影子比对：clist 与 legacy 同时抓，只落差异报告，不写 klines.json")
    args = ap.parse_args(argv)

    os.makedirs(LOG_DIR, exist_ok=True)
    fh = open(os.path.join(LOG_DIR, f"sector-kline-{datetime.now():%Y-%m-%d}.log"), "a", encoding="utf-8")
    t0 = time.time()
    log("=" * 60, fh)
    log("板块日K补齐开始", fh)

    meta = _read(META_FILE) or {}
    mapdoc = _read(MAP_FILE) or _read(MAP_FILE_FALLBACK) or {}
    bk_map = mapdoc.get("map") or {}
    if not meta or (not bk_map and args.source != "auto"):
        log("[FAIL] 缺少 sectors_meta.json 或 sector_bk_map.json 映射种子", fh)
        fh.close()
        return 1

    only = {c.strip().lower() for c in args.only.split(",") if c.strip()} or None
    original_stat = os.stat(KLINE_FILE) if os.path.isfile(KLINE_FILE) else None
    store = load_store()
    mdate = (store.get("sh000300") or [{}])[-1].get("date") or market_date(store)
    benchmark_dates = {r["date"] for r in store.get("sh000300", [])}
    import integrity
    if not args.dry_run and not args.shadow and (not benchmark_dates or mdate != integrity.expected_day()):
        log("[FAIL] 沪深300未对齐最近收盘日，暂停行业更新", fh)
        fh.close()
        return 1

    log(f"本地标的 {len(store)} · 市场最新交易日 {mdate} · 映射种子 {len(bk_map)} 条", fh)

    # 划分待办：新鲜 → 跳过；落后 1~STALE_DAYS 天 → 轻量增量（抓最近 LIGHT_LIMIT 根）；
    # 落后 > STALE_DAYS 天或历史不足 → 全量补齐。
    # 关键：不能再把「落后 1 天」当「已最新」跳过——11-25 板块停更事故的根因。
    from datasource import shenwan
    days = sorted(benchmark_dates)
    todo, skip, stale_alert = [], [], []
    for pt in meta:
        if only and pt not in only:
            continue
        bk = bk_map.get(pt)
        if not bk and args.source != "auto":
            skip.append((pt, "无BK映射"))
            continue
        bars = store.get(pt) or []
        lag = _days_between(bars[-1]["date"], mdate) if (mdate and bars) else 0
        if not args.force and len(bars) >= args.min and shenwan.aligned(bars, days):
            skip.append((pt, f"已最新({len(bars)}根,{bars[-1]['date']})"))
            continue
        if lag > ALERT_LAG_DAYS:
            stale_alert.append((pt, lag, bars[-1]["date"] if bars else "无"))
        present = {b["date"] for b in bars[-61:]}
        historical_gap = bars and any(d <= bars[-1]["date"] and d not in present
                                      for d in days[-61:])
        if args.force or not bars or historical_gap or len(bars) < max(276, args.min) or lag > STALE_DAYS:
            mode = "全量"
        else:
            mode = "轻量"
        todo.append((pt, bk, len(bars), mode, lag))

    if stale_alert:
        log(f"[WARN] {len(stale_alert)} 个板块末日期落后市场超过 {ALERT_LAG_DAYS} 天：", fh)
        for pt, lag, last in stale_alert[:10]:
            log(f"   {pt} 末 {last} 落后 {lag} 天", fh)
        if len(stale_alert) > 10:
            log(f"   ... 其余 {len(stale_alert)-10} 个略", fh)
    n_light = sum(1 for x in todo if x[3] == "轻量")
    log(f"② 待补 {len(todo)}（轻量 {n_light} · 全量 {len(todo)-n_light}）· 跳过 {len(skip)}", fh)
    for pt, why in skip[:6]:
        log(f"   skip {pt}: {why}", fh)

    if args.dry_run:
        for pt, bk, n, mode, lag in todo[:20]:
            log(f"   todo {pt} → {bk} [{mode}] 落后{lag}天 (本地{n}根)", fh)
        log(f"[DRY-RUN] 未抓数、未写盘", fh)
        fh.close()
        return 0

    if not todo:
        log("全部板块已最新，无需抓取，klines.json 未改动", fh)
        fh.close()
        return 0

    from datasource import sectorflow

    # ---- clist 批量快照：一次拿全部板块当日 OHLCV + 资金流 ----
    # 只在「只差今天这一根」时启用；15:05 前/休市/周末一律不写，宁可少一天也不污染历史。
    snap, snap_day, snap_note = None, None, ""
    today_iso = datetime.now().strftime("%Y-%m-%d")
    gap = _trading_gap(mdate, today_iso) if mdate else 99
    only_today = (mdate == today_iso)  # 大盘已更新到今天，逐行业再检查是否只缺一根
    if args.source != "legacy" and todo:
        if not only_today:
            snap_note = (f"市场末日 {mdate} 距今天 {today_iso} 隔 {gap} 个工作日，"
                         f"中间有缺口，本轮回退逐板块补齐")
            log(f"① clist 快照跳过：{snap_note}", fh)
        else:
            try:
                snap = sectorflow.sector_snapshot()
                srows = snap.get("rows") or {}
                zero = sum(1 for r in srows.values() if not r.get("chg"))
                if not snap.get("closed"):
                    snap_note = "未到 15:05，clist 拿到的是未收盘半根，只读不写"
                elif datetime.now().weekday() >= 5:
                    snap_note = "周末，clist 快照不作为新交易日写入"
                elif srows and zero >= len(srows) * 0.9:
                    snap_note = f"九成板块涨跌幅为 0（{zero}/{len(srows)}），疑似休市，拒写"
                else:
                    snap_day = today_iso
                log(f"① clist 快照 {snap['count']} 个板块（pz={snap['pz']} · {snap['pages']} 页 · "
                    f"total={snap['total']}）· 写入日 {snap_day or '不写'}"
                    + (f" · {snap_note}" if snap_note else ""), fh)
                if args.shadow:
                    snap_day = snap_day or mdate      # 影子模式只比对，用市场末日对齐
            except Exception as e:  # noqa: BLE001
                snap_note = f"{type(e).__name__}: {e}"
                snap = None
                log(f"① clist 快照失败，回落逐板块抓取：{snap_note}", fh)
                if args.source == "clist":
                    log("[FAIL] --source clist 指定但快照不可用，klines.json 未改动", fh)
                    fh.close()
                    return 1

    got, failed, short = 0, 0, 0
    zero_gain = 0                   # 抓回来但不比本地新的板块数（不计成功，见合并处）
    got_light, got_full = 0, 0
    from_dc = 0
    from_clist = 0                  # 本次由 clist 批量快照补齐的板块数
    shadow_rows: list[dict] = []    # --shadow 比对明细
    streak = 0                      # 连续失败计数（仅东财抓取路径）：单个板块偶发失败跳过即可
    STREAK_LIMIT = 5
    changed = set()
    dc_failures = 0
    for i, (pt, bk, n, mode, lag) in enumerate(todo, 1):
        if not bk:
            continue
        src = ""
        local_last = (store.get(pt) or [{}])[-1].get("date")
        # clist 只覆盖「当日一根」：本地末日必须正好是市场末日（即只差今天），
        # 落后多天说明中间还有缺口，硬用 clist 会留下断档，必须逐板块抓 kline。
        can_clist = bool(snap_day and snap and only_today and mode == "轻量"
                         and local_last and _trading_gap(local_last, snap_day) == 1
                         and bk in (snap.get("rows") or {})
                         and not snap["rows"][bk].get("ohlc_partial"))

        if args.shadow:
            srow = ((snap or {}).get("rows") or {}).get(bk) or {}
            legacy = sectorflow.fetch_bk_kline(bk, limit=min(args.limit, LIGHT_LIMIT))
            last = legacy[-1] if legacy else {}
            diff = (round((srow["close"] - last["close"]) / last["close"] * 100, 3)
                    if srow.get("close") and last.get("close") else None)
            shadow_rows.append({
                "pt": pt, "bk": bk, "day": snap_day,
                "clist": {k: srow.get(k) for k in
                          ("open", "high", "low", "close", "volume", "amount", "chg", "ohlc_partial")},
                "legacy": {k: last.get(k) for k in
                           ("date", "open", "high", "low", "close", "volume", "amount")},
                "close_diff_pct": diff,
            })
            log(f"   [shadow {i}/{len(todo)}] {pt}←{bk} clist={srow.get('close')} "
                f"legacy={last.get('close')} 偏差={diff}% "
                f"{'[OHLC缺失]' if srow.get('ohlc_partial') else ''}", fh)
            time.sleep(REQ_SLEEP)
            continue

        old = store.get(pt, [])
        merged = None
        if can_clist:
            src = "clist"
            srow = snap["rows"][bk]
            bar = {k: srow.get(k) for k in ("open", "high", "low", "close", "volume", "amount")}
            merged = checked_merge(old, [dict(bar, date=snap_day)], days)
        if merged is None and args.source != "clist" and streak < STREAK_LIMIT and not sectorflow.upstream_state().get("blocked"):
            src = "东财"
            limit = min(args.limit, LIGHT_LIMIT) if mode == "轻量" else args.limit
            fresh = sectorflow.fetch_bk_kline(bk, limit=limit, allow_tushare=False)
            merged = checked_merge(old, fresh, days)
            streak = 0 if fresh else streak + 1
            if streak == STREAK_LIMIT:
                log("东财连续失败，暂停东财请求，继续检查备源", fh)
            time.sleep(REQ_SLEEP)
        if merged is None and args.source == "auto" and dc_failures < 3:
            from datasource import tushare
            if tushare.available():
                try:
                    src = "tushare-dc"
                    # 增量失效时拉整段，兼顾早期缺口与同日不完整的历史。
                    fresh = tushare.sector_index_bars(bk, args.limit)
                    merged = checked_merge(old, fresh, days)
                    dc_failures = 0 if fresh else dc_failures + 1
                except Exception as exc:
                    dc_failures += 1
                    log(f"[dc_daily] {bk} 请求失败 {type(exc).__name__}", fh)
        if merged is not None and len(merged) < args.min:
            short += 1
            continue
        if merged is None:
            failed += 1
            log(f"[{i}/{len(todo)}] {pt} 无完整同源行情，保留原数据", fh)
            continue
        if merged == old:
            zero_gain += 1
            continue
        changed.add(pt)
        store[pt] = merged
        got += 1
        got_light += int(mode == "轻量")
        got_full += int(mode == "全量")
        from_clist += int(src == "clist")
        from_dc += int(src == "tushare-dc")
        log(f"[{i}/{len(todo)}] {pt}←{bk} [{mode}/{src}] {len(merged)} 根，末日 {mdate}", fh)

    # ---- 影子比对：不写库，只落差异报告，供解封后核对 clist 与 kline 口径 ----
    if args.shadow:
        path = os.path.join(LOG_DIR, f"sector-clist-shadow-{datetime.now():%Y-%m-%d}.json")
        bad = [x for x in shadow_rows if x["close_diff_pct"] is None
               or abs(x["close_diff_pct"]) > 0.05]
        json.dump({"asof": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "snap_day": snap_day, "total": len(shadow_rows),
                   "mismatch": len(bad), "items": shadow_rows},
                  open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        log(f"③ 影子比对 {len(shadow_rows)} 个板块，偏差>0.05% 或缺失 {len(bad)} 个 → {path}", fh)
        log("   klines.json 未改动（--shadow）", fh)
        fh.close()
        return 0

    # 防复发校验：腾讯 pt 快照一旦混进东财 BK 序列，会出现量纲断层
    # （2026-11-24 首次、2026-11-27 复发）。写盘前剔除少数派段。
    #
    # 注意：这里的剔除是「宁可少几根也不留断层」的兜底，不是修复。当污染段是
    # 长历史（例：元件 308 根旧口径 + 10 根东财真值）时，剔除只会把历史削光，
    # 所以低于 MIN_BARS 就保留原样、只告警，交给 jobs.repair_sector_kline_scale
    # 用东财重抓整段覆盖——那才是能补回历史的正解。
    from jobs.repair_sector_kline_scale import outlier_indexes
    fixed_jumps = 0
    for pt in changed:
        nodes = store[pt]
        bad = outlier_indexes(nodes)
        if not bad:
            continue
        bad_dates = {nodes[j]["date"] for j in bad}
        cleaned = [b for b in nodes if b["date"] not in bad_dates]
        if not shenwan.aligned(cleaned, days):
            log(f"   [量纲校验] {pt} 剔除后序列不完整，"
                f"保留原样并告警；请跑 python -m jobs.repair_sector_kline_scale --only {pt}", fh)
            continue
        store[pt] = cleaned
        fixed_jumps += 1
        log(f"   [量纲校验] {pt} 剔除断层 {len(nodes)} → {len(cleaned)} 根", fh)

    if got or fixed_jumps:
        save_store(store, changed, original_stat)
        log(f"③ 写入 {KLINE_FILE}：本次补齐 {got} 个板块（轻量 {got_light} · 全量 {got_full}，"
            f"其中 clist {from_clist} · dc_daily {from_dc} · 东财 {got-from_dc-from_clist}）"
            f"· 历史不足保留 {short} · 失败/熔断 {failed} · 零增量 {zero_gain}", fh)
    else:
        log(f"③ 无板块补齐成功（不足 {short} · 失败 {failed} · 零增量 {zero_gain}），"
            f"klines.json 未改动", fh)

    if args.source == "auto" and not args.shadow and benchmark_dates:
        from datasource import shenwan
        days = sorted(benchmark_dates)
        missing = {c: meta[c]["name"] for c, *_ in todo
                   if not shenwan.aligned(store.get(c, []), days)}
        if missing:
            try:
                refreshed = shenwan.refresh(RAW, missing, days, lambda msg: log(msg, fh))
                log(f"[申万] 更新 {refreshed} 个行业，使用独立日线", fh)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                log(f"[申万] 暂不可用 {type(exc).__name__}", fh)
            from jobs import sector_history
            try:
                sector_history.prepare(DATA_DIR, store["sh000300"], missing, lambda msg: log(msg, fh))
            except (ValueError, OSError, TypeError, KeyError) as exc:
                log(f"[收盘] {type(exc).__name__}，保留已有行情", fh)
            recovered = sector_history.supplement(DATA_DIR, mdate).get("rows", {})
            shenwan.refresh_history(RAW, {k: v for k, v in missing.items() if k not in recovered},
                                    days, lambda msg: log(msg, fh))
            available = sum(bool(shenwan.cached(RAW, c, days)) for c in missing)
            log(f"[申万] 同日行情 {available}/{len(missing)}，历史缺口不参与阶段计算", fh)
            fh.close()
            return 0 if available == len(missing) else 1
    log(f"完成，耗时 {time.time()-t0:.1f}s", fh)
    fh.close()
    return 0 if got + zero_gain == len(todo) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
