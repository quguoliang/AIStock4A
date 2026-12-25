"""同花顺金融数据（扶摇 Financial-API）统一适配层（纯标准库 urllib，零新增依赖）。

定位：与腾讯 / 东财 / Tushare 互补的官方结构化数据源，统一挂在降级链上：
  · 凭据优先级：data/.secrets/hithink.json > 环境变量 HITHINK_FINANCE_API_KEY > 仓库根 .env
  · 未配置凭据时 available() 返回 False，全站所有调用自动跳过，零影响、零报错
  · 代码转换：sh600519 ↔ 600519.SH（sz920xxx 自动归一为 .BJ；886042.TI 保留 .TI）
  · 单位换算：同花顺成交量 volume 为「股」，统一 ÷100 转为本项目口径「手」；
    snapshots() 成交额 amount 统一 ÷10000 转为「万元」（对齐腾讯快照字段），
    K 线 bar 的 amount 保持「元」（对齐 datasource.base 统一行格式）
  · 限流治理：复用 fallback.RateLimiter（默认 HITHINK_RPM=120）；遇到 HTTP 429 或
    业务 code=4001 时指数退避重试并触发短暂冷却；code=2001（无效 Key）冷却 10 分钟

数据边界（文档明示仅限端内或不公开，本模块不调用）：
  主力资金流向、分钟 K / 分时 / tick / Level-2、筹码形态、新增概念、成交额预测、资讯事件库。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any

from data_paths import DATA_DIR
from datasource.base import DataSource, normalize_nodes
from datasource.fallback import RateLimiter

CN_TZ = timezone(timedelta(hours=8))
DEFAULT_BASE = "https://fuyao.aicubes.cn"
DEFAULT_TIMEOUT = 15
DEFAULT_RPM = 120
SECRET_FILE = os.path.join(DATA_DIR, ".secrets", "hithink.json")

_CACHE: dict[str, tuple[float, Any]] = {}
_CACHE_LOCK = threading.RLock()
_MEM: dict[str, Any] = {"client": None, "cooldown_until": 0.0, "cooldown_reason": "",
                        "auth_failed_until": 0.0}
_INDEX_PREFIXES = ("sh000", "sz399", "bj899")
_UP_STAT_RE = re.compile(r"(\d+)\s*天\s*(\d+)\s*板")

# 快讯公开栏目 ID
FLASH_TAGS: dict[str, int] = {
    "a_share": 21103,
    "notice": 34843,
    "futures": 33775,
    "anomaly": 21111,
    "hk": 21105,
    "us": 21107,
}


class HithinkError(RuntimeError):
    """同花顺扶摇 API 返回错误或网络异常。"""

    def __init__(self, path: str, code: Any, msg: str):
        self.path = path
        self.code = code
        super().__init__(f"Hithink {path} 失败 code={code}: {msg}")


# ---------------------------------------------------------------- 凭据与状态
def _base_url() -> str:
    return (os.environ.get("HITHINK_API_BASE") or DEFAULT_BASE).strip().rstrip("/") or DEFAULT_BASE


def _api_key() -> str:
    """读取 API Key（绝不打印、绝不写入日志或快照）。"""
    try:
        with open(SECRET_FILE, encoding="utf-8") as f:
            d = json.load(f)
        v = (d.get("api_key") or d.get("key") or "").strip()
        if v:
            return v
    except (OSError, ValueError, AttributeError):
        pass
    env_key = (os.environ.get("HITHINK_FINANCE_API_KEY") or "").strip()
    if env_key:
        return env_key
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for path in (os.path.join(os.getcwd(), ".env"),
                 os.path.join(here, ".env"),
                 os.path.join(os.path.dirname(here), ".env")):
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if not s or s.startswith("#"):
                        continue
                    if s.startswith("export "):
                        s = s[7:].strip()
                    if s.startswith("HITHINK_FINANCE_API_KEY") and "=" in s:
                        k, v = s.split("=", 1)
                        if k.strip() != "HITHINK_FINANCE_API_KEY":
                            continue
                        v = v.strip()
                        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                            v = v[1:-1]
                        elif " #" in v:
                            v = v.split(" #", 1)[0].strip()
                        if v:
                            return v
        except OSError:
            continue
    return ""


def credentials_changed():
    _MEM["auth_failed_until"] = 0.0
    clear_cache()


def available() -> bool:
    """凭据已配且未处于鉴权/限流冷却期时返回 True。"""
    now = time.time()
    if now < _MEM["auth_failed_until"] or now < _MEM["cooldown_until"]:
        return False
    return bool(_api_key())


def status() -> dict[str, Any]:
    """脱敏运行状态（不含任何密钥字符）。"""
    now = time.time()
    has_key = bool(_api_key())
    return {
        "configured": has_key,
        "available": has_key and now >= _MEM["auth_failed_until"] and now >= _MEM["cooldown_until"],
        "base_url": _base_url(),
        "cooldown_left": max(0, int(_MEM["cooldown_until"] - now)),
        "cooldown_reason": _MEM["cooldown_reason"] if now < _MEM["cooldown_until"] else "",
        "auth_failed_left": max(0, int(_MEM["auth_failed_until"] - now)),
    }


def _cached(key: str, ttl: float, maker, *, cache_empty: bool = False):
    now = time.time()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and now < hit[0]:
            return hit[1]
    val = maker()
    if cache_empty or (val is not None and val not in ({}, [], "")):
        with _CACHE_LOCK:
            if len(_CACHE) >= 2000:
                now2 = time.time()
                expired = [k for k, (exp, _) in _CACHE.items() if now2 >= exp]
                for k in expired:
                    _CACHE.pop(k, None)
                if len(_CACHE) >= 2000:
                    for k, _ in sorted(_CACHE.items(), key=lambda kv: kv[1][0])[:len(_CACHE) - 1500]:
                        _CACHE.pop(k, None)
            _CACHE[key] = (time.time() + ttl, val)
    return val


def clear_cache(prefix: str = "") -> None:
    with _CACHE_LOCK:
        if not prefix:
            _CACHE.clear()
            return
        for k in [k for k in _CACHE if k.startswith(prefix)]:
            _CACHE.pop(k, None)


# ---------------------------------------------------------------- 代码与时间换算
def code_to_ths(code: str) -> str:
    """sh600519 → 600519.SH；sz920001 / bj920001 → 920001.BJ；886042.TI 原样保留。"""
    s = str(code or "").strip()
    if not s:
        return ""
    if "." in s:
        num, suf = s.split(".", 1)
        suf = suf.strip().upper()
        num = num.strip().upper()
        if num.isdigit() and len(num) == 6 and num.startswith("920") and suf in ("SH", "SZ", "BJ"):
            suf = "BJ"
        return f"{num}.{suf}"
    lo = s.lower()
    if len(lo) >= 8 and lo[:2] in ("sh", "sz", "bj") and lo[2:].isdigit():
        num = lo[2:]
        suf = "BJ" if (num.startswith("920") and lo[:2] in ("sz", "bj")) else lo[:2].upper()
        return f"{num}.{suf}"
    if len(lo) == 6 and lo.isdigit():
        if lo.startswith(("4", "8", "920")):
            return f"{lo}.BJ"
        if lo.startswith(("5", "6", "9")):
            return f"{lo}.SH"
        return f"{lo}.SZ"
    return s.upper()


def ths_to_code(thscode: str) -> str:
    """600519.SH → sh600519；920001.BJ → bj920001；886042.TI 保留原样。"""
    s = str(thscode or "").strip().upper()
    if not s:
        return ""
    if "." in s:
        num, suf = s.split(".", 1)
        if suf in ("SH", "SZ", "BJ"):
            return suf.lower() + num
        return s
    return s.lower()


def is_index_code(code: str) -> bool:
    s = str(code or "").strip()
    if s.upper().endswith(".TI"):
        return True
    lo = ths_to_code(s).lower()
    if lo.startswith(_INDEX_PREFIXES):
        return True
    try:
        from config.universe import INDEX_META
        return lo in INDEX_META
    except Exception:
        return False


def _f(v) -> float | None:
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        x = float(v)
        return x if x == x and abs(x) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _today_cn() -> str:
    return datetime.now(CN_TZ).strftime("%Y-%m-%d")


def _iso_day(day: str | date | datetime | None) -> str:
    if day is None:
        return _today_cn()
    if isinstance(day, datetime):
        return day.astimezone(CN_TZ).strftime("%Y-%m-%d") if day.tzinfo else day.strftime("%Y-%m-%d")
    if isinstance(day, date):
        return day.isoformat()
    s = str(day).strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s[:10]


def _day_start_ms(day: str) -> int:
    d = datetime.strptime(_iso_day(day), "%Y-%m-%d").replace(tzinfo=CN_TZ)
    return int(d.timestamp() * 1000)


def _day_end_ms(day: str) -> int:
    d = datetime.strptime(_iso_day(day), "%Y-%m-%d").replace(
        hour=23, minute=59, second=59, tzinfo=CN_TZ)
    return int(d.timestamp() * 1000)


def _ms_to_day(ms) -> str | None:
    v = _f(ms)
    if v is None or v <= 0:
        return None
    return datetime.fromtimestamp(v / 1000.0, CN_TZ).strftime("%Y-%m-%d")


def _ms_to_dt(ms) -> str | None:
    v = _f(ms)
    if v is None or v <= 0:
        return None
    return datetime.fromtimestamp(v / 1000.0, CN_TZ).strftime("%Y-%m-%d %H:%M")


def _hhmm_to_int(s: Any) -> int | None:
    """'09:34' → 93400；'09:34:12' → 93412。兼容 dragon._fbt_min 与 engine_watchlist._fbt_hhmm。"""
    if s in (None, "", 0):
        return None
    if isinstance(s, (int, float)):
        return int(s) if int(s) > 0 else None
    digits = re.sub(r"\D", "", str(s))
    if not digits:
        return None
    if len(digits) == 4:
        digits += "00"
    elif len(digits) == 3:
        digits = "0" + digits + "00"
    elif len(digits) > 6:
        digits = digits[:6]
    try:
        return int(digits)
    except ValueError:
        return None


def _parse_up_stat(text: str | None) -> tuple[int | None, int | None]:
    if not text:
        return None, None
    m = _UP_STAT_RE.search(str(text))
    if m:
        return int(m.group(1)), int(m.group(2))
    return None, None


def _chunks(seq: list[str], n: int):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _fq_to_adjust(fq: str | None) -> str:
    s = (fq or "qfq").strip().lower()
    if s in ("qfq", "forward"):
        return "forward"
    if s in ("hfq", "backward"):
        return "backward"
    return "none"


def _period_to_interval(period: str | None) -> str:
    s = (period or "day").strip().lower()
    return {"day": "1d", "1d": "1d", "week": "1w", "1w": "1w",
            "month": "1mo", "1mo": "1mo"}.get(s, "1d")


# ---------------------------------------------------------------- 低层 HTTP 客户端
class HithinkClient:
    """线程安全的轻量 REST 客户端：限流 + 429/4001 退避 + 冷却保护。"""

    def __init__(self, timeout: int = DEFAULT_TIMEOUT, rpm: int | None = None):
        self.timeout = timeout
        limit = int(rpm or os.environ.get("HITHINK_RPM") or DEFAULT_RPM)
        self._limiter = RateLimiter(max(1, limit))
        self.call_count = 0

    def get(self, path: str, params: dict[str, Any] | None = None, *,
            timeout: int | None = None, retries: int = 2,
            mark_auth_fail: bool = True) -> Any:
        now = time.time()
        if now < _MEM["auth_failed_until"]:
            raise HithinkError(path, "AUTH_COOLDOWN", "API Key 鉴权冷却中")
        if now < _MEM["cooldown_until"]:
            raise HithinkError(path, "RATE_COOLDOWN",
                               f"限流冷却中（剩余 {int(_MEM['cooldown_until'] - now)}s）")
        key = _api_key()
        if not key:
            raise HithinkError(path, "NO_KEY", "未配置 HITHINK_FINANCE_API_KEY")

        clean_params = {k: str(v).lower() if isinstance(v, bool) else str(v)
                        for k, v in (params or {}).items()
                        if v is not None and v != ""}
        qs = urllib.parse.urlencode(clean_params)
        url = f"{_base_url()}{path}" + (f"?{qs}" if qs else "")
        headers = {
            "X-api-key": key,
            "Accept": "application/json",
            "User-Agent": "AIStock4A/1.0",
        }

        last_err: Exception | None = None
        for attempt in range(retries + 1):
            self._limiter.wait()
            req = urllib.request.Request(url, headers=headers)
            try:
                self.call_count += 1
                with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                    raw = resp.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                body = ""
                try:
                    body = e.read().decode("utf-8", "replace")[:200]
                except Exception:
                    pass
                if e.code == 429 and attempt < retries:
                    time.sleep(1.0 * (2 ** attempt))
                    continue
                if e.code == 429:
                    _MEM["cooldown_until"] = time.time() + 30.0
                    _MEM["cooldown_reason"] = "HTTP 429"
                elif e.code in (401, 403) and mark_auth_fail:
                    _MEM["auth_failed_until"] = time.time() + 60.0
                raise HithinkError(path, e.code, body or str(e.reason)) from e
            except Exception as e:
                last_err = e
                if attempt < retries:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise HithinkError(path, "NET", f"{type(e).__name__}: {str(e)[:180]}") from e

            try:
                payload = json.loads(raw)
            except ValueError as e:
                raise HithinkError(path, "BAD_JSON", raw[:160]) from e

            code = payload.get("code")
            if code == 0:
                return payload.get("data")
            msg = str(payload.get("message") or payload.get("msg") or "")[:200]
            if code == 4001:
                if attempt < retries:
                    time.sleep(1.0 * (2 ** attempt))
                    continue
                _MEM["cooldown_until"] = time.time() + 30.0
                _MEM["cooldown_reason"] = f"code=4001 {msg}"
            elif code == 2001 and mark_auth_fail:
                _MEM["auth_failed_until"] = time.time() + 600.0
            raise HithinkError(path, code, msg)

        raise HithinkError(path, "NET", str(last_err or "unknown"))


def client() -> HithinkClient:
    c = _MEM["client"]
    if c is None:
        with _CACHE_LOCK:
            c = _MEM["client"]
            if c is None:
                c = HithinkClient()
                _MEM["client"] = c
    return c


# ---------------------------------------------------------------- 1. 交易日历
def trading_days(start_date: str | None = None, end_date: str | None = None) -> list[str]:
    """查询闭区间 [start_date, end_date] 的 A 股交易日（YYYY-MM-DD 升序）。"""
    params: dict[str, Any] = {}
    if start_date and end_date:
        params["start_date"] = _iso_day(start_date).replace("-", "")
        params["end_date"] = _iso_day(end_date).replace("-", "")
    ck = f"cal:{params.get('start_date','')}:{params.get('end_date','')}"

    def _load():
        data = client().get("/api/a-share/calendar/trading-days", params) or {}
        out = []
        for it in data.get("item") or []:
            ds = it.get("date")
            if ds and len(str(ds)) == 8:
                s = str(ds)
                out.append(f"{s[:4]}-{s[4:6]}-{s[6:]}")
            else:
                d = _ms_to_day(it.get("date_ms"))
                if d:
                    out.append(d)
        return sorted(set(out))

    return _cached(ck, 6 * 3600, _load)


def holidays_for_range(start_date: str, end_date: str) -> tuple[list[str], list[str], list[str]]:
    """根据交易日历反推出 (holidays 工作日休市, extra_sessions 周末开市, trading_days)。

    仅覆盖到接口实际返回的最后一天（防把尚未公布的明年休市日误标成节假日）。
    """
    tdays = trading_days(start_date, end_date)
    if not tdays:
        return [], [], []
    tset = set(tdays)
    d0 = datetime.strptime(_iso_day(start_date), "%Y-%m-%d").date()
    d1 = min(datetime.strptime(_iso_day(end_date), "%Y-%m-%d").date(),
             datetime.strptime(tdays[-1], "%Y-%m-%d").date())
    hols, extras = [], []
    cur = d0
    while cur <= d1:
        iso = cur.isoformat()
        if cur.weekday() < 5:
            if iso not in tset:
                hols.append(iso)
        else:
            if iso in tset:
                extras.append(iso)
        cur += timedelta(days=1)
    return hols, extras, tdays


# ---------------------------------------------------------------- 2. K 线与行情快照
def _bar_rows(items: list[dict]) -> list[dict]:
    out = []
    for r in items or []:
        d = _ms_to_day(r.get("date_ms"))
        if not d:
            continue
        vol = _f(r.get("volume"))
        out.append({
            "date": d,
            "open": _f(r.get("open_price")),
            "high": _f(r.get("high_price")),
            "low": _f(r.get("low_price")),
            "close": _f(r.get("close_price")),
            # 同花顺 volume 单位为股，本项目 bar 统一为手
            "volume": round(vol / 100.0, 2) if vol is not None else 0.0,
            "amount": _f(r.get("turnover")),
        })
    return normalize_nodes(out)


def _date_window_ms(limit: int, end: str | None = None,
                    max_years: int = 9, period: str = "day") -> tuple[int, int]:
    end_d = datetime.strptime(_iso_day(end), "%Y-%m-%d").date()
    iv = _period_to_interval(period)
    mult = 32.0 if iv == "1mo" else (7.5 if iv == "1w" else 1.75)
    span_days = max(30, int(limit * mult) + 30)
    span_days = min(span_days, max_years * 365)
    start_d = end_d - timedelta(days=span_days)
    return _day_start_ms(start_d.isoformat()), _day_end_ms(end_d.isoformat())


def stock_bars(code: str, limit: int = 420, end: str | None = None,
               fq: str = "qfq", period: str = "day") -> list[dict]:
    """获取单只 A 股或指数历史 K 线（默认前复权日线），返回标准 bar 列表。"""
    ths = code_to_ths(code)
    if not ths:
        return []
    interval = _period_to_interval(period)
    if is_index_code(code):
        start_ms, end_ms = _date_window_ms(limit, end, max_years=4)
        data = client().get("/api/a-share-index/prices/historical", {
            "thscode": ths, "interval": "1d", "start": start_ms, "end": end_ms,
        }) or {}
        rows = _bar_rows(data.get("item") or [])
        return rows[-limit:] if limit > 0 else rows

    start_ms, end_ms = _date_window_ms(limit, end, max_years=9)
    if interval != "1d":
        res = stock_bars_batch([code], limit=limit, end=end, fq=fq, period=period)
        return res.get(ths_to_code(ths)) or res.get(code) or []
    data = client().get("/api/a-share/prices/historical", {
        "thscode": ths, "interval": "1d", "start": start_ms, "end": end_ms,
        "adjust": _fq_to_adjust(fq),
    }) or {}
    rows = _bar_rows(data.get("item") or [])
    return rows[-limit:] if limit > 0 else rows


def stock_bars_batch(codes: list[str], limit: int = 420, end: str | None = None,
                     fq: str = "qfq", period: str = "day") -> dict[str, list[dict]]:
    """批量获取 A 股 / 指数历史 K 线（每批最多 10 只）。"""
    uniq = list(dict.fromkeys(str(c).strip() for c in (codes or []) if c))
    if not uniq:
        return {}
    stocks = [c for c in uniq if not is_index_code(c) and not c.lower().startswith("pt")]
    indices = [c for c in uniq if is_index_code(c)]
    out: dict[str, list[dict]] = {}
    interval = _period_to_interval(period)
    adj = _fq_to_adjust(fq)

    if stocks:
        start_ms, end_ms = _date_window_ms(limit, end, max_years=9, period=period)
        for batch in _chunks(stocks, 10):
            ths_map = {code_to_ths(c): c for c in batch}
            try:
                data = client().get("/api/a-share/prices/historical-batch", {
                    "thscodes": ",".join(ths_map.keys()),
                    "interval": interval, "start": start_ms, "end": end_ms, "adjust": adj,
                }) or {}
                for grp in data.get("item") or []:
                    key = ths_map.get(str(grp.get("thscode") or "").upper()) or ths_to_code(grp.get("thscode") or "")
                    rows = _bar_rows(grp.get("item") or [])
                    if rows:
                        out[key] = rows[-limit:] if limit > 0 else rows
            except HithinkError as e:
                if e.code in ("AUTH_COOLDOWN", "RATE_COOLDOWN", 2001):
                    break
                continue

    if indices:
        start_ms, end_ms = _date_window_ms(limit, end, max_years=4)
        for batch in _chunks(indices, 10):
            ths_map = {code_to_ths(c): c for c in batch}
            try:
                data = client().get("/api/a-share-index/prices/historical-batch", {
                    "thscodes": ",".join(ths_map.keys()),
                    "interval": "1d", "start": start_ms, "end": end_ms,
                }) or {}
                for grp in data.get("item") or []:
                    key = ths_map.get(str(grp.get("thscode") or "").upper()) or ths_to_code(grp.get("thscode") or "")
                    rows = _bar_rows(grp.get("item") or [])
                    if rows:
                        out[key] = rows[-limit:] if limit > 0 else rows
            except HithinkError:
                continue
    return out


def _norm_snap_item(it: dict, ts_ms: Any) -> dict | None:
    price = _f(it.get("last_price"))
    if price is None or price <= 0:
        return None
    prev = _f(it.get("prev_price"))
    op = _f(it.get("open_price"))
    hi = _f(it.get("high_price"))
    lo = _f(it.get("low_price"))
    vol_shares = _f(it.get("volume"))
    turnover_yuan = _f(it.get("turnover"))
    chg_pct = _f(it.get("price_change_ratio_pct"))
    amp = round((hi - lo) / prev * 100, 2) if (prev and hi and lo) else None
    code = ths_to_code(it.get("thscode") or "")
    qdate = _ms_to_day(ts_ms)
    return {
        "code": code,
        "name": it.get("name") or "",
        "price": price,
        "prev": prev,
        "open": op,
        "high": hi,
        "low": lo,
        "chg": round(chg_pct, 2) if chg_pct is not None else (
            round((price / prev - 1) * 100, 2) if prev else None),
        "chg_val": _f(it.get("price_change")),
        "volume": round(vol_shares / 100.0, 2) if vol_shares is not None else None,   # 手
        "amount": round(turnover_yuan / 1e4, 2) if turnover_yuan is not None else None,  # 万元
        "amplitude": amp,
        "vol_ratio": None,
        "turnover": None,
        "quote_date": qdate,
        "timestamp": ts_ms,
        "source": "hithink",
    }


def snapshots(codes: list[str]) -> dict[str, dict]:
    """批量实时快照（自动拆分 A 股与指数；每批最多 100 只）。字段对齐 TencentSource.snapshots。"""
    uniq = list(dict.fromkeys(str(c).strip() for c in (codes or []) if c))
    if not uniq:
        return {}
    stocks = [c for c in uniq if not is_index_code(c) and not c.lower().startswith("pt")]
    indices = [c for c in uniq if is_index_code(c)]
    out: dict[str, dict] = {}
    for batch in _chunks(stocks, 100):
        ths_keys: dict[str, list[str]] = {}
        for c in batch:
            ths_keys.setdefault(code_to_ths(c), []).append(c)
        try:
            data = client().get("/api/a-share/prices/snapshot",
                                {"thscodes": ",".join(ths_keys.keys())}) or {}
            ts = data.get("timestamp")
            for it in data.get("item") or []:
                row = _norm_snap_item(it, ts)
                if row and row["code"]:
                    ths = str(it.get("thscode") or "").upper()
                    for k in ths_keys.get(ths) or [row["code"]]:
                        out[k] = row
        except HithinkError as e:
            if e.code in ("AUTH_COOLDOWN", "RATE_COOLDOWN", 2001):
                break
            continue
    for batch in _chunks(indices, 100):
        ths_keys = {}
        for c in batch:
            ths_keys.setdefault(code_to_ths(c), []).append(c)
        try:
            data = client().get("/api/a-share-index/prices/snapshot",
                                {"thscodes": ",".join(ths_keys.keys())}) or {}
            ts = data.get("timestamp")
            for it in data.get("item") or []:
                row = _norm_snap_item(it, ts)
                if row and row["code"]:
                    ths = str(it.get("thscode") or "").upper()
                    for k in ths_keys.get(ths) or [row["code"]]:
                        out[k] = row
        except HithinkError:
            continue
    return out


# ---------------------------------------------------------------- 3~7. 特色数据（涨跌停 / 异动 / 监管 / 龙虎榜 / 热榜）
def _paginate_pool(path: str, day: str | None, sort_field: str,
                   sort_dir: str = "asc", max_pages: int = 5) -> list[dict]:
    items: list[dict] = []
    date_ms = _day_start_ms(day) if day else None
    for page in range(1, max_pages + 1):
        params: dict[str, Any] = {"page": page, "size": 200,
                                  "sort_field": sort_field, "sort_dir": sort_dir}
        if date_ms is not None:
            params["date_ms"] = date_ms
        data = client().get(path, params) or {}
        part = data.get("item") or []
        items.extend(part)
        pg = data.get("pagination") or {}
        pages = int(pg.get("pages") or 1)
        if page >= pages or len(part) < 200:
            break
    return items


def zt_pool(day: str | None = None) -> dict[str, dict]:
    """涨停池 → 对齐 evidence.zt_pool，并附带 limit_up_reason / continue_text / max_fund。"""
    iso = _iso_day(day)
    raw = _paginate_pool("/api/a-share/special-data/limit-up-pool", iso,
                         sort_field="limit_up_time", sort_dir="asc")
    out: dict[str, dict] = {}
    for it in raw:
        code = ths_to_code(it.get("thscode") or "")
        if not code:
            continue
        fbt = _hhmm_to_int(it.get("limit_up_time"))
        days, ct = _parse_up_stat(it.get("continue_day_text"))
        out[code] = {
            "name": it.get("name"),
            "lbc": int(it.get("continue_day_cnt") or 0) or None,
            "fbt": fbt,
            "lbt": fbt,
            "zbc": it.get("open_times") if it.get("open_times") is not None else 0,
            "fund": _f(it.get("seal_money")),
            "max_fund": _f(it.get("max_seal_money")),
            "hybk": None,
            "days": days,
            "ct": ct,
            "reason": it.get("limit_up_reason"),
            "continue_text": it.get("continue_day_text"),
            "is_st": bool(it.get("is_st")),
            "is_new": bool(it.get("is_new")),
            "price": _f(it.get("last_price")),
            "chg": _f(it.get("price_change_ratio_pct")),
            "source": "hithink",
        }
    return out


def limit_break_pool(day: str | None = None) -> list[dict]:
    """当日炸板池。"""
    iso = _iso_day(day)
    return _cached(f"lb:{iso}", 300, lambda: _load_limit_break(iso))


def _load_limit_break(iso: str) -> list[dict]:
    raw = _paginate_pool("/api/a-share/special-data/limit-break-pool", iso,
                         sort_field="price_change_ratio_pct", sort_dir="desc")
    out = []
    for it in raw:
        code = ths_to_code(it.get("thscode") or "")
        if not code:
            continue
        out.append({
            "code": code,
            "name": it.get("name"),
            "price": _f(it.get("last_price")),
            "chg": _f(it.get("price_change_ratio_pct")),
            "zbc": int(it.get("open_times") or 0),
            "fbt": _hhmm_to_int(it.get("first_seal_time")),
            "lbt": _hhmm_to_int(it.get("last_seal_time")),
            "turnover": _f(it.get("turnover_ratio_pct")),
            "amount": round(_f(it.get("turnover")) / 1e4, 2) if _f(it.get("turnover")) is not None else None,
            "source": "hithink",
        })
    return out


def limit_down_pool(day: str | None = None) -> list[dict]:
    """当日跌停池。"""
    iso = _iso_day(day)
    return _cached(f"ld:{iso}", 300, lambda: _load_limit_down(iso))


def _load_limit_down(iso: str) -> list[dict]:
    raw = _paginate_pool("/api/a-share/special-data/limit-down-pool", iso,
                         sort_field="last_limit_time", sort_dir="desc")
    out = []
    for it in raw:
        code = ths_to_code(it.get("thscode") or "")
        if not code:
            continue
        out.append({
            "code": code,
            "name": it.get("name"),
            "price": _f(it.get("last_price")),
            "chg": _f(it.get("price_change_ratio_pct")),
            "first_limit_time": it.get("first_limit_time"),
            "last_limit_time": it.get("last_limit_time"),
            "turnover": _f(it.get("turnover_ratio_pct")),
            "source": "hithink",
        })
    return out


def limit_up_ladder() -> dict:
    """近 30 个交易日连板梯队矩阵。"""
    return _cached("ladder", 600, lambda: client().get("/api/a-share/special-data/limit-up-ladder") or {})


def limit_up_statistics(day: str | None = None) -> dict:
    """封板率、炸板家数、连板晋级率与精确连板统计。"""
    iso = _iso_day(day) if day else ""
    params = {"date": iso} if iso else {}
    return _cached(f"lustat:{iso}", 300,
                   lambda: client().get("/api/a-share/special-data/limit-up-statistics", params) or {})


def abnormal_monitor(state: str = "current", max_pages: int = 10) -> list[dict]:
    """严重异动与重点监控记录（state=current|history）。"""
    def _load():
        out = []
        for page in range(1, max_pages + 1):
            data = client().get("/api/a-share/special-data/abnormal-monitor-list",
                                {"state": state, "page": page, "size": 30}) or {}
            part = data.get("item") or []
            for it in part:
                code = ths_to_code(it.get("thscode") or "")
                if not code:
                    continue
                out.append({
                    "code": code,
                    "name": it.get("name") or "",
                    "start_date": _ms_to_day(it.get("start_date_ms")),
                    "end_date": _ms_to_day(it.get("end_date_ms")),
                    "monitor_type": it.get("monitor_type"),
                    "monitor_label": it.get("monitor_label") or "",
                    "is_severe": it.get("monitor_type") in (1, 2),
                })
            pg = data.get("pagination") or {}
            if not pg.get("has_next") or len(part) < 30:
                break
        return out

    return _cached(f"abmon:{state}", 1800, _load)


def abnormal_monitor_map(trade_date: str | None = None) -> dict[str, dict]:
    """返回在 trade_date 生效的官方监管记录 {code: record}（严重异动优先于重点监控）。"""
    target = _iso_day(trade_date) if trade_date else _today_cn()
    rows = list(abnormal_monitor("current"))
    if target < _today_cn():
        try:
            rows.extend(abnormal_monitor("history", max_pages=5))
        except Exception:
            pass
    out: dict[str, dict] = {}
    for r in rows:
        sd, ed = r.get("start_date"), r.get("end_date")
        if sd and target < sd:
            continue
        if ed and target > ed:
            continue
        c = r["code"]
        prev = out.get(c)
        if not prev or (r.get("is_severe") and not prev.get("is_severe")):
            out[c] = r
    return out


def anomaly_analysis(codes: list[str] | None = None,
                     tag_codes: list[str] | None = None) -> dict[str, dict]:
    """查询当日个股异动解读。传 codes 时按 50 只分批查；否则查全市场列表。"""
    def _norm(items: list[dict], ts_ms: Any) -> dict[str, dict]:
        out: dict[str, dict] = {}
        day = _ms_to_day(ts_ms) or _today_cn()
        for it in items or []:
            c = ths_to_code(it.get("thscode") or "")
            if not c:
                continue
            out[c] = {
                "code": c,
                "name": it.get("stock_name") or "",
                "tag": it.get("tag_name") or "",
                "content": (it.get("analysis_content") or "").strip(),
                "keywords": [k for k in (it.get("keyword_list") or []) if k],
                "date": day,
                "source": "hithink",
            }
        return out

    if codes is None:
        tags = ",".join(t.upper() for t in (tag_codes or []) if t)
        ck = f"anom_all:{tags}"

        def _load_all():
            try:
                data = client().get("/api/a-share/special-data/anomaly-analysis-list",
                                    {"tag_codes": tags or None}) or {}
                return _norm(data.get("item") or [], data.get("timestamp"))
            except HithinkError as e:
                if e.code == 3002:
                    return {}
                raise

        return _cached(ck, 180, _load_all, cache_empty=True)

    uniq = list(dict.fromkeys(c for c in codes if c and not is_index_code(c)))
    out: dict[str, dict] = {}
    for batch in _chunks(uniq, 50):
        ths_keys: dict[str, list[str]] = {}
        for c in batch:
            tc = code_to_ths(c)
            if re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", tc):
                ths_keys.setdefault(tc, []).append(c)
        ths = list(ths_keys.keys())
        if not ths:
            continue
        ck = "anom:" + ",".join(sorted(ths))
        try:
            part = _cached(ck, 180, lambda t=ths: _norm(
                (client().get("/api/a-share/special-data/anomaly-analysis-stock",
                              {"thscodes": ",".join(t)}) or {}).get("item") or [], None),
                cache_empty=True)
            for norm_c, rec in part.items():
                for k in ths_keys.get(code_to_ths(norm_c)) or [norm_c]:
                    out[k] = rec
        except HithinkError as e:
            if e.code == 3002:
                continue
            break
    return out


def hot_stock_list(period: str = "day", limit: int = 50) -> list[dict]:
    """同花顺 A 股热股榜（period=day|hour，最多 100 条）。"""
    p = "hour" if period == "hour" else "day"
    lim = max(1, min(100, int(limit)))
    return _cached(f"hot:{p}:{lim}", 180, lambda: _load_rank(
        "/api/a-share/special-data/hot-stock-list", p, lim))


def skyrocket_list(period: str = "day", limit: int = 50) -> list[dict]:
    """同花顺 A 股热度飙升榜（period=day|hour，最多 100 条）。"""
    p = "hour" if period == "hour" else "day"
    lim = max(1, min(100, int(limit)))
    return _cached(f"sky:{p}:{lim}", 180, lambda: _load_rank(
        "/api/a-share/special-data/skyrocket-list", p, lim))


def _load_rank(path: str, period: str, limit: int) -> list[dict]:
    data = client().get(path, {"period": period, "limit": limit}) or {}
    ts = _ms_to_dt(data.get("timestamp"))
    out = []
    for it in data.get("item") or []:
        c = ths_to_code(it.get("thscode") or "")
        if not c:
            continue
        out.append({
            "code": c,
            "name": it.get("name") or "",
            "rank": it.get("rank"),
            "heat": str(it.get("heat") or ""),
            "rank_change": it.get("rank_change"),
            "rank_trend": it.get("rank_trend") or "",
            "updated_at": ts,
            "source": "hithink",
        })
    return out


def dragon_tiger_list(day: str | None = None, board_type: str = "all") -> dict:
    """龙虎榜榜单（board_type=all|org|hot_money）。"""
    bt = board_type if board_type in ("all", "org", "hot_money") else "all"
    iso = _iso_day(day) if day else ""
    params: dict[str, Any] = {"board_type": bt}
    if iso:
        params["date"] = iso

    def _load():
        data = client().get("/api/a-share/special-data/dragon-tiger-list", params) or {}
        return data

    return _cached(f"dtlist:{bt}:{iso}", 600, _load)


def dragon_tiger_stock_institution(code: str, day: str | None = None,
                                   range_days: int | None = None) -> list[dict]:
    """个股龙虎榜机构买卖金额与营业部身份详情。"""
    ths = code_to_ths(code)
    params: dict[str, Any] = {"thscode": ths}
    if day:
        params["date"] = _iso_day(day)
    if range_days in (1, 3):
        params["range_days"] = range_days
    ck = f"dtinst:{ths}:{params.get('date','')}:{range_days or ''}"
    try:
        data = _cached(ck, 600, lambda: client().get(
            "/api/a-share/special-data/dragon-tiger-stock-institution", params) or {})
        return data.get("item") or []
    except HithinkError:
        return []


def dragon_tiger_stock(code: str, day: str, *, raise_on_error: bool = False) -> dict:
    """单股龙虎榜 → 对齐 evidence.dragon_tiger，并附带机构/游资/人气/涨停原因/营业部。"""
    iso = _iso_day(day)
    target = ths_to_code(code_to_ths(code))
    try:
        all_d = dragon_tiger_list(iso, "all") or {}
    except HithinkError:
        if raise_on_error:
            raise
        return {"on_board": False}
    if all_d.get("trade_date") and str(all_d["trade_date"])[:10] != iso:
        return {"on_board": False}
    matches = [r for r in (all_d.get("stock_items") or [])
               if ths_to_code(r.get("thscode") or "") == target]
    if not matches:
        return {"on_board": False}
    # 优先当日榜（range_days=1）
    matches.sort(key=lambda r: (r.get("range_days") or 9))
    r = matches[0]
    concepts = [x.get("name") for x in (r.get("concept_list") or []) if isinstance(x, dict) and x.get("name")]

    # 补充游资名单
    hot_money_names: list[str] = []
    try:
        hm_d = dragon_tiger_list(iso, "hot_money") or {}
        for hm in hm_d.get("hot_money_items") or []:
            nm = hm.get("name")
            for row in hm.get("rows") or []:
                if ths_to_code(row.get("thscode") or "") == target and nm:
                    hot_money_names.append(nm)
                    break
    except Exception:
        pass

    # 补充机构/营业部明细
    inst_items = dragon_tiger_stock_institution(target, iso, r.get("range_days"))
    inst0 = inst_items[0] if inst_items else {}

    org_net = _f(r.get("org_net_value")) if r.get("org_net_value") is not None else _f(inst0.get("org_net_value"))
    org_buy_n = r.get("org_buy_num") if r.get("org_buy_num") is not None else inst0.get("org_buy_num")
    org_sell_n = r.get("org_sell_num") if r.get("org_sell_num") is not None else inst0.get("org_sell_num")
    hm_net = _f(r.get("hot_money_net_value"))

    parts = []
    if org_buy_n or org_sell_n:
        parts.append(f"机构{org_buy_n or 0}买{org_sell_n or 0}卖"
                     + (f" 净{org_net / 1e8:+.2f}亿" if org_net is not None else ""))
    if hot_money_names:
        parts.append("游资：" + "、".join(hot_money_names[:4]))
    elif hm_net is not None and hm_net != 0:
        parts.append(f"游资净{hm_net / 1e8:+.2f}亿")
    if r.get("limit_reason"):
        parts.append(f"原因：{r['limit_reason']}")

    return {
        "on_board": True,
        "explain": "；".join(parts) or None,
        "net_buy": _f(r.get("net_value")),
        "buy_amt": _f(r.get("buy_value")),
        "sell_amt": _f(r.get("sell_value")),
        "deal_amt": _f(r.get("amount")),
        "reason": r.get("limit_reason") or f"{r.get('range_days', 1)}日龙虎榜",
        "range_days": r.get("range_days"),
        "turnover_ratio": None,
        "hot_rank": r.get("hot_rank"),
        "limit_reason": r.get("limit_reason"),
        "concepts": concepts,
        "org_net_buy": org_net,
        "org_buy_num": org_buy_n,
        "org_sell_num": org_sell_n,
        "hot_money_net_buy": hm_net,
        "hot_money_names": hot_money_names,
        "buy_departments": inst0.get("buy_departments") or [],
        "sell_departments": inst0.get("sell_departments") or [],
        "source": "hithink",
    }


def dragon_tiger_dept_classic(department_id: str) -> dict:
    return _cached(f"dept_c:{department_id}", 1800, lambda: client().get(
        "/api/a-share/special-data/dragon-tiger-department-classic-record",
        {"department_id": department_id}) or {})


def dragon_tiger_dept_history(department_id: str, page: int = 1, size: int = 30,
                              min_net_buy: int | None = None,
                              sort_field: str = "trade_date", sort_dir: str = "desc") -> dict:
    params: dict[str, Any] = {
        "department_id": department_id,
        "page": max(1, int(page)),
        "size": max(1, min(30, int(size))),
        "sort_field": sort_field,
        "sort_dir": sort_dir,
    }
    if min_net_buy in (5000000, 30000000, 50000000, 100000000):
        params["min_net_buy_amount"] = min_net_buy
    return client().get("/api/a-share/special-data/dragon-tiger-department-history", params) or {}


# ---------------------------------------------------------------- 8. 集合竞价
def auction_snapshot(codes: list[str], stage: str = "final") -> dict[str, dict]:
    """A 股集合竞价快照（每批最多 100 只，stage=live|final）。"""
    st = "live" if stage == "live" else "final"
    uniq = list(dict.fromkeys(c for c in (codes or []) if c and not is_index_code(c)))
    out: dict[str, dict] = {}
    for batch in _chunks(uniq, 100):
        ths_keys: dict[str, list[str]] = {}
        for c in batch:
            ths_keys.setdefault(code_to_ths(c), []).append(c)
        try:
            data = client().get("/api/a-share/auction/snapshot",
                                {"thscodes": ",".join(ths_keys.keys()), "stage": st}) or {}
            phase = data.get("auction_phase")
            dstatus = data.get("data_status")
            for it in data.get("item") or []:
                ths = str(it.get("thscode") or "").upper()
                c = ths_to_code(ths)
                if not c:
                    continue
                row = {
                    "code": c,
                    "name": it.get("name") or "",
                    "price": _f(it.get("auction_price")),
                    "pct": _f(it.get("auction_pct")),
                    "volume": _f(it.get("auction_volume")),
                    "amount": _f(it.get("auction_amount")),
                    "unmatched": _f(it.get("auction_unmatched")),
                    "turnover_pct": _f(it.get("auction_turnover_pct")),
                    "yesterday_ratio_pct": _f(it.get("auction_yesterday_ratio_pct")),
                    "volume_ratio": _f(it.get("auction_volume_ratio")),
                    "prev_close": _f(it.get("pre_close_price")),
                    "float_mktcap": _f(it.get("float_market_cap")),
                    "phase": phase,
                    "data_status": dstatus,
                }
                for k in ths_keys.get(ths) or [c]:
                    out[k] = row
        except HithinkError as e:
            if e.code in ("AUTH_COOLDOWN", "RATE_COOLDOWN", 2001):
                break
            continue
    return out


def auction_benchmark(day: str | None = None) -> dict:
    """短线风向标集合竞价基准。"""
    params = {"date": _iso_day(day)} if day else {}
    return _cached(f"auc_bm:{params.get('date','')}", 120, lambda: client().get(
        "/api/a-share/auction/short-term-benchmark", params) or {})


def auction_opportunities(day: str | None = None, market: str = "a_share",
                          exclude_st: bool = False, codes: list[str] | None = None,
                          page: int = 1, size: int = 20) -> dict:
    """集合竞价个股机会筛选。"""
    params: dict[str, Any] = {
        "market": market or "a_share",
        "exclude_st": bool(exclude_st),
        "page": max(1, int(page)),
        "size": max(1, min(20, int(size))),
    }
    if day:
        params["date"] = _iso_day(day)
    if codes:
        params["thscodes"] = ",".join(code_to_ths(c) for c in codes[:50])
    return client().get("/api/a-share/special-data/auction-stock-opportunities", params) or {}


def auction_opportunity_dates() -> list[str]:
    data = _cached("auc_dates", 1800, lambda: client().get(
        "/api/a-share/special-data/auction-opportunity-dates") or {})
    return data.get("dates") or data.get("item") or []


# ---------------------------------------------------------------- 9~11. 资讯 / 公告 / 财务 / 估值 / 概念
def news_flash(tag_id: int = 21103, seq: str = "0") -> list[dict]:
    """同花顺快讯（21103=A股, 34843=公告, 21111=异动, 21105=港股, 21107=美股, 33775=期货）。"""
    data = client().get("/api/news/flash/list", {"tag_id": int(tag_id), "seq": str(seq)}) or {}
    out = []
    for it in data.get("items") or []:
        url = (it.get("encoded_url") or "").strip()
        out.append({
            "id": str(it.get("id") or ""),
            "seq": str(it.get("seq") or ""),
            "title": (it.get("title") or "").strip(),
            "summary": (it.get("summary") or "").strip(),
            "url": url,
            "time": _ms_to_dt(it.get("create_time_ms")) or _today_cn() + " 00:00",
            "tags": [t.get("name") for t in (it.get("tags") or []) if isinstance(t, dict) and t.get("name")],
            "source": "同花顺快讯",
        })
    return out


def news_notices(code: str, limit: int = 12, ctime: str = "0", classify: str = "all") -> list[dict]:
    """个股公告列表。"""
    ths = code_to_ths(code)
    data = client().get("/api/news/notice/list", {
        "thscode": ths, "ctime": ctime,
        "limit": max(1, min(100, int(limit))), "classify": classify,
    }) or {}
    out = []
    for it in data.get("items") or []:
        title = (it.get("title") or "").strip()
        if not title:
            continue
        out.append({
            "date": (it.get("date") or "")[:10],
            "title": title,
            "url": it.get("pc_url") or None,
            "seq": str(it.get("seq") or ""),
            "note_type": it.get("note_type"),
            "source": "hithink",
        })
    return out


def news_notice_detail(seq: str) -> dict:
    """公告详情与结构化解读。"""
    if not seq:
        return {}
    return _cached(f"ndet:{seq}", 3600, lambda: client().get(
        "/api/news/notice/detail", {"seq": str(seq)}) or {})


def news_stock_timeline(code: str, size: int = 10, offset: str = "first") -> list[dict]:
    """个股分时新闻。"""
    ths = code_to_ths(code)
    data = client().get("/api/news/stock/timeline-list", {
        "thscode": ths, "offset": offset, "size": max(1, min(100, int(size))),
    }) or {}
    out = []
    for it in data.get("items") or []:
        title = (it.get("title") or "").strip()
        if not title:
            continue
        out.append({
            "date": _ms_to_dt(it.get("publish_time_ms")) or _today_cn(),
            "title": title,
            "summary": (it.get("summary") or "").strip(),
            "url": it.get("jump_url") or None,
            "source": it.get("source") or "同花顺资讯",
            "hit": True,
        })
    return out


def news_topics(limit: int = 10, important_only: bool = False) -> list[dict]:
    """热门深度专题（含产业链传导 propagation_chain）。"""
    data = client().get("/api/news/topic/hot-list", {
        "limit": max(1, min(10, int(limit))),
        "important_only": bool(important_only),
    }) or {}
    return data.get("items") or []


def valuations(codes: list[str]) -> dict[str, dict]:
    """批量最新估值快照（PE_TTM / PE_MRQ / PB_MRQ / PS_TTM / PCF_TTM）。"""
    uniq = list(dict.fromkeys(c for c in (codes or []) if c and not is_index_code(c)))
    out: dict[str, dict] = {}
    for batch in _chunks(uniq, 50):
        ths_keys: dict[str, list[str]] = {}
        for c in batch:
            ths_keys.setdefault(code_to_ths(c), []).append(c)
        try:
            data = client().get("/api/a-share/valuations/snapshot",
                                {"thscodes": ",".join(ths_keys.keys())}) or {}
            for it in data.get("item") or []:
                ths = str(it.get("thscode") or "").upper()
                c = ths_to_code(ths)
                if not c:
                    continue
                row = {
                    "code": c, "name": it.get("name"),
                    "pe_ttm": _f(it.get("pe_ttm")), "pe_mrq": _f(it.get("pe_mrq")),
                    "pb_mrq": _f(it.get("pb_mrq")), "ps_ttm": _f(it.get("ps_ttm")),
                    "pcf_ttm": _f(it.get("pcf_ttm")), "source": "hithink",
                }
                for k in ths_keys.get(ths) or [c]:
                    out[k] = row
        except HithinkError:
            continue
    return out


def financial_income(code: str, period: str = "quarterly", limit: int = 8) -> list[dict]:
    """单只 A 股合并利润表多期序列。"""
    p = "annual" if period == "annual" else "quarterly"
    data = client().get("/api/a-share/financials/income-statements", {
        "thscode": code_to_ths(code), "period": p, "limit": max(1, min(20, int(limit))),
    }) or {}
    return data.get("item") or []


def financial_indicators(code: str, report: str) -> dict[str, float | None]:
    """单只 A 股指定报告期（如 2026-3）的五类财务指标，拉平为 {index_id: float}。"""
    data = client().get("/api/a-share/financials/indicators", {
        "thscode": code_to_ths(code), "report": report,
    }) or {}
    out: dict[str, float | None] = {}
    for ab in data.get("abilities") or []:
        for ind in ab.get("indicators") or []:
            iid = ind.get("index_id")
            if iid:
                out[iid] = _f(ind.get("value"))
    return out


def stock_sectors(codes: list[str], sector_type: str | None = None) -> dict[str, list[dict]]:
    """批量反查个股所属同花顺概念/行业/地域/特色板块（每批最多 100 只）。"""
    uniq = list(dict.fromkeys(c for c in (codes or []) if c and not is_index_code(c)))
    out: dict[str, list[dict]] = {}
    for batch in _chunks(uniq, 100):
        ths_keys: dict[str, list[str]] = {}
        for c in batch:
            ths_keys.setdefault(code_to_ths(c), []).append(c)
        params: dict[str, Any] = {"thscode": ",".join(ths_keys.keys())}
        if sector_type in ("cn_concept", "industry", "region", "tszs"):
            params["type"] = sector_type
        try:
            data = client().get("/api/a-share-index/constituents/ths-index-list-by-stock", params) or {}
            for grp in data.get("item") or []:
                ths = str(grp.get("thscode") or "").upper()
                c = ths_to_code(ths)
                if c:
                    idx_list = grp.get("index_list") or []
                    for k in ths_keys.get(ths) or [c]:
                        out[k] = idx_list
        except HithinkError:
            continue
    return out


def ths_index_list(tag: str = "cn_concept") -> list[dict]:
    """同花顺指数目录（cn_concept / industry / region / tszs）。"""
    t = tag if tag in ("cn_concept", "industry", "region", "tszs") else "cn_concept"
    return _cached(f"ths_idx:{t}", 3600, lambda: (
        client().get("/api/a-share-index/catalog/ths-index-list", {"tag": t}) or {}
    ).get("item") or [])


def ths_index_stocks(thscode: str) -> list[dict]:
    """同花顺板块/指数成分股列表。"""
    ths = str(thscode or "").strip().upper()
    return _cached(f"ths_stk:{ths}", 3600, lambda: [
        {"code": ths_to_code(it.get("thscode") or ""), "thscode": it.get("thscode"),
         "name": it.get("name") or ""}
        for it in (client().get("/api/a-share-index/constituents/ths-stock-list",
                                {"thscode": ths}) or {}).get("item") or []
        if it.get("thscode")
    ])


# ---------------------------------------------------------------- 12~13. 代码表 / 检索 / ETF / Market Dump
def tickers_list(asset_type: str = "a-share", page_size: int = 10000) -> list[dict]:
    """拉取全量代码表（自动分页）。"""
    lim = max(1, min(10000, int(page_size)))
    out, offset = [], 0
    for _ in range(20):
        data = client().get("/api/meta/tickers/list",
                            {"asset_type": asset_type, "limit": lim, "offset": offset}) or {}
        part = data.get("item") or []
        out.extend(part)
        if len(part) < lim:
            break
        offset += lim
    return out


def tickers_search(q: str, asset_type: str | None = None, limit: int = 20) -> list[dict]:
    """跨市场模糊搜索。"""
    params: dict[str, Any] = {"q": q, "limit": max(1, min(50, int(limit)))}
    if asset_type:
        params["asset_type"] = asset_type
    data = client().get("/api/meta/tickers/search", params) or {}
    return data.get("item") or []


def etf_snapshot(codes: list[str]) -> dict[str, dict]:
    """场内 ETF/LOF 实时快照（每批最多 100 只）。"""
    uniq = list(dict.fromkeys(str(c).strip() for c in (codes or []) if c))
    out: dict[str, dict] = {}
    for batch in _chunks(uniq, 100):
        ths = [code_to_ths(c) for c in batch]
        data = client().get("/api/fund/market/snapshot", {"thscode": ",".join(ths)}) or {}
        ts = data.get("timestamp")
        for it in data.get("item") or []:
            row = _norm_snap_item(it, ts)
            if row and row["code"]:
                row["turnover"] = _f(it.get("turnover_ratio_pct"))
                out[row["code"]] = row
    return out


def etf_bars(code: str, limit: int = 60, end: str | None = None) -> list[dict]:
    """单只 ETF 前复权历史日线（近 5 年）。"""
    ths = code_to_ths(code)
    start_ms, end_ms = _date_window_ms(limit, end, max_years=4)
    data = client().get("/api/fund/market/historical", {
        "thscode": ths, "interval": "1d", "start": start_ms, "end": end_ms,
    }) or {}
    rows = _bar_rows(data.get("item") or [])
    return rows[-limit:] if limit > 0 else rows


def market_dump_download_url(kind: str = "daily-k-10d") -> dict:
    """获取全市场 Parquet 预签名下载链接（daily-k / daily-k-10d / adjustment-factors）。

    注：官方文档注明网页按钮使用登录态 Cookie；若 X-api-key 返回 401/403/2001，
    调用方应回退到本地已下载 Parquet 文件或 historical-batch。
    """
    if kind not in ("daily-k", "daily-k-10d", "adjustment-factors"):
        raise ValueError(f"未知 dump 类型：{kind}")
    return client().get(f"/api/dump/market-dumps/{kind}/download-url",
                        retries=0, mark_auth_fail=False) or {}


# ---------------------------------------------------------------- DataSource 接口实现
class HithinkSource(DataSource):
    """实现统一 DataSource：支持 DATA_SOURCE=hithink 切换。"""

    name = "hithink"

    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.client = client()

    def fetch_kline(self, codes: list[str], limit: int = 500, end: str | None = None,
                    period: str = "day", fq: str = "qfq") -> dict[str, list[dict]]:
        # 若本地存在已同步的 market_dump（含前复权计算），优先从本地秒读
        try:
            from datasource import market_dump
            local = (market_dump.read_bars(codes, limit=limit, end=end, fq=fq,
                                           require_full=(limit > 10))
                     if period == "day" else {})
        except Exception:
            local = {}
        missing = [c for c in dict.fromkeys(codes or []) if c not in local]
        if missing:
            fetched = stock_bars_batch(missing, limit=limit, end=end, fq=fq, period=period)
            local.update(fetched)
        return local

    def snapshots(self, codes: list[str]) -> dict[str, dict]:
        return snapshots(codes)

    def fetch_sentiment(self) -> dict:
        stat = limit_up_statistics() or {}
        day = stat.get("trade_date") or _today_cn()
        ld = limit_down_pool(day) if stat else []
        lu = int(stat.get("limit_up_stock_count") or 0)
        sr = _f(stat.get("seal_rate"))
        return {
            "date": day,
            "up": None, "down": None, "flat": None, "total": None,
            "limit_up": lu,
            "limit_down": len(ld),
            "limit_break": int(stat.get("open_stock_count") or 0),
            "touched_limit_up": int(stat.get("touched_limit_up_stock_count") or 0),
            "seal_rate": round(sr * 100, 1) if sr is not None else None,
            "board_stats": stat.get("page_boards") or [],
            "source": "hithink",
        }


__all__ = [
    "HithinkError", "HithinkClient", "HithinkSource", "FLASH_TAGS",
    "client", "available", "status", "clear_cache",
    "code_to_ths", "ths_to_code", "is_index_code",
    "trading_days", "holidays_for_range",
    "stock_bars", "stock_bars_batch", "snapshots",
    "zt_pool", "limit_break_pool", "limit_down_pool", "limit_up_ladder", "limit_up_statistics",
    "abnormal_monitor", "abnormal_monitor_map",
    "anomaly_analysis", "hot_stock_list", "skyrocket_list",
    "dragon_tiger_list", "dragon_tiger_stock", "dragon_tiger_stock_institution",
    "dragon_tiger_dept_classic", "dragon_tiger_dept_history",
    "auction_snapshot", "auction_benchmark", "auction_opportunities", "auction_opportunity_dates",
    "news_flash", "news_notices", "news_notice_detail", "news_stock_timeline", "news_topics",
    "valuations", "financial_income", "financial_indicators",
    "stock_sectors", "ths_index_list", "ths_index_stocks",
    "tickers_list", "tickers_search",
    "etf_snapshot", "etf_bars",
    "market_dump_download_url",
]
