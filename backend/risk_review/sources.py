"""只获取评测可见的证据。评测进程的网络缓存与官网分开。"""
from collections import Counter
from datetime import date, timedelta
import re
import time
from urllib.parse import urlencode

from datasource import hithink as ht, nethttp
from datasource.tencent import TencentSource
import integrity
from .scoring import iso, market_data, num, assess, post_zt_divergence


def financials(rows, day):
    # 同期比较必须使用截至评测日已披露的版本，报告期末不是披露日。
    periods = {}
    for r in rows:
        end = ht._ms_to_day(r.get("period_end_ms"))
        pub = ht._ms_to_day(r.get("report_date_ms"))
        if not end or not pub or not end <= pub <= day:
            continue
        if end not in periods or pub > periods[end][0]:
            periods[end] = (pub, r)
    if not periods:
        return {}
    end = max(periods)
    pub, row = periods[end]
    prev = periods.get(str(int(end[:4]) - 1) + end[4:], ("", {}))[1]

    def yoy(k):
        value, base = num(row.get(k)), num(prev.get(k))
        if value is not None and base and base > 0:
            return (value / base - 1) * 100

    rev, net = num(row.get("operating_income")), num(row.get("parent_holder_net_profit"))
    return dict(period=end, published=pub, revenue_yoy=yoy("operating_income"),
                profit_yoy=yoy("parent_holder_net_profit"),
                margin=net/rev*100 if rev and rev > 0 and net is not None else None)


def bulk_finance(codes, day):
    """多只同时获取，按公告日期约束。返回空缺的公司再查同花顺。"""
    tickers = {ht.code_to_ths(c): c for c in codes}
    group = ",".join(f'"{k}"' for k in tickers)
    fields = ("SECUCODE,REPORT_DATE,NOTICE_DATE,TOTALOPERATEREVE,PARENTNETPROFIT,"
              "TOTALOPERATEREVETZ,PARENTNETPROFITTZ")
    cutoff = (date.fromisoformat(day) - timedelta(days=185)).isoformat()
    params = dict(reportName="RPT_F10_FINANCE_MAINFINADATA", columns=fields,
                  filter=f"""(SECUCODE in ({group}))(NOTICE_DATE<='{day}')(REPORT_DATE>='{cutoff}')""",
                  pageNumber=1, pageSize=50, sortColumns="REPORT_DATE,NOTICE_DATE",
                  sortTypes="-1,-1", source="HSF10", client="PC")
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get?" + urlencode(params)
    payload = nethttp.http_json(url, timeout=6, retry=0)
    if not payload.get("success"):
        raise ValueError("财报源未成功返回")
    rows = (payload.get("result") or {}).get("data") or []
    by_code = {}
    for r in rows:
        code = tickers.get(r.get("SECUCODE"))
        period, pub = iso(r.get("REPORT_DATE")), iso(r.get("NOTICE_DATE"))
        if not code or not cutoff <= period <= pub <= day:
            continue
        old = by_code.get(code)
        if old and (period, pub) <= (old["period"], old["published"]):
            continue
        rev, profit = num(r.get("TOTALOPERATEREVE")), num(r.get("PARENTNETPROFIT"))
        by_code[code] = dict(period=period, published=pub, revenue_yoy=num(r.get("TOTALOPERATEREVETZ")),
                             profit_yoy=num(r.get("PARENTNETPROFITTZ")),
                             margin=profit/rev*100 if rev and rev > 0 and profit is not None else None)
    return by_code


def _board_member_key(row):
    code = ht.ths_to_code(row.get("thscode") or "")
    if code:
        return code, True
    # 同花顺全榜会包含深/沪 B 股（200xxx / 900xxx），其 thscode 为 None 但计入 stock_count。
    ticker = str(row.get("ticker") or "").strip()
    if not row.get("thscode") and re.fullmatch(r"(?:200|900)\d{3}", ticker):
        return "b:" + ticker, False
    return "", False


def board_codes(payload, day, kind):
    if payload.get("trade_date") != day or payload.get("board_type") != kind:
        return None
    rows = payload.get("stock_items") or []
    seen, a_codes = set(), set()
    for r in rows:
        key, is_a = _board_member_key(r)
        if key:
            seen.add(key)
            if is_a:
                a_codes.add(key)
    # 接口空包/不完整榜单（或 A 股条目缺少 thscode）不能证明没有风险。
    if (not seen or len(seen) != payload.get("stock_count")
            or len(rows) != payload.get("count")):
        return None
    if kind == "all":
        # 游资专题接口只返回部分席位。使用日期与总条数均核对过的全榜记录，仅返回 A 股代码。
        out = set()
        for r in rows:
            if num(r.get("hot_money_net_value")) is not None:
                code = ht.ths_to_code(r.get("thscode") or "")
                if code:
                    out.add(code)
        return out
    return a_codes


def shareholders(code, day):
    # 原版框架的流通股东维度仅用于持仓背景，排除未知披露日及混期。
    params = dict(reportName="RPT_F10_EH_FREEHOLDERS",
                  columns="END_DATE,HOLDER_NAME,HOLD_RATIO,HOLDER_RANK,NOTICE_DATE",
                  filter=f'(SECUCODE="{ht.code_to_ths(code)}")', pageSize=10,
                  sortColumns="END_DATE,HOLDER_RANK", sortTypes="-1,1", source="HSF10", client="PC")
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get?" + urlencode(params)
    rows = (nethttp.http_json(url, timeout=5, retry=0).get("result") or {}).get("data") or []
    if len(rows) != 10 or len({r.get("HOLDER_RANK") for r in rows}) != 10:
        return None
    period = iso(rows[0].get("END_DATE"))
    if not period or not all(iso(r.get("END_DATE")) == period and
                             period <= iso(r.get("NOTICE_DATE")) <= day and
                             num(r.get("HOLD_RATIO")) is not None for r in rows):
        return None
    total = sum(r["HOLD_RATIO"] for r in rows)
    if 0 < total <= 100:
        return f"{period} 前十大流通股东合计持股比例 {total:.1f}%"


