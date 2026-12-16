"""数据源适配层

目的：把「数据从哪来」与「数据怎么算」彻底分开。
     engines/ 只认标准化的 row（date/open/high/low/close/volume/amount），
     jobs/   只认 DataSource 接口，
     换数据源（westock → Tushare → 本地库）时只改 datasource/ 下的实现。

统一行格式（bar）：
    {"date": "2026-10-30", "open": 1.0, "high": 1.0, "low": 1.0,
     "close": 1.0, "volume": 1234.0, "amount": 5678.0}
    注意：date 升序（早 → 晚），volume 单位为手，amount 单位为元（缺失填 None）。
"""
from __future__ import annotations

from abc import ABC, abstractmethod


class DataSource(ABC):
    """所有数据源实现的统一接口"""

    name: str = "base"

    @abstractmethod
    def fetch_kline(self, codes: list[str], limit: int = 500, end: str | None = None,
                    period: str = "day", fq: str = "qfq") -> dict[str, list[dict]]:
        """返回 {code: [bar, ...]}，缺失的代码不出现在结果里"""

    @abstractmethod
    def fetch_sentiment(self) -> dict:
        """返回市场情绪快照（涨跌家数、涨跌停、新高新低）"""

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def clean_qfq_bars(code: str, limit: int, source_fn, verbose: bool = False) -> tuple[list[dict], str]:
    """取一段干净的同源前复权日 K，返回 (bars, 来源名)。

    腾讯 qfq 在除权切换日自身就有口径缺陷：除权前的历史已按新因子缩小，
    除权当日及之后却没缩，于是出现「24.81 → 17.00」这种假断层。主源抓回
    后先用 engines.chart.fq_break_date 自检，检出断层就切 Tushare 的
    daily × adj_factor 自算 qfq（整段按最新因子归一，同源无拼接）。

    这是所有「需要干净前复权日 K」的入口共用的守门方法：
    main._build_chart / jobs.rebuild_chart_fq 都走这里，避免各处重复写回退。
    """
    from engines.chart import fq_break_date

    def clean(bars: list[dict]) -> bool:
        if len(bars) < 60:
            return False
        dates = [b["date"] for b in bars]
        rows = [[b.get("open"), b.get("close"), b.get("low"), b.get("high")] for b in bars]
        return not fq_break_date(dates, rows, code=code)

    try:
        primary = normalize_nodes(source_fn([code], limit=limit).get(code) or [])
    except Exception as e:
        if verbose:
            print(f"[qfq] {code} 主源失败：{type(e).__name__}: {e}")
        primary = []
    if clean(primary):
        return primary, "primary"

    try:
        from datasource import tushare
        if tushare.available():
            ts_rows = tushare.stock_bars(code, limit=limit, fq="qfq")
            if clean(ts_rows):
                if verbose:
                    print(f"[qfq] {code} 主源复权断层 → 切 Tushare")
                return ts_rows, "tushare"
    except Exception as e:
        if verbose:
            print(f"[qfq] {code} Tushare 回退失败：{type(e).__name__}: {e}")

    if not str(code or "").lower().startswith("pt"):
        try:
            from datasource import hithink
            if hithink.available():
                ht_rows = hithink.stock_bars(code, limit=limit, fq="qfq")
                if clean(ht_rows):
                    if verbose:
                        print(f"[qfq] {code} 主源复权断层 → 切同花顺前复权")
                    return ht_rows, "hithink"
        except Exception as e:
            if verbose:
                print(f"[qfq] {code} 同花顺回退失败：{type(e).__name__}: {e}")
    return primary, "unclean"


def normalize_nodes(nodes: list[dict]) -> list[dict]:
    """把各数据源返回的原始节点统一成标准 bar（升序）

    注意 westock 的收盘价字段叫 last，不是 close；两个都认，避免静默取到 0。
    """
    out = []
    for n in nodes or []:
        d = n.get("date") or n.get("trade_date") or n.get("day")
        if not d:
            continue
        d = str(d)
        if len(d) == 8 and d.isdigit():  # 20261030 → 2026-10-30
            d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        close = n.get("close")
        if close in (None, ""):
            close = n.get("last")
        try:
            bar = {
                "date": d,
                "open": float(n.get("open") or 0),
                "high": float(n.get("high") or 0),
                "low": float(n.get("low") or 0),
                "close": float(close or 0),
                "volume": float(n.get("volume") or n.get("vol") or 0),
                "amount": float(n["amount"]) if n.get("amount") not in (None, "") else None,
                # 换手率（%）原样带下去：日 K 库/长历史缓存里已经回补过（东财 f61），
                # 以前这里把它丢掉，周/月/年 K 聚合就拿不到换手，
                # 只能每次重新请求东财（还有 10 分钟冷却，第二个周期就没值了）。
                "turnover": float(n["turnover"]) if n.get("turnover") not in (None, "") else None,
            }
        except (TypeError, ValueError):
            continue
        if bar["close"] <= 0:  # 收盘价缺失的行没有分析价值，丢弃
            continue
        out.append(bar)
    out.sort(key=lambda x: x["date"])
    return out
