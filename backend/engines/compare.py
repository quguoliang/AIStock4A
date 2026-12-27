"""多股比对：时间轴对齐、归一化、相似度（纯函数，零第三方依赖）。

设计口径（2026-12-26 确认）：
  1. 后端算。本模块不读文件、不写文件、不联网，输入是上游取好的 chart payload
     字典（code → payload），输出可直接给前端，因而能进门禁做数值单测。
  2. 时间轴两种语义：
       absolute  各股 dates 的并集交易日历，停牌/新股留 None，折线断开不插值
       relative  T0 = 各自区间首日，按「第 N 个交易日」对齐，用于找跨时期相似形态
  3. 走势用归一化收盘（区间首日=100），量能默认量能倍数 volume/MA20(volume)，
     可切换换手率（%）。所有股票强制同一 fq/period，禁止逐股不同口径。
     另输出同源归一化 OHLC，供蜡烛图使用（ECharts 约定 [开,收,低,高]，空位 '-'）。
  4. 默认只比最近 60 个交易日；window 白名单 60/120/250。显式日期区间或逐股区间
     自带长度，此时窗口不生效，仍受 250 根缓存同源上限约束。
  5. 相似度不是单一 DTW，而是形状 / 同向 / 量能 / 领先滞后四项融合，分项全返回，
     避免黑箱：DTW 允许时间扭曲，但用 Sakoe-Chiba 约束带 + 非对角步惩罚，
     防止「慢慢涨」和「急拉后横盘」被配成高相似。pair_similarity 是唯一的打分入口，
     相似曲线全池扫描与人工比对共用同一口径。
  6. 每只股票另输出 ohlc_raw（真实价格 OHLC，非归一化），供同轴独立 K 线使用；
     归一化数值只用于相似度计算与分组缩略图，不作为主视图。

无 numpy/scipy（requirements 只有 fastapi/uvicorn/pydantic）：全部为纯 Python。
复杂度：8 只 = 28 对 × 250 点 × 约束带约 21 格 ≈ 15 万次运算，毫秒级。
"""
from __future__ import annotations

import math
import re

MAX_CODES = 8
MIN_CODES = 2
MAX_POINTS = 250          # 与 chart_payload(keep=250) 一致，保证同源同口径
DEFAULT_WINDOW = 60       # 默认只比最近 60 个交易日（用户 2026-12-26 确认）
WINDOW_CHOICES = (60, 120, 250)
MIN_VALID = 30            # 有效点少于此数不硬算相似度
MAX_LAG = 10
W_SHAPE, W_TREND, W_VOL, W_LAG = 0.45, 0.25, 0.20, 0.10
VALID_MODES = ("absolute", "relative")
VALID_VIEWS = ("line", "candle")
VALID_VOL_STYLES = ("bar", "line")
VALID_VOLS = ("ma20", "turnover")
VALID_FQ = ("qfq", "bfq", "hfq")
VALID_PERIODS = ("day", "week", "month", "year")


class CompareParamError(ValueError):
    """参数非法，路由层统一转 400。"""