def closing_quote(q, day):
    stamp = str(q.get("quote_time") or "")
    if (q.get("quote_date") == day and re.fullmatch(day.replace("-", "") + r"15[0-5]\d[0-5]\d", stamp)
            and integrity.positive(q.get("price"))):
        return q
    return {}


class Collector:
    def __init__(self, root, day, preview, budget=840):
        self.root, self.day, self.preview = root, day, preview
        self.until = time.monotonic() + budget
        self.failures = Counter()
        self.network = ht.available()
        self.errors = 0

    def call(self, fn, *args, **kwargs):
        if not self.network or self.errors >= 4 or time.monotonic() >= self.until:
            self.failures["未请求"] += 1
            return None
        try:
            data = fn(*args, **kwargs)
            self.errors = 0
            return data
        except Exception:
            self.errors += 1
            self.failures[fn.__name__] += 1
            return None

    def collect(self, targets, quotes):
        day = self.day
        # 补充持仓和关注池报价时保留原始快照，发布前仍需与磁盘二次核对。
        quotes = dict(quotes)
        codes = list(targets)
        raw = integrity.read(self.root/"raw/klines.json", {})
        if not self.preview:
            src = TencentSource()
            try:
                missing = [c for c in codes if not quotes.get(c)]
                if missing:
                    for c, q in src.snapshots(missing).items():
                        quotes[c] = closing_quote(q, day)
            except Exception:
                self.failures["收盘报价"] += 1
            finally:
                src.close()
        boards = {}
        for key, kind in [("hot", "all"), ("org", "org")]:
            payload = self.call(ht.dragon_tiger_list, day, kind) or {}
            boards[key] = board_codes(payload, day, kind)
        bars = {}
        for i in range(0, len(codes), 10):
            batch = self.call(ht.stock_bars_batch, codes[i:i+10], limit=260, end=day) or {}
            bars.update(batch)
            if i >= 20 and not bars:
                break
        # 当前新闻、异动和估值只用于当天背景，预览不调用最新值。
        valuations, anomaly = {}, {}
        if not self.preview:
            anomaly = self.call(ht.anomaly_analysis) or {}
            for i in range(0, len(codes), 50):
                valuations.update(self.call(ht.valuations, codes[i:i+50]) or {})
        financial = {}
        for i in range(0, len(codes), 16):
            if time.monotonic() >= self.until:
                break
            try:
                financial.update(bulk_finance(codes[i:i+16], day))
            except Exception:
                self.failures["批量财报"] += 1
                if self.failures["批量财报"] >= 2:
                    break
        results = []
        for code, item in targets.items():
            local = integrity.read(self.root/"profile"/(code+".json"), {}) or {}
            if local.get("code") != code or iso(local.get("fetched_at")) != day:
                local = {}
            basic = local.get("basic") or {}
            cached = closing_quote(dict(basic, quote_time=basic.get("time"), quote_date=day), day)
            q = quotes.get(code) or cached
            rows = bars.get(code) or (raw.get(code) or {}).get("nodes") or []
            market = market_data(day, rows, q)
            context = []
            held = "held" in item["sources"]
            focus = "focus" in item["sources"]
            finance = financial.get(code, {})
            notices = (local.get("notices") or {}).get("items")
            # 首期优先为持仓和关注买点补公告，预览禁止采集无日期的当前资讯。
            if not self.preview or held or focus:
                if not finance:
                    finance = financials(self.call(ht.financial_income, code, limit=8) or [], day)
                if not self.preview or not notices:
                    notices = self.call(ht.news_notices, code, limit=30) or notices
            if not self.preview and held:
                from profile import basic as get_basic
                try:
                    b = get_basic(code)
                    b = closing_quote(dict(b, quote_time=b.get("time"), quote_date=day), day)
                    if b:
                        cached = b
                except Exception:
                    self.failures["持仓估值"] += 1
                try:
                    note = shareholders(code, day)
                    if note:
                        context.append(note)
                except Exception:
                    self.failures["股东"] += 1
            pe = num((valuations.get(code) or {}).get("pe_ttm")) or num(cached.get("pe_ttm"))
            cap = num(cached.get("float_mktcap"))
            if pe is not None:
                context.append(f"滚动市盈率 {pe:.1f} 倍" if pe > 0 else "滚动市盈率无正值")
            if cap and cap > 0:
                context.append(f"流通市值 {cap:,.1f} 亿元")
            detail = anomaly.get(code) or {}
            if detail.get("date") == day and detail.get("tag"):
                context.append("同花顺异动 · " + str(detail["tag"])[:50])
            if not self.preview and (held or focus):
                news = self.call(ht.news_stock_timeline, code, size=5) or []
                for n in news:
                    if iso(n.get("date")) == day and n.get("title"):
                        context.append("当日资讯 · " + str(n["title"])[:85])
                        break
            events = {k: code in v if v is not None else None for k, v in boards.items()}
            events.update(notices=notices, notice_day=day, board_day=day)
            chip = integrity.read(self.root/"reports"/"chips"/day/(code+".json"), {}) or {}
            tail = post_zt_divergence(code, day, rows)
            result = assess(day, market, finance, events,
                            chip if chip.get("code") == code else {}, tail_risk=tail)
            results.append({**item, **result, "context":context})
        return results

