"""相似曲线：当天异动池全池扫描 + 代表股星形分组（纯函数，零第三方依赖）。

设计口径（2026-12-26 确认）：
  1. 归一化收盘只用于「算相似」和分组卡缩略图；主视图是各股自己的真实 K 线，
     由 /api/compare 的 ohlc_raw 提供，本模块不做价格统一化展示。
  2. 两级筛查：先用降采样指纹做全对粗筛，每只只留 Top N 邻居，再对候选对跑
     compare.pair_similarity 的融合打分（与人工比对同一口径）。异动池可能到
     300 只，全对 DTW 会在同步请求里跑几千万格，不能这么干。
  3. 分组是「代表股 + 星形约束」：成员必须和代表股的融合分 ≥ 阈值，避免
     A 像 B、B 像 C 的链式粘连把几十只串成一组；贪心分配、组内不重复。
  4. 形态描述由代表股序列的规则特征生成，不调 LLM、不给涨跌预测。

无 numpy/scipy：全部为纯 Python，输入是上游取好的 screener items 与 chart payload。
"""
from __future__ import annotations

from engines.compare import (DEFAULT_WINDOW, MAX_POINTS, MIN_VALID, WINDOW_CHOICES,
                             CompareParamError, _clip, _normalized,
                             _zscore, pair_similarity, pearson,
                             series_from_chart)

MIN_WINDOW = MIN_VALID
DEFAULT_THRESHOLD = 75.0
MIN_THRESHOLD, MAX_THRESHOLD = 40.0, 95.0
DEFAULT_TOP_NEIGHBORS = 6
COARSE_CUT = 0.75
FP_SIZE = 16
MAX_GROUP = 8             # 与比对抽屉一次最多 8 只一致
MAX_GROUPS = 12
MIN_GROUP = 2


def validate_similar_params(window=DEFAULT_WINDOW, threshold=DEFAULT_THRESHOLD,
                            min_group=MIN_GROUP, max_group=MAX_GROUP,
                            max_groups=MAX_GROUPS):
    """校验并归一化参数；非法抛 CompareParamError，路由层统一转 400。"""
    def num(v, label, lo, hi, cast=int):
        try:
            x = cast(v)
        except (TypeError, ValueError) as e:
            raise CompareParamError(f"{label} 必须是数字") from e
        if not lo <= x <= hi:
            raise CompareParamError(f"{label} 仅支持 {lo}~{hi}")
        return x
    return (num(window, "window", MIN_WINDOW, MAX_POINTS),
            num(threshold, "threshold", MIN_THRESHOLD, MAX_THRESHOLD, float),
            num(min_group, "min_group", 2, MAX_GROUP),
            num(max_group, "max_group", 2, MAX_GROUP),
            num(max_groups, "max_groups", 1, 50))


def _fingerprint(values, size=FP_SIZE):
    """z-score 后等距重采样，粗筛用短指纹而不是整段 60~250 点。"""
    z, _ = _zscore(values)
    if len(z) < 2:
        return []
    return [z[round(k * (len(z) - 1) / (size - 1))] for k in range(size)]


