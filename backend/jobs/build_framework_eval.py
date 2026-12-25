"""买点评测 · 每日自动评测任务

做什么（用户 2026-12-21 确认）：
    1. 关注页「出现买点的股票列表」生成后（focus_pool.json），对其中的买点股自动跑评测；
    2. 异动模块（screener/{date}.json）中非卖点个股同样自动跑评测；
       sig == 'sell' 的卖点股不跑「买点评测」，与前端 tab 显示口径一致；
    3. 结果落盘 JSON + MD，标记评测日期；同一只股票多天结果按日期倒序留档，
       前端 API /api/framework/{code} 已支持按 date 取历史、默认取最新。

为什么独立成 job：
    EOD ⑦ 只产出关注池、screener 只产出异动清单，两者都只做「选股」，
    评测跑在各自之后，不阻塞快照/图表主链路；失败只记日志，不影响上游任务。

用法（在 backend/ 目录下）：
    python -m jobs.build_framework_eval                    # 当日：关注买点 + 异动个股
    python -m jobs.build_framework_eval --date 2026-12-21
    python -m jobs.build_framework_eval --source focus     # 只跑关注买点
    python -m jobs.build_framework_eval --source screener  # 只跑异动个股
    python -m jobs.build_framework_eval --codes sz002432,sz300652  # 手动指定
    python -m jobs.build_framework_eval --limit 30         # 上限（默认 0=不限，防 API 限流时按需设置）

产出（DATA_DIR/reports/framework_traces/）：
    {code}_{date}.json   完整评测 trace（含 input/framework/risk/eval_date/source）
    {code}_{date}.md     报告
    summary_{date}.md    当日汇总
    index.json           {code: [date, ...]} 倒序日期索引（供前端一次取全历史）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import OrderedDict
from datetime import date as _date
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import env_loader  # noqa: E402
env_loader.load_env()

from data_paths import DATA_DIR  # noqa: E402
from framework import classify  # noqa: E402
from risk_analysis import analyze_risk  # noqa: E402
import framework_collect  # noqa: E402

# 直接复用后端的输入组装 / 报告渲染，保证评测口径与手工版完全一致；
# 不依赖 tools 下的实验脚本，避免把未完成的回测代码带进生产链路。
import framework_report as rfr  # noqa: E402

OUT_DIR = os.path.join(DATA_DIR, "reports", "framework_traces")
INDEX_PATH = os.path.join(OUT_DIR, "index.json")
SNAP = os.path.join(DATA_DIR, "snapshot")
SCREENER = os.path.join(DATA_DIR, "screener")


def log(msg: str):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _load_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def target_codes(source: str, day: str, codes_arg: str) -> List[dict]:
    """汇总两类来源的代码：关注买点 + 异动个股；按 code 去重，标注来源。"""
    if codes_arg:
        return [{"code": c.strip().lower(), "name": "", "source": "manual"}
                for c in codes_arg.split(",") if c.strip()]

    out: "OrderedDict[str, dict]" = OrderedDict()
    if source in ("all", "focus"):
        d = _load_json(os.path.join(SNAP, "focus_pool.json"), {}) or {}
        for it in d.get("items") or []:
            if it.get("type") != "buy":
                continue
            c = str(it.get("code") or "").lower()
            if c:
                out[c] = {"code": c, "name": it.get("name") or "", "source": "focus"}
    if source in ("all", "screener"):
        d = _load_json(os.path.join(SCREENER, f"{day}.json"), {}) or {}
        for it in d.get("items") or []:
            # 卖点股（如放量下跌并触发 sell 信号）不做「买点评测」，
            # 也不占用评测名额；前端对应右栏同样隐藏买点评测 tab。
            if it.get("sig") == "sell":
                continue
            c = str(it.get("code") or "").lower()
            if not c:
                continue
            src = out[c]["source"] + "+screener" if c in out else "screener"
            out[c] = {"code": c, "name": it.get("name") or "", "source": src}
    return list(out.values())


def update_index(entries: List[dict], day: str):
    """维护 {code: [倒序日期]} 索引，供前端一次拿到该股所有评测日期。"""
    idx = _load_json(INDEX_PATH, {}) or {}
    for e in entries:
        c = e["code"]
        dates = [d for d in idx.get(c, []) if d != day]
        dates.append(day)
        idx[c] = sorted(dates, reverse=True)
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = INDEX_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)
    os.replace(tmp, INDEX_PATH)


def run_one(code: str, name: str, day: str, source: str) -> dict | None:
    """采集 → 评测 → 落盘，返回摘要行；单只失败返回 None 不中断。"""
    try:
        got = framework_collect.collect_one(code, day)
        # build_input 期望 raw = {"quote": {code: {...}}, ...}，这里把单只结果包一层
        raw = {k: ({code: v} if isinstance(v, dict) else {code: v})
               for k, v in got["raw"].items()}
        data = rfr.build_input(code, raw)
        if name and not data.get("name"):
            data["name"] = name

        fw_input = {k: v for k, v in data.items() if not k.startswith("_")}
        fr = classify(fw_input)
        risk_input = dict(fw_input)
        risk_input["lhb"] = data.get("_lhb") or {}
        risk = analyze_risk(risk_input)

        payload = {
            "eval_date": day,
            "eval_source": source,
            "data_status": got["status"],
            "input": data, "framework": fr, "risk": risk,
        }
        md = rfr.render_report(code, data, fr, risk)
        os.makedirs(OUT_DIR, exist_ok=True)
        json_path = os.path.join(OUT_DIR, f"{code}_{day}.json")
        md_path = os.path.join(OUT_DIR, f"{code}_{day}.md")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(md)
        c = fr["conclusion"]
        return {"code": code, "name": data.get("name"), "source": source,
                "framework": c["base_framework"], "score": c["score"],
                "risk": risk["risk_level"], "risk_score": risk["risk_score"]}
    except Exception as e:
        log(f"  ! {code} 评测失败：{type(e).__name__}: {e}")
        return None


def write_summary(rows: List[dict], day: str):
    lines = [f"# 买点评测汇总（{day}）", "",
             "| 代码 | 名称 | 来源 | 定价框架 | 得分 | 风险 | 风险分 |",
             "|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['code']} | {r.get('name') or '—'} | {r['source']} | "
                     f"{r['framework']} | {r['score']} | {r['risk']} | {r['risk_score']} |")
    lines += ["", "以上为数据分析，不构成买卖建议。", ""]
    with open(os.path.join(OUT_DIR, f"summary_{day}.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default="")
    ap.add_argument("--source", choices=("all", "focus", "screener"), default="all")
    ap.add_argument("--codes", default="")
    ap.add_argument("--limit", type=int, default=0,
                    help="上限（默认 0 表示不限制，确保当日异动池全覆盖；>0 时截取前 N 只）")
    ap.add_argument("--skip-existing", action="store_true",
                    help="跳过当日已评测的票（断点续跑/补漏用）")
    args = ap.parse_args()

    day = args.date or _date.today().isoformat()
    targets = target_codes(args.source, day, args.codes)
    if args.skip_existing:
        targets = [t for t in targets
                   if not os.path.exists(os.path.join(OUT_DIR, f"{t['code']}_{day}.json"))]
    if args.limit > 0:
        targets = targets[:args.limit]
    log(f"买点评测 {day} · source={args.source} · 目标 {len(targets)} 只")

    ok: List[dict] = []
    for i, t in enumerate(targets, 1):
        log(f"  [{i}/{len(targets)}] {t['code']} {t.get('name') or ''} ({t['source']})")
        r = run_one(t["code"], t.get("name") or "", day, t["source"])
        if r:
            ok.append(r)
    if ok:
        update_index(ok, day)
        write_summary(ok, day)
    log(f"完成：{len(ok)}/{len(targets)} 只 → {OUT_DIR}")


if __name__ == "__main__":
    main()