def validate_params(codes, mode="absolute", vol="ma20", fq="qfq",
                    period="day", ranges=None, from_date=None, to_date=None,
                    window=DEFAULT_WINDOW):
    """校验并归一化参数；返回 (codes, mode, vol, fq, period, ranges, from, to, window)。"""
    if isinstance(codes, str):
        codes = [x.strip() for x in codes.split(",") if x.strip()]
    if not isinstance(codes, (list, tuple)):
        raise CompareParamError("codes 必须是股票代码列表")
    seen, uniq = set(), []
    for c in codes:
        c = str(c).strip().lower()
        if not c:
            continue
        if not re.fullmatch(r"(?:sh|sz|bj)[0-9]{6}", c):
            raise CompareParamError("请使用带交易所前缀的六位股票代码")
        if c in seen:
            continue
        seen.add(c)
        uniq.append(c)
    if len(uniq) < MIN_CODES:
        raise CompareParamError(f"至少选择 {MIN_CODES} 只股票才能比对")
    if len(uniq) > MAX_CODES:
        raise CompareParamError(f"一次最多比对 {MAX_CODES} 只股票")
    if mode not in VALID_MODES:
        raise CompareParamError("mode 仅支持 absolute / relative")
    if vol not in VALID_VOLS:
        raise CompareParamError("vol 仅支持 ma20 / turnover")
    if fq not in VALID_FQ:
        raise CompareParamError("fq 仅支持 qfq / bfq / hfq")
    if period not in VALID_PERIODS:
        raise CompareParamError("period 仅支持 day / week / month / year")
    try:
        window = int(window)
    except (TypeError, ValueError) as e:
        raise CompareParamError("window 必须是交易日数量") from e
    if window not in WINDOW_CHOICES:
        raise CompareParamError("window 仅支持 60 / 120 / 250 个交易日")
    ranges = ranges or {}
    if not isinstance(ranges, dict):
        raise CompareParamError("ranges 必须是按股票代码索引的对象")
    if len(ranges) > MAX_CODES:
        raise CompareParamError("ranges 最多包含 8 只股票的区间")
    norm = {}
    for k, v in ranges.items():
        code = str(k).strip().lower()
        if code not in seen:
            raise CompareParamError(f"ranges 里的 {code} 不在 codes 列表中")
        if not isinstance(v, dict):
            raise CompareParamError(f"{code} 的区间必须是 {{from,to}} 对象")
        f, t = v.get("from"), v.get("to")
        for label, d in (("from", f), ("to", t)):
            if d is not None and (not isinstance(d, str) or len(d) != 10
                                  or d[4] != "-" or d[7] != "-"
                                  or not d.replace("-", "").isdigit()):
                raise CompareParamError(f"{code} 的 {label} 日期格式应为 YYYY-MM-DD")
        if f and t and f > t:
            raise CompareParamError(f"{code} 的起始日期不能晚于结束日期")
        norm[code] = {"from": f, "to": t}
    for label, d in (("from", from_date), ("to", to_date)):
        if d is not None and (not isinstance(d, str) or len(d) != 10
                              or d[4] != "-" or d[7] != "-"
                              or not d.replace("-", "").isdigit()):
            raise CompareParamError(f"{label} 日期格式应为 YYYY-MM-DD")
    if from_date and to_date and from_date > to_date:
        raise CompareParamError("起始日期不能晚于结束日期")
    return uniq, mode, vol, fq, period, norm, from_date, to_date, window


def has_custom_range(ranges) -> bool:
    """逐股区间里是否真有日期，空 {from:null,to:null} 不算自定义（仍按默认窗口）。"""
    return any((v.get("from") or v.get("to"))
               for v in (ranges or {}).values() if isinstance(v, dict))


def effective_window(mode, ranges, from_date, to_date, window=DEFAULT_WINDOW):
    """返回 (生效的截断长度, 窗口是否被应用)。自定义区间自带长度，不再按窗口截断。"""
    custom = bool(from_date or to_date or (mode == "relative" and has_custom_range(ranges)))
    return (MAX_POINTS if custom else min(window, MAX_POINTS)), (not custom)


# ---------------------------------------------------------------- 序列构造

def _floats(rows):
    out = []
    for v in rows or []:
        try:
            out.append(float(v) if v is not None else None)
        except (TypeError, ValueError):
            out.append(None)
    return out


