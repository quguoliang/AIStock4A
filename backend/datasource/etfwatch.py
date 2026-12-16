"""国家队资金跟踪：宽基 ETF 份额口径（日频，盘后）。

## 为什么盯份额而不是主力净流入

ETF 的二级资金流（东财 f62）分不清「国家队申购」和「套利盘买入」：一篮子股票
换 ETF 份额的套利会把主力净流入推得很高，而份额一动不动。总份额只随一级申购
赎回变化，是「真金白银进出」最接近的日频代理。所以页面上的判读规则是：

    份额增加        → 有资金申购（可能是国家队，也可能是机构/散户）
    份额不动、资金流大 → 套利或做市，不是新增资金
    份额减少、指数在涨 → 有人借上涨赎回离场

所有结论都写「疑似」：份额只能说明「有钱进来」，不能说明「谁的钱」。

## 两个数据来源，精度差一个量级

    实时快照  push2 clist  份额 = f20 总市值 ÷ f2 最新价
              与 stock/get 的 f84（总份额）逐只核对一致——510300 561.03 亿份、
              588000 1055.16 亿份、159915 569.87 亿份，相对误差 < 0.01%。
              日频主口径：一次请求覆盖全部 8 只，不逐只打接口。

    历史回补  push2his kline 份额 = 成交量(手) × 100 ÷ 换手率
              换手率只有两位有效数字，1.5% 时相对误差约 0.3%（≈1.8 亿份
              ≈ 7 亿元），只能用来建历史基线、不能用来判断单日小额申赎。
              落盘标 src="kline"，前端标「粗略」。

## 请求预算（硬约束：不许把上游打限流）

    日常   1 次/天。挂在 EOD 成功分支里，跟着 15:30 那班车走，不新增调度、
           不新增时间点、不逐只请求。
    页面   只读本地 JSON，绝不实时打上游；当天缺数据时最多补抓 3 次（落盘
           计数，跨进程共享），失败就直接显示缓存并标明。
    回补   jobs/backfill_etf_shares.py 一次性 8 次 kline，默认不跑。
"""
from __future__ import annotations

import json
import os
import time

from data_paths import DATA_DIR
from datasource import fallback, nethttp, tushare
from datasource.sectorflow import CLIST_URL, _get

# 8 只宽基，覆盖大中小盘 + 双创。选的都是同指数里份额最大的那只，
# 追加一两只不需要改代码，加一行即可（一次请求返回全部，边际成本为零）。
POOL: tuple[dict, ...] = (
    {"code": "510300", "secid": "1.510300", "name": "沪深300ETF", "mgr": "华泰柏瑞", "idx": "沪深300"},
    {"code": "510310", "secid": "1.510310", "name": "沪深300ETF", "mgr": "易方达", "idx": "沪深300"},
    {"code": "510050", "secid": "1.510050", "name": "上证50ETF", "mgr": "华夏", "idx": "上证50"},
    {"code": "563360", "secid": "1.563360", "name": "中证A500ETF", "mgr": "华泰柏瑞", "idx": "中证A500"},
    {"code": "510500", "secid": "1.510500", "name": "中证500ETF", "mgr": "南方", "idx": "中证500"},
    {"code": "512100", "secid": "1.512100", "name": "中证1000ETF", "mgr": "南方", "idx": "中证1000"},
    {"code": "159915", "secid": "0.159915", "name": "创业板ETF", "mgr": "易方达", "idx": "创业板指"},
    {"code": "588000", "secid": "1.588000", "name": "科创50ETF", "mgr": "华夏", "idx": "科创50"},
)

STORE = os.path.join(DATA_DIR, "raw", "etf_national.json")
# 二级资金流单独存一份：份额序列在这套数据源里是近似常数（3 年极差 1.18%），
# 判读申赎不可用；二级主力/超大单有真实波动，才是这张卡的主信号。
FLOW_STORE = os.path.join(DATA_DIR, "raw", "etf_flow.json")
TX_KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/kline/kline"
TX_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
FLOW_KEEP = 150               # 二级序列保留的交易日数
FIELDS = "f12,f14,f2,f3,f6,f20,f62,f66,f69,f184,f267,f124"
_ORDER = {p["code"]: i for i, p in enumerate(POOL)}
MAX_TRIES = 3                 # 同一天页面触发补抓的上限（正常永远用不到）
SCHEMA = 2

