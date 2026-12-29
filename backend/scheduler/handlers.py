"""任务处理器注册表与「工作集」查询。

核心约定（对应方案里的动态任务三分类）：
  ① 工作集变化（新增持仓） → 不新增 job，job 每次触发扫 tracking_plans；
  ② 频率档变化             → 按 cad 分桶，固定 5 个 job；
  ③ 真·自定义 cron         → job_defs + 运行时 add_job。

handler 签名统一为 ``(params: dict, ctx: dict) -> dict``，返回值必须可 JSON 序列化，
会被写进 job_runs.detail。真实取数一律走子进程调用现有 jobs 模块（保留 CLI 手工
入口、不污染主进程的 sys.argv），且默认 dry_run 只记录不执行。
"""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
from typing import Callable

import data_paths
HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(HERE, ".."))
DATA_DIR = data_paths.DATA_DIR

CAD_BUCKETS = ("daily", "twice_weekly", "weekly", "quarterly", "event")


def work_items(cad: str | None = None, data_dir: str | None = None,
               repo=None) -> list[dict]:
    """扫跟踪方案的工作集。优先文件（主链路 STORAGE_READ=files 未切换），
    文件为空时退回 tracking_plans 表，方便后续切读路径后无缝衔接。
    """
    root = data_dir or DATA_DIR
    items: list[dict] = []
    for p in sorted(glob.glob(os.path.join(root, "tracking", "*", "meta.json"))):
        try:
            with open(p, encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            continue
        freq = meta.get("frequency") or {}
        kind = freq.get("kind") if isinstance(freq, dict) else None
        if cad and kind != cad:
            continue
        items.append({"code": meta.get("code") or os.path.basename(os.path.dirname(p)),
                      "name": meta.get("name"), "cad": kind,
                      "status": meta.get("status") or "active"})
    if items or repo is None:
        return items
    try:
        rows = repo.list_rows("tracking_plans")
    except Exception:
        return items
    for row in rows:
        freq = row.get("frequency") or {}
        kind = freq.get("kind") if isinstance(freq, dict) else None
        if cad and kind != cad:
            continue
        if (row.get("status") or "active") != "active":
            continue
        items.append({"code": row.get("code"), "name": row.get("name"),
                      "cad": kind, "status": "active"})
    return items


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """超时后杀掉整棵进程树——只杀直接子进程会留下继续抓数的孙进程。

    jobs.eod 内部还会用 Popen 派生 fetch_sector_klines / research 等子任务，
    subprocess.run 的 timeout 只 kill 直接子进程，孙进程会变孤儿继续跑几小时，
    持续请求上游把熔断反复续期（2026-12-01 东财再次被掐的真因）。
    这里创建独立进程组 + 平台原生树杀：Windows 用 taskkill /T /F，
    POSIX 用 killpg，最后兜底 proc.kill()。
    """
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=15)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except Exception:                          # noqa: BLE001  平台差异兜底
        try:
            proc.kill()
        except Exception:                      # noqa: BLE001
            pass


def _subprocess(module: str, args: list[str], ctx: dict) -> dict:
    """真实执行：另起独立进程组跑现有 CLI，超时连孙进程一起杀。"""
    cmd = [sys.executable, "-m", module, *args]
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    timeout = int(ctx.get("timeout", 900))
    # CREATE_NEW_PROCESS_GROUP(Windows) / start_new_session(POSIX)：
    # 让整条子进程链自成一组，超时才能一次性清干净，不给孤儿留活口。
    popen_kw: dict = {}
    if os.name == "nt":
        popen_kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kw["start_new_session"] = True
    try:
        p = subprocess.Popen(cmd, cwd=BACKEND, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True,
                             encoding="utf-8", errors="replace", env=env,
                             **popen_kw)
    except Exception as e:                     # 解释器/路径异常，不许打断调度线程
        return {"command": " ".join(cmd), "error": f"{type(e).__name__}: {e}"}
    try:
        out, err = p.communicate(timeout=timeout)
        return {"command": " ".join(cmd), "returncode": p.returncode,
                "stdout_tail": (out or "")[-800:],
                "stderr_tail": (err or "")[-400:]}
    except subprocess.TimeoutExpired:
        _kill_process_tree(p)
        try:
            out, err = p.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            out, err = "", ""
        return {"command": " ".join(cmd),
                "error": f"TimeoutExpired: 超过 {timeout}s，已杀进程树（含孙进程）",
                "returncode": p.returncode if p.returncode is not None else -9,
                "stdout_tail": (out or "")[-800:],
                "stderr_tail": (err or "")[-400:],
                "timeout": True, "tree_killed": True}
    except Exception as e:                     # noqa: BLE001
        _kill_process_tree(p)
        return {"command": " ".join(cmd), "error": f"{type(e).__name__}: {e}"}