def series_from_chart(payload: dict) -> dict:
    """chart_payload → 标准序列；不顺手改原对象。

    bars 是 [open, close, low, high]，volumes / turnover 与 dates 1:1。
    MA20 在**完整序列**上算好再裁剪，避免区间首日的量能倍数用了不足 20 根的窗口。
    """
    d = payload or {}
    dates = list(d.get("dates") or [])
    bars = d.get("bars") or []
    closes = _floats([b[1] if isinstance(b, (list, tuple)) and len(b) > 1 else None
                      for b in bars])
    opens = _floats([b[0] if isinstance(b, (list, tuple)) and len(b) > 0 else None
                     for b in bars])
    lows = _floats([b[2] if isinstance(b, (list, tuple)) and len(b) > 2 else None
                    for b in bars])
    highs = _floats([b[3] if isinstance(b, (list, tuple)) and len(b) > 3 else None
                     for b in bars])
    volumes = _floats(d.get("volumes"))
    turnover = _floats(d.get("turnover"))
    n = len(dates)
    for arr in (closes, opens, lows, highs, volumes, turnover):
        arr.extend([None] * (n - len(arr)))
    ratio = []
    for i in range(n):
        v = volumes[i]
        if v is None:
            ratio.append(None)
            continue
        lo = max(0, i - 19)
        win = [volumes[j] for j in range(lo, i + 1)
               if volumes[j] is not None and volumes[j] > 0]
        ratio.append(round(v / (sum(win) / len(win)), 4) if win else None)
    return {
        "code": d.get("code") or "",
        "name": d.get("name") or d.get("code") or "",
        "dates": dates,
        "close": closes[:n],
        "open": opens[:n], "low": lows[:n], "high": highs[:n],
        "volume": volumes[:n],
        "turnover": turnover[:n],
        "vol_ratio": ratio,
    }


def _clip(s: dict, from_d=None, to_d=None, limit=MAX_POINTS) -> dict:
    n = len(s["dates"])
    keep = [i for i in range(n)
            if (not from_d or s["dates"][i] >= from_d)
            and (not to_d or s["dates"][i] <= to_d)][-limit:]
    out = {k: s[k] for k in ("code", "name")}
    out["dates"] = [s["dates"][i] for i in keep]
    for k in ("close", "open", "low", "high", "volume", "turnover", "vol_ratio"):
        out[k] = [s[k][i] for i in keep]
    return out


def _normalized(values):
    """归一化收盘：区间首日有效收盘 = 100；无效点留 None。"""
    base = next((v for v in values if v is not None and v > 0), None)
    if not base:
        return [None] * len(values)
    return [round(v / base * 100, 4) if v is not None else None for v in values]


def _ohlc(s: dict) -> list:
    """归一化 OHLC，ECharts candlestick 约定 [开,收,低,高]；无数据用 '-'（不画）。"""
    base = next((v for v in s["close"] if v is not None and v > 0), None)
    out = []
    for o, c, l, h in zip(s["open"], s["close"], s["low"], s["high"]):
        if not base or c is None:
            out.append("-")
            continue
        o = c if o is None else o
        l = c if l is None else l
        h = c if h is None else h
        out.append([round(v / base * 100, 4) for v in (o, c, l, h)])
    return out


def _ohlc_raw(s: dict) -> list:
    """真实价格 OHLC（不复归一），ECharts candlestick [开,收,低,高]；无数据 '-'。"""
    out = []
    for o, c, l, h in zip(s["open"], s["close"], s["low"], s["high"]):
        if c is None:
            out.append("-")
            continue
        o = c if o is None else o
        l = c if l is None else l
        h = c if h is None else h
        out.append([round(v, 4) for v in (o, c, l, h)])
    return out


def _out_series(s: dict, axis_len: int) -> dict:
    """把已对齐的序列补成固定长度，统一输出字段。"""
    def fit(arr, blank=None):
        arr = list(arr or [])[:axis_len]
        arr.extend([blank] * (axis_len - len(arr)))
        return arr
    close_idx = fit(s["close_idx"])
    return {
        "code": s["code"], "name": s["name"],
        "dates": fit(s["dates"]),
        "close_idx": close_idx,
        "ohlc": fit(s["ohlc"], "-"),
        "ohlc_raw": fit(s["ohlc_raw"], "-"),
        "volume": fit(s["volume"]),
        "vol": fit(s["vol"]),
        "turnover": fit(s["turnover"]),
        "missing": sum(1 for v in close_idx if v is None),
        "valid": sum(1 for v in close_idx if v is not None),
    }


