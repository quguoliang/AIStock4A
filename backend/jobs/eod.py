"""EOD 一键编排：抓数 -> 快照 -> 提醒

用法：
    python -m jobs.eod                 # 完整管道（默认）
    python -m jobs.eod --quick         # 快速基础快照（跳过 5000 股成分扫描与 AI 研报）
    python -m jobs.eod --skip-fetch    # 跳过抓取，只用本地数据重建快照（离线调试用）
    python -m jobs.eod --force-fetch   # 强制重抓全部标的（补历史时用）
    python -m jobs.eod --skip-members  # 跳过行业成分股扫描与全市场关注池
    python -m jobs.eod --skip-research # 跳过个股研究档案生成（首次生成较慢）
    python -m jobs.eod --force-members # 强制重算全部行业成分股快照（默认复用当日缓存）

退出码：0 成功 / 1 部分数据或任务失败 / 2 快照构建中断 / 3 数据未通过校验
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime

from data_paths import DATA_DIR
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = DATA_DIR
SNAP = os.path.join(DATA, "snapshot")
LOG_DIR = os.path.join(DATA, "logs")
ALERT_FILE = os.path.join(SNAP, "alerts.json")

sys.path.insert(0, HERE)
from config import universe  # noqa: E402


def log(msg, fh=None):
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    if fh:
        fh.write(line + "\n")
        fh.flush()


def run(cmd: list[str], fh, title: str) -> bool:
    """执行子任务：实时透传输出，同时写入 EOD 日志。

    以前用 capture_output=True 攒完再一次性打印，⑥ 全量跑 20 分钟时终端看起来
    像卡死（其实子进程正在刷 [n/124]）。现在逐行透传，进度实时可见。
    PYTHONUNBUFFERED=1 保证子进程 print 不攒在管道缓冲里。
    """
    log(f"[RUN] {title}", fh)
    t = time.time()
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    p = subprocess.Popen(
        cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
    )
    tail: list[str] = []
    try:
        assert p.stdout is not None
        for line in p.stdout:
            line = line.rstrip("\r\n")
            tail.append(line)
            if len(tail) > 15:
                tail.pop(0)
            if line.strip():
                print("   " + line, flush=True)
                fh.write("   " + line + "\n")
                fh.flush()
        rc = p.wait()
    except KeyboardInterrupt:
        # Ctrl-C 时一并停掉子进程，别留孤儿在后台继续烧请求
        p.terminate()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill()
        fh.flush()
        fh.close()
        raise
    if rc != 0:
        for line in tail:
            print("   ! " + line, flush=True)
            fh.write("   ! " + line + "\n")
        fh.flush()
        log(f"[FAIL] {title} 失败（exit {rc}，{time.time() - t:.1f}s）", fh)
        return False
    log(f"[OK] {title} 完成（{time.time() - t:.1f}s）", fh)
    return True


import integrity


def build_alerts() -> dict:
    """把自选 + 持仓在近 14 天内触发的信号整理成提醒清单"""
    sig_path = os.path.join(SNAP, "signals.json")
    if not os.path.exists(sig_path):
        return {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "items": []}
    signals = json.load(open(sig_path, encoding="utf-8"))

    watch = {c for c, _ in universe.watch_items()}   # 以用户清单为准，前端增删后自动生效
    hold = set(universe.hold_codes())          # 以用户清单为准，前端增删后自动生效
    nms = universe.names()

    # 以全市场最新交易日为基准，回溯 14 个自然日
    market = integrity.read(os.path.join(SNAP, "market.json"), {})
    latest = market.get("date")
    cutoff = None
    if latest:
        from datetime import timedelta
        cutoff = (datetime.strptime(latest, "%Y-%m-%d") - timedelta(days=14)).strftime("%Y-%m-%d")

    items = []
    for s in signals:
        scope = "holding" if s["code"] in hold else ("watchlist" if s["code"] in watch else None)
        if not scope:
            continue
        if s.get("batch_id") != market.get("batch_id") or integrity.lifecycle(s, latest, cutoff) not in ("active", "sell"):
            continue
        items.append({
            "code": s["code"], "name": s.get("name") or nms.get(s["code"], s["code"]),
            "type": s["type"], "date": s["date"], "sub": s.get("sub"),
            "price": s.get("price"), "pivot": s.get("pivot"), "stop": s.get("stop"),
            "quality": s.get("quality"), "grade": s.get("grade"),
            "scope": scope,
            "text": ("买点 " + (s.get("sub") or "")
                     + f" · 质量{s.get('quality', '-')}分({s.get('grade', '-')})"
                     + (f" · 盘后技术止损 {s.get('stop')}" if s.get("stop") else ""))
                    if s["type"] == "buy"
                    else "放量跌破 60 日最低收盘（离场信号）",
        })
    items.sort(key=lambda x: (x["date"], -(x.get("quality") or 0)), reverse=True)
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "base_date": latest, "batch_id": market.get("batch_id"),
        "window_days": 14,
        "count": len(items),
        "items": items,
    }


def main(argv=None) -> int:
    argv = argv or []
    quick = "--quick" in argv
    skip_fetch = "--skip-fetch" in argv
    force_fetch = "--force-fetch" in argv
    force_members = "--force-members" in argv
    skip_members = "--skip-members" in argv or quick
    skip_research = "--skip-research" in argv or quick

    os.makedirs(LOG_DIR, exist_ok=True)
    fh = open(os.path.join(LOG_DIR, f"eod-{datetime.now():%Y-%m-%d}.log"), "a", encoding="utf-8")
    t0 = time.time()
    log("=" * 66, fh)
    log("EOD 管道开始", fh)

    # 交易日历自动同步（同花顺，每 30 天一次；无 Key 静默跳过）
    if not skip_fetch:
        try:
            from scheduler import calendar as _cal
            cr = _cal.ensure_synced(max_age_days=30)
            if cr and cr.get("ok"):
                log(f"○ 交易日历已同步（{cr['coverage'][0]}~{cr['coverage'][1]}，休市 {cr['holidays']} 天）", fh)
        except Exception as e:
            log(f"  [warn] 交易日历同步跳过：{type(e).__name__}: {e}", fh)
        if (os.environ.get("HITHINK_USE_DUMP") or "").strip().lower() in ("1", "true", "yes"):
            run([sys.executable, "-m", "jobs.sync_market_dump"], fh, "⓪a 同步同花顺全市场 Parquet")

    # ⓪ 板块骨架自愈：仓库自带静态种子，网络可用时每周从线上申万列表刷新一次
    #    代码/名称；种子缺失或从未在线刷新过则立即重建，保证 ① 抓取能把 124 个
    #    申万二级行业纳入。本步失败不阻断主流程（② 已有缺文件容错）。
    meta_path = os.path.join(DATA, "raw", "sectors_meta.json")
    stamp_path = os.path.join(DATA, "cache", "sectors_meta_refreshed.json")
    stale = (not os.path.exists(meta_path)) or (not os.path.exists(stamp_path))
    if not stale:
        try:
            stale = (datetime.now() - datetime.fromtimestamp(os.path.getmtime(stamp_path))).days >= 7
        except Exception:
            stale = True
    if stale and not skip_fetch:
        run([sys.executable, "-m", "tools.rebuild_sectors_meta"], fh, "⓪ 重建申万二级板块骨架")
    else:
        log("○ 申万板块骨架 7 天内已刷新，跳过", fh)

    # 先更新基准，再按同一交易日补齐行业。
    sector_ok = members_ok = pool_ok = True
    fetch_ok = True
    if skip_fetch:
        log("○ 跳过抓取（--skip-fetch）", fh)
    else:
        cmd = [sys.executable, "-m", "jobs.fetch_daily"]
        if force_fetch:
            cmd.append("--force")
        fetch_ok = run(cmd, fh, "① 抓取行情与情绪")
        if not fetch_ok:
            log("抓取失败，30 秒后仅重试行情步骤一次", fh)
            time.sleep(30)
            fetch_ok = run(cmd, fh, "① 重试行情与情绪")
        if not fetch_ok:
            log("[FAIL] 行情或情绪获取失败，保留已发布批次，暂停本次后续任务", fh)
            fh.close()
            return 3

        sector_ok = run([sys.executable, "-m", "jobs.fetch_sector_klines"], fh, "补齐板块日K")

        # 先复核末根，快照及其下游只消费最终收盘价。离线模式不触发外部行情。
        run([sys.executable, "-m", "jobs.verify_close", "--fix"], fh, "①b 盘后收盘价复核")

    snap_ok = run([sys.executable, "-m", "jobs.build_snapshot"], fh, "② 构建阶段/关键点快照")
    if not snap_ok:
        log("[FAIL] 快照构建失败，管道中止", fh)
        fh.close()
        return 2

    market, _ = integrity.overview(SNAP)
    if market["health"]["issues"]:
        log("[WARN] " + "；".join(market["health"]["issues"]), fh)
    if market.get("date") != integrity.expected_day():
        log("[FAIL] 基准日期不符或抓取失败，暂停提醒、关注池、记账与研究任务", fh)
        fh.close()
        return 3

    log("[RUN] ③ 生成提醒清单", fh)
    alerts = build_alerts()
    os.makedirs(SNAP, exist_ok=True)
    integrity.publish(ALERT_FILE, alerts)
    log(f"[OK] 提醒 {alerts['count']} 条（基准日 {alerts.get('base_date')}） -> {ALERT_FILE}", fh)
    for a in alerts["items"][:6]:
        log(f"   · {a['name']}({a['code']}) {a['date']} {a['text']}", fh)

    # ④ 全市场「代码->名称」表：全局搜索靠它覆盖新股 / 科创板 / 北交所，
    #    每周刷新一次即可（约 8 秒）；失败不影响 EOD 主流程。
    names_path = os.path.join(SNAP, "stock_names.json")
    stale = True
    if os.path.exists(names_path):
        try:
            stale = (datetime.now() - datetime.fromtimestamp(os.path.getmtime(names_path))).days >= 7
        except Exception:
            stale = True
    if stale and not skip_fetch:
        run([sys.executable, "-m", "tools.build_stock_names"], fh, "④ 刷新全市场股票名称表")
    else:
        log("○ 股票名称表 7 天内已更新，跳过", fh)

    # ⑤ 行业口径映射表的刷新已拆成独立 job（sector_map_refresh，每周日凌晨 3 点）。
    #    原因：它要抓 496 个东财行业的成分股，是全天最大的单次请求突发（曾达
    #    1000+ 次 clist），和盘后 EOD 挤在同一出口 IP 会直接触发东财限流。
    #    这里只在映射表完全缺失（首次部署 / 文件损坏）时兜底重建一次，保证 ⑥
    #    有输入；正常情况一律跳过，由独立 job 低频错峰维护。
    map_path = os.path.join(SNAP, "flow_sector_map.json")
    if skip_members:
        log("○ 跳过行业口径映射表重建（--skip-members / --quick）", fh)
    elif not os.path.exists(map_path):
        log("! 行业口径映射表缺失，EOD 兜底重建（应配置 sector_map_refresh 独立任务）", fh)
        run([sys.executable, "-m", "tools.build_flow_sector_map"], fh, "⑤ 兜底重建行业口径映射表")
    else:
        log("○ 行业口径映射表由独立任务 sector_map_refresh 维护，EOD 跳过", fh)

    # ⑥ 行业成分股阶段快照：成员源已切到东财申万 496 个 BK 的全量成分股
    #    （exact + 三级 parent 反查汇总到 124 个 pt，含科创板/北交所/次新股）。
    #    以前这一步只在手动执行 jobs/fetch_members 或前端首次下钻时生成，
    #    EOD 不刷新，导致板块下钻/行业异动/搜索行业标签长期滞后。
    #    必须在 ⑤ 之后：本步直接读 ⑤ 产出的 flow_sector_map.json / flow_members.json。
    #    全量约 6~10 分钟，单行业失败会保留旧快照，不中断主流程。
    #    默认不加 --force：fetch_members 自带「当日 as_of 已算过就跳过」的断点续跑，
    #    新交易日 as_of 变化会自动重算；只有显式 --force-members 才强刷（补历史/改口径用）。
    #    这样同日重跑（失败重试、手动补跑）只补缺的行业，不会每次都烧 20 分钟。
    if skip_fetch or skip_members:
        log("○ 跳过成分股阶段快照（--skip-fetch / --quick）", fh)
    else:
        cmd = [sys.executable, "-m", "jobs.fetch_members", "--all"]
        if force_members:
            cmd.append("--force")
        members_ok = run(cmd, fh, "⑥ 刷新行业成分股阶段快照（东财申万全量）")

    # ⑦ 全市场关注池：把 ⑥ 产出的 5109 只成分股阶段/关键点信号汇总、筛选、
    #    排序成「今天值得关注的股票」，写 focus_pool.json 供 /api/signals 读取。
    #    必须在 ⑥ 之后（本步直接读 members/*.json）。约 7 秒，其中对入选的
    #    80 只补精确信号字段与图表缓存。--skip-fetch 是「只用本地数据重建快照」
    #    的离线调试模式，此时跳过 ⑦，避免用不回填行情的池子覆盖正式关注池。
    #    以前关注页读的是 build_snapshot.py 对 klines.json 里 62 只历史股票
    #    算出的 signals.json，池子自指闭环、永远不新增，已由本步取代。
    if skip_fetch or skip_members:
        log("○ 跳过全市场关注池汇总（--skip-fetch / --quick，不覆盖正式池）", fh)
        if quick and not skip_fetch:
            try:
                from engines import intraday_pivot
                wp = intraday_pivot.build_watch_pool()
                log(f"[OK] 已基于现有图表刷新盘中临界候选池（{wp.get('count', 0)} 只）", fh)
            except Exception as e:
                log(f"  [warn] 刷新盘中临界候选池跳过：{type(e).__name__}: {e}", fh)
    else:
        pool_ok = members_ok and run([sys.executable, "-m", "jobs.build_focus_pool"], fh, "⑦ 汇总全市场关注池")

    # ⑧ 持仓每日盈亏：读 ② 刚产出的收盘快照，把今天的「当日盈亏 / 累计盈亏」
    #    落一条到 data/portfolio/pnl_daily.json，供持仓页看连续每日盈亏。
    #    一天一条、同日重跑覆盖；不依赖 ⑥⑦，也不需要联网。
    pnl_ok = run([sys.executable, "-m", "jobs.snapshot_pnl"], fh, "⑧ 记录持仓每日盈亏快照")

    # 以收盘时持仓为准，在模拟换仓前发送。离线重建和快速刷新不外发。
    digest_ok = True
    if not skip_fetch and not skip_members:
        review_ok = run([sys.executable, "-m", "jobs.radar_review"], fh, "⑧a 雷达触发后复盘")
        digest_ok = run([sys.executable, "-m", "jobs.holdings_digest", "--send"], fh,
                        "⑧a 逐股持仓复盘") and review_ok

    # ⑧b 自动交易（模拟记账）：读 ⑦ 的关注池 A 档买点按收盘价建仓（分组 MM-DD买点），
    #     再对全部持仓做止损检查（成本 −N% 或 峰值收益率回撤 N 个百分点）。
    #     开关在 data/portfolio/autotrade.json，默认关；关着时 job 秒退。
    #     注意：当天新建仓不在 ② 的 holdings.json 里 → 无当日收盘价 → 止损自动跳过，
    #     符合「当天建仓、次日起盯止损」。
    auto_ok = True
    if (skip_fetch or skip_members or not (sector_ok and pool_ok and pnl_ok)
            or market["health"]["issues"] or market["coverage"].get("implied_sectors")):
        log("○ 跳过模拟交易（未完整同步、含反算前收或数据质量未通过）", fh)
    else:
        auto_ok = run([sys.executable, "-m", "jobs.autotrade_daily"], fh, "⑧b 自动交易（建仓+止损）")

    # ⑨ 个股研究档案：持仓全量 + 关注池质量分 Top20 常驻生成六章 md，
    #    其余关注股在页面点开时按需生成；每天巡检已有档案的重大公告指纹，
    #    命中变化即重建（不占日配额）。首次生成较慢（每只要写 2500+ 字），
    #    之后只做增量检查。--skip-research 可跳过这一步单独排查。
    research_ok = True
    if skip_research or not pool_ok:
        log("○ 跳过个股研究档案（--skip-research）", fh)
    else:
        research_ok = run([sys.executable, "-m", "jobs.build_research"], fh,
            "⑨ 生成 / 巡检个股研究档案")

    # 本地异动任务通常晚于 EOD。手工重跑且已有当日池时才在此分组。
    if (not skip_fetch and not skip_members and
            os.path.isfile(os.path.join(DATA, "screener", market["date"] + ".json"))):
        run([sys.executable, "-m", "jobs.build_similar_curves", "--date", market["date"]],
            fh, "异动池相似曲线分组")

    log(f"EOD 管道结束，总耗时 {time.time() - t0:.1f}s", fh)
    fh.close()
    return 0 if (sector_ok and pool_ok and pnl_ok and digest_ok and research_ok and auto_ok and not market["health"]["issues"]) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