def _guard(ctx: dict, label: str, extra: dict | None = None) -> dict | None:
    if not ctx.get("dry_run", True):
        return None
    return {"dry_run": True, "would_run": label, **(extra or {})}


def h_noop(params: dict, ctx: dict) -> dict:
    return _guard(ctx, "noop") or {"ok": True, "echo": params}


def _pregen_enabled(params: dict) -> bool:
    """PREGEN_ON_EOD：EOD 成功后是否接着产出 pregen。params 可单独覆盖。"""
    if "pregen" in params:
        return bool(params["pregen"])
    v = (os.environ.get("PREGEN_ON_EOD") or "1").strip().lower()
    return v not in ("0", "false", "no", "off")


def pregen_chain(params: dict, ctx: dict) -> dict:
    """接线：把「digest → producer → 契约校验 → pregen」串成盘后一步。

    只读已产出的 ``data/cases/{交易日}/digest.json``；缺失时才调用现成的
    ``tools.pregen export``（绿区代码一行不改）。整条链路是**尽力而为**：
    任何一步失败只写进 detail，绝不把已经成功的 EOD 判成 error，也不抛异常
    打断调度线程。影子期 dry_run 默认开，本函数根本不会被调用。
    """
    # params.date 可显式指定补跑的历史交易日（自定义 job_defs 用）；
    # 未指定时沿用调度上下文里的 trade_date。
    day = str(params.get("date") or ctx.get("trade_date") or "")[:10]
    if not day:
        return {"ok": False, "reason": "上下文缺少 trade_date"}
    digest = os.path.join(DATA_DIR, "cases", day, "digest.json")
    steps: list[dict] = []
    if not os.path.isfile(digest):
        r = _subprocess("tools.pregen", ["export"], ctx)
        steps.append({"step": "export_digest", **r})
        if r.get("returncode") != 0:
            return {"ok": False, "reason": f"{day} 无 digest.json 且导出失败",
                    "steps": steps}
        if not os.path.isfile(digest):
            return {"ok": False, "reason": "export 只产出当日 digest，与本次交易日不一致",
                    "steps": steps}
    producer = str(params.get("producer") or os.environ.get("PRODUCER") or "llm_direct")
    limit = params.get("limit")
    args = ["--apply", "--date", day, "--producer", producer, "--json"]
    if limit:
        args += ["--limit", str(limit)]
    r = _subprocess("jobs.build_cases", args, ctx)
    steps.append({"step": "build_cases_apply", **r})
    return {"ok": r.get("returncode") == 0, "date": day, "producer": producer,
            "digest": digest, "steps": steps,
            "stdout_tail": (r.get("stdout_tail") or "")[-400:]}


def h_eod(params: dict, ctx: dict) -> dict:
    g = _guard(ctx, "jobs.eod", {"items": len(work_items(repo=ctx.get("repo")))})
    if g:
        return g                              # dry-run 分录保持原样，验收断言不受影响
    args = list(params.get("args") or [])
    if params.get("skip_fetch") and "--skip-fetch" not in args:
        # 显式要求跳过抓取时（离线重建快照）才加；默认必须是完整管道。
        # 以前无参数时强制 --skip-fetch，导致调度器每天「准时」跑完却一条新
        # 行情都没抓，页面永远停在昨天——这是最隐蔽的假成功。
        args.append("--skip-fetch")
    # 全管道（抓数 + 快照 + 成分股 + 关注池 + 研究档案）正常 8~20 分钟，
    # 首次或成分股缓存失效时更久；沿用 900 秒会把正在干活的子进程杀掉。
    result = _subprocess("jobs.eod", args, {**ctx, "timeout": int(
        params.get("timeout") or ctx.get("timeout") or 2700)})
    if result.get("returncode") == 0:
        # 国家队宽基 ETF 份额快照：搭 EOD 这班车，不新增调度、不新增时间点。
        # 一次 clist 请求覆盖 8 只（份额 = 总市值 ÷ 收盘价），成本是每天 1 次。
        # 失败必须吞掉——单张卡没数据不该让整条 EOD 管道算失败。
        try:
            from datasource import etfwatch
            st = etfwatch.capture()
            last = max(st.get("days") or {"": {}})
            result["etf_national"] = {
                "date": last or None,
                "rows": len(((st.get("days") or {}).get(last) or {}).get("rows") or []),
            }
        except Exception as e:                # noqa: BLE001
            result["etf_national"] = {"ok": False,
                                      "reason": f"{type(e).__name__}: {e}"[:140]}
    if result.get("returncode") == 0 and _pregen_enabled(params):
        try:
            result["pregen"] = pregen_chain(params, ctx)
        except Exception as e:                # noqa: BLE001 产出失败不许拖垮 EOD
            result["pregen"] = {"ok": False, "reason": f"{type(e).__name__}: {e}"}
    return result