def align(charts: dict, codes: list[str], mode="absolute", ranges=None,
          vol="ma20", from_date=None, to_date=None, window=DEFAULT_WINDOW) -> dict:
    """对齐为统一坐标系。不做插值：没有数据就是 None / OHLC 用 '-' 空位。"""
    ranges = ranges or {}
    limit, applied = effective_window(mode, ranges, from_date, to_date, window)
    clipped = []
    for code in codes:
        p = charts.get(code)
        if not p:
            continue
        s = series_from_chart(p)
        if mode == "relative":
            r = ranges.get(code) or {}
            s = _clip(s, r.get("from"), r.get("to"), limit)
        else:
            s = _clip(s, from_date, to_date, limit)
        s["close_idx"] = _normalized(s["close"])
        s["ohlc"] = _ohlc(s)
        s["ohlc_raw"] = _ohlc_raw(s)
        s["vol"] = s["turnover"] if vol == "turnover" else s["vol_ratio"]
        clipped.append(s)

    if mode == "relative":
        axis_len = max((len(s["dates"]) for s in clipped), default=0)
        axis = [f"T{i}" for i in range(axis_len)]
        series = [_out_series(s, axis_len) for s in clipped]
    else:
        axis = sorted({d for s in clipped for d in s["dates"]})[-limit:]
        pos = {d: i for i, d in enumerate(axis)}
        series = []
        for s in clipped:
            o = {k: s[k] for k in ("code", "name")}
            for k in ("dates", "close_idx", "ohlc", "ohlc_raw", "volume", "vol", "turnover"):
                arr = ["-" if k in ("ohlc", "ohlc_raw") else None] * len(axis)
                for i, d in enumerate(s["dates"]):
                    j = pos.get(d)
                    if j is not None:
                        arr[j] = s[k][i]
                o[k] = arr
            o["dates"] = list(axis)
            series.append(_out_series(o, len(axis)))
    return {"mode": mode, "axis": axis, "series": series,
            "window": window, "window_applied": applied, "points": limit}


# ---------------------------------------------------------------- 相似度

def _zscore(values):
    """对有效点做 z-score；返回（压缩后的值列表，原始下标列表）。"""
    vals = [v for v in values if v is not None and math.isfinite(v)]
    if len(vals) < 2:
        return [], []
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / len(vals)
    sd = math.sqrt(var)
    if sd < 1e-9:
        return [0.0] * len(vals), [i for i, v in enumerate(values)
                                  if v is not None and math.isfinite(v)]
    out, idx = [], []
    for i, v in enumerate(values):
        if v is not None and math.isfinite(v):
            out.append((v - mean) / sd)
            idx.append(i)
    return out, idx


def pearson(a, b):
    """两条等长序列（含 None）的皮尔逊相关系数；跳过无效点。"""
    pairs = [(x, y) for x, y in zip(a, b)
             if x is not None and y is not None
             and math.isfinite(x) and math.isfinite(y)]
    n = len(pairs)
    if n < 3:
        return 0.0
    ma = sum(x for x, _ in pairs) / n
    mb = sum(y for _, y in pairs) / n
    sa = math.sqrt(sum((x - ma) ** 2 for x, _ in pairs) / n)
    sb = math.sqrt(sum((y - mb) ** 2 for _, y in pairs) / n)
    if sa < 1e-9 or sb < 1e-9:
        return 0.0
    return max(-1.0, min(1.0, sum((x - ma) * (y - mb) for x, y in pairs) / (n * sa * sb)))


