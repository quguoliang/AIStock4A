"""统一前复权口径：检测并重建被「不复权 / 旧分红因子」污染的本地缓存。

背景
----
1) engines/periods.py 旧版在线补长历史优先走新浪不复权，落盘 klines_extra.json，
   导致周/月/年 K 与日 K 口径分叉；
2) jobs/fetch_daily.py 按日期并集增量合并，只覆盖最近 60 根，
   除息后更早的历史仍保留旧分红因子。

本脚本用当前腾讯 qfq（前置 clean_fq_bars 守门）逐只对比，找出收盘比例漂移
超过 2% 的标的，先备份再整体替换对应缓存；不复权整段恒偏高也会被识别。

用法
----
    python -m jobs.rebuild_fq_cache --dry-run
    python -m jobs.rebuild_fq_cache --only sz000001,sh600519
    python -m jobs.rebuild_fq_cache
    python -m jobs.rebuild_chart_fq --precise   # 随后重建日K图缓存
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

if __name__ == "__main__":
    import env_loader
    env_loader.load_env()

from data_paths import DATA_DIR  # noqa: E402
from datasource.base import clean_fq_bars  # noqa: E402
from datasource.tencent import TencentSource  # noqa: E402

RAW = os.path.join(DATA_DIR, "raw")
KLINE_FILE = os.path.join(RAW, "klines.json")
EXTRA_FILE = os.path.join(RAW, "klines_extra.json")
DRIFT = 0.02
BATCH = 40


def _nodes(v):
    return v.get("nodes") if isinstance(v, dict) else v


def _drift(old_bars, new_bars) -> tuple[float, float, bool]:
    """返回 (前段中位比, 后段中位比, 是否漂移)；比值 = 旧收盘 / 现 qfq 收盘"""
    q = {b["date"]: b["close"] for b in new_bars}
    ratio = []
    for b in old_bars or []:
        v = q.get(b.get("date"))
        if v and b.get("close"):
            ratio.append(b["close"] / v)
    if len(ratio) < 40:
        return 0.0, 0.0, False
    k = int(len(ratio) * 0.6)
    em = statistics.median(ratio[:k])
    lm = statistics.median(ratio[k:])
    bad = abs(em - 1) > DRIFT or abs(lm - 1) > DRIFT or abs(em - lm) > DRIFT
    return round(em, 4), round(lm, 4), bad


def fetch_qfq(src: TencentSource, codes: list[str], limit: int) -> dict[str, list[dict]]:
    out = {}
    for i in range(0, len(codes), BATCH):
        chunk = codes[i:i + BATCH]
        for code in chunk:
            bars, source = clean_fq_bars(code, limit, src.fetch_kline, fq="qfq")
            if bars and source != "unclean":
                out[code] = bars
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default="", help="只检查指定代码（逗号分隔）")
    args = ap.parse_args(argv)
    only = [c.strip() for c in args.only.split(",") if c.strip()]

    def load(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    raw = load(KLINE_FILE)
    extra = load(EXTRA_FILE)
    targets = only if only else sorted(set(raw) | set(extra))
    targets = [c for c in targets if not c.startswith(("pt", "sh000", "sz399"))]
    print(f"待检查 {len(targets)} 只（dry-run={args.dry_run}）")

    src = TencentSource(verbose=False)
    try:
        limit = max([500] + [len(_nodes(store.get(c)) or []) for c in targets for store in (raw, extra)])
        qfq = fetch_qfq(src, targets, limit)
        print(f"现 qfq 抓取成功 {len(qfq)}/{len(targets)}")
        fix_extra, fix_raw = [], []
        for code in targets:
            bars = qfq.get(code)
            if not bars or len(bars) < 60:
                continue
            def covers(store):
                old = _nodes(store.get(code))
                return (old and old[-1]["date"] <= bars[-1]["date"]
                        and old[0]["date"] >= bars[0]["date"])
            if covers(extra):
                em, lm, bad = _drift(_nodes(extra.get(code)), bars)
                if bad or not isinstance(extra[code], dict) or extra[code].get("fq") != "qfq":
                    fix_extra.append((code, em, lm))
            if covers(raw):
                em, lm, bad = _drift(_nodes(raw.get(code)), bars)
                if bad:
                    fix_raw.append((code, em, lm))
        print(f"klines_extra 漂移 {len(fix_extra)} 只，klines 漂移 {len(fix_raw)} 只")
        for code, em, lm in (fix_extra[:10] + fix_raw[:10]):
            print(f"  {code} 前段比={em} 后段比={lm}")
        if args.dry_run or (not fix_extra and not fix_raw):
            return 0

        bak = os.path.join(DATA_DIR, "backup_fq_" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        os.makedirs(bak, exist_ok=True)
        for p in (KLINE_FILE, EXTRA_FILE):
            if os.path.exists(p):
                shutil.copy2(p, os.path.join(bak, os.path.basename(p)))
        print("已备份至", bak)

        for code, _, _ in fix_extra:
            extra[code] = {"nodes": qfq[code], "bars_n": len(qfq[code]), "fq": "qfq"}
        for code, _, _ in fix_raw:
            raw[code] = {"nodes": qfq[code]}

        for p, obj, fixes in ((EXTRA_FILE, extra, fix_extra), (KLINE_FILE, raw, fix_raw)):
            if not fixes:
                continue
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, p)
        print("重建写回完成。接着运行：python -m jobs.rebuild_chart_fq --precise")
        return 0
    finally:
        src.close()


if __name__ == "__main__":
    raise SystemExit(main())