def h_sector_kline_retry(params: dict, ctx: dict) -> dict:
    """板块日 K 延迟补跑：捡回 EOD 15:30 因临时网络故障漏掉的增量。

    背景：板块 K 线先问东财 BK 源、失败再退腾讯成分股。EOD 时段上游偶发
    DNS/SSL 断连会让它整批 0 成功，klines.json 被原子写保护原地不动，数据
    就卡住一两天。这里在盘后晚些时候（18:30）再跑一次增量补齐——此时网络
    多半已恢复，且脚本本身幂等（已最新的板块跳过），不会重复抓。
    """
    g = _guard(ctx, "jobs.fetch_sector_klines")
    if g:
        return g
    args = list(params.get("args") or [])
    result = _subprocess("jobs.fetch_sector_klines", args,
                         {**ctx, "timeout": int(params.get("timeout") or 900)})
    # 数据层变更后必须重建下游：18:30 补数若真写进 klines.json，页面阶段仍
    # 停在 15:30 的快照，用户看到「今天没有板块变化」而重算却有——这是
    # 2026-12-07 实证的假象。零增量（上游还没出数）时无需重建。
    # 不依赖 stdout 尾部文案。即使上次补数后发布中断，仍要重新核验并补发。
    if result.get("returncode") in (0, 1):
        try:
            result["snapshot"] = _subprocess("jobs.build_snapshot", ["--sectors-only"],
                                             {**ctx, "timeout": 600})
            if result["snapshot"].get("returncode") != 0:
                result["error"] = "行业快照补发失败"
            else:
                import integrity
                m, _ = integrity.overview(os.path.join(DATA_DIR, "snapshot"))
                if m["coverage"]["sectors_current"] != m["coverage"].get("sectors_total"):
                    result["error"] = "行业阶段覆盖仍不完整"
        except Exception as e:
            result["error"] = "行业快照补发失败"
            result["snapshot"] = {"ok": False, "reason": f"{type(e).__name__}: {e}"[:140]}
    return result


def h_sector_map(params: dict, ctx: dict) -> dict:
    """行业口径映射表刷新：从 EOD 拆出的独立低频任务。

    原在 EOD ⑤ 每周触发，一次抓 496 个东财行业成分股（1000+ 次 clist 请求），
    和盘后抓数挤在同一出口 IP 必撞限流。改到周日凌晨单独跑，脚本内部带成员
    快照增量复用（TTL 内不重抓），实际请求降到几十次。
    """
    g = _guard(ctx, "tools.build_flow_sector_map")
    if g:
        return g
    args = ["--force"] if params.get("force") else []
    return _subprocess("tools.build_flow_sector_map", args,
                       {**ctx, "timeout": int(params.get("timeout") or 1800)})


def h_pregen(params: dict, ctx: dict) -> dict:
    """独立产出任务：供自定义 job_defs 用（不占 7 个固定 job）。"""
    g = _guard(ctx, "pregen_chain", {"date": str(ctx.get("trade_date") or "")[:10]})
    if g:
        return g
    return pregen_chain(params, ctx)


