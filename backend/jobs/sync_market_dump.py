"""同步同花顺 Market Dumps（全市场日 K + 复权因子 Parquet）。

用法（在 backend/ 目录）：
    python -m jobs.sync_market_dump          # 缺全量下全量，默认下近 10 日增量；复权因子每周更新
    python -m jobs.sync_market_dump --full   # 强制重下 10 年全量日 K 与复权因子
    python -m jobs.sync_market_dump --10d    # 仅下载近 10 交易日增量
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import env_loader  # noqa: E402
env_loader.load_env()

from datasource import market_dump as md  # noqa: E402


def _stale(kind: str, max_days: float) -> bool:
    p = md.dump_path(kind)
    if not os.path.isfile(p):
        return True
    try:
        return (time.time() - os.path.getmtime(p)) / 86400.0 >= max_days
    except OSError:
        return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="同步同花顺全市场 Parquet")
    ap.add_argument("--full", action="store_true", help="强制下载 10 年全量与复权因子")
    ap.add_argument("--10d", dest="only_10d", action="store_true", help="仅下载近 10 日增量")
    ap.add_argument("--factors", action="store_true", help="强制下载复权因子")
    args = ap.parse_args(argv)

    plan: list[str] = []
    if args.only_10d:
        plan = ["daily-k-10d"]
    else:
        if args.full or _stale("daily-k", 30):
            plan.append("daily-k")
        if _stale("daily-k-10d", 0.5) or "daily-k" not in plan:
            plan.append("daily-k-10d")
        if args.full or args.factors or _stale("adjustment-factors", 7):
            plan.append("adjustment-factors")

    results = []
    ok_all = True
    for k in plan:
        print(f"[market_dump] 下载 {k} …", flush=True)
        r = md.download(k)
        results.append(r)
        if r.get("ok"):
            print(f"[market_dump] 完成 {k}：{r['bytes'] / 1048576:.1f} MB", flush=True)
        else:
            ok_all = False
            print(f"[market_dump] 失败 {k}：{r.get('reason')}", flush=True)
    if md.parquet_engine() is None:
        print("[market_dump] 提示：未安装 duckdb/pyarrow，运行 pip install -r requirements-marketdb.txt 后即可本地读取加速。", flush=True)
    print(json.dumps({"ok": ok_all, "engine": md.parquet_engine(), "results": results}, ensure_ascii=False))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