# 反推精度：f2 三位小数 + f20 整数元，561 亿份时折算成金额约 ±3 亿元。
# 单日净申购低于这个数视为噪声，不参与信号判定，但表格里照常显示。
NOISE_YUAN = 5e8
# 日 K 反推（成交量 ÷ 换手率）的相对误差上界：换手率只给两位小数，舍入半格
# 是 0.005 个百分点，所以份额相对误差 ≈ 0.005 / turn。换手率越低越不准——
# 1.5% 换手时 0.33%（510300 约 ±1.8 亿份），12% 换手时只有 0.04%。
# 实测校验（11-27 同日 日K vs 快照）：8 只偏差 -0.05%~+0.19%，4 正 4 负，
# 说明这个公式既没有系统性偏高也没有偏低，是随机的舍入误差，只能算误差带、
# 不能当成固定偏置去"校正"（校正等于把真实申赎抹平）。
REL_TURN = 0.005
DEFAULT_REL = 0.003           # 历史行没存 turn 时的兜底相对误差
# 二级资金流的判读阈值（元）。8 只宽基合计的日波动量级是 ±50 亿上下，
# 所以「大额」要设到 80 亿才不至于天天报警。
TH_CATCH = 30e8               # 逆势日「有人接」的门槛
TH_BURST = 80e8               # 单日大额进出
TH_FLOW5 = 150e8              # 5 日累计
TH_WEAK = -1.0                # 加权涨跌低于这个值算「走弱」


# ---------------------------------------------------------------- 存储

def _load() -> dict:
    try:
        with open(STORE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("days"), dict):
            d.setdefault("schema", SCHEMA)
            return d
    except Exception:  # noqa: BLE001
        pass
    return {"schema": SCHEMA, "days": {}, "last_try": {}}


def _save(d: dict) -> None:
    try:
        os.makedirs(os.path.dirname(STORE), exist_ok=True)
        tmp = STORE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        os.replace(tmp, STORE)
    except Exception:  # noqa: BLE001
        pass


def _n(v):
    try:
        f = float(v)
        return f
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 二级序列

def _load_flow() -> dict:
    try:
        with open(FLOW_STORE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("days"), dict):
            return d
    except Exception:  # noqa: BLE001
        pass
    return {"schema": 1, "days": {}}