def h_news_round(params: dict, ctx: dict) -> dict:
    g = _guard(ctx, "jobs.fetch_news")
    if g:
        return g
    # 检索档跟着配置页走：默认 none（固定源、零 Key），配了 Key 后自动切 search_api，
    # llm_websearch = LLM 服务端联网搜索直出 patch（对齐生产 WebSearch 方式）。
    provider = str(params.get("provider") or os.environ.get("SEARCH_PROVIDER") or "none")
    if provider.lower() == "llm_websearch":
        # 独立档：检索+判断合一在 news_websearch 内完成，传 --apply 即可，
        # 不走 fetch_news 的 --provider/--judge 参数。其余档位保持原路径字节不变。
        return _subprocess("jobs.news_websearch", ["--apply"], ctx)
    args = list(params.get("args") or ["--provider", provider, "--apply"])
    # 判断层对齐生产：只对确有增量、且标注到板块/个股的新闻落盘。
    # NEWS_JUDGE=0 可显式关掉（回退事实层直抓）；默认开，避免机械抓取跑偏。
    judge_env = (os.environ.get("NEWS_JUDGE") or "").strip().lower()
    judge_on = params.get("judge")
    if judge_on is None:
        judge_on = judge_env not in ("0", "false", "no", "off")
    if judge_on and "--judge" not in args:
        args = args + ["--judge"]
    return _subprocess("jobs.fetch_news", args, ctx)


def h_rumor_collect(params: dict, ctx: dict) -> dict:
    """市场小作文采集：每半小时一轮，落 inbox/rumors 审计副本。

    与 news_round 同档（LLM 联网搜索），但搜的是传闻/段子/未证实消息，
    写独立 inbox，不碰 news 事实层。all_days 与 news 一致——周末也有传闻发酵。
    """
    g = _guard(ctx, "jobs.rumor_collect")
    if g:
        return g
    return _subprocess("jobs.rumor_collect", [],
                       {**ctx, "timeout": int(params.get("timeout") or 360)})


def h_rumor_digest(params: dict, ctx: dict) -> dict:
    """市场小作文早报：读前一日 inbox，去重/分真伪/热度排序，出 md + json。

    早上 8:30 跑，此时当天采集（9:02 起）还没开始，必须整理昨天那一整天的
    轮次；否则会拿到空 inbox 出空报告。可用 params.date 显式覆盖（手工补跑）。
    """
    g = _guard(ctx, "jobs.rumor_digest")
    if g:
        return g
    day = str(params.get("date") or "")
    if not day:
        from datetime import datetime, timedelta, timezone
        day = (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=1)).strftime("%Y-%m-%d")
    return _subprocess("jobs.rumor_digest", ["--date", day],
                       {**ctx, "timeout": int(params.get("timeout") or 180)})


def h_autotrade(params: dict, ctx: dict) -> dict:
    """自动交易（模拟记账）：A 档买点建仓 + 全部持仓止损，按 owner 逐个执行。

    每个用户的配置/持仓/峰值互相隔离，所以必须以其 owner 身份各跑一个子进程。
    未启用认证（或 db 未切）时沿用单用户语义：只跑 default。
    """
    g = _guard(ctx, "jobs.autotrade_daily")
    if g:
        return g
    base = []
    if params.get("date"):
        base += ["--date", str(params["date"])]
    if params.get("dry_run"):
        base.append("--dry-run")
    if params.get("buy_only"):
        base.append("--buy-only")
    if params.get("sell_only"):
        base.append("--sell-only")

    owners = [str(x).strip() for x in (params.get("owners") or []) if str(x).strip()]
    if not owners:
        owners = _autotrade_owners(ctx)
    results = {}
    for owner in owners:
        args = base + ["--owner", owner]
        r = _subprocess("jobs.autotrade_daily", args,
                        {**ctx, "timeout": int(params.get("timeout") or 180)})
        results[owner] = r
    ok = all(r.get("returncode") == 0 and not r.get("error")
             for r in results.values())
    return {"ok": ok, "owners": owners, "results": results}


def _autotrade_owners(ctx: dict) -> list[str]:
    """枚举有资格跑自动交易的用户 owner；失败时回落 default，绝不空跑。"""
    try:
        import auth
        from auth import UserStore
        from db.repository import get_repository
        import os
        if (os.environ.get("STORAGE_READ") or "files").strip().lower() != "db":
            return ["default"]                     # 文件档没有多用户，保持原语义
        store = UserStore(get_repository().connection)
        owners = store.list_active_owners()
        return owners or ["default"]
    except Exception:                              # noqa: BLE001  降级单用户，绝不让 EOD 断掉
        return ["default"]


