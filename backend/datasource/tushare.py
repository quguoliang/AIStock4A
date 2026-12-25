"""Tushare Pro 数据源（付费档 5000+ 积分实测全通）

定位：不是「换主源」，而是东财被限流时的**统一第三级兜底**。
    盘中：腾讯（免费实时）→ 东财（口径最全）→ tushare（盘后口径）
    EOD ：东财 → tushare → 腾讯/缓存
本模块是 tushare 访问的全站唯一实现：
    · token 读配置页密钥文件（优先）/ 环境变量 / .env，绝不打印、绝不入 Git
    · HTTP 走直连 opener（实测本机代理对 api.tushare.pro 返回 403）
    · 全局滑动窗口限流（TUSHARE_RPM，默认 180 次/分钟）
    · 原始响应统一转成 list[dict]（fields × items 拉平）
    · 每个业务域的字段映射只写一次，供 sectorflow/evidence/engine_m5/etfwatch 共用

接口权限实测（2026-12-03，5000 分档）：
    daily / adj_factor / moneyflow / moneyflow_ind_dc / moneyflow_ind_ths /
    sw_daily / dc_index / dc_member / limit_list_d / stk_mins / rt_min /
    rt_tick / fund_daily / fund_share 均返回正常数据；rt_k 无权限（需单独开通）。
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta
from typing import Any

from datasource import nethttp
from datasource.base import DataSource, normalize_nodes
from datasource.fallback import RateLimiter

API_URL = "https://api.tushare.pro"
DEFAULT_TIMEOUT = 15
DEFAULT_RPM = 180

_CACHE: dict[str, tuple[float, Any]] = {}
_MEM: dict[str, Any] = {"token": None, "client": None}


class TushareError(RuntimeError):
    """Tushare 接口返回错误（code != 0）。"""

    def __init__(self, api: str, code: Any, msg: str):
        self.api, self.code = api, code
        super().__init__(f"Tushare {api} 失败 code={code}: {msg}")


def _secret_file_token() -> str:
    """读配置页写入的 .secrets/tushare.json（跟随 DATA_DIR）；每次重读，保存即生效。"""
    try:
        from data_paths import DATA_DIR
        data_dir = DATA_DIR
    except Exception:                       # 独立脚本可能未把 backend 加入 sys.path
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        raw = (os.environ.get("ASTOCK_DATA_DIR") or "").strip()
        data_dir = raw if os.path.isabs(raw) else os.path.join(root, raw or "data")
    try:
        with open(os.path.join(data_dir, ".secrets", "tushare.json"), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return ""
    return str(d.get("token") or "").strip() if isinstance(d, dict) else ""


def _token() -> str:
    """按「密钥文件 → 环境变量 → 内存缓存 → .env」取 token；只返回字符串，不记录来源细节。"""
    # 配置页写入的文件优先：每次重读，保存即生效；无文件才走历史链路。
    file_tok = _secret_file_token()
    if file_tok:
        return file_tok
    tok = (os.environ.get("TUSHARE_TOKEN") or "").strip()
    if tok:
        return tok
    if _MEM["token"] is not None:
        return _MEM["token"]
    # 任务可能从 backend/ 或仓库根启动，两处 .env 都找一遍
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for path in (os.path.join(os.getcwd(), ".env"),
                 os.path.join(here, ".env"),
                 os.path.join(os.path.dirname(here), ".env")):
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    m = re.match(r"\s*TUSHARE_TOKEN\s*=\s*['\"]?([^'\"\n#]+)", line)
                    if m:
                        _MEM["token"] = m.group(1).strip()
                        return _MEM["token"]
        except OSError:
            continue
    _MEM["token"] = ""
    return ""


def _cached(key: str, ttl: float, maker):
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = maker()
    if val is not None and val not in ({}, []):
        _CACHE[key] = (time.time(), val)
    return val


class TushareClient:
    """低层 HTTP 客户端：直连 + 限流 + 字段拉平 + 统一异常。"""

    def __init__(self, timeout: int = DEFAULT_TIMEOUT, rpm: int | None = None):
        self.timeout = timeout
        # 实测插件宿主注入的代理会让 api.tushare.pro 返回 403，必须直连
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._limiter = RateLimiter(int(rpm or os.environ.get("TUSHARE_RPM") or DEFAULT_RPM))

    def call(self, api: str, params: dict | None = None, fields: str = "") -> list[dict]:
        # 接口级冷却：tushare 的频次限制是按接口分别计的（实测 stk_mins 仅
        # 1 次/小时），撞到频次错误后本地静默 1 小时，不再重复消耗付费额度。
        cool = _CACHE.get("cooldown:" + api)
        if cool and time.time() < cool[0]:
            raise TushareError(api, "COOLDOWN", f"接口频次冷却中，剩余 {int(cool[0] - time.time())}s")
        tok = _token()
        if not tok:
            raise TushareError(api, "NO_TOKEN", "未配置 TUSHARE_TOKEN（环境变量或仓库根 .env）")
        body = json.dumps({"api_name": api, "token": tok,
                           "params": params or {}, "fields": fields},
                          ensure_ascii=False).encode("utf-8")
        self._limiter.wait()
        req = urllib.request.Request(API_URL, data=body,
                                     headers={"Content-Type": "application/json"})
        with self._opener.open(req, timeout=self.timeout) as r:
            d = json.loads(r.read().decode("utf-8", "ignore"))
        code = d.get("code")
        if code != 0:
            msg = str(d.get("msg") or "").replace(tok, "***")[:200]
            if str(code) in ("40203", "40204") or "频次" in msg or "频率超限" in msg:
                _CACHE["cooldown:" + api] = (time.time() + 3600.0, True)
            raise TushareError(api, code, msg)
        data = d.get("data") or {}
        names = data.get("fields") or []
        return [dict(zip(names, row)) for row in (data.get("items") or [])]


def client() -> TushareClient:
    if _MEM["client"] is None:
        _MEM["client"] = TushareClient()
    return _MEM["client"]


def available() -> bool:
    """token 配了才把 tushare 挂进回落链，避免无凭据时白跑一次。"""
    return bool(_token())


def call(api: str, params: dict | None = None, fields: str = "") -> list[dict]:
    return client().call(api, params, fields)


# ---------------------------------------------------------------- 通用工具

def _d8(day: str | datetime | None) -> str:
    if day is None:
        return datetime.now().strftime("%Y%m%d")
    if isinstance(day, datetime):
        return day.strftime("%Y%m%d")
    return str(day).replace("-", "")[:8]


def _day_str(day: str) -> str:
    s = _d8(day)
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def ts_to_code(ts_code: str) -> str:
    """600111.SH → sh600111；920564.BJ → bj920564。"""
    s = str(ts_code or "").strip().upper()
    if "." in s:
        num, mkt = s.split(".", 1)
        return {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(mkt, mkt.lower()) + num
    return s.lower()


def code_to_ts(code: str) -> str:
    """sh600111 → 600111.SH。"""
    s = str(code or "").strip().lower()
    if len(s) >= 8 and s[:2] in ("sh", "sz", "bj"):
        return s[2:] + "." + s[:2].upper()
    # 纯 6 位代码（ETF 池、工具脚本常见写法）：按交易所号段补后缀
    if len(s) == 6 and s.isdigit():
        mkt = "SH" if s[0] in "56" else ("SZ" if s[0] in "013" else "BJ")
        return s + "." + mkt
    return s.upper()


def _start_date(days: int) -> str:
    """按自然日多留 60% 余量，确保拿够 days 个交易日。"""
    return (datetime.now() - timedelta(days=int(days * 1.7) + 20)).strftime("%Y%m%d")


def _bars(rows: list[dict], date_key: str = "trade_date") -> list[dict]:
    """tushare 行 → 标准 bar（date/open/high/low/close/volume/amount）。"""
    out = []
    for r in rows or []:
        d = r.get(date_key)
        if not d:
            continue
        out.append({
            "date": _day_str(d),
            "open": r.get("open"), "high": r.get("high"),
            "low": r.get("low"), "close": r.get("close"),
            "volume": r.get("vol"), "amount": r.get("amount"),
        })
    return normalize_nodes(out)


# ---------------------------------------------------------------- 个股

def stock_bars(code: str, limit: int = 420, end: str | None = None,
               fq: str = "qfq") -> list[dict]:
    """个股日 K。qfq/hfq 用 daily × adj_factor 现算（pro_bar 不在 HTTP API 里）。"""
    ts = code_to_ts(code)
    end_d = _d8(end)
    start = _start_date(limit)
    rows = call("daily", {"ts_code": ts, "start_date": start, "end_date": end_d})
    if not rows:
        return []
    rows.sort(key=lambda r: str(r.get("trade_date") or ""))
    rows = rows[-int(limit):]
    if (fq or "").lower() in ("qfq", "hfq"):
        try:
            adj = call("adj_factor", {"ts_code": ts, "start_date": start, "end_date": end_d})
            amap = {str(r.get("trade_date")): float(r.get("adj_factor") or 1)
                    for r in adj}
            if amap:
                cur = amap.get(str(rows[-1].get("trade_date"))) or 1.0
                mode = (fq or "").lower()
                for r in rows:
                    factor = amap.get(str(r.get("trade_date"))) or 1.0
                    rel = (factor / cur) if mode == "qfq" else (factor / cur)
                    for k in ("open", "high", "low", "close"):
                        if r.get(k) is not None:
                            r[k] = round(float(r[k]) * rel, 4)
        except Exception:                          # noqa: BLE001  复权失败就退不复权
            pass
    return _bars(rows)


def m5_bars(code: str, day: str, limit: int = 100) -> tuple[list[dict], float | None]:
    """5min K → (engine_m5 的 bars, 昨收)。freq 必须大写 "5MIN"（实测）。

    注意：5000 分档实测 stk_mins 的频次是 **1 次/小时**，只适合单只股票的
    最后兜底（腾讯/东财都挂时），不能做全池批量；频次命中后 call() 会自动
    冷却 1 小时，不在同一小时里反复浪费调用。
    """
    ts = code_to_ts(code)
    d = _day_str(day)
    rows = call("stk_mins", {"ts_code": ts, "freq": "5MIN",
                             "start_date": f"{d} 09:00:00",
                             "end_date": f"{d} 15:00:00"})
    bars = []
    for r in rows:
        t = str(r.get("trade_time") or "")
        if len(t) < 16:
            continue
        bars.append({"time": t[11:16], "o": r.get("open"), "c": r.get("close"),
                     "h": r.get("high"), "l": r.get("low"),
                     "v": r.get("vol") or 0.0, "a": r.get("amount")})
    bars = [b for b in bars if all(b.get(k) is not None for k in ("o", "c", "h", "l"))]
    bars.sort(key=lambda b: b["time"])
    if not bars:
        raise RuntimeError(f"tushare stk_mins 无 {d} 数据")
    prev = None
    try:
        dt = datetime.strptime(d, "%Y-%m-%d") - timedelta(days=1)
        hist = call("daily", {"ts_code": ts, "start_date": _d8(dt),
                              "end_date": _d8(dt)})
        if hist:
            prev = hist[-1].get("close")
    except Exception:                              # noqa: BLE001
        pass
    return bars[:int(limit)], prev


def stock_moneyflow(code: str, days: int = 5) -> dict:
    """近 N 日个股资金流 → evidence.fund_flow 的结构。"""
    ts = code_to_ts(code)
    rows = call("moneyflow", {"ts_code": ts, "start_date": _start_date(days),
                              "end_date": _d8(None)})
    rows.sort(key=lambda r: str(r.get("trade_date") or ""))
    rows = rows[-int(days):]
    out = []
    for r in rows:
        # moneyflow 里只有买/卖额（万元），净额需自行相减；单位与东财口径一致
        # tushare 金额单位是万元，东财 fflow 是元；统一乘 1e4 保持下游口径一致
        net = lambda k: round(((r.get(f"buy_{k}_amount") or 0) -
                               (r.get(f"sell_{k}_amount") or 0)) * 1e4, 2)
        main = r.get("net_mf_amount")
        out.append({"date": _day_str(r.get("trade_date")),
                    "main": round(main * 1e4, 2) if main is not None else None,
                    "small": net("sm"), "mid": net("md"),
                    "big": net("lg"), "super": net("elg")})
    out = [x for x in out if x.get("main") is not None]
    if not out:
        return {}
    last = out[-1]
    return {"date": last["date"], "main_net": last["main"],
            "small_net": last.get("small"), "mid_net": last.get("mid"),
            "big_net": last.get("big"), "super_net": last.get("super"),
            "main_net_5d": sum((x["main"] or 0) for x in out), "rows": out,
            "source": "tushare"}


def zt_pool(day: str) -> dict[str, dict]:
    """涨停池 → evidence.zt_pool 的 code → {name,lbc,fbt,lbt,zbc,fund,hybk,days,ct}。"""
    rows = call("limit_list_d", {"trade_date": _d8(day)})
    out: dict[str, dict] = {}
    for r in rows:
        code = ts_to_code(r.get("ts_code"))
        if not code:
            continue
        stat = str(r.get("up_stat") or "").split("/")
        out[code] = {
            "name": r.get("name"), "lbc": r.get("limit_times"),
            "fbt": r.get("first_time"), "lbt": r.get("last_time"),
            "zbc": r.get("open_times"), "fund": r.get("fd_amount"),
            "hybk": r.get("industry"),
            "days": int(stat[0]) if len(stat) == 2 and stat[0].isdigit() else None,
            "ct": int(stat[1]) if len(stat) == 2 and stat[1].isdigit() else None,
            "source": "tushare",
        }
    return out


# ---------------------------------------------------------------- 板块

def sector_ranking(day: str | None = None) -> list[dict]:
    """东财口径板块资金流排行 → sectorflow 的行结构（含四档拆分）。

    moneyflow_ind_dc 是盘后接口：今天没出数时向前回溯最多 7 个自然日，
    拿到最近一个交易日的数据（行内 asof 标明真实日期，前端口径可追溯）。
    """
    def once(d8: str) -> list[dict]:
        rows = call("moneyflow_ind_dc", {"trade_date": d8})
        out = []
        for r in rows:
            # 只取「行业」496 个，与东财 m:90+t:2 一致；概念/地域不进 TOP10
            if str(r.get("content_type") or "") != "行业":
                continue
            bk = str(r.get("ts_code") or "").upper().replace(".DC", "")
            if not bk.startswith("BK"):
                continue
            out.append({
                "bk": bk, "name": r.get("name"), "src": "tushare",
                "chg": r.get("pct_change"), "main": r.get("net_amount"),
                "main_pct": r.get("net_amount_rate"),
                "super": r.get("buy_elg_amount"), "big": r.get("buy_lg_amount"),
                "mid": r.get("buy_md_amount"), "small": r.get("buy_sm_amount"),
                "super_pct": r.get("buy_elg_amount_rate"),
                "asof": _day_str(r.get("trade_date")),
            })
        return out

    base = datetime.strptime(_d8(day), "%Y%m%d")
    for back in range(8):
        d8 = (base - timedelta(days=back)).strftime("%Y%m%d")
        rows = once(d8)
        if rows:
            return rows
    return []


def sector_flow_history(bk: str, days: int = 30) -> list[dict]:
    """单板块逐日资金流 → sectorflow.history 的 days[] 结构。"""
    ts = str(bk).upper().replace(".DC", "") + ".DC"
    rows = call("moneyflow_ind_dc", {"ts_code": ts,
                                     "start_date": _start_date(days),
                                     "end_date": _d8(None)})
    rows.sort(key=lambda r: str(r.get("trade_date") or ""))
    out = []
    for r in rows[-int(days):]:
        out.append({
            "date": _day_str(r.get("trade_date")),
            "main": r.get("net_amount"), "main_pct": r.get("net_amount_rate"),
            "small": r.get("buy_sm_amount"), "mid": r.get("buy_md_amount"),
            "big": r.get("buy_lg_amount"), "super": r.get("buy_elg_amount"),
            "super_pct": r.get("buy_elg_amount_rate"),
            "close": r.get("close"), "chg": r.get("pct_change"),
        })
    return out


def sector_members(bk: str, day: str | None = None) -> list[dict]:
    """东财 BK 成分股 + 当日行情/资金 → /api/market/flow/sector 的 members[]。

    东财 clist 被限流时的备源。三次请求拿全：
      dc_member(ts_code=BKxxxx.DC, trade_date=...)  → 成分股名单
      daily(trade_date=...)                        → 收盘价 / 涨跌幅 / 成交额
      moneyflow(trade_date=...)                    → 主力净额

    注意 dc_member 必须同时传 ts_code 与 trade_date：只传 ts_code 会返回
    8000 行全量成分（实测），只传 index_code 则过滤完全失效。
    单位：Tushare moneyflow 金额为万元、daily.amount 为千元；对外统一成
    东财口径（main 为元、main_pct 为百分数）。
    """
    bk = str(bk or "").upper().replace(".DC", "")
    if not bk.startswith("BK"):
        return []
    ts = bk + ".DC"
    base = datetime.strptime(_d8(day), "%Y%m%d")
    rows: list[dict] = []
    asof = ""
    for back in range(7):
        d8 = (base - timedelta(days=back)).strftime("%Y%m%d")
        try:
            rows = call("dc_member", {"ts_code": ts, "trade_date": d8})
        except Exception:  # noqa: BLE001 - 单日无数据继续向前找
            continue
        if rows:
            asof = d8
            break
    if not rows:
        return []

    quotes, flows = {}, {}
    try:
        for r in call("daily", {"trade_date": asof}):
            quotes[str(r.get("ts_code") or "").upper()] = r
    except Exception:  # noqa: BLE001 - 行情缺列时退化为无价格，不阻断名单
        pass
    try:
        for r in call("moneyflow", {"trade_date": asof}):
            flows[str(r.get("ts_code") or "").upper()] = r
    except Exception:  # noqa: BLE001
        pass

    out = []
    for r in rows:
        ts_code = str(r.get("con_code") or "").upper()
        code = ts_to_code(ts_code)
        if not code:
            continue
        q, f = quotes.get(ts_code) or {}, flows.get(ts_code) or {}
        main_w = f.get("net_mf_amount")
        amount_k = q.get("amount")
        # 万元→元 乘 1e4；千元→元 乘 1e3，故比值系数为 10，再转百分数即 1000
        out.append({
            "code": code,
            "name": r.get("name"),
            "price": q.get("close"),
            "chg": q.get("pct_chg"),
            "main": round(main_w * 1e4, 2) if main_w is not None else None,
            "main_pct": (round(main_w / amount_k * 1000, 2)
                         if main_w is not None and amount_k else None),
        })
    return out


def _bk_name_map() -> dict[str, str]:
    """BK 代码 → 东财行业名（dc_index 5000 行，按天缓存）。"""
    def maker() -> dict[str, str]:
        rows = call("dc_index", {})
        return {str(r.get("ts_code") or "").upper(): str(r.get("name") or "")
                for r in rows if r.get("ts_code") and r.get("name")}
    return _cached("tushare:bkname", 86400.0, maker)


def _local_sectors() -> list[dict]:
    def maker() -> list[dict]:
        from data_paths import DATA_DIR
        path = os.path.join(DATA_DIR, "snapshot", "sectors.json")
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, list) else (d.get("items") or [])
        except OSError:
            return []
    return _cached("tushare:localsectors", 86400.0, maker)


def sector_index_bars(bk: str, limit: int = 500) -> list[dict]:
    """东财板块同源备份。dc_daily 的股换算为东财 K 线的手，金额仍为元。"""
    bk = str(bk or "").upper().removesuffix(".DC")
    if not re.fullmatch(r"BK[0-9]+", bk) or limit < 1:
        return []
    symbol = bk + ".DC"
    rows = call("dc_daily", {"ts_code": symbol, "start_date": _start_date(limit),
                              "end_date": _d8(None)})
    if not rows or any(row.get("ts_code") != symbol for row in rows):
        return []
    bars = _bars(rows)
    for bar in bars:
        bar["volume"] /= 100
    return bars[-limit:]


# ---------------------------------------------------------------- ETF

def fund_daily(code: str, limit: int = 300) -> list[dict]:
    ts = code_to_ts(code)
    rows = call("fund_daily", {"ts_code": ts, "start_date": _start_date(limit),
                               "end_date": _d8(None)})
    rows.sort(key=lambda r: str(r.get("trade_date") or ""))
    return _bars(rows[-int(limit):])


def fund_share(code: str, days: int = 10) -> list[dict]:
    ts = code_to_ts(code)
    rows = call("fund_share", {"ts_code": ts, "start_date": _start_date(days),
                               "end_date": _d8(None)})
    rows.sort(key=lambda r: str(r.get("trade_date") or ""))
    return [{"date": _day_str(r.get("trade_date")),
             "shares": r.get("fd_share"), "type": r.get("fund_type")}
            for r in rows[-int(days):]]


# ---------------------------------------------------------------- DataSource 接口

class TushareSource(DataSource):
    """实现统一 DataSource：EOD 可 DATA_SOURCE=tushare 整体切换。"""

    name = "tushare"

    def __init__(self, token: str | None = None, verbose: bool = False):
        if token:
            os.environ["TUSHARE_TOKEN"] = token
        self.verbose = verbose

    def fetch_kline(self, codes, limit: int = 500, end: str | None = None,
                    period: str = "day", fq: str = "qfq") -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for code in dict.fromkeys(codes or []):
            try:
                bars = stock_bars(code, limit=limit, end=end, fq=fq)
                if bars:
                    out[code] = bars
            except Exception:                      # noqa: BLE001  单只失败不拖垮全池
                continue
        return out

    def fetch_sentiment(self) -> dict:
        rows = call("limit_list_d", {"trade_date": _d8(None)})
        return {"date": _d8(None), "zt_count": len(rows), "source": "tushare"}


__all__ = ["TushareError", "TushareClient", "TushareSource", "client", "available",
           "call", "stock_bars", "m5_bars", "stock_moneyflow", "zt_pool",
           "sector_ranking", "sector_flow_history", "sector_index_bars",
           "fund_daily", "fund_share", "ts_to_code", "code_to_ts"]