def _shape_label(close_idx, vol):
    """代表股序列 → 规则形态短语，只描述已发生的形状。"""
    vals = [v for v in close_idx if v is not None]
    if len(vals) < 5:
        return "样本不足"
    n = len(vals)
    chg = vals[-1] / vals[0] - 1 if vals[0] else 0.0
    peak, dd = vals[0], 0.0
    for v in vals:
        peak = max(peak, v)
        dd = max(dd, (peak - v) / peak if peak else 0.0)
    q = max(1, n // 4)
    early = sum(vals[:q]) / q
    late = sum(vals[-q:]) / q
    tail = late / early - 1 if early else 0.0
    hot = [v for v in (vol or []) if v is not None]
    burst = sum(1 for v in hot if v > 1.5) / len(hot) if hot else 0.0
    amp = "放量" if burst > 0.25 else ("缩量" if burst < 0.06 else "")
    if abs(chg) < 0.04 and dd < 0.15:
        return amp + "窄幅横盘整理"
    if chg > 0.08 and tail > 0:
        return amp + "持续上行"
    if chg > 0.08:
        return amp + "冲高后回吐"
    if chg < -0.08 and tail < 0:
        return amp + "持续下行"
    if chg < -0.08:
        return amp + "探底后修复"
    if dd > 0.15 and tail > 0.02:
        return amp + "回踩后再上行"
    return amp + "区间震荡"


def _prepared(pool, charts, window, date=None):
    """池子 → 有效序列与排除名单。不插值：不足有效点的股票不参与相似判定。"""
    prepared, excluded = {}, []
    need = max(MIN_VALID, int(window * 0.7))
    for row in pool or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip().lower()
        if not code:
            continue
        payload = (charts or {}).get(code)
        if not payload:
            excluded.append({"code": code, "name": row.get("name") or code,
                             "reason": "暂无图表缓存"})
            continue
        s = series_from_chart(payload)
        # 历史日重算时，缓存可能已经更新到之后的交易日。
        s = _clip(s, to_d=date, limit=window)
        if date and (not s["dates"] or s["dates"][-1] != date):
            excluded.append({"code": code, "name": row.get("name") or code,
                             "reason": "缺少异动当日收盘价"})
            continue
        s["close_idx"] = _normalized(s["close"])
        valid = sum(1 for v in s["close_idx"] if v is not None)
        if valid < need:
            excluded.append({"code": code, "name": row.get("name") or code,
                             "reason": f"有效交易日不足（{valid}/{window}）"})
            continue
        s["valid"] = valid
        s["fp"] = _fingerprint(s["close_idx"])
        s["vol"] = s["vol_ratio"]
        s["info"] = {k: row.get(k) for k in ("name", "tag", "stage", "chg",
                                             "vol_ratio", "price", "industry")}
        prepared[code] = s
    return prepared, excluded


def _candidates(prepared, top_neighbors=DEFAULT_TOP_NEIGHBORS):
    """粗筛：全对指纹相关 + 每只 Top N 邻居，返回候选对与粗筛对数。"""
    codes = sorted(prepared)
    coarse = []
    for i, a in enumerate(codes):
        fa = prepared[a]["fp"]
        if not fa:
            continue
        for b in codes[i + 1:]:
            fb = prepared[b]["fp"]
            if not fb:
                continue
            r = pearson(fa, fb)
            coarse.append((a, b, r))
    nearest = {c: [] for c in codes}
    for a, b, r in coarse:
        nearest[a].append((r, b))
        nearest[b].append((r, a))
    keep = set()
    for c, arr in nearest.items():
        for r, other in sorted(arr, key=lambda x: (-x[0], x[1]))[:top_neighbors]:
            if r >= COARSE_CUT * 0.5:
                keep.add(tuple(sorted((c, other))))
    for a, b, r in coarse:
        if r >= COARSE_CUT:
            keep.add(tuple(sorted((a, b))))
    return sorted(keep), len(coarse)


def _score_pairs(prepared, candidates):
    out = []
    for a, b in candidates:
        sa, sb = prepared[a], prepared[b]
        # 停牌日期留空，避免用一只股票的周一去匹配另一只的周二。
        ca, cb, va, vb = sa["close_idx"], sb["close_idx"], sa["vol"], sb["vol"]
        if sa["dates"] != sb["dates"]:
            axis = sorted(set(sa["dates"]) | set(sb["dates"]))[-max(len(ca), len(cb)):]
            def align(s, values):
                by_date = dict(zip(s["dates"], values))
                return [by_date.get(day) for day in axis]
            ca, cb, va, vb = align(sa, ca), align(sb, cb), align(sa, va), align(sb, vb)
        out.append(pair_similarity(ca, cb, va, vb, vol="ma20", a_code=a, b_code=b))
    out.sort(key=lambda x: (x["score"] is not None, x["score"] or 0), reverse=True)
    return out


def _group(prepared, pairs, threshold, min_group, max_group, max_groups):
    """代表股星形分组：成员与代表股分数 ≥ 阈值，组内不重复、贪心分配。"""
    scores, deg, best = {}, {}, {}
    for p in pairs:
        if p["score"] is None or p["score"] < threshold:
            continue
        key = tuple(sorted((p["a"], p["b"])))
        scores[key] = p["score"]
        for c in key:
            deg[c] = deg.get(c, 0) + 1
            best[c] = max(best.get(c, 0.0), p["score"])
    codes = sorted(prepared)
    used, groups = set(), []
    for rep in sorted(codes, key=lambda c: (-deg.get(c, 0), -best.get(c, 0.0), c)):
        if rep in used or len(groups) >= max_groups:
            continue
        cand = []
        for c in codes:
            if c == rep or c in used:
                continue
            sc = scores.get(tuple(sorted((rep, c))))
            if sc is not None:
                cand.append((c, sc))
        cand.sort(key=lambda x: (-x[1], x[0]))
        picked = cand[:max_group - 1]
        if 1 + len(picked) < min_group:
            continue
        member_codes = [rep] + [c for c, _ in picked]
        members = []
        for c in member_codes:
            s = prepared[c]
            info = s["info"] or {}
            members.append({
                "code": c, "name": info.get("name") or s["name"] or c,
                "score": 100.0 if c == rep else round(scores[tuple(sorted((rep, c)))], 1),
                "tag": info.get("tag"), "stage": info.get("stage"),
                "chg": info.get("chg"), "vol_ratio": info.get("vol_ratio"),
                "industry": info.get("industry"),
                "close_idx": s["close_idx"],
            })
        avg = round(sum(m["score"] for m in members if m["code"] != rep)
                    / max(1, len(members) - 1), 1)
        rep_s = prepared[rep]
        groups.append({
            "id": f"G{len(groups) + 1}", "rep": rep,
            "rep_name": members[0]["name"],
            "shape": _shape_label(rep_s["close_idx"], rep_s["vol"]),
            "avg_score": avg, "members": members,
        })
        used.update(member_codes)
    return groups


def scan_pool(pool, charts, window=DEFAULT_WINDOW, threshold=DEFAULT_THRESHOLD,
              min_group=MIN_GROUP, max_group=MAX_GROUP, max_groups=MAX_GROUPS,
              date=None, **extra):
    """主入口：screener items + chart payload → 分组结果（不读写文件、不联网）。"""
    window, threshold, min_group, max_group, max_groups = validate_similar_params(
        window, threshold, min_group, max_group, max_groups)
    if min_group > max_group:
        raise CompareParamError("最小组容量不能超过最大组容量")
    prepared, excluded = _prepared(pool, charts, window, date)
    candidates, screened = _candidates(prepared)
    pairs = _score_pairs(prepared, candidates)
    groups = _group(prepared, pairs, threshold, min_group, max_group, max_groups)
    axis = sorted({d for s in prepared.values() for d in s["dates"]})[-window:]
    return {
        "date": date, "window": window, "threshold": threshold,
        "min_group": min_group, "max_group": max_group, "max_groups": max_groups,
        "from": axis[0] if axis else None, "to": axis[-1] if axis else None,
        "universe": len(pool or []), "covered": len(prepared),
        "excluded": excluded,
        "pairs": pairs,
        "groups": groups,
        "curves": {c: {"name": s["name"], "dates": s["dates"],
                       "close_idx": s["close_idx"], "vol": s["vol"],
                       "info": s["info"], "valid": s["valid"]}
                   for c, s in prepared.items()},
        "stats": {
            "screened": screened, "scored": len(pairs),
            "groups": len(groups),
            "grouped": len({m["code"] for g in groups for m in g["members"]}),
            "window_choices": list(WINDOW_CHOICES), "min_window": MIN_WINDOW,
        },
    }


__all__ = ["scan_pool", "validate_similar_params", "_fingerprint", "_shape_label",
           "DEFAULT_WINDOW", "DEFAULT_THRESHOLD", "MIN_WINDOW",
           "MAX_GROUP", "MAX_GROUPS", "MIN_GROUP"]