def h_dragon(params: dict, ctx: dict) -> dict:
    """擒龙任务：按 mode 分盘后（建池+验证）与盘中（腾讯快照验证）。

    mode=daily   跑 jobs.dragon_daily（闸门一建池 + 闸门二验证）。
    mode=intraday 跑 jobs.dragon_intraday --slot {open|mid|close}（零东财请求）。
    盘中任务用交易日过滤（默认 all_days=False），节假日不跑。
    """
    g = _guard(ctx, "dragon", {"mode": params.get("mode")})
    if g:
        return g
    mode = str(params.get("mode") or "daily")
    if mode == "intraday":
        slot = str(params.get("slot") or "open")
        return _subprocess("jobs.dragon_intraday", ["--slot", slot],
                           {**ctx, "timeout": int(params.get("timeout") or 300)})
    # daily
    return _subprocess("jobs.dragon_daily", [],
                       {**ctx, "timeout": int(params.get("timeout") or 600)})


def h_screener_scan(params: dict, ctx: dict) -> dict:
    """全市场异动快照：盘后扫一次，供资金雷达取当日强势股。

    数据来自腾讯批量快照，零东财请求，可安全排在擒龙之后、雷达之前。
    产物 data/screener/{行情日期}.json。此前没有定时任务、全靠人工点
    /api/screener/scan，导致 15:55 的雷达常拿到 T-1 强势股（12-02 那次
    19:33 生成时当天快照 23:27 才补），现把这一步纳入调度链。
    """
    g = _guard(ctx, "screener.scan")
    if g:
        return g
    return _subprocess("screener", [],
                       {**ctx, "timeout": int(params.get("timeout") or 600)})


def h_flow_radar(params: dict, ctx: dict) -> dict:
    """板块资金雷达：按日聚合资金流 / 强势股 / 资讯催化，落盘一张因果表。

    排在 EOD、擒龙、事件巡检与全市场异动扫描之后跑（16:05），此时板块资金
    快照与当日强势股快照都已落定；--offline 仅用于人工重建，定时任务一律
    走三级回落的线上模式。线上模式若发现当天 screener 快照仍缺失，引擎端
    会现场补扫一次（见 engines/flow_radar._strength_index），不让时点错位
    再次产出 T-1 强势股。
    """
    g = _guard(ctx, "flow_radar", {})
    if g:
        return g
    args = []
    if params.get("offline"):
        args.append("--offline")
    if params.get("date"):
        args += ["--date", str(params["date"])]
    return _subprocess("jobs.flow_radar", args,
                       {**ctx, "timeout": int(params.get("timeout") or 300)})


def h_tracking_review(params: dict, ctx: dict) -> dict:
    """跟踪期产出：真的去跑 jobs.tracking_review，不再只回报工作集。

    工作集仍然是「每次触发扫 tracking_plans」——新增持仓不需要新 job，
    这也是固定分桶的立身之本。真实取数与模型调用在子进程里做，
    主服务不会被一次慢检索拖住。
    """
    cad = params.get("cad") or "daily"
    only = str(params.get("code") or "").strip().lower()
    owner = str(params.get("owner") or "default").strip() or "default"
    # 后台 job 无 HTTP 上下文：先注入 owner，让 work_items 按该用户读方案。
    import auth
    tok = auth.current_owner.set(owner)
    try:
        # 按方案频率建出来的专属 job 会带 code，只跑这一只；
        # 分桶 job 没有 code，仍按 cad 扫工作集。
        items = work_items(None if only else cad, repo=ctx.get("repo"))
        if only:
            items = [i for i in items if i["code"] == only]
        g = _guard(ctx, "tracking_review", {"cad": cad, "code": only or None,
                                            "owner": owner, "items": len(items),
                                            "codes": [i["code"] for i in items][:20]})
        if g:
            return g
        if not items:
            return {"ok": True, "cad": cad, "items": 0, "owner": owner,
                    "note": f"cad={cad} 下没有启用的跟踪方案"}
        args = ["--code", only] if only else ["--cad", cad]
        if params.get("limit"):
            args += ["--limit", str(int(params["limit"]))]
        if params.get("force"):
            args.append("--force")
        if owner != "default":
            args += ["--owner", owner]
        r = _subprocess("jobs.tracking_review", args, ctx)
    finally:
        auth.current_owner.reset(tok)
    r.update({"cad": cad, "owner": owner, "items": len(items),
              "codes": [i["code"] for i in items][:20]})
    # 子进程 returncode 非 0 但仍有 JSON 汇总时，把汇总摊到 detail 顶层方便排查
    tail = (r.get("stdout_tail") or "").strip().splitlines()
    for line in reversed(tail):
        line = line.strip()
        if line.startswith("{"):
            try:
                r["summary"] = json.loads(line)
            except ValueError:
                pass
            break
    return r


