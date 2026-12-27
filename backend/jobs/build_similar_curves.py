"""当天异动池相似曲线分组（盘后或手动重算）。

读取 screener 结果和前复权图表，按日写 similar_curves/<date>.json。
默认限量补抓缺失行情，不改共享快照。离线使用 --fill-limit 0，缺失数据记入 excluded。

用法：
    python -m jobs.build_similar_curves --fill-limit 0
    python -m jobs.build_similar_curves --window 120 --threshold 80
    python -m jobs.build_similar_curves --date 2026-12-25
"""
from __future__ import annotations

import argparse
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="异动池相似曲线分组")
    ap.add_argument("--date", default=None, help="异动日期，默认最近一期")
    ap.add_argument("--window", type=int, default=60, help="回看交易日数 30~250")
    ap.add_argument("--threshold", type=float, default=75.0, help="成组最低融合分 40~95")
    ap.add_argument("--fill-limit", type=int, default=120, help="最多补抓多少只缺失缓存")
    args = ap.parse_args(argv)

    import similar_curves
    d = similar_curves.scan(date=args.date, window=args.window,
                            threshold=args.threshold, fill_limit=args.fill_limit,
                            force=True)
    st = d.get("stats") or {}
    print(f"[相似曲线] {d.get('date')} · 窗口 {d.get('window')} 交易日 · 阈值 {d.get('threshold')}")
    print(f"[相似曲线] 异动池 {d.get('universe')} 只 · 有效 {d.get('covered')} 只 · "
          f"补抓 {d.get('filled')} 只 · 排除 {len(d.get('excluded') or [])} 只")
    print(f"[相似曲线] 粗筛 {st.get('screened')} 对 · 精算 {st.get('scored')} 对 · "
          f"分组 {st.get('groups')} 组 / 命中 {st.get('grouped')} 只")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