def dtw_distance(a, b, band_ratio=0.10, warp_penalty=0.02):
    """带 Sakoe-Chiba 约束的 DTW，返回（按路径长度归一化的平均距离，扭曲率）。

    a/b 是已压缩掉无效点的 z-score 序列。约束带按两序列长度比例缩放，
    保证 dtw_distance(a,b) == dtw_distance(b,a)（相似度矩阵对称性）。
    非对角步加一点惩罚，抑制「乱配」造成的假高相似。
    """
    la, lb = len(a), len(b)
    if la < 2 or lb < 2:
        return None, 0.0
    r = max(5, int(round(band_ratio * max(la, lb))))
    inf = float("inf")
    # 约束带判据写成 abs(i*lb - j*la) <= r*max(la,lb)，交换 a/b 后不等式不变，
    # 这是相似矩阵对称的前提；不能用「以 i 为中心的定宽窗口」那种单边写法。
    band = r * max(la, lb)
    # 三组滚动数组：累计代价 / 非对角步数 / 路径步数，避免存 250×250 矩阵
    prev, prev_warp, prev_len = [inf] * (lb + 1), [0] * (lb + 1), [0] * (lb + 1)
    prev[0] = 0.0
    for i in range(1, la + 1):
        cur, cur_warp, cur_len = [inf] * (lb + 1), [0] * (lb + 1), [0] * (lb + 1)
        lo = max(1, math.floor((i * lb - band) / la) - 1)
        hi = min(lb, math.ceil((i * lb + band) / la) + 1)
        for j in range(lo, hi + 1):
            if abs(i * lb - j * la) > band:
                continue
            cost = abs(a[i - 1] - b[j - 1])
            cand = ((prev[j - 1], prev_warp[j - 1], prev_len[j - 1], 0.0),
                    (cur[j - 1], cur_warp[j - 1] + 1, cur_len[j - 1] + 1, warp_penalty),
                    (prev[j], prev_warp[j] + 1, prev_len[j] + 1, warp_penalty))
            best = min(cand, key=lambda x: x[0] + x[3])
            if best[0] < inf:
                cur[j] = best[0] + cost + best[3]
                cur_warp[j], cur_len[j] = best[1], best[2] + 1
        prev, prev_warp, prev_len = cur, cur_warp, cur_len
    if prev[lb] == inf or prev_len[lb] == 0:
        return None, 0.0
    return prev[lb] / prev_len[lb], prev_warp[lb] / prev_len[lb]


def best_lag(a, b, max_lag=MAX_LAG):
    """互相关取峰。返回 (lag, corr)：lag>0 表示 b 领先 a |lag| 个交易日。

    做法是把 a 向前平移 lag 后与 b 对齐求皮尔逊：
        corr(a[t+lag], b[t])  →  a 的较晚位置与 b 的当前位置同步，说明 b 先动。
    """
    n = len(a)
    best, best_r = 0, pearson(a, b)
    usable = sum(1 for x, y in zip(a, b) if x is not None and y is not None)
    if usable < MIN_VALID:
        return 0, best_r
    for lag in range(1, max_lag + 1):
        if n - lag < MIN_VALID:
            break
        for L in (lag, -lag):
            aa = a[lag:] + [None] * lag if L > 0 else [None] * lag + a[:n - lag]
            r = pearson(aa, b)
            if r > best_r + 1e-9:
                best_r, best = r, L
    return best, best_r


def _shape_similarity(a, b):
    za, ia = _zscore(a)
    zb, ib = _zscore(b)
    if len(za) < MIN_VALID or len(zb) < MIN_VALID:
        return None, 0.0
    dist, warp = dtw_distance(za, zb)
    if dist is None:
        return None, warp
    return 1.0 / (1.0 + dist), warp


