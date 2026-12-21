"""只读汇总擒龙首板断板第 3 日的前瞻记录。运行 python -m jobs.dragon_review。"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from statistics import mean, median

from engines import dragon, dragon_tracking as tracking


def review() -> dict:
    """只比较当天冻结的样本。按观察日等权，不能将同一日的多只股票视为独立日期。"""
    counts = {True: Counter(), False: Counter()}
    returns = {True: [], False: []}
    groups = defaultdict(lambda: {True: [], False: []})
    backfilled = 0
    for path in sorted(dragon.DRAGON_DIR.glob("tracking-*.json")):
        data = dragon._load(path) or {}
        if data.get("version") != 1 or data.get("cost_pct") != tracking.COST_PCT:
            continue
        for row in data.get("outcomes", []):
            if row.get("backfilled", True):
                backfilled += 1
                continue
            hit = row["sample"]
            counts[hit][row["state"]] += 1
            if row["state"] != "priced":
                continue
            returns[hit].append(row["net_pct"])
            if row.get("score") is None or row.get("regime") in (None, "unknown"):
                continue
            key = (row["signal_date"], row["score_version"], row["score"], row["limit"], row["regime"])
            groups[key][hit].append(row["net_pct"])

    # 逐只命中股减去同日同分对照均值，先日内平均，再按交易日等权。
    daily = defaultdict(list)
    for key, sides in groups.items():
        if sides[False] and sides[True]:
            baseline = mean(sides[False])
            daily[key[0]].extend(x - baseline for x in sides[True])
    diff = [mean(rows) for rows in daily.values()]

    def stats(hit):
        xs = returns[hit]
        return {"计价状态": dict(counts[hit]), "已计价均值%": round(mean(xs), 3) if xs else None,
                "已计价中位数%": round(median(xs), 3) if xs else None,
                "已计价最差%": min(xs, default=None)}

    return {
        "口径": "断板第3日收盘分组，次日开盘至第5日收盘。仅描述到期有记录样本，未计价不按零收益处理。",
        "往返成本假设_百分点": tracking.COST_PCT,
        "排除补录数": backfilled, "缩量回踩": stats(True), "同为首板突破但未命中": stats(False),
        "可配对的观察日数": len(diff), "配对命中数": sum(map(len, daily.values())),
        "配对日等权差_百分点": round(mean(diff), 3) if diff else None,
    }


if __name__ == "__main__":
    print(json.dumps(review(), ensure_ascii=False, indent=2))