def h_weekly_review(params: dict, ctx: dict) -> dict:
    return h_tracking_review({"cad": "weekly", **params}, ctx)


def h_quarterly_review(params: dict, ctx: dict) -> dict:
    return h_tracking_review({"cad": "quarterly", **params}, ctx)


def h_event_watch(params: dict, ctx: dict) -> dict:
    """event 类不是 cron 能覆盖的，靠 EOD 公告巡检，这里只做兜底记录。"""
    return _guard(ctx, "event_watch", {"note": "事件驱动，由 EOD 公告巡检触发"}) or {"ok": True}


def h_intraday_pivot(params: dict, ctx: dict) -> dict:
    g = _guard(ctx, "intraday_pivot")
    if g:
        return g
    from engines import intraday_pivot
    res = intraday_pivot.scan_live(include_near=True, enrich_hithink=True)
    return {"phase": res.get("phase"), "watch_count": res.get("watch_count"),
            "counts": res.get("counts"), "stop_alerts": len(res.get("stop_alerts") or [])}


def h_auction_watch(params: dict, ctx: dict) -> dict:
    stage = str(params.get("stage") or "auto")
    g = _guard(ctx, "auction_watch", {"stage": stage})
    if g:
        return g
    from engines import auction_watch
    res = auction_watch.overview(stage=stage)
    return {"available": res.get("available"), "pool_count": res.get("pool_count"),
            "snapshots": len(res.get("snapshots") or []),
            "opportunities": len(res.get("opportunities") or [])}


def h_calendar_sync(params: dict, ctx: dict) -> dict:
    g = _guard(ctx, "calendar_sync")
    if g:
        return g
    from scheduler import calendar
    return calendar.sync_from_hithink()


def h_market_dump(params: dict, ctx: dict) -> dict:
    args = ["--full"] if params.get("full") else []
    g = _guard(ctx, "jobs.sync_market_dump", {"args": args})
    if g:
        return g
    return _subprocess("jobs.sync_market_dump", args,
                       {**ctx, "timeout": int(params.get("timeout") or 600)})


def h_system_health(params: dict, ctx: dict) -> dict:
    from jobs import system_health
    from data_paths import DATA_PATH
    import integrity
    phase = params.get("phase", "close")
    if phase not in ("preopen", "close", "late"):
        return {"error": "未知巡检周期"}
    guard = _guard(ctx, "system_health")
    if guard:
        return guard
    backup = None
    if phase in ("close", "late"):
        from jobs.portfolio_backup import create
        try:
            backup = create(DATA_PATH, integrity.today(), ctx["repo"].cfg.path)
        except Exception as exc:
            backup = type(exc).__name__
    report = system_health.live(ctx["state"], probe=phase == "preopen")
    if backup is not None:
        report["checks"].append(dict(label="业务备份", ok=isinstance(backup, int),
                                     detail=f"已校验 {backup} 项" if isinstance(backup, int) else backup))
        report["ok"] = all(r["ok"] for r in report["checks"])
    report["phase"] = phase
    folder = DATA_PATH/"health"
    integrity.publish(folder/(integrity.today()+"-"+phase+".json"), report)
    integrity.publish(folder/(phase+".json"), report)
    issues = [r["label"] for r in report["checks"] if not r["ok"]]
    return {"ok": True, "as_of": report["as_of"]} if not issues else {"error": "、".join(issues)}


def h_industry_watch(params: dict, ctx: dict) -> dict:
    return (_guard(ctx, "jobs.industry_watch") or
            _subprocess("jobs.industry_watch", ["--daily"], {**ctx, "timeout": 2400}))