def _save_flow(d: dict) -> None:
    try:
        days = d.get("days") or {}
        keep = sorted(days)[-FLOW_KEEP:]
        d["days"] = {k: days[k] for k in keep}
        d["schema"] = 1
        d["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        os.makedirs(os.path.dirname(FLOW_STORE), exist_ok=True)
        tmp = FLOW_STORE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        os.replace(tmp, FLOW_STORE)
    except Exception:  # noqa: BLE001
        pass


def _record_flow(day: str, rows: list[dict]) -> None:
    """把当日的二级主力/超大单并入序列。数据在同一次 clist 里，零额外请求。"""
    if not day or not rows:
        return
    st = _load_flow()
    cell = st["days"].get(day) or {}
    got = 0
    for r in rows:
        if r.get("main") is None:
            continue
        cell[r["code"]] = {"m": r.get("main"), "s": r.get("main_super")}
        got += 1
    if not got:
        return
    st["days"][day] = cell
    _save_flow(st)


# ---------------------------------------------------------------- 抓取

def _fetch() -> tuple[str, str, list[dict]]:
    """取回全部宽基 ETF：东财 clist → tushare（fund_daily + fund_share）。

    返回 (数据日期, 抓取时刻, rows)。东财被掐时 tushare 提供行情与真实份额
    （不再用市值÷价格倒推），资金流字段留空，页面按「无资金流」显示。
    """
    def _em_fetch() -> tuple[str, str, list[dict]]:
        fs = ",".join(f"i:{p['secid']}" for p in POOL)
        q = (f"?pn=1&pz={len(POOL) + 4}&po=1&np=1&fltt=2&invt=2&fid=f3"
             f"&fs={fs}&fields={FIELDS}")
        data = (_get(CLIST_URL + q, timeout=10).get("data") or {})
        diff = data.get("diff") or []
        if not diff:
            raise RuntimeError("东财 clist 未返回 ETF 行情")

        by_code = {p["code"]: p for p in POOL}
        rows: list[dict] = []
        stamps: list[int] = []
        for x in diff:
            code = str(x.get("f12") or "").strip()
            meta = by_code.get(code)
            if not meta:
                continue
            price = _n(x.get("f2"))
            mktcap = _n(x.get("f20"))
            ts = _n(x.get("f124"))
            if ts and ts > 1e9:
                stamps.append(int(ts))
            if not price or not mktcap:
                continue                       # 停牌/缺字段：先不落，免得污染份额序列
            rows.append({
                "code": code,
                "name": meta["name"],
                "mgr": meta["mgr"],
                "idx": meta["idx"],
                "price": round(price, 4),
                "chg": _n(x.get("f3")),
                "amount": _n(x.get("f6")),
                "main": _n(x.get("f62")),
                "main_pct": _n(x.get("f184")),
                "main_super": _n(x.get("f66")),
                "super_pct": _n(x.get("f69")),
                "main5": _n(x.get("f267")),
                "mktcap": mktcap,
                # 份额（份）= 总市值 ÷ 最新价。f20 本身就是「份额 × 最新价」，
                # 两个数同源自洽，所以这个除法不是估算，是还原。
                "shares": mktcap / price,
            })
        if not rows:
            raise RuntimeError("ETF 行情字段缺失（price/mktcap 全为空）")

        # 数据日期取行情时间戳（f124）的日期，而不是本地日期：周末/节假日抓到的
        # 是最近一个交易日的收盘数据，按本地日期落会造出「周六」这条假记录。
        day = time.strftime("%Y-%m-%d", time.localtime(max(stamps))) if stamps \
            else time.strftime("%Y-%m-%d")
        clock = time.strftime("%H:%M", time.localtime(max(stamps))) if stamps else "00:00"
        rows.sort(key=lambda r: _ORDER.get(r["code"], 99))
        return day, clock, rows

    def _ts_fetch() -> tuple[str, str, list[dict]]:
        """东财熔断时退 tushare：行情取 fund_daily，份额取真实 fund_share。"""
        rows: list[dict] = []
        days: list[str] = []
        for p in POOL:
            code = p["code"]
            try:
                bars = tushare.fund_daily(code, limit=2)
                shares = tushare.fund_share(code, days=2)
            except Exception:                      # noqa: BLE001  单只失败不影响整池
                continue
            if not bars:
                continue
            last = bars[-1]
            price = last.get("close") or 0
            if not price:
                continue
            days.append(last["date"])
            rows.append({
                "code": code, "name": p["name"], "mgr": p["mgr"], "idx": p["idx"],
                "price": round(float(price), 4), "chg": None,
                "amount": last.get("amount"),
                "main": None, "main_pct": None, "main_super": None,
                "super_pct": None, "main5": None,
                "mktcap": None,
                "shares": (shares[-1].get("shares") if shares else None),
            })
        if not rows:
            raise RuntimeError("tushare 未返回 ETF 行情")
        day = max(days) if days else time.strftime("%Y-%m-%d")
        rows.sort(key=lambda r: _ORDER.get(r["code"], 99))
        return day, "收盘", rows

    value, _src = fallback.first_ok("ETF份额快照", [
        fallback.Provider("eastmoney", _em_fetch,
                          available=fallback.em_available("push2.eastmoney.com", "clist")),
        fallback.Provider("tushare", _ts_fetch, available=tushare.available),
    ])
    return value


def capture(force: bool = False) -> dict:
    """抓一次并落盘。幂等：同一天已有定稿记录就直接返回，不打上游。

    draft（行情时间戳早于 15:00）的记录允许被后续调用覆盖——EOD 15:30 那班车
    偶尔会早于东财刷新收盘数据，覆盖一次就修正了，不算新增日常请求。
    """
    st = _load()
    now = time.localtime()
    lt = st.get("last_try") or {}
    day0 = time.strftime("%Y-%m-%d", now)

    if not force:
        # 当天尝试次数上限：页面接口在数据缺失时会调这里，刷新几次不能变成几次请求
        if lt.get("date") == day0 and int(lt.get("n") or 0) >= MAX_TRIES:
            raise RuntimeError(f"今日已尝试 {MAX_TRIES} 次仍无有效数据，"
                               f"停止重试（{str(lt.get('err') or '')[:60]}）")
        # 今天已经成功抓过一版定稿 → 直接返回，连请求都不发。这一层是「不增加
        # 拉取负担」的最后一道闸：EOD 与页面接口都会调 capture，没有它同日会抓两遍。
        done = lt.get("day")
        if (lt.get("date") == day0 and not lt.get("err") and done
                and (st.get("days") or {}).get(done)
                and not st["days"][done].get("draft")):
            return st

    try:
        day, clock, rows = _fetch()
    except Exception as e:  # noqa: BLE001
        n = int(lt.get("n") or 0) + 1 if lt.get("date") == day0 else 1
        st["last_try"] = {"date": day0, "n": n, "at": time.strftime("%H:%M:%S"),
                          "err": f"{type(e).__name__}: {e}"[:160]}
        _save(st)
        raise

    old = (st["days"].get(day) or {})
    if old and not force:
        # 已有定稿就跳过；draft 才覆盖
        if not old.get("draft"):
            st["last_try"] = {"date": day0, "day": day,
                              "n": int(lt.get("n") or 0) if lt.get("date") == day0 else 1,
                              "at": time.strftime("%H:%M:%S"), "err": ""}
            _save(st)
            return st

    st.setdefault("days", {})[day] = {
        "asof": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "quote_clock": clock,
        # 盘中抓到的价格/市值会随行情抖动，标 draft，等收盘后覆盖
        "draft": clock < "15:00",
        "src": "clist",
        "rows": rows,
    }
    st["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    st["last_try"] = {"date": day0, "day": day,
                      "n": int(lt.get("n") or 0) if lt.get("date") == day0 else 1,
                      "at": time.strftime("%H:%M:%S"), "err": ""}
    _save(st)
    _record_flow(day, rows)
    return st


def _tx_kline_rows(p: dict, days: int) -> list[dict]:
    """腾讯不复权日 K：date / close / volume / chg，金额按收盘价近似。

    腾讯日 K 只有 6 列（无换手率、无成交额、无涨跌幅），所以：
      · chg    用前一交易日收盘价现算；
      · amount 用 close × volume(手) × 100 近似（VWAP 与收盘通常差千分之几）；
      · turn   留空，份额/市值反推交给已有 clist 行，不编数。
    """
    sym = ("sh" if str(p.get("secid") or "").startswith("1.") else "sz") + str(p["code"])
    url = f"{TX_KLINE_URL}?param={sym},day,,,{max(2, int(days))}"
    d = nethttp.http_json(url, timeout=12, retry=0, headers=TX_UA)
    node = ((d.get("data") or {}).get(sym)) or {}
    arr = node.get("day") or node.get("qfqday") or []
    out, prev = [], None
    for r in arr:
        if len(r) < 6:
            continue
        day, close, vol = str(r[0]), _n(r[2]), _n(r[5])
        if not (day and close and vol):
            continue
        chg = round((close / prev - 1) * 100, 2) if prev else None
        out.append({"day": day, "close": close, "amount": close * vol * 100,
                    "chg": chg, "vol": vol, "turn": None, "api": "tencent"})
        prev = close
    return out


def backfill_kline(days: int = 25, pause: float = 1.2) -> dict:
    """用日 K 补历史基线（一次性，不在日常链路里），腾讯优先、东财兜底。

    东财 kline 能给出换手率，份额 = 成交量(手) × 100 ÷ 换手率(%)，但精度比实时
    快照差一个量级，所以落盘 src="kline"、页面标「粗略」，且**不覆盖**已有 clist 记录。
    腾讯日 K 没有换手率，只补价格/涨跌/成交额，份额字段留空；已有行的换手率会沿用。
    逐只请求之间留 pause，历史教训是 push2his 连发会被 TCP 层直接掐断。
    """
    from datasource.sectorflow import KLINE_URL
    st = _load()
    ok, fail = 0, []
    for p in POOL:
        krows, tx_err, em_err, ht_err = [], "", "", ""
        # ---- 主源：腾讯日 K（不碰东财 kline 熔断桶）----
        try:
            krows = _tx_kline_rows(p, days)
            if not krows:
                raise RuntimeError("腾讯日K为空")
        except Exception as e:  # noqa: BLE001
            tx_err = f"腾讯 {type(e).__name__}"
            krows = []

        # ---- 兜底：东财，只有腾讯取不到时才发请求 ----
        if not krows:
            try:
                q = (f"?secid={p['secid']}&klt=101&fqt=0&lmt={max(2, int(days))}&end=20500101"
                     "&fields1=f1,f2,f3,f4,f5,f6"
                     "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61")
                data = (_get(KLINE_URL + q, timeout=12).get("data") or {})
                for line in (data.get("klines") or []):
                    f = line.split(",")
                    if len(f) < 11:
                        continue
                    krows.append({"day": f[0], "close": _n(f[2]), "amount": _n(f[6]),
                                  "chg": _n(f[8]), "vol": _n(f[5]), "turn": _n(f[10]),
                                  "api": "eastmoney"})
                if not krows:
                    raise RuntimeError("东财日K为空")
            except Exception as e:  # noqa: BLE001
                em_err = f"东财 {type(e).__name__}"
                krows = []

        # ---- 兜底 2：同花顺 ETF 前复权日 K（腾讯与东财都失败时）----
        if not krows:
            try:
                from datasource import hithink
                if hithink.available():
                    sym = ("sh" if str(p.get("secid") or "").startswith("1.") else "sz") + str(p["code"])
                    bars = hithink.etf_bars(sym, limit=max(2, int(days)))
                    prev_c = None
                    for b in bars:
                        c = _n(b.get("close"))
                        v = _n(b.get("volume"))
                        if not (b.get("date") and c and v):
                            continue
                        chg = round((c / prev_c - 1) * 100, 2) if prev_c else None
                        krows.append({"day": b["date"], "close": c,
                                      "amount": _n(b.get("amount")) or (c * v * 100),
                                      "chg": chg, "vol": v, "turn": None, "api": "hithink"})
                        prev_c = c
            except Exception as e:  # noqa: BLE001
                ht_err = f"同花顺 {type(e).__name__}"
        if not krows:
            errs = "; ".join(x for x in (tx_err, em_err, ht_err) if x) or "无数据"
            fail.append(f"{p['code']}: {errs}")
            time.sleep(pause * 2)
            continue

        for r in krows:
            day, close, amount, chg, vol = (r["day"], r["close"], r["amount"],
                                            r["chg"], r["vol"])
            if not (day and close and vol):
                continue
            day_d = st["days"].get(day) or {"asof": None, "src": "kline", "rows": []}
            if day_d.get("src") == "clist":
                continue                          # 实时快照优先，绝不覆盖
            rows = {x["code"]: x for x in (day_d.get("rows") or [])}
            old = rows.get(p["code"]) or {}
            # 腾讯日K没有换手率；老行若已有东财换手率就沿用，不编数
            turn = r.get("turn") or _n(old.get("turn"))
            shares = vol * 100 / (turn / 100) if turn else None
            rows[p["code"]] = {
                "code": p["code"], "name": p["name"], "mgr": p["mgr"], "idx": p["idx"],
                "price": close, "chg": chg, "amount": amount,
                "main": None, "main_pct": None,
                # 规模必须是「反推份额 × 收盘价」；写成 成交量 × 价格 那是成交额，
                # 会把加权涨跌幅的权重整个搞错（差两个数量级）。
                "shares": shares,
                "mktcap": shares * close if shares else None,
                # 换手率本身要留下：它是这条份额的误差来源，summary() 靠它算
                # 误差带（0.005/turn），不存就没法判断某个读数是不是噪声。
                "turn": turn,
                "api": r.get("api"),
            }
            day_d["rows"] = sorted(rows.values(), key=lambda r: _ORDER.get(r["code"], 99))
            day_d.setdefault("draft", False)
            st["days"][day] = day_d
        ok += 1
        time.sleep(pause)
    st["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    st["backfill"] = {"at": st["updated_at"], "days": days, "ok": ok, "fail": fail}
    _save(st)
    return {"ok": ok, "fail": fail, "days": len(st["days"])}


# ---------------------------------------------------------------- 派生

def _signals(flow, flow5, chg_w, series) -> list[dict]:
    """二级资金流判读。全部输出「疑似」，且刻意把「承接」和「追涨」分开。

    份额口径在这里被弃用：这套数据源的 ETF 总份额三年极差只有 1.18%，任何
    申购赎回都被压成 0.1% 的噪声，用它下结论等于编数。二级净额（f62）在
    同一份数据里波动正常（单日 -67 亿到 +51 亿），才是可用信号。
    """
    out: list[dict] = []
    pos_streak = neg_streak = 0
    for s in reversed(series):
        if (s.get("flow") or 0) > 0:
            pos_streak += 1
        else:
            break
    for s in reversed(series):
        if (s.get("flow") or 0) < 0:
            neg_streak += 1
        else:
            break

    if flow is not None and chg_w is not None:
        if chg_w <= TH_WEAK and flow >= TH_CATCH:
            out.append({"kind": "承接", "level": "warn",
                        "text": f"宽基加权 {chg_w:.2f}% 走弱，二级主力却净流入 "
                                f"+{flow / 1e8:.0f} 亿，疑似逆势承接"})
        if chg_w >= 1.0 and flow <= -TH_CATCH:
            out.append({"kind": "撤退", "level": "warn",
                        "text": f"宽基加权 +{chg_w:.2f}% 上涨，二级主力净流出 "
                                f"{flow / 1e8:.0f} 亿，疑似借涨减仓"})
        if chg_w >= 3.0 and flow >= TH_CATCH:
            out.append({"kind": "追涨", "level": "calm",
                        "text": f"大涨 {chg_w:.2f}% 伴随二级净流入 +{flow / 1e8:.0f} 亿，"
                                f"属追涨特征，不是护盘（护盘发生在下跌日）"})
        if chg_w <= 3.0 and flow >= TH_BURST and chg_w > TH_WEAK:
            out.append({"kind": "放量", "level": "warn",
                        "text": f"二级主力净流入 +{flow / 1e8:.0f} 亿，量级偏大"})
    if flow5 is not None and flow5 >= TH_FLOW5 and pos_streak >= 2:
        out.append({"kind": "流入", "level": "warn",
                    "text": f"近 5 日累计 +{flow5 / 1e8:.0f} 亿、连续 {pos_streak} 日净流入"})
    if flow5 is not None and flow5 <= -TH_FLOW5:
        out.append({"kind": "流出", "level": "warn",
                    "text": f"近 5 日累计 {flow5 / 1e8:.0f} 亿，二级持续净流出"})
    if not out:
        out.append({"kind": "平静", "level": "calm",
                    "text": "二级资金平淡，未见大额进出"})
    return out


def _rel_err(row: dict | None) -> float:
    """该行份额的相对误差上界（0 表示精确）。

    clist 是 f20/f2 的精确还原（与 f84 核对误差 0.000%），记 0；kline 是
    成交量 ÷ 换手率，受换手率两位小数舍入影响，相对误差上界 0.005/turn。
    """
    if not row or row.get("src") != "kline":
        return 0.0
    t = _n(row.get("turn"))
    return (REL_TURN / t) if t else DEFAULT_REL


def summary(lookback: int = 30) -> dict:
    """读本地记录，算出每只与合计的净申购、以及信号。全程不打上游。"""
    st = _load()
    days: dict = st.get("days") or {}
    dates = sorted(d for d in days if (days[d].get("rows")))
    if not dates:
        return {"date": None, "asof": None, "stale": True, "days": 0, "rows": [],
                "totals": {}, "signals": [], "series": [], "note": "尚无数据"}

    # 按代码拉成序列，顺带记下该日来源（clist 精确 / kline 粗略）
    per: dict[str, list[dict]] = {}
    for d in dates:
        src = days[d].get("src") or "clist"
        for r in days[d]["rows"]:
            x = dict(r)
            x["date"] = d
            x["src"] = x.get("src") or src
            per.setdefault(x["code"], []).append(x)

    last_date = dates[-1]
    prev_date = dates[-2] if len(dates) > 1 else None
    rows_out: list[dict] = []
    tot = {"net": 0.0, "net5": 0.0, "net20": 0.0, "mktcap": 0.0,
           "shares": 0.0, "d_shares": 0.0, "main": 0.0, "cap_w": 0.0,
           "err": 0.0, "err5": 0.0, "err20": 0.0,
           "main5": 0.0, "super": 0.0}
    have5 = have20 = have1 = have5m = 0

    for p in POOL:
        seq = per.get(p["code"]) or []
        if not seq or seq[-1]["date"] != last_date:
            continue
        cur = seq[-1]
        prev = seq[-2] if len(seq) >= 2 else None
        price = cur.get("price") or 0
        shares = cur.get("shares")
        d_shares = (shares - prev["shares"]) if (prev and shares and prev.get("shares")) else None
        net = d_shares * price if d_shares is not None else None
        # 误差带：两端份额误差相加。全是 clist 时 err=0（差是真差）；只要有一端
        # 是日 K 反推，err 就可能与 net 同量级 —— 这时读数不能拿来下结论。
        err = None
        if net is not None:
            rel = _rel_err(cur) + _rel_err(prev)
            err = abs(shares) * rel * price if rel else 0.0
        # 净申购用「份额差 × 当日价」，不用规模差：规模差里混着净值涨跌，
        # 4.16 元的 ETF 涨 5% 就多出 100 多亿「假流入」。
        def _cum(k: int):
            """近 k 日累计净申购，连同它的误差带一起返回。

            5/20 日也是「两端份额相减」，误差带和单日同一个公式——只是基数
            更大、看起来更像真信号，所以更要说清它是多少。
            """
            if len(seq) < k + 1:
                return None, None
            base = seq[-(k + 1)]
            b = base.get("shares")
            if not (b and shares):
                return None, None
            rel = _rel_err(cur) + _rel_err(base)
            return (shares - b) * price, (abs(shares) * rel * price if rel else 0.0)
        (net5, err5), (net20, err20) = _cum(5), _cum(20)
        if net5 is not None:
            have5 += 1
            tot["net5"] += net5
            tot["err5"] += err5 or 0.0
        if net20 is not None:
            have20 += 1
            tot["net20"] += net20
            tot["err20"] += err20 or 0.0
        if net is not None:
            have1 += 1
            tot["net"] += net
            tot["d_shares"] += d_shares
            tot["err"] += err or 0.0
        tot["mktcap"] += cur.get("mktcap") or 0
        tot["shares"] += shares or 0
        tot["main"] += cur.get("main") or 0
        tot["super"] += cur.get("main_super") or 0
        if cur.get("main5") is not None:
            tot["main5"] += cur["main5"]
            have5m += 1
        if cur.get("chg") is not None:
            tot["cap_w"] += cur["chg"] * (cur.get("mktcap") or 0)
        rows_out.append({
            "code": p["code"], "name": p["name"], "mgr": p["mgr"], "idx": p["idx"],
            "price": cur.get("price"), "chg": cur.get("chg"),
            "main": cur.get("main"), "main_pct": cur.get("main_pct"),
            "super": cur.get("main_super"), "super_pct": cur.get("super_pct"),
            "flow": cur.get("main"), "flow5": cur.get("main5"),
            "amount": cur.get("amount"),
            "mktcap": cur.get("mktcap"), "shares": shares,
            "d_shares": d_shares, "net": net, "net5": net5, "net20": net20,
            "err5": err5, "err20": err20,
            "noise5": bool(err5 is not None and net5 is not None and abs(net5) <= err5),
            "noise20": bool(err20 is not None and net20 is not None and abs(net20) <= err20),
            # 任一端点来自日 K 反推就标粗略，前端加「≈」
            "approx": bool(cur.get("src") == "kline" or (prev and prev.get("src") == "kline")),
            # 误差带（元）与「读数被误差淹没」标记：后端判一次，前端就不必各自
            # 猜阈值。noise=true 时这个 net 不能当作申购/赎回读。
            "err": err,
            "noise": bool(err is not None and net is not None and abs(net) <= err),
            "hist_days": len(seq),
        })

    chg_w = (tot["cap_w"] / tot["mktcap"]) if tot["mktcap"] else None

    # 精确快照（clist）占多少天：决定这张卡现在到底能不能读。只有 1 天精确值时，
    # 任何跨口径的份额差都被误差带盖住，页面要能说清这一点而不是让人以为是 0。
    exact_days = sum(1 for d in dates if (days[d].get("src") or "clist") == "clist")

    # 合计序列：用二级资金流（同一份数据里唯一有真实波动的一列）。
    # 份额差不再成图 —— 这套数据源份额近似常数，画出来是一条零线，会误导。
    fs = _load_flow()
    fl = fs.get("days") or {}
    fl_dates = sorted(fl)

    def _day_chg(day_d: dict | None):
        if not day_d:
            return None
        cap = mcap = 0.0
        for r in day_d.get("rows") or []:
            if r.get("chg") is not None and r.get("mktcap"):
                cap += r["chg"] * r["mktcap"]
                mcap += r["mktcap"]
        return round(cap / mcap, 2) if mcap else None

    series: list[dict] = []
    for d in fl_dates[-lookback:]:
        cell = fl.get(d) or {}
        m = [v.get("m") for v in cell.values() if v.get("m") is not None]
        s = [v.get("s") for v in cell.values() if v.get("s") is not None]
        if not m:
            continue
        series.append({"date": d, "flow": sum(m), "super": sum(s) if s else None,
                       "chg": _day_chg(days.get(d))})

    sigs = _signals(tot["main"] if rows_out else None,
                    tot["main5"] if (rows_out and have5m == len(rows_out)) else None,
                    chg_w, series)

    return {
        "date": last_date,
        "asof": days[last_date].get("asof"),
        "quote_clock": days[last_date].get("quote_clock"),
        "draft": bool(days[last_date].get("draft")),
        "src": days[last_date].get("src") or "clist",
        "stale": False,
        "days": len(dates),
        "flow_days": len(fl_dates),
        "exact_days": exact_days,
        # 5 日/20 日要几个交易日才可信，先告诉前端，免得「—」被当成 0
        "need5": max(0, 6 - len(dates)),
        "need20": max(0, 21 - len(dates)),
        "rows": rows_out,
        "totals": {
            # 主信号：二级主力净额（f62）与其 5 日累计（f267）
            "flow": tot["main"] if rows_out else None,
            "flow5": tot["main5"] if (rows_out and have5m == len(rows_out)) else None,
            "super": tot["super"] if rows_out else None,
            "chg_w": chg_w,
            "mktcap": tot["mktcap"], "shares": tot["shares"],
            "count": len(rows_out),
            # 份额口径保留但降级：这套数据源的份额不反映申赎，仅供参考
            "net": tot["net"] if have1 else None,
            "d_shares": tot["d_shares"] if have1 else None,
            "err": tot["err"] if have1 else None,
            "noise": bool(have1 and abs(tot["net"]) <= tot["err"]),
            "net5": tot["net5"] if have5 else None,
            "net20": tot["net20"] if have20 else None,
            "err5": tot["err5"] if have5 else None,
            "err20": tot["err20"] if have20 else None,
            "noise5": bool(have5 and abs(tot["net5"]) <= tot["err5"]),
            "noise20": bool(have20 and abs(tot["net20"]) <= tot["err20"]),
        },
        "signals": sigs,
        "series": series,
        "note": "",
    }


def ensure_today() -> dict:
    """页面接口入口：优先用本地记录，只在「确实该有新数据」时才补抓一次。

    判断「该有新数据」用的是时间窗而不是文件年龄，因为份额是日频：工作日
    15:05 之前、周末、以及已有当天记录时，一律不碰上游。节假日会多抓一次，
    由 capture 内部的 MAX_TRIES 兜住，最多 3 次。
    """
    try:
        st = summary()
    except Exception:  # noqa: BLE001
        st = {"date": None, "note": "本地记录读取失败"}
    now = time.localtime()
    today = time.strftime("%Y-%m-%d", now)
    clock = time.strftime("%H:%M", now)
    settled = bool(st.get("date")) and (
        st["date"] >= today          # 已有今天（或未来）的记录
        or now.tm_wday >= 5          # 周末：最近交易日的数据就是全部
        or clock < "15:05")          # 今天还没收盘
    if settled and not st.get("draft"):
        return st
    try:
        capture()
    except Exception as e:  # noqa: BLE001
        cur = st if st.get("date") else summary()
        cur["stale"] = True
        cur["note"] = (f"上游取数失败，显示 {cur.get('date') or '—'} 的快照："
                       f"{type(e).__name__}")
        return cur
    return summary()
