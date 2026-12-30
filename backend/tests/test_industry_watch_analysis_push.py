"""行业追踪 R1-R4 黑盒验收与回归测试：数据兜底、盘后整体+突破筛选、飞书推送与短历史K线。

全套使用临时隔离目录、离线 socket 拦截或本地 127.0.0.1 沙箱回调，绝不触碰生产配置或外网。
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI

from industry_watch import api, feishu, runner
from industry_watch.analysis import _snapshot_aux, screen_topic_breakouts
from industry_watch.archive import append, archive, rows, time_cn
from industry_watch.catalog import BATTERY, POWER, SAMPLES
from industry_watch.market import fetch_closed_quotes, quotes, save_quotes
from industry_watch.service import board
from jobs import industry_watch as iw_job
import main

DAY = "2026-12-28"
PREV_DAY = "2026-12-25"
POST_CLOSE = f"{DAY}T16:30"


def _trading_days(end_day: str, count: int) -> list[str]:
    d = date.fromisoformat(end_day)
    out = []
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= timedelta(days=1)
    out.reverse()
    return out


def _make_bars(
    days: list[str],
    closes: list[float],
    volumes: list[float] | None = None,
) -> list[dict]:
    vols = volumes or [1000.0] * len(days)
    out = []
    for d, c, v in zip(days, closes, vols):
        out.append({
            "date": d,
            "open": round(c * 0.99, 4),
            "high": round(c * 1.01, 4),
            "low": round(c * 0.985, 4),
            "close": round(c, 4),
            "volume": float(v),
            "amount": round(c * float(v) * 100, 2),
        })
    return out


def _asgi_request(app: FastAPI, method: str, path: str, body: bytes | None = None,
                  headers: list[tuple[bytes, bytes]] | None = None,
                  client: tuple[str, int] = ("127.0.0.1", 12345)) -> tuple[int, dict]:
    """直接在进程内走 FastAPI ASGI 链路，真实触发 Body 校验与路由，不依赖 httpx。"""
    hdrs = list(headers or [])
    if body is not None and not any(k.lower() == b"content-type" for k, _ in hdrs):
        hdrs.append((b"content-type", b"application/json"))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": hdrs,
        "client": client,
        "server": ("127.0.0.1", 8100),
    }
    sent = False
    chunks: list[bytes] = []
    status_holder = [500]

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body or b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            status_holder[0] = message["status"]
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    asyncio.run(app(scope, receive, send))
    raw = b"".join(chunks).decode("utf-8", "replace")
    parsed = json.loads(raw) if raw.strip() else {}
    return status_holder[0], parsed


class _FakeSrc:
    """仅用于离线验证 _build_chart 的短历史 K 线桩。"""

    def __init__(self, qfq_bars: list[dict], bfq_bars: list[dict] | None = None):
        self.qfq_bars = qfq_bars
        self.bfq_bars = bfq_bars or qfq_bars

    def fetch_kline(self, codes, limit=420, fq="qfq"):
        bars = self.bfq_bars if fq == "bfq" else self.qfq_bars
        return {c: [dict(b) for b in bars] for c in codes}


class IndustryWatchR1DataAndApiTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "calendar").mkdir(parents=True, exist_ok=True)
        (self.root / "snapshot").mkdir(parents=True, exist_ok=True)
        (self.root / "calendar" / "holidays.json").write_text(
            json.dumps({"coverage": ["2026-01-01", "2027-12-31"], "holidays": []}),
            encoding="utf-8",
        )
        (self.root / "snapshot" / "stock_names.json").write_text(
            json.dumps({"items": [{"code": "sz300450", "name": "先导智能"}]}),
            encoding="utf-8",
        )
        guard = patch("socket.socket.connect", side_effect=AssertionError("禁止外网请求"))
        guard.start()
        self.addCleanup(guard.stop)

    def test_sync_empty_and_omitted_body_and_readonly_get(self):
        test_app = FastAPI()
        test_app.include_router(api.router)
        test_app.state.auth_config = SimpleNamespace(enabled=False, required=False)

        with patch.object(api, "DATA_PATH", self.root), \
             patch.dict(os.environ, {"AUTH_REQUIRED": "0", "STORAGE_READ": "files", "HOST": "127.0.0.1"}), \
             patch.object(api, "_live_sync_options", return_value=dict(provider=None, web_search=None, fetch_quotes=False)):
            # 1. GET /api/industry-watch 必须保持纯只读
            st_get, body_get = _asgi_request(test_app, "GET", "/api/industry-watch")
            self.assertEqual(st_get, 200)
            self.assertFalse(body_get["started"])
            self.assertFalse((self.root / "industry_watch").exists())
            self.assertFalse((self.root / "astock.db").exists())

            # 2. POST /api/industry-watch/send 必须继续返回 404
            st_send, _ = _asgi_request(test_app, "POST", "/api/industry-watch/send", b"{}")
            self.assertEqual(st_send, 404)

            # 3. POST /api/industry-watch/sync 显式空体 {} 返回 200（非 422）
            st_empty, body_empty = _asgi_request(test_app, "POST", "/api/industry-watch/sync", b"{}")
            self.assertEqual(st_empty, 200, body_empty)
            self.assertTrue(body_empty["started"])

            # 4. POST /api/industry-watch/sync 完全省略请求体也返回 200（非 422）
            st_omitted, body_omitted = _asgi_request(test_app, "POST", "/api/industry-watch/sync", None)
            self.assertEqual(st_omitted, 200, body_omitted)
            self.assertTrue(body_omitted["started"])

    def test_multi_source_quote_fallback_tencent_filters_future_bars(self):
        with patch("datasource.hithink.available", return_value=False):
            opts = runner.live_options()
        self.assertIsNone(opts["provider"])
        self.assertTrue(opts["fetch_quotes"])

        days = _trading_days("2026-12-30", 82)
        target_day = "2026-12-28"
        # 包含 target_day 之后的未来交易日 bar（12-29, 12-30），必须被严格过滤
        idx_closes = [3000.0 + i for i in range(82)]
        stock_closes = [20.0] * 79 + [21.5, 25.0, 26.0]  # 12-28 收 21.5；12-29/30 不可泄漏
        stock_vols = [1000.0] * 79 + [1800.0, 5000.0, 5000.0]
        fake_bars = {
            "sh000300": _make_bars(days, idx_closes),
            "sz300450": _make_bars(days, stock_closes, stock_vols),
        }

        with patch("datasource.tencent.TencentSource.fetch_kline", return_value=fake_bars) as tx_mock:
            res = fetch_closed_quotes(None, ["sz300450"], target_day, self.root, time_cn(f"{target_day}T16:30"))

        tx_mock.assert_called_once()
        self.assertIsNotNone(res)
        self.assertEqual(res["date"], target_day)
        row = res["stocks"]["sz300450"]
        self.assertEqual(row["close"], 21.5)
        self.assertGreater(row["pivot60"], 0)
        self.assertAlmostEqual(row["vol_ratio"], 1.8, places=2)
        self.assertLessEqual(row["bars_tail"][-1]["date"], target_day)
        self.assertNotIn("2026-12-29", [b["date"] for b in row.get("bars_tail") or []])

    def test_snapshot_charts_fallback_respects_ready_gate(self):
        days = _trading_days(DAY, 65)
        bars = [[19.0, 20.0 + (0.8 if i == 64 else 0.0), 18.8, 20.9] for i in range(65)]
        vols = [1000.0] * 64 + [1700.0]
        charts_dir = self.root / "snapshot" / "charts"
        charts_dir.mkdir(parents=True, exist_ok=True)
        (charts_dir / "sz300450.json").write_text(
            json.dumps({"code": "sz300450", "generated_at": POST_CLOSE, "dates": days, "bars": bars, "volumes": vols}),
            encoding="utf-8",
        )

        # Case 1: market.json 晚于截止时刻 (20:01 > 20:00) -> ready=False，严禁回退 charts/
        (self.root / "snapshot" / "market.json").write_text(
            json.dumps({"date": DAY, "generated_at": f"{DAY}T20:01:00", "indices": []}),
            encoding="utf-8",
        )
        blocked = quotes(self.root, {"sz300450"}, DAY, PREV_DAY, time_cn(f"{DAY}T20:00"))
        self.assertFalse(blocked["ready"])
        self.assertNotIn("sz300450", blocked["stocks"])

        # 独立缓存只提供指数，不得授权超时的图表及辅助信号。
        save_quotes(self.root, DAY, dict(date=DAY, generated_at=POST_CLOSE, index=0.2, stocks={}))
        aux = self.root / "snapshot" / "breakout_watch.json"
        aux.write_text(json.dumps(dict(as_of=DAY, generated_at=POST_CLOSE, items=[dict(code="sz300450")])))
        cached = quotes(self.root, {"sz300450"}, DAY, PREV_DAY, time_cn(f"{DAY}T20:00"))
        self.assertTrue(cached["ready"])
        self.assertFalse(cached["snapshot_ready"])
        self.assertNotIn("sz300450", cached["stocks"])
        self.assertEqual(_snapshot_aux(self.root, DAY, cached), ({}, {}))

        # Case 2: market.json 合法收盘 -> ready=True，允许回退 charts/
        (self.root / "snapshot" / "market.json").write_text(
            json.dumps({"date": DAY, "generated_at": f"{DAY}T16:00:00", "indices": [{"code": "sh000300", "chg": 0.4}]}),
            encoding="utf-8",
        )
        ok = quotes(self.root, {"sz300450"}, DAY, PREV_DAY, time_cn(f"{DAY}T20:00"))
        self.assertTrue(ok["ready"])
        self.assertIn("sz300450", ok["stocks"])
        self.assertAlmostEqual(ok["stocks"]["sz300450"]["close"], 20.8, places=2)
        self.assertIn("sz300450", _snapshot_aux(self.root, DAY, ok)[0])
        for file in (aux, charts_dir / "sz300450.json"):
            file.write_text(json.dumps(dict(json.loads(file.read_text()), generated_at=f"{DAY}T20:01")))
        late = quotes(self.root, {"sz300450"}, DAY, PREV_DAY, time_cn(f"{DAY}T20:00"))
        self.assertNotIn("sz300450", late["stocks"])
        self.assertEqual(_snapshot_aux(self.root, DAY, late), ({}, {}))

    def test_explicit_missing_return_cannot_be_overwritten_by_older_cache_or_chart(self):
        days = _trading_days(DAY, 28)
        code = "sz300450"
        snap = self.root / "snapshot"
        (snap / "charts").mkdir()
        (snap / "market.json").write_text(json.dumps(dict(date=DAY, generated_at=POST_CLOSE, indices=[])))
        (snap / "charts" / f"{code}.json").write_text(json.dumps(dict(
            code=code, dates=days, generated_at=POST_CLOSE,
            bars=[[100 + i, 101 + i, 99 + i, 102 + i] for i in range(len(days))],
            volumes=[1000] * len(days))))
        for clock, change in (("16:00", 8.), ("17:00", None)):
            save_quotes(self.root, DAY, dict(date=DAY, generated_at=f"{DAY}T{clock}",
                        stocks={code: dict(close=128, chg=0.79, chg5=change)}))
        row = quotes(self.root, {code}, DAY, PREV_DAY, time_cn(f"{DAY}T19:00"))["stocks"][code]
        self.assertIsNone(row["chg5"])
        self.assertAlmostEqual(row["chg20"], (128 / 108 - 1) * 100, places=3)

    def test_chart_fallback_requires_exact_five_and_twenty_day_closes(self):
        days = _trading_days(DAY, 28)
        days = [d for d in days if d not in (days[-6], days[-21])]
        snap = self.root / "snapshot"
        (snap / "charts").mkdir()
        (snap / "market.json").write_text(json.dumps(dict(date=DAY, generated_at=POST_CLOSE, indices=[])))
        (snap / "charts" / "sz300450.json").write_text(json.dumps(dict(
            code="sz300450", dates=days, generated_at=POST_CLOSE,
            bars=[[100 + i, 101 + i, 99 + i, 102 + i] for i in range(len(days))],
            volumes=[1000] * len(days))))
        current = quotes(self.root, {"sz300450"}, DAY, PREV_DAY, time_cn(f"{DAY}T20:00"))
        row = current["stocks"]["sz300450"]
        self.assertGreater(row["chg"], 0)
        self.assertIsNone(row["chg5"])
        self.assertIsNone(row["chg20"])


class IndustryWatchR2AnalysisTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "calendar").mkdir(parents=True, exist_ok=True)
        (self.root / "calendar" / "holidays.json").write_text(
            json.dumps({"coverage": ["2026-01-01", "2027-12-31"], "holidays": []}),
            encoding="utf-8",
        )
        guard = patch("socket.socket.connect", side_effect=AssertionError("禁止外网请求"))
        guard.start()
        self.addCleanup(guard.stop)

    def _init_archive(self, clock: str = f"{PREV_DAY}T17:00"):
        board(self.root, "tester", "collect", now=time_cn(clock), batch=[])

    def _solid_codes(self) -> list[str]:
        return sorted({
            s["code"] for s in SAMPLES
            if s["topic"] == BATTERY and s["code"] and s["stage"] not in ("关联待核", "撤销", "风险")
        })

    def _dc_codes(self) -> list[str]:
        return sorted({
            s["code"] for s in SAMPLES
            if s["topic"] == POWER and s["code"] and s["stage"] not in ("关联待核", "撤销", "风险")
        })

    def test_industry_analysis_regimes_and_link_breakdown(self):
        self._init_archive()
        solid_codes = self._solid_codes()
        dc_codes = self._dc_codes()

        # Insufficient: 无任何行情数据时，regime == insufficient
        empty_rep = board(self.root, "tester", "read", now=time_cn(POST_CLOSE))["report"]
        solid_empty = next(t for t in empty_rep["topics"] if t["key"] == BATTERY)
        self.assertEqual(solid_empty["industry_analysis"]["trend_regime"], "insufficient")

        # Strong vs Divergent vs Weak
        # Solid: >60% 上涨，等权 >0，跑赢沪深300 -> strong
        stocks_strong = {}
        for idx, c in enumerate(solid_codes):
            chg = 2.4 if idx < len(solid_codes) - 2 else -0.4
            stocks_strong[c] = {"code": c, "name": c, "industry": 1.0, "close": 20.0, "chg": chg, "chg5": 4.0, "chg20": 8.0}
        # DC: 龙头暴涨 +18%，其余全跌 -1.2%，广度 < 0.45 且剔除龙头 < 0 -> divergent
        stocks_div = {}
        for idx, c in enumerate(dc_codes):
            chg = 18.0 if idx == 0 else -1.2
            stocks_div[c] = {"code": c, "name": c, "industry": -0.5, "close": 30.0, "chg": chg, "chg5": 1.0, "chg20": 2.0}
        save_quotes(self.root, DAY, {
            "date": DAY,
            "generated_at": f"{DAY}T15:30:00+08:00",
            "index": 0.2,
            "stocks": {**stocks_strong, **stocks_div},
        })
        rep = board(self.root, "tester", "read", now=time_cn(POST_CLOSE))["report"]
        t_solid = next(t for t in rep["topics"] if t["key"] == BATTERY)
        t_dc = next(t for t in rep["topics"] if t["key"] == POWER)
        ia_solid = t_solid["industry_analysis"]
        ia_dc = t_dc["industry_analysis"]

        self.assertEqual(ia_solid["trend_regime"], "strong")
        self.assertGreaterEqual(ia_solid["breadth_ratio"], 0.6)
        self.assertGreater(ia_solid["excess_vs_index"], 0)
        self.assertIsNotNone(ia_solid["excess_vs_sw"])
        self.assertTrue(ia_solid["headline"])
        self.assertTrue(ia_solid["summary"])
        self.assertTrue(ia_solid["key_drivers"])
        self.assertTrue(ia_solid["link_breakdown"])
        self.assertEqual(ia_dc["trend_regime"], "divergent")

        # Weak: 所有股票下跌 -> weak
        stocks_weak = {
            c: {"code": c, "name": c, "industry": -1.5, "close": 18.0, "chg": -2.5, "chg5": -5.0, "chg20": -8.0}
            for c in solid_codes + dc_codes
        }
        save_quotes(self.root, DAY, {
            "date": DAY,
            "generated_at": f"{DAY}T16:00:00+08:00",
            "index": -0.5,
            "stocks": stocks_weak,
        })
        rep_weak = board(self.root, "tester", "read", now=time_cn(POST_CLOSE))["report"]
        self.assertEqual(rep_weak["topics"][0]["industry_analysis"]["trend_regime"], "weak")

    def test_objective_breakout_screening_and_no_full_llm_scan(self):
        self._init_archive()
        days = _trading_days(DAY, 75)
        solid_codes = self._solid_codes()
        self.assertGreaterEqual(len(solid_codes), 10)

        # 选取 3 只制造 3 类客观突破，其余全部保持低位/缩量非突破
        c_pivot = solid_codes[0]
        c_follow = solid_codes[1]
        c_near = solid_codes[2]
        non_breakout_codes = solid_codes[3:]

        bars_map = {
            "sh000300": _make_bars(days, [3000.0 + i * 0.5 for i in range(75)]),
        }
        # 1) pivot_breakout: 前60日最高收盘 20.0，今日放量 1.9x 收 21.2
        bars_map[c_pivot] = _make_bars(
            days,
            [19.0 + (i % 5) * 0.25 for i in range(74)] + [21.2],
            [1000.0] * 74 + [1900.0],
        )
        # 2) recent_followthrough: 3日前放量 1.7x 突破 20.0 至 20.6，今日缩量回踩守住 20.3 (>= 20.0*0.98) 且 chg5 > 0
        c2 = [19.0] * 70 + [19.3, 20.6, 20.3, 20.2, 20.35]
        v2 = [1000.0] * 71 + [1700.0, 1050.0, 1000.0, 1050.0]
        bars_map[c_follow] = _make_bars(days, c2, v2)
        # 3) volume_surge_near_pivot: 前60日最高收盘 20.0（倒数第30天出现），今日放量 1.6x 涨 +3.1% 至 19.7（距前高 -1.5%）
        c3 = [17.8] * 44 + [20.0] + [18.4] * 28 + [19.1, 19.7]
        v3 = [1000.0] * 74 + [1600.0]
        bars_map[c_near] = _make_bars(days, c3, v3)
        # 4) 其余全部非突破（远离前高且缩量）
        for nc in non_breakout_codes:
            c_other = [24.0] + [19.5] * 73 + [19.4]
            bars_map[nc] = _make_bars(days, c_other, [900.0] * 75)

        with patch("datasource.tencent.TencentSource.fetch_kline", return_value=bars_map):
            fetch_closed_quotes(None, solid_codes, DAY, self.root, time_cn(f"{DAY}T15:30"))

        # 确保即使 ai.config() 可用，也绝不会对未突破公司发起 LLM 请求
        with patch.dict(os.environ, INDUSTRY_WATCH_LLM="1"), patch("ai.config", return_value=True), \
             patch("ai.chat_stream") as chat:
            rep = board(self.root, "tester", "read", now=time_cn(POST_CLOSE))["report"]
            chat.assert_not_called()

        t_solid = next(t for t in rep["topics"] if t["key"] == BATTERY)
        breakouts = t_solid["breakouts"]
        by_code = {b["code"]: b for b in breakouts}

        self.assertIn(c_pivot, by_code)
        self.assertEqual(by_code[c_pivot]["breakout_type"], "pivot_breakout")
        self.assertIn(c_follow, by_code)
        self.assertEqual(by_code[c_follow]["breakout_type"], "recent_followthrough")
        self.assertIn(c_near, by_code)
        self.assertEqual(by_code[c_near]["breakout_type"], "volume_surge_near_pivot")
        for nc in non_breakout_codes:
            self.assertNotIn(nc, by_code)

        for b in breakouts:
            self.assertTrue(b["focus_summary"])
            self.assertTrue(b["breakout_label"])

        meta = rep["analysis_meta"]
        self.assertFalse(meta["indiscriminate_full_scan"])
        self.assertEqual(meta["breakout_count"], len(rep["breakouts"]))
        self.assertLessEqual(len(breakouts), 8)
        self.assertLessEqual(len(rep["breakouts"]), 12)
        self.assertTrue(rep["overall_summary"]["headline"])
        self.assertEqual(rep["overall_summary"]["breakout_total"], len(rep["breakouts"]))

        # preview 包含行业整体分析与突破公司摘要
        self.assertIn(t_solid["industry_analysis"]["headline"][:8], rep["preview"])
        self.assertIn(by_code[c_pivot]["name"], rep["preview"])

    def test_local_high_below_sixty_day_pivot_is_not_followthrough(self):
        days = _trading_days(DAY, 75)
        prices, volumes = [95.] * 75, [100.] * 75
        prices[45] = 100.
        prices[-3:] = [98.2, 98.1, 98.4]
        volumes[72] = 180.
        code = "sz300450"
        bars = {code: _make_bars(days, prices, volumes)}
        with patch("datasource.tencent.TencentSource.fetch_kline", return_value=bars):
            fetch_closed_quotes(None, [code], DAY, self.root, time_cn(POST_CLOSE))
        market = quotes(self.root, {code}, DAY, PREV_DAY, time_cn(POST_CLOSE))
        row = market["stocks"][code]
        self.assertEqual(row["pivot60"], 100.)
        self.assertFalse(row.get("recent_breakout"))
        topic = dict(key="test", name="观察", pins=[code], links=[])
        self.assertEqual(screen_topic_breakouts(topic, market, DAY), ([], 1))

    def test_windows_dedup_grades_and_distinct_watch_quotes(self):
        self._init_archive()
        save_quotes(self.root, DAY, dict(date=DAY, generated_at=POST_CLOSE, index=0.33,
                    stocks={s["code"]: dict(close=22, chg=0.8, chg5=9., chg20=17.)
                            for s in SAMPLES if s["code"]}))
        now = time_cn(POST_CLOSE)
        report = board(self.root, "tester", "read", now=now)["report"]
        solid = next(t for t in report["topics"] if t["key"] == BATTERY)
        self.assertEqual(solid["market"]["pool_mode"], "prior_day")
        self.assertEqual(solid["market"]["ref_windows"]["5"]["mean"], 9.)
        for output in (report["preview"], str(solid["industry_analysis"]["key_drivers"]),
                       feishu.build_message(report)["markdown"]):
            self.assertNotIn("+9.00%", output)
            self.assertNotIn("+17.00%", output)
        initial = board(self.root, "new", "collect", now=now, batch=[])["report"]
        card = feishu.build_message(initial)["markdown"]
        self.assertIn("当前名单参考回看", card)
        self.assertIn("+9.00%", card)
        self.assertIn("+17.00%", card)
        grades = solid["industry_analysis"]["company_grades"]
        self.assertEqual((list(grades.values()).count("A"), list(grades.values()).count("B")), (3, 18))
        power = next(t for t in initial["topics"] if t["key"] == POWER)
        formal = {q["code"] for q in power["market"]["stocks"]}
        monitored = {q["code"] for q in power["watch_stocks"] if q["close"] == 22}
        self.assertTrue(formal < monitored)
        self.assertEqual(len(formal), power["market"]["size"])
        self.assertEqual(len(monitored), power["monitored"])

    def test_model_only_for_screened_stocks_cached_and_falls_back(self):
        self._init_archive()
        now = time_cn(POST_CLOSE)
        save_quotes(self.root, DAY, dict(date=DAY, generated_at=POST_CLOSE, index=0.3,
                    stocks={"sz300450": dict(close=21, chg=5, pivot60=20, vol_ratio=1.8),
                            "sz002460": dict(close=11, chg=-1, pivot60=20, vol_ratio=0.8)}))
        summary = "该股收盘放量超过关键点，后续观察成交持续性。"
        with patch.dict(os.environ, INDUSTRY_WATCH_LLM="1"), patch("ai.config", return_value=True), \
             patch("ai.chat_stream", return_value=[summary]) as chat, patch("industry_watch.service.fetch_closed_quotes"):
            def sync(owner):
                return board(self.root, owner, "collect", now=now, batch=[], fetch_quotes=True)["report"]

            rep = sync("tester")
            self.assertEqual(chat.call_count, 1)
            self.assertEqual(chat.call_args.args[0]["code"], "sz300450")
            self.assertIn(summary, rep["preview"])
            for rep in (board(self.root, "tester", "read", now=now)["report"], sync("tester")):
                self.assertEqual(rep["breakouts"][0]["focus_summary"], summary)
                self.assertEqual(rep["breakouts"][0]["summary_source"], "model")
            self.assertEqual(chat.call_count, 1)
            with patch.dict(os.environ, INDUSTRY_WATCH_LLM="0"):
                self.assertNotEqual(sync("off")["breakouts"][0]["focus_summary"], summary)
                self.assertEqual(chat.call_count, 1)
            chat.side_effect = RuntimeError("模拟失败")
            failed = sync("other")["breakouts"][0]
            self.assertTrue(failed["focus_summary"])
            self.assertNotEqual(failed["focus_summary"], summary)
            self.assertEqual(chat.call_count, 2)

    def test_preview_preserves_headline_dedup(self):
        # 构造同公司多条待核新闻，验证 preview 去重不被行业分析/突破段落破坏
        self._init_archive("2026-12-27T18:00")
        items = [
            dict(title=f"龙蟠科技固态电池概念盘中涨超{i}%", time=f"{DAY}T09:3{i}",
                 source="测试", code="sh603906", url=f"https://example.org/lp{i}")
            for i in range(1, 6)
        ] + [
            dict(title="广汽集团：已实现60Ah全固态电芯连续制备", time=f"{DAY}T10:00",
                 source="测试", code="sh601238", url="https://example.org/gac1"),
            dict(title="广汽集团：60Ah全固态电芯连续制备进展", time=f"{DAY}T10:05",
                 source="测试", code="sh601238", url="https://example.org/gac2"),
        ]
        doc = board(self.root, "tester", "collect", now=time_cn(POST_CLOSE), batch=items)
        pv = doc["report"]["preview"]
        self.assertEqual(pv.count("广汽集团"), 1)
        self.assertEqual(pv.count("龙蟠科技"), 1)

    def test_screen_topic_breakouts_ignores_incomplete_bars_tail_without_crashing(self):
        """回归测试：bars_tail 含缺失/非正收盘价时，screen_topic_breakouts 不得因 max() 空序列抛 ValueError。"""
        from industry_watch.analysis import screen_topic_breakouts

        topic = {"key": BATTERY, "name": "固态电池", "links": ["材料"], "ignored": [], "pins": []}
        evidence = [{
            "topic": BATTERY,
            "code": "sz002460",
            "name": "赣锋锂业",
            "link": "材料",
            "stage": "中试",
            "grade": "B",
            "fact": "测试中试进展",
            "check": "跟踪验证",
            "kind": "review",
            "published": DAY,
        }]
        market = {
            "ready": True,
            "index": 0.2,
            "stocks": {
                "sz002460": {
                    "code": "sz002460",
                    "name": "赣锋锂业",
                    "close": 21.2,
                    "chg": 1.5,
                    "chg5": 3.2,
                    "vol_ma20": 1000.0,
                    "vol_ratio": 1.1,
                    "bars_tail": [
                        {"date": "2026-12-23", "close": None, "volume": 1000.0},
                        {"date": "2026-12-24", "close": None, "volume": 1000.0},
                        {"date": "2026-12-25", "close": 21.0, "volume": 1800.0},
                        {"date": DAY, "close": 21.2, "volume": 1100.0},
                    ],
                },
            },
        }
        breakouts, screened = screen_topic_breakouts(topic, market, DAY, evidence=evidence)
        self.assertEqual(screened, 1)
        self.assertIsInstance(breakouts, list)


class IndustryWatchR3FeishuPushTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "calendar").mkdir(parents=True, exist_ok=True)
        (self.root / "calendar" / "holidays.json").write_text(
            json.dumps({"coverage": ["2026-01-01", "2027-12-31"], "holidays": ["2026-12-31"]}),
            encoding="utf-8",
        )
        flags = patch.dict(os.environ, AUTH_REQUIRED="0", STORAGE_READ="files",
                           INDUSTRY_WATCH_PUSH_OWNER="", INDUSTRY_WATCH_FEISHU="1", SCHEDULER_DRY_RUN="0")
        flags.start()
        self.addCleanup(flags.stop)
        save_quotes(self.root, DAY, dict(date=DAY, generated_at=POST_CLOSE, index=0.3,
                    stocks={s["code"]: dict(close=10, chg=1.0) for s in SAMPLES if s["code"]}))
        # 确保已有默认归档
        board(self.root, "local", "collect", now=time_cn(f"{PREV_DAY}T16:00"), batch=[])
        self._sock_guard = patch("socket.socket.connect", side_effect=AssertionError("禁止外网请求"))
        self._sock_guard.start()
        self.addCleanup(self._sock_guard.stop)

    def test_protected_owner_must_be_verified_and_status_is_admin_only(self):
        now = time_cn(f"{DAY}T19:10")
        board(self.root, "user:researcher", "topic", {"name": "私有主题"}, now=time_cn(POST_CLOSE))
        sent = []
        def send(**kwargs):
            sent.append(kwargs["markdown"])
            return True

        with patch.dict(os.environ, AUTH_REQUIRED="1", AUTH_ADMIN_USER="admin"):
            self.assertEqual(feishu.push_daily(self.root, now=now, send_fn=send)["skipped"], "no_owner")
            self.assertFalse(feishu.get_push_status(self.root, now=now)["owner_resolved"])
            board(self.root, "user:default", "collect", now=time_cn(f"{PREV_DAY}T16:00"), batch=[])
            with closing(sqlite3.connect(self.root / "astock.db")) as conn, conn:
                conn.execute("CREATE TABLE users(username,role,owner,disabled)")
                conn.execute("INSERT INTO users VALUES('admin','admin','default',0)")
            self.assertEqual(feishu.resolve_push_owner(self.root), "user:default")
            mismatch = feishu.push_daily(self.root, owner="user:researcher", now=now, dry_run=True)
            self.assertEqual(mismatch["skipped"], "owner_mismatch")
            self.assertTrue(feishu.push_daily(self.root, now=now, send_fn=send)["ok"])
            self.assertEqual(len(sent), 1)
            self.assertNotIn("私有主题", sent[0])
            self.assertEqual(feishu.get_push_status(self.root, now=now)["today_status"], "sent")
            with closing(sqlite3.connect(self.root / "astock.db")) as conn, conn:
                conn.execute("UPDATE users SET disabled=1")
            self.assertIsNone(feishu.resolve_push_owner(self.root))
            req = SimpleNamespace(
                state=SimpleNamespace(user=dict(role="user", owner="researcher")),
                app=SimpleNamespace(state=SimpleNamespace(auth_config=SimpleNamespace(required=True, enabled=True))),
                client=SimpleNamespace(host="127.0.0.1"))
            with patch.object(api, "DATA_PATH", self.root):
                response = api.overview(req)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("push_status", json.loads(response.body))
                with self.assertRaises(api.HTTPException) as denied:
                    api.push_status(req)
                self.assertEqual(denied.exception.status_code, 403)

    def test_concurrent_delivery_reserves_before_sending(self):
        entered, release = threading.Event(), threading.Event()
        calls = []
        now = time_cn(f"{DAY}T19:10")

        def send(**kwargs):
            calls.append(kwargs["title"])
            entered.set()
            return release.wait(5)

        def push():
            return feishu.push_daily(self.root, now=now, send_fn=send)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(push)
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(pool.submit(push).result(timeout=3)["skipped"], "sending")
            finally:
                release.set()
            self.assertEqual(first.result()["status"], "sent")
        self.assertEqual(push()["skipped"], "duplicate")
        self.assertEqual(len(calls), 1)

    def test_failed_can_retry_unknown_does_not_retry(self):
        now = time_cn(f"{DAY}T19:10")
        self.assertEqual(feishu.push_daily(self.root, now=now, send_fn=lambda **kw: False)["status"], "failed")
        calls = []
        def uncertain(**kwargs):
            calls.append(1)
            raise TypeError("模拟回调已投递后异常")
        self.assertEqual(feishu.push_daily(self.root, now=now, send_fn=uncertain)["status"], "unknown")
        self.assertEqual(feishu.push_daily(self.root, now=now, send_fn=uncertain)["skipped"], "unknown")
        self.assertEqual(len(calls), 1)

    def test_test_delivery_isolated_across_days_and_rejects_stale_dates(self):
        now = time_cn(f"{DAY}T19:10")
        calls = []
        def send(**kwargs):
            calls.append(kwargs["title"])
            return True
        for day in ("2026-12-29", "2026-12-22", "bad"):
            with self.assertRaises(ValueError):
                feishu.push_daily(self.root, now=now, day=day, force=True, send_fn=send)
        with self.assertRaisesRegex(ValueError, "重新预览"):
            feishu.push_daily(self.root, now=now, expected_market_day=PREV_DAY, force=True, send_fn=send)
        weekend = time_cn("2026-12-27T10:30")
        self.assertTrue(feishu.push_daily(self.root, now=weekend, force=True, send_fn=send)["test"])
        self.assertTrue(feishu.push_daily(self.root, now=now, force=True, send_fn=send)["test"])
        self.assertIsNone(feishu.get_push_status(self.root, now=now)["last_push"])
        self.assertEqual(feishu.push_daily(self.root, now=now, send_fn=send)["status"], "sent")
        self.assertEqual(["【测试】" in title for title in calls], [True, True, False])
        with archive(self.root, "local", now) as db:
            self.assertEqual([r["day"] for r in rows(db, "push_test")], [DAY, "2026-12-27"])
            self.assertEqual(sum(r["status"] == "sent" for r in rows(db, "push")), 1)

    def test_legacy_weekend_receipt_cannot_block_monday_but_real_delivery_still_counts(self):
        now = time_cn(f"{DAY}T19:10")
        for owner, sent_at in (("local", "2026-12-27T09:00"), ("user:other", f"{DAY}T17:00")):
            board(self.root, owner, "collect", now=time_cn(f"{PREV_DAY}T16:00"), batch=[])
            receipt = dict(status="sent", day=DAY, at=sent_at)
            with archive(self.root, owner, now, write=True) as db:
                append(db, "push", DAY, time_cn(sent_at), receipt)
            path = feishu._delivery_file(self.root, owner, DAY)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(receipt))
        self.assertIsNone(feishu.get_push_status(self.root, now=now)["last_push"])
        self.assertEqual(feishu.push_daily(self.root, now=now, send_fn=lambda **kw: True)["status"], "sent")
        with patch.dict(os.environ, INDUSTRY_WATCH_PUSH_OWNER="other"):
            self.assertEqual(feishu.push_daily(self.root, now=now, send_fn=self.fail)["skipped"], "duplicate")

    def test_dry_run_matches_scheduler_for_manual_and_formal_delivery(self):
        now = time_cn(f"{DAY}T19:10")
        for flag in ("", "yes", "1", "ON", "true"):
            with self.subTest(flag=flag), patch.dict(os.environ, SCHEDULER_DRY_RUN=flag):
                self.assertTrue(feishu.get_push_status(self.root, now=now)["dry_run"])
                for force in (True, False):
                    res = feishu.push_daily(self.root, now=now, force=force, send_fn=self.fail)
                    self.assertEqual(res["skipped"], "dry_run")

    def test_failed_collection_calendar_and_incomplete_quotes_leave_no_receipt(self):
        now = time_cn(f"{DAY}T19:10")
        with patch.object(runner, "live_options", return_value={}), \
             patch.object(runner, "board", side_effect=RuntimeError("采集失败")):
            result = runner.daily(self.root, now=now, send_fn=self.fail)
            self.assertEqual(result["errors"], 1)
            self.assertEqual(result["push"]["skipped"], "not_collected")
        tomorrow = time_cn("2026-12-29T19:10")
        preview = feishu.push_daily(self.root, now=tomorrow, dry_run=True)
        self.assertIn("尚无法判断是否有突破", preview["markdown"])
        self.assertEqual(feishu.push_daily(self.root, now=tomorrow, send_fn=self.fail)["skipped"], "incomplete_quotes")
        save_quotes(self.root, "2026-12-29", dict(date="2026-12-29", generated_at="2026-12-29T17:00",
                    index=0.3, stocks={"sz300450": dict(close=10, chg=1.)}))
        self.assertEqual(feishu.push_daily(self.root, now=tomorrow, send_fn=self.fail)["skipped"], "incomplete_quotes")
        cal = self.root / "calendar" / "holidays.json"
        original = cal.read_text()
        cal.write_text(json.dumps(dict(coverage=["2020-01-01", "2025-12-31"], holidays=[])))
        self.assertEqual(feishu.push_daily(self.root, now=now, send_fn=self.fail)["skipped"], "no_calendar")
        cal.write_text(original)
        self.assertIsNone(feishu.get_push_status(self.root, now=now)["last_push"])
        self.assertEqual(feishu.push_daily(self.root, now=now, send_fn=lambda **kw: True)["status"], "sent")

    def test_daily_push_gating_idempotency_and_single_owner(self):
        calls = []

        def fake_send(*args, **kwargs):
            calls.append((args, kwargs))
            return {"ok": True, "feishu": {"ok": True, "reason": ""}}

        live_opts = dict(provider=None, web_search=None, fetch_quotes=False, disclosure_scan=None)
        with patch.object(runner, "live_options", return_value=live_opts):
            # 1. 休市日 (2026-12-31 在 holidays 中) 跳过推送，errors == 0
            s_hol = runner.daily(self.root, now=time_cn("2026-12-31T19:10"), push=True, send_fn=fake_send)
            self.assertEqual(s_hol["errors"], 0)
            self.assertEqual(len(calls), 0)

            # 2. 盘前 / 盘中 (<15:00) 跳过推送，errors == 0
            s_pre = runner.daily(self.root, now=time_cn(f"{DAY}T14:30"), push=True, send_fn=fake_send)
            self.assertEqual(s_pre["errors"], 0)
            self.assertEqual(len(calls), 0)

            # 3. SCHEDULER_DRY_RUN=1 跳过推送
            with patch.dict(os.environ, {"SCHEDULER_DRY_RUN": "1"}):
                s_dry = runner.daily(self.root, now=time_cn(f"{DAY}T19:10"), push=True, send_fn=fake_send)
                self.assertEqual(s_dry["errors"], 0)
                self.assertEqual(len(calls), 0)

            # 4. 交易日盘后 (>=15:00) 首次推送成功，第二次同日运行幂等跳过
            with patch.dict(os.environ, {"SCHEDULER_DRY_RUN": "0"}):
                s1 = runner.daily(self.root, now=time_cn(f"{DAY}T19:10"), push=True, send_fn=fake_send)
                self.assertEqual(s1["errors"], 0)
                self.assertEqual(len(calls), 1)

                s2 = runner.daily(self.root, now=time_cn(f"{DAY}T19:25"), push=True, send_fn=fake_send)
                self.assertEqual(s2["errors"], 0)
                self.assertEqual(len(calls), 1, "同日重复执行不应重复推送")

    def test_total_source_outage_cannot_use_previous_cached_quotes_to_claim_success(self):
        now = time_cn(f"{DAY}T19:10")
        def unavailable(*args, **kwargs):
            raise RuntimeError("来源不可用")

        opts = dict(web_search=unavailable, disclosure_scan=unavailable, fetch_quotes=True)
        with patch.object(runner, "live_options", return_value=opts), \
             patch("industry_watch.service.fetch_closed_quotes", return_value=None):
            result = runner.daily(self.root, now=now, send_fn=self.fail)
        self.assertEqual(result["push"]["skipped"], "not_collected")
        self.assertIsNone(feishu.get_push_status(self.root, now=now)["last_push"])

    def test_only_target_collection_failure_blocks_delivery(self):
        now = time_cn(f"{DAY}T19:10")
        board(self.root, "user:other", "collect", now=time_cn(POST_CLOSE), batch=[])

        def collect(root, owner, *args, **kwargs):
            if owner != "local":
                raise RuntimeError("其他账户采集失败")
            return board(root, owner, *args, **kwargs)

        with patch.object(runner, "live_options", return_value={}), patch.object(runner, "board", collect):
            res = runner.daily(self.root, now=now, send_fn=lambda **kwargs: True)
            self.assertEqual(res["errors"], 1)
            self.assertEqual(res["archives"], 1)
            self.assertEqual(res["push"]["status"], "sent")

    def test_multi_account_designated_owner_only_pushes_once(self):
        board(self.root, "user:alice", "collect", now=time_cn(f"{PREV_DAY}T16:00"), batch=[])
        board(self.root, "user:bob", "collect", now=time_cn(f"{PREV_DAY}T16:00"), batch=[])
        calls = []

        def fake_send(*args, **kwargs):
            calls.append((args, kwargs))
            return {"ok": True, "feishu": {"ok": True, "reason": ""}}

        live_opts = dict(provider=None, web_search=None, fetch_quotes=False, disclosure_scan=None)
        with patch.object(runner, "live_options", return_value=live_opts), \
             patch.dict(os.environ, {
                 "AUTH_REQUIRED": "1",
                 "AUTH_ADMIN_USER": "admin",
                 "INDUSTRY_WATCH_PUSH_OWNER": "alice",
                 "SCHEDULER_DRY_RUN": "0",
             }):
            res = runner.daily(self.root, now=time_cn(f"{DAY}T19:10"), push=True, send_fn=fake_send)
        self.assertEqual(res["errors"], 0)
        self.assertEqual(len(calls), 1, "多用户模式只能由单一指定归属档案推送一次")

    def test_api_push_endpoints_and_local_mock_webhook_delivery(self):
        received: list[dict] = []

        class _HookHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8")
                received.append(json.loads(raw))
                resp = json.dumps({"code": 0, "msg": "ok"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

            def log_message(self, *args, **kwargs):
                pass

        fixed = patch("industry_watch.feishu.datetime", wraps=datetime)
        fixed.start().now.return_value = time_cn(f"{DAY}T19:10")
        self.addCleanup(fixed.stop)
        # 仅对本用例临时放行本地 127.0.0.1 HTTP mock 服务
        self._sock_guard.stop()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _HookHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)

        test_app = FastAPI()
        test_app.include_router(api.router)
        test_app.state.auth_config = SimpleNamespace(enabled=False, required=False)

        # 未配置任何 webhook 时，绝不能泄露宿主 backend/data/.secrets/notify.json
        with patch.object(api, "DATA_PATH", self.root), \
             patch.dict(os.environ, {
                 "AUTH_REQUIRED": "0",
                 "HOST": "127.0.0.1",
                 "NOTIFY_FEISHU_WEBHOOK": "",
                 "NOTIFY_FEISHU_SECRET": "",
             }):
            st0, d0 = _asgi_request(test_app, "GET", "/api/industry-watch/push/status")
            self.assertEqual(st0, 200)
            self.assertEqual(d0["code"], 0)
            self.assertFalse(d0["data"]["feishu_configured"])
            self.assertEqual(d0["data"]["masked_webhook"], "")

            # dry_run=true 即使未配置 webhook 也返回 Card 2.0 + markdown 预览，零网络调用
            st_dry, d_dry = _asgi_request(
                test_app, "POST", "/api/industry-watch/push/trigger",
                json.dumps({"dry_run": True}).encode("utf-8"),
            )
            self.assertEqual(st_dry, 200)
            self.assertEqual(d_dry["code"], 0)
            self.assertTrue(d_dry["data"]["ok"])
            self.assertTrue(d_dry["data"]["dry_run"])
            self.assertEqual(d_dry["data"]["card"]["schema"], "2.0")
            self.assertTrue(d_dry["data"]["markdown"])
            self.assertEqual(len(received), 0)

        # 注入隔离目录的本地沙箱 webhook 并关闭干跑
        sec_dir = self.root / ".secrets"
        sec_dir.mkdir(parents=True, exist_ok=True)
        (sec_dir / "notify.json").write_text(json.dumps({
            "feishu": {"webhook": f"http://127.0.0.1:{port}/hook", "secret": "test-secret"}
        }), encoding="utf-8")

        with patch.object(api, "DATA_PATH", self.root), \
             patch.dict(os.environ, {
                 "AUTH_REQUIRED": "0",
                 "HOST": "127.0.0.1",
                 "NOTIFY_WEBHOOK_ALLOW_LOCAL": "1",
                 "SCHEDULER_DRY_RUN": "0",
                 "NOTIFY_FEISHU_WEBHOOK": "",
                 "NOTIFY_FEISHU_SECRET": "",
             }):
            # 配置开关持久化在 industry_watch/push_config.json，且顶层目录仍只有允许集合
            st_cfg, d_cfg = _asgi_request(
                test_app, "POST", "/api/industry-watch/push/config",
                json.dumps({"push_enabled": True}).encode("utf-8"),
            )
            self.assertEqual(st_cfg, 200)
            self.assertTrue(d_cfg["data"]["feishu_configured"])
            self.assertTrue(d_cfg["data"]["push_enabled"])
            self.assertNotIn(f":{port}/hook", d_cfg["data"]["masked_webhook"])
            self.assertTrue(
                {p.name for p in self.root.iterdir()}.issubset({"snapshot", "calendar", "industry_watch", ".secrets"})
            )

            # 非 dry_run 触发（使用 force=True 允许任意时间验证发送通道）
            st_send, d_send = _asgi_request(
                test_app, "POST", "/api/industry-watch/push/trigger",
                json.dumps({"dry_run": False, "force": True}).encode("utf-8"),
            )
            self.assertEqual(st_send, 200)
            self.assertTrue(d_send["data"]["ok"], d_send)
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0]["msg_type"], "interactive")
            self.assertEqual(received[0]["card"]["schema"], "2.0")
            self.assertIn("sign", received[0])

            self.assertIn("测试", received[0]["card"]["header"]["title"]["content"])
            # 测试发送不占用正式回执，正式发送成功后才判重。
            st_live, d_live = _asgi_request(
                test_app, "POST", "/api/industry-watch/push/trigger",
                json.dumps({"dry_run": False}).encode("utf-8"),
            )
            self.assertEqual(st_live, 200)
            self.assertEqual(d_live["data"]["status"], "sent")
            self.assertEqual(len(received), 2)
            st_dup, d_dup = _asgi_request(
                test_app, "POST", "/api/industry-watch/push/trigger",
                json.dumps({"dry_run": False, "force": False}).encode("utf-8"),
            )
            self.assertEqual(st_dup, 200)
            self.assertEqual(d_dup["data"].get("skipped"), "duplicate")
            self.assertEqual(len(received), 2)

    def test_jobs_cli_daily_respects_no_push_and_dry_run_push(self):
        with patch.object(iw_job, "DATA_PATH", self.root), \
             patch("industry_watch.runner.daily", return_value={"archives": 1, "topics": 2, "discovered": 0, "changes": 0, "checked": 0, "gaps": 0, "errors": 0}) as daily_mock, \
             patch("sys.argv", ["jobs.industry_watch", "--daily", "--no-push"]):
            iw_job.main()
        daily_mock.assert_called_once()
        self.assertIs(daily_mock.call_args.kwargs.get("push"), False)


class ShortHistoryChartFallbackR4Tests(unittest.TestCase):
    def test_build_chart_supports_short_history_qfq_and_bfq(self):
        days = _trading_days(DAY, 45)
        qfq_bars = _make_bars(days, [20.0 + i * 0.1 for i in range(45)])
        bfq_bars = _make_bars(days, [40.0 + i * 0.2 for i in range(45)])
        fake_src = _FakeSrc(qfq_bars, bfq_bars)

        with TemporaryDirectory() as td, \
             patch.object(main, "DATA_DIR", td), \
             patch.object(main, "SNAP", os.path.join(td, "snapshot")), \
             patch.object(main, "CHARTS", os.path.join(td, "snapshot", "charts")), \
             patch.object(main, "_src", return_value=fake_src), \
             patch.object(main, "_bench", return_value=qfq_bars), \
             patch.object(main, "_attach_turnover"), \
             patch("integrity.expected_day", return_value=DAY):
            q_payload = main._build_chart("sz300999", fq="qfq")
            self.assertIsNotNone(q_payload)
            self.assertEqual(len(q_payload["dates"]), 45)
            self.assertEqual(len(q_payload["bars"]), 45)
            self.assertIsNone(q_payload["last"]["stage"])
            self.assertEqual(q_payload["last"]["sub"], "数据积累中")
            self.assertTrue(all(v is None for v in q_payload["ma250"]))
            self.assertIsNotNone(q_payload["ma30"][-1])

            b_payload = main._build_chart("sz300999", fq="bfq")
            self.assertIsNotNone(b_payload)
            self.assertEqual(b_payload["fq"], "bfq")
            self.assertEqual(len(b_payload["bars"]), 45)
            self.assertAlmostEqual(b_payload["last"]["close"], bfq_bars[-1]["close"], places=2)


if __name__ == "__main__":
    unittest.main()
