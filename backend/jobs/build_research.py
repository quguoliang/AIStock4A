"""盘后生成个股研究档案：常驻池全量 + 重大公告巡检 + 其余按需。

口径（2026-12-01 增量策略，用户确认）：
    常驻  持仓全量 + 关注池买点按质量分 Top 20，满 3 天才全量刷新一次；
          期间只有当日涨跌 >=8% / 换手 >=20% / 重大公告指纹变化才提前重建；
    按需  关注池其余不预生成，页面点开时走 /api/research/{code}/refresh 后台生成；
    巡检  全量已有档案只做本地 30 天 TTL 扫描 + 公告指纹批量粗筛，
          不再做完整证据 hash 检查（研报列表/目标价每日滚动会误判重建）；
    重建  30 天 TTL、公告指纹变化、常驻池 3 天到期、当日异动、手动 --force。

用法（在 server/ 目录下）：
    python -m jobs.build_research                 # 常驻池 + 重大公告巡检
    python -m jobs.build_research --limit 3       # 只跑前 3 只（做样例/调试）
    python -m jobs.build_research --only sz002371 --force
    python -m jobs.build_research --full-check    # 对全部已有档案做完整证据 hash 检查
    python -m jobs.build_research --workers 1     # 串行（排查模型超时时用）

说明：首次生成会比较慢（每只要写六章 + 依赖因素），默认 4 并发；
之后每天只做增量检查，几乎不调用模型。EOD 第 ⑨ 步调用本任务。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from data_paths import DATA_PATH
HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import research  # noqa: E402

SNAP = DATA_PATH /"snapshot"


def log(msg: str):
    print(msg, flush=True)


def holding_codes() -> list[str]:
    try:
        import store
        return list(store.codes())
    except Exception:
        try:
            rows = json.load(open(SNAP / "holdings.json", encoding="utf-8"))
            rows = rows if isinstance(rows, list) else rows.get("items", [])
            return [r["code"] for r in rows if r.get("code")]
        except Exception:
            return []


def focus_top(n: int = 20) -> list[str]:
    """关注池买点按质量分降序，取 Top N（卖点不进常驻池）。"""
    try:
        d = json.load(open(SNAP / "focus_pool.json", encoding="utf-8"))
    except Exception:
        return []
    import integrity
    market = integrity.read(SNAP / "market.json", {})
    integrity.assess(d, market)
    rows = [x for x in (d.get("items") or []) if x["current"] and x["lifecycle"] == "active" and x.get("code")]
    rows.sort(key=lambda x: x.get("quality") or 0, reverse=True)
    return [x["code"] for x in rows[:n]]


def resident_codes(top: int = 20) -> list[str]:
    out, seen = [], set()
    for c in holding_codes() + focus_top(top):
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="生成个股基本面研究档案")
    ap.add_argument("--limit", type=int, default=0, help="只处理常驻池前 N 只")
    ap.add_argument("--only", type=str, default="", help="只处理指定代码")
    ap.add_argument("--top", type=int, default=20, help="关注池常驻只数")
    ap.add_argument("--force", action="store_true", help="常驻池全部强制重建")
    ap.add_argument("--full-check", action="store_true", help="巡检改为逐只公告精查（不再做完整证据 hash 检查）")
    # 并发从 4 降到 2：EOD 15:30 后常驻池 + 巡检会集中打东财公告/F10 接口，
    # 并发过高是盘后突发限流的主因之一。降并发 + 巡检间隔把尖峰摊平。
    ap.add_argument("--workers", type=int, default=2, help="并发数（默认 2，抑制东财突发）")
    ap.add_argument("--inspect-gap", type=float, default=0.5,
                    help="巡检每只票之间的间隔秒数（默认 0.5，避免连续打 F10）")
    ap.add_argument("--no-inspect", action="store_true", help="跳过重大公告巡检")
    ap.add_argument("--no-batch", action="store_true",
                    help="巡检不走批量粗筛，逐只打 F10（回退旧行为，排查用）")
    a = ap.parse_args(argv)

    # 开源版默认不带 data/.secrets/llm.json。没有模型通道时生成模板档案即可，
    # 不该让 EOD 第 ⑨ 步整步 FAIL（V2 配了密钥时行为不变）。
    import ai
    no_llm = not bool(ai.config())
    if no_llm:
        log("○ 未配置模型通道，本轮按 fallback 生成基础档案（不调用模型）")

    t0 = time.time()
    if a.only:
        targets = [a.only]
    else:
        targets = resident_codes(a.top)
        if a.limit:
            targets = targets[:a.limit]
    log(f"[研究档案] 常驻池 {len(targets)} 只（持仓全量 + 关注池质量分 Top {a.top}）· 并发 {a.workers}")

    results = []

    def run_one(code, kind="resident", force=False):
        try:
            return code, research.generate(code, force=force, kind=kind, skip_llm=no_llm)
        except Exception as e:
            return code, {"code": code, "error": f"{type(e).__name__}: {e}"}

    # LLM 402（余额不足）快速熔断：密钥有效但账户欠费时，每只票都会白跑一次
    # 模型调用再失败，26 只 + 巡检能把 EOD 拖到几小时，进而触发调度超时、
    # 留下抓数的孤儿进程把东财熔断反复续期。连续 N 次 402 就判定通道不可用，
    # 剩余目标直接跳过，让 EOD 正常收尾（人工充值后再跑本任务即可补）。
    llm_down = False
    quota_hits = 0

    def _quota_exceeded(err: str) -> bool:
        return ("402" in err or "Payment Required" in err
                or "Insufficient Balance" in err or "insufficient_balance" in err)

    done = 0
    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as pool:
        fs = [pool.submit(run_one, c, "resident", a.force) for c in targets]
        for fut in as_completed(fs):
            code, r = fut.result()
            done += 1
            err = r.get("error") or ""
            if _quota_exceeded(err):
                quota_hits += 1
                if quota_hits >= 3 and not llm_down:
                    llm_down = True
                    log(f"  ! 模型通道连续 {quota_hits} 次 402（余额不足），"
                        f"跳过剩余 {len(targets) - done} 只的 LLM 生成")
            if llm_down and quota_hits:
                r = {**r, "skipped": "模型通道 402 余额不足，本轮跳过"}
                err = ""
            results.append(r)
            if err:
                log(f"  [{done}/{len(targets)}] ✗ {code} {err}")
            elif r.get("skipped"):
                log(f"  [{done}/{len(targets)}] ○ {code} {r['skipped']}")
            else:
                log(f"  [{done}/{len(targets)}] ✓ {code} {r.get('mode')} · "
                    f"{r.get('valuation')} · {r.get('generated_at')}")

    # 重大公告巡检：所有已有档案（含已掉出关注池的），按增量口径只重建真正变化的。
    #
    # 2026-12-01 去掉原来的「周一 / --full-check 完整证据 hash 检查」：
    #   _stable_hash 掺了研报列表、机构目标价、同业分位这些每日滚动字段，
    #   82 只里有 44 只天天被判需要重建，是 LLM 费用失控主因。
    # 新口径只有两类重建：① 30 天 TTL 到期（本地 meta 判定，零网络）；
    # ② 重大公告指纹变化（批量粗筛 + 逐只精查）。财报 / 目标价的自然更新
    #   交给常驻池「3 天一次全量刷新」覆盖，不必每天对全量档案重复打模型。
    inspected = rebuilt = 0
    if not a.no_inspect and not a.only:
        existing = [c for c in research.existing_codes() if c not in set(targets)]
        # ① 纯本地 TTL 扫描：对全部已有档案判定，不联网、不调模型
        todo = [c for c in existing if research.ttl_expired(c)]
        # ② 公告指纹：批量粗筛，只对「可能有新公告」的票做 F10 精查
        #    --full-check / --no-batch 保留逐只模式，但不再做完整证据 hash 检查
        if not existing:
            hot: dict[str, str] = {}
        elif a.no_batch or a.full_check:
            hot = {c: "?" for c in existing}
        else:
            hot = research.major_hot(existing)
        log(f"[研究档案] 巡检已有档案 {len(existing)} 只"
            f"（TTL 到期 {len(todo)} · 公告指纹粗筛命中 {len(hot)}）"
            + ("· 逐只模式" if (a.no_batch or a.full_check) else ""))
        for i, c in enumerate(existing):
            if c not in hot or c in todo:
                continue
            if i and a.inspect_gap > 0:
                time.sleep(a.inspect_gap)   # 摊平连续 F10 请求，避免瞬间突发触发限流
            inspected += 1
            hit = research.major_changed(c)
            # 精查过且指纹没变 → 记住「已看到哪天」，明天不再重复精查
            if not hit:
                research.mark_notice_seen(c, hot.get(c) or "")
            if hit:
                todo.append(c)
        if llm_down:
            log(f"  ○ 模型通道 402，跳过 {len(todo)} 只档案重建（公告指纹仍照常记录）")
            for c in todo:
                research.mark_notice_seen(c, hot.get(c) or "")
        else:
            with ThreadPoolExecutor(max_workers=max(1, a.workers)) as pool:
                fs = [pool.submit(run_one, c, "maintenance", True) for c in todo]
                for fut in as_completed(fs):
                    code, r = fut.result()
                    if not r.get("error"):
                        rebuilt += 1
                    log(f"  ↻ {code} 重建：{r.get('mode') or r.get('error')}")

    ok = sum(1 for r in results if not r.get("error") and not r.get("skipped"))
    skip = sum(1 for r in results if r.get("skipped"))
    err = sum(1 for r in results if r.get("error"))
    log(f"[研究档案] 完成：新建/重建 {ok} · 跳过 {skip} · 失败 {err} · "
        f"精查 {inspected} · 公告触发重建 {rebuilt} · "
        f"档案总数 {len(research.existing_codes())} · 耗时 {time.time() - t0:.1f}s")
    return 0 if err == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