def pair_similarity(a_close, b_close, va=None, vb=None, vol="ma20",
                    a_code="", b_code="", valid=0) -> dict:
    """一对序列的融合打分，人工比对与相似曲线扫描共用唯一口径。

    分项全部返回：形状 DTW / 同向 Pearson / 量能 Pearson / 领先滞后一致性。
    样本不足返回 score=None 与 reason，不硬凑分数。
    """
    valid = sum(a is not None and b is not None for a, b in zip(a_close, b_close))
    shape, warp = _shape_similarity(a_close, b_close) if valid >= MIN_VALID else (None, 0.0)
    trend = pearson(a_close, b_close)
    va, vb = list(va or []), list(vb or [])
    if vol == "ma20":
        va = [math.log1p(v) if v is not None and v > 0 else None for v in va]
        vb = [math.log1p(v) if v is not None and v > 0 else None for v in vb]
    vol_r = pearson(va, vb)
    lag, lag_r = best_lag(a_close, b_close)
    common = {
        "a": a_code, "b": b_code, "pearson": round(trend, 4),
        "vol_pearson": round(vol_r, 4), "lag": lag,
        "lag_corr": round(lag_r, 4), "warp": round(warp, 4), "valid": valid,
    }
    if shape is None:
        return {**common, "score": None, "reason": "样本不足", "shape": None}
    lag_fit = max(0.0, 1.0 - abs(lag) / MAX_LAG)
    score = 100.0 * (W_SHAPE * shape
                     + W_TREND * max(0.0, trend)
                     + W_VOL * max(0.0, vol_r)
                     + W_LAG * lag_fit)
    return {**common, "score": round(score, 1), "reason": "",
            "shape": round(shape, 4)}


def similarity_matrix(aligned: dict, vol="ma20") -> list[dict]:
    """两两相似对，按融合分降序。"""
    ss = aligned["series"]
    out = []
    for i in range(len(ss)):
        for j in range(i + 1, len(ss)):
            a, b = ss[i], ss[j]
            out.append(pair_similarity(
                a["close_idx"], b["close_idx"], a["vol"], b["vol"], vol=vol,
                a_code=a["code"], b_code=b["code"],
                valid=min(a["valid"], b["valid"])))
    out.sort(key=lambda x: (x["score"] is not None, x["score"] or 0), reverse=True)
    return out


def compare(charts: dict, codes: list[str], mode="absolute", ranges=None,
            vol="ma20", from_date=None, to_date=None, **meta) -> dict:
    """纯函数主入口：上游取好 chart payload 后调用。"""
    codes, mode, vol, fq, period, ranges, from_date, to_date, window = validate_params(
        codes, mode, vol, meta.get("fq", "qfq"), meta.get("period", "day"),
        ranges, from_date, to_date, meta.get("window", DEFAULT_WINDOW))
    aligned = align(charts, codes, mode, ranges, vol, from_date, to_date, window)
    return {
        "mode": mode, "axis": aligned["axis"], "series": aligned["series"],
        "similarity": similarity_matrix(aligned, vol),
        "meta": {
            "fq": fq, "period": period, "vol": vol, "mode": mode,
            "max_codes": MAX_CODES, "max_points": MAX_POINTS,
            "default_window": DEFAULT_WINDOW,
            "window_choices": list(WINDOW_CHOICES),
            "window": aligned["window"], "window_applied": aligned["window_applied"],
            "points": aligned["points"],
            "min_valid": MIN_VALID, "weights": {
                "shape": W_SHAPE, "trend": W_TREND, "vol": W_VOL, "lag": W_LAG},
            "requested": codes,
            "resolved": [s["code"] for s in aligned["series"]],
            "missing_charts": [c for c in codes if not charts.get(c)],
            **{k: v for k, v in meta.items()
               if k not in ("fq", "period", "mode", "vol", "window")},
        },
    }


__all__ = ["compare", "align", "series_from_chart", "similarity_matrix",
           "pair_similarity", "pearson", "dtw_distance", "best_lag", "validate_params",
           "effective_window", "has_custom_range", "CompareParamError",
           "MAX_CODES", "MIN_CODES", "MAX_POINTS", "DEFAULT_WINDOW",
           "WINDOW_CHOICES", "MIN_VALID", "VALID_MODES", "VALID_VOLS",
           "VALID_FQ", "VALID_PERIODS", "VALID_VIEWS", "VALID_VOL_STYLES"]