JOB_HANDLERS: dict[str, Callable[[dict, dict], dict]] = {
    "industry_watch": h_industry_watch,
    "noop": h_noop,
    "system_health": h_system_health,
    "eod": h_eod,
    "sector_kline_retry": h_sector_kline_retry,
    "sector_map": h_sector_map,
    "pregen": h_pregen,
    "news_round": h_news_round,
    "rumor_collect": h_rumor_collect,
    "rumor_digest": h_rumor_digest,
    "autotrade": h_autotrade,
    "dragon": h_dragon,
    "screener_scan": h_screener_scan,
    "flow_radar": h_flow_radar,
    "tracking_review": h_tracking_review,
    "weekly_review": h_weekly_review,
    "quarterly_review": h_quarterly_review,
    "event_watch": h_event_watch,
    "intraday_pivot": h_intraday_pivot,
    "auction_watch": h_auction_watch,
    "calendar_sync": h_calendar_sync,
    "market_dump": h_market_dump,
}

# 固定 job：数量恒定，新增标的只往表里插一行，不 add_job
FIXED_JOBS: tuple[dict, ...] = (
    {"id": "industry_watch", "job_type": "industry_watch", "cron": "10 19 * * *",
     "params": {}, "all_days": True, "dedupe": "natural_day",
     "note": "行业追踪：发现公司、核对公告原文并按证据等级归档，含休市日"},
    {"id": "health_preopen", "job_type": "system_health", "cron": "10 9 * * 1-5",
     "params": {"phase": "preopen"}, "catchup": False, "note": "盘前核验行情、持仓、止损和通知配置"},
    {"id": "health_close", "job_type": "system_health", "cron": "45 16 * * 1-5",
     "params": {"phase": "close"}, "catchup": False, "note": "核对收盘快照、持仓日报与雷达复盘"},
    {"id": "health_late", "job_type": "system_health", "cron": "55 22 * * 1-5",
     "params": {"phase": "late"}, "catchup": False, "note": "晚间补数后复核数据质量"},
    # 周字段一律用**标准 crontab 口径**：0/7=周日、1=周一 … 5=周五。
    # 历史上这里按 APScheduler 的 0=Mon 写成 0-4，而 builtin 后端按标准 crontab
    # 解释，结果 builtin 下周五漏跑、周日空跑（已被交易日过滤吞掉，表现为
    # 每周少一天数据且不报错）。现已统一：本文件/接口/文档只用标准口径，
    # APScheduler 后端在 backends.crontab_to_apscheduler 里做一次映射。
    {"id": "eod_close", "job_type": "eod", "cron": "30 15 * * 1-5",
     "params": {}, "note": "盘后 EOD 管道（15:30 收盘后留 30 分钟给数据源落定；交易日过滤由 core 执行）"},
    # 板块日 K 延迟补跑：EOD 15:30 的板块 K 线补齐若遇临时 DNS/SSL 故障会整批失败，
    # 脚本原子写保护会让 klines.json 停在旧日。18:30 再跑一次增量补齐，脚本幂等
    # （已最新板块跳过），无需额外网络预算即可自动捡回断档。
    {"id": "sector_kline_retry", "job_type": "sector_kline_retry", "cron": "30 18 * * 1-5",
     "params": {}, "note": "板块日K延迟补跑（18:30）：捡回 EOD 时段因临时网络故障漏掉的增量，幂等"},
    {"id": "sector_kline_late", "job_type": "sector_kline_retry", "cron": "30 22 * * 1-5",
     "params": {}, "catchup": False, "note": "申万日线晚间发布后复核缺失行业"},
    # 行业口径映射表：从 EOD 拆出，周日凌晨 3 点单独跑。原在盘后和抓数一起跑，
    # 496 个行业的成分股翻页是全天最大突发（1000+ 次 clist），是东财限流主因之一。
    # all_days=True 绕开交易日过滤——周日本就不是交易日。
    # catchup=False：这是「周日 3 点」的错峰任务，不能按交易日追补。否则周五
    # 重启服务时，run_catchup 会把它当成「今天缺跑」立刻拉起，在工作日白天
    # 打出 1000+ 次 clist，既撞限流又毫无意义（2026-11-27 07:41 就这么跑过一次）。
    {"id": "sector_map_refresh", "job_type": "sector_map", "cron": "0 3 * * 0",
     "params": {}, "all_days": True, "catchup": False,
     "note": "行业口径映射表（东财BK→本地pt），周日凌晨错峰刷新，增量复用成员快照"},
    # 消息采集不走交易日日历：周末和节假日恰恰是政策、海外市场、公司公告的
    # 高发时段，周一开盘前必须已经在库里。all_days 会绕过 core 的交易日守卫。
    {"id": "news_half_hour", "job_type": "news_round", "cron": "0,30 9-23 * * *",
     "params": {}, "all_days": True,
     "note": "资讯增量，每天（含周末节假日）9:00-23:30 每半小时，覆盖盘后与海外消息"},
    # 市场小作文：与资讯同频但独立通道，搜传闻/段子/未证实消息，写 inbox/rumors，
    # 不碰 news 事实层。周末照跑（传闻常在周末发酵），错峰 +2 分钟避免与资讯撞 LLM 配额。
    {"id": "rumor_half_hour", "job_type": "rumor_collect", "cron": "2,32 9-23 * * *",
     "params": {}, "all_days": True,
     "note": "市场小作文采集，每天（含周末）9:02-23:32 每半小时，错峰 2 分钟避开资讯检索"},
    # 小作文早报：次日早上整理昨日采集，读当天 inbox 去重分真伪出 md+json。
    # 8:30 在盘前，赶在开盘前给到；all_days 保证周末也出（周末消息周一要能用）。
    {"id": "rumor_digest", "job_type": "rumor_digest", "cron": "30 8 * * *",
     "params": {}, "all_days": True, "catchup": False,
     "note": "市场小作文早报，每天 8:30 整理当日 inbox（含周末），去重/分真伪/热度Top3"},
    # 跟踪类不再用固定分桶：每只 active 方案在 tracking_jobs.sync_all() 里
    # 按自己的 frequency.rrule 注册一条 track-<code> 任务。分桶的触发时刻和
    # 方案 label 对不上（方案写周一 08:20，桶却是周五 16:25），留着会重复出期。
    # 15:50 在 EOD（15:30 起，约 8 分钟）之后，确保事件巡检读到当天新快照。
    {"id": "track_event", "job_type": "event_watch", "cron": "50 15 * * 1-5",
     "params": {}, "note": "事件维度兜底巡检（在 EOD 完成后）"},
    # 擒龙：盘后建池+验证排在 EOD（15:30 起约 8 分钟）与事件巡检之后。
    # 盘中三个时点只走腾讯快照，零东财请求；交易日过滤由 core 默认执行。
    {"id": "dragon_daily", "job_type": "dragon", "cron": "45 15 * * 1-5",
     "params": {"mode": "daily"},
     "note": "擒龙盘后：闸门二验证上一交易日潜龙 + 闸门一建今日潜龙池（东财涨停池单次缓存）"},
    {"id": "dragon_open", "job_type": "dragon", "cron": "35 9 * * 1-5",
     "params": {"mode": "intraday", "slot": "open"},
     "note": "擒龙盘中 09:35：腾讯快照查潜龙开盘晋级/破板（零东财请求）"},
    {"id": "dragon_mid", "job_type": "dragon", "cron": "0 10 * * 1-5",
     "params": {"mode": "intraday", "slot": "mid"},
     "note": "擒龙盘中 10:00：腾讯快照查潜龙晋级/破板（零东财请求）"},
    {"id": "dragon_close", "job_type": "dragon", "cron": "45 14 * * 1-5",
     "params": {"mode": "intraday", "slot": "close"},
     "note": "擒龙盘中 14:45：腾讯快照查潜龙尾盘晋级/破板（零东财请求）"},
    # 全市场异动快照：原来只有人工点 /api/screener/scan 才生成，导致资金雷达
    # 15:55 跑时经常只能回退 T-1 快照（12-02 19:33 生成时当天快照 23:27 才补）。
    # 现排在擒龙 15:45 / 事件巡检 15:50 之后 15:52 跑，纯腾讯快照零东财请求，
    # 耗时约 1~3 分钟，给后面的雷达留足 3 分钟缓冲。
    {"id": "screener_scan", "job_type": "screener_scan", "cron": "52 15 * * 1-5",
     "params": {}, "note": "全市场异动快照（腾讯源）：15:52 产出当日强势股，供 16:05 资金雷达使用"},
    # 资金雷达挪到 16:05：EOD 15:30、擒龙 15:45、事件巡检 15:50、
    # 异动快照 15:52 之后，确保强势股快照与资金流同日，不再 T-1。
    {"id": "flow_radar", "job_type": "flow_radar", "cron": "5 16 * * 1-5",
     "params": {}, "note": "板块资金雷达：资金流+强势股+资讯催化 → 每日一张因果表"},
)

__all__ = ["JOB_HANDLERS", "FIXED_JOBS", "CAD_BUCKETS", "work_items"]
