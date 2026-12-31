import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import Response

import integrity
import main

CN_TZ = timezone(timedelta(hours=8))
CODE = "sh600519"
PREV_DAY = "2026-12-28"
TODAY = "2026-12-29"


def _make_chart_payload(code: str = CODE, fq: str = "qfq", count: int = 70, last_date: str = PREV_DAY) -> dict:
    # Build deterministic, split-free synthetic daily bars ending on last_date
    end_dt = datetime.strptime(last_date, "%Y-%m-%d").date()
    dates = []
    d = end_dt
    while len(dates) < count:
        if d.weekday() < 5:
            dates.append(d.isoformat())
        d -= timedelta(days=1)
    dates.reverse()

    bars = []
    volumes = []
    turnover = []
    closes = []
    for i in range(count):
        base = 100.0 + i * 0.25
        op = round(base, 2)
        cl = round(base + 0.15, 2)
        lo = round(base - 0.3, 2)
        hi = round(base + 0.45, 2)
        bars.append([op, cl, lo, hi])
        closes.append(cl)
        volumes.append(10000 + i * 100)
        turnover.append(round(1.1 + i * 0.01, 2))

    def _ma(n: int):
        out = []
        for idx in range(count):
            if idx + 1 < n:
                out.append(None)
            else:
                out.append(round(sum(closes[idx + 1 - n: idx + 1]) / n, 2))
        return out

    pivot_line = [
        round(max(closes[idx - 60: idx]), 2) if idx >= 60 else None
        for idx in range(count)
    ]
    return {
        "code": code,
        "name": "贵州茅台",
        "fq": fq,
        "dates": dates,
        "bars": bars,
        "volumes": volumes,
        "turnover": turnover,
        "pivot_line": pivot_line,
        "ma30": _ma(30),
        "ma60": _ma(60),
        "ma120": _ma(120),
        "ma250": _ma(250),
        "bands": [{"start": dates[0], "end": dates[-1], "stage": 2, "sub": "S2A"}],
        "pivots": [{"date": dates[-3], "price": round(closes[-3] + 1.5, 2), "score": 88}],
        "signals": [{"type": "buy", "date": dates[-2], "price": closes[-2], "stop": round(closes[-2] - 3.5, 2)}],
        "last": {
            "close": closes[-1],
            "stage": 2,
            "sub": "S2A",
            "confirmed": "S2A",
            "stop": round(closes[-2] - 3.5, 2),
            "pivot": round(closes[-3] + 1.5, 2),
            "rs60": 12.4,
            "dist52": -3.1,
        },
    }


def _fake_datetime_cls(fixed_cn_now: datetime):
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_cn_now.replace(tzinfo=None)
            return fixed_cn_now.astimezone(tz)

    return _FixedDatetime


class ChartLiveOverlayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data_dir = self.root / "data"
        self.snap_dir = self.data_dir / "snapshot"
        self.charts_dir = self.snap_dir / "charts"
        self.charts_dir.mkdir(parents=True, exist_ok=True)
        self.cal_path = self.data_dir / "calendar" / "holidays.json"
        self.cal_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_calendar()
        (self.snap_dir / "market.json").write_text(
            json.dumps({"date": PREV_DAY, "generated_at": f"{PREV_DAY} 16:00:00", "coverage": {}}),
            encoding="utf-8",
        )

    def _write_calendar(self, holidays=None, extra_sessions=None):
        self.cal_path.write_text(
            json.dumps({"holidays": holidays or [], "extra_sessions": extra_sessions or []}),
            encoding="utf-8",
        )

    def _write_chart_cache(self, payload: dict, code: str = CODE, fq: str = "qfq") -> Path:
        name = f"{code}.json" if fq == "qfq" else f"{code}_{fq}.json"
        p = self.charts_dir / name
        p.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return p

    def _call_chart(self, now_cn: datetime, *, code: str = CODE, period: str = "day",
                    fq: str = "qfq", live: int = 0, quotes=None, expected_day_str: str = PREV_DAY,
                    skip_turnover: bool = False):
        fixed_dt = _fake_datetime_cls(now_cn)
        quote_map = {} if quotes is None else quotes
        with patch.object(main, "DATA_DIR", str(self.data_dir)), \
             patch.object(main, "SNAP", str(self.snap_dir)), \
             patch.object(main, "CHARTS", str(self.charts_dir)), \
             patch.object(main, "datetime", fixed_dt), \
             patch.object(integrity, "expected_day", return_value=expected_day_str), \
             patch.dict(os.environ, {"ASTOCK_CALENDAR": str(self.cal_path)}), \
             patch.object(main, "_fetch_live_quotes", return_value=quote_map) as fetch_mock, \
             patch.object(main, "_write_chart") as write_mock:
            if skip_turnover:
                with patch.object(main, "_ensure_turnover"):
                    res = main.chart(code, Response(), period=period, fq=fq, live=live)
            else:
                res = main.chart(code, Response(), period=period, fq=fq, live=live)
        return res, fetch_mock, write_mock

    def test_trading_hours_live_overlay_does_not_mutate_disk_cache(self):
        payload = _make_chart_payload()
        cache_path = self._write_chart_cache(payload)
        before_bytes = cache_path.read_bytes()
        before_mtime = cache_path.stat().st_mtime_ns

        now_cn = datetime(2026, 12, 29, 10, 30, 0, tzinfo=CN_TZ)
        quote = {
            "open": 118.0,
            "price": 120.5,
            "low": 117.2,
            "high": 121.0,
            "prev": payload["bars"][-1][1],
            "chg": 2.64,
            "volume": 35000,
            "turnover": 2.35,
            "quote_date": TODAY,
            "quote_time": "20261229102945",
        }
        res, fetch_mock, write_mock = self._call_chart(
            now_cn, live=1, quotes={CODE: quote}
        )
        data = res["data"]

        fetch_mock.assert_called_once_with([CODE])
        write_mock.assert_not_called()
        self.assertEqual(cache_path.read_bytes(), before_bytes)
        self.assertEqual(cache_path.stat().st_mtime_ns, before_mtime)

        self.assertTrue(data["is_live"])
        self.assertTrue(data["trading_hours"])
        self.assertEqual(data["session_state"], "盘中")
        self.assertEqual(len(data["dates"]), len(payload["dates"]) + 1)
        self.assertEqual(data["dates"][-1], TODAY)
        self.assertEqual(data["bars"][-1], [118.0, 120.5, 117.2, 121.0])
        self.assertEqual(data["volumes"][-1], 35000)
        self.assertEqual(data["turnover"][-1], 2.35)
        self.assertEqual(
            data["live_bar"],
            {
                "date": TODAY,
                "open": 118.0,
                "close": 120.5,
                "low": 117.2,
                "high": 121.0,
                "volume": 35000,
                "turnover": 2.35,
                "prev_close": payload["bars"][-1][1],
                "chg": 2.64,
                "quote_time": "20261229102945",
                "source": "tencent",
            },
        )
        for key in ("volumes", "turnover", "pivot_line", "ma30", "ma60", "ma120", "ma250"):
            self.assertEqual(len(data[key]), len(data["dates"]), f"{key} length mismatch")

    def test_signal_and_stage_isolation_between_live_and_baseline(self):
        payload = _make_chart_payload()
        self._write_chart_cache(payload)
        now_cn = datetime(2026, 12, 29, 10, 30, 0, tzinfo=CN_TZ)
        quote = {
            "open": 130.0,
            "price": 135.0,
            "low": 129.0,
            "high": 136.0,
            "prev": payload["bars"][-1][1],
            "volume": 99999,
            "turnover": 8.8,
            "quote_date": TODAY,
            "quote_time": "20261229102950",
        }
        base_res, _, _ = self._call_chart(now_cn, live=0)
        live_res, _, _ = self._call_chart(now_cn, live=1, quotes={CODE: quote})
        base = base_res["data"]
        live = live_res["data"]

        self.assertEqual(live["bands"], base["bands"])
        self.assertEqual(live["pivots"], base["pivots"])
        self.assertEqual(live["signals"], base["signals"])
        self.assertEqual(live["signals"][-1]["stop"], base["signals"][-1]["stop"])
        for field in ("stage", "sub", "confirmed", "stop", "pivot", "rs60", "dist52", "close"):
            self.assertEqual(live["last"][field], base["last"][field], f"last.{field} altered")

    def test_toggle_off_default_skips_quote_fetch_and_appends_no_bar(self):
        payload = _make_chart_payload()
        self._write_chart_cache(payload)
        now_cn = datetime(2026, 12, 29, 10, 30, 0, tzinfo=CN_TZ)

        res, fetch_mock, _ = self._call_chart(now_cn, live=0)
        data = res["data"]

        fetch_mock.assert_not_called()
        self.assertFalse(data["is_live"])
        self.assertIsNone(data["live_bar"])
        self.assertTrue(data["trading_hours"])
        self.assertEqual(data["dates"], payload["dates"])
        self.assertEqual(data["bars"], payload["bars"])

    def test_outside_trading_hours_preopen_postclose_weekend_and_holiday(self):
        payload = _make_chart_payload()
        self._write_chart_cache(payload)
        quote = {
            "open": 118.0,
            "price": 119.0,
            "low": 117.5,
            "high": 119.5,
            "quote_date": TODAY,
            "quote_time": "20261229092000",
        }

        # Pre-open 09:20
        res_pre, fetch_pre, _ = self._call_chart(
            datetime(2026, 12, 29, 9, 20, 0, tzinfo=CN_TZ), live=1, quotes={CODE: quote}
        )
        fetch_pre.assert_not_called()
        self.assertFalse(res_pre["data"]["is_live"])
        self.assertIsNone(res_pre["data"]["live_bar"])
        self.assertFalse(res_pre["data"]["trading_hours"])
        self.assertEqual(res_pre["data"]["session_state"], "盘前")
        self.assertEqual(res_pre["data"]["dates"], payload["dates"])

        # Post-close 15:05 (expected_day is TODAY, so keep cache on PREV_DAY with expected_day_str=PREV_DAY or TODAY)
        res_post, fetch_post, _ = self._call_chart(
            datetime(2026, 12, 29, 15, 5, 0, tzinfo=CN_TZ),
            live=1,
            quotes={CODE: {**quote, "quote_time": "20261229150000"}},
            expected_day_str=PREV_DAY,
        )
        fetch_post.assert_not_called()
        self.assertFalse(res_post["data"]["is_live"])
        self.assertIsNone(res_post["data"]["live_bar"])
        self.assertFalse(res_post["data"]["trading_hours"])
        self.assertEqual(res_post["data"]["session_state"], "盘后")

        # Weekend Sunday 10:30
        res_wknd, fetch_wknd, _ = self._call_chart(
            datetime(2026, 12, 27, 10, 30, 0, tzinfo=CN_TZ),
            live=1,
            quotes={CODE: {**quote, "quote_date": "2026-12-27", "quote_time": "20261227103000"}},
        )
        fetch_wknd.assert_not_called()
        self.assertFalse(res_wknd["data"]["is_live"])
        self.assertIsNone(res_wknd["data"]["live_bar"])
        self.assertFalse(res_wknd["data"]["trading_hours"])
        self.assertEqual(res_wknd["data"]["session_state"], "休市")

        # Weekday Holiday (休市)
        self._write_calendar(holidays=[TODAY])
        res_hol, fetch_hol, _ = self._call_chart(
            datetime(2026, 12, 29, 10, 30, 0, tzinfo=CN_TZ),
            live=1,
            quotes={CODE: {**quote, "quote_time": "20261229102945"}},
        )
        fetch_hol.assert_not_called()
        self.assertFalse(res_hol["data"]["is_live"])
        self.assertIsNone(res_hol["data"]["live_bar"])
        self.assertFalse(res_hol["data"]["trading_hours"])
        self.assertEqual(res_hol["data"]["session_state"], "休市")

    def test_lunch_break_shows_morning_bar_with_hithink_timestamp_normalization(self):
        payload = _make_chart_payload()
        self._write_chart_cache(payload)
        lunch_now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=CN_TZ)
        morning_ts_ms = int(datetime(2026, 12, 29, 11, 30, 0, tzinfo=CN_TZ).timestamp() * 1000)

        hithink_quote = {
            "open": 118.2,
            "price": 119.8,
            "low": 117.9,
            "high": 120.1,
            "volume": 22000,
            "turnover": 1.48,
            "quote_date": TODAY,
            "timestamp": morning_ts_ms,
            "source": "hithink",
        }
        res, _, _ = self._call_chart(lunch_now, live=1, quotes={CODE: hithink_quote})
        data = res["data"]
        self.assertTrue(data["is_live"])
        self.assertFalse(data["trading_hours"])
        self.assertEqual(data["session_state"], "午休")
        self.assertEqual(data["live_bar"]["quote_time"], "20261229113000")
        self.assertEqual(data["live_bar"]["source"], "hithink")
        self.assertEqual(len(data["dates"]), len(payload["dates"]) + 1)

        # Quote before 11:25 during lunch break should be rejected
        early_ts_ms = int(datetime(2026, 12, 29, 11, 20, 0, tzinfo=CN_TZ).timestamp() * 1000)
        res_early, _, _ = self._call_chart(
            lunch_now, live=1, quotes={CODE: {**hithink_quote, "timestamp": early_ts_ms}}
        )
        self.assertFalse(res_early["data"]["is_live"])
        self.assertIsNone(res_early["data"]["live_bar"])

    def test_already_closed_today_in_cache_avoids_duplicate_bar(self):
        payload = _make_chart_payload(last_date=TODAY)
        self._write_chart_cache(payload)
        (self.snap_dir / "market.json").write_text(
            json.dumps({"date": TODAY, "generated_at": f"{TODAY} 15:30:00", "coverage": {}}),
            encoding="utf-8",
        )
        now_cn = datetime(2026, 12, 29, 14, 0, 0, tzinfo=CN_TZ)
        res, fetch_mock, _ = self._call_chart(
            now_cn,
            live=1,
            quotes={CODE: {"open": 120, "price": 121, "low": 119, "high": 122, "quote_date": TODAY, "quote_time": "20261229135950"}},
            expected_day_str=TODAY,
        )
        data = res["data"]
        fetch_mock.assert_not_called()
        self.assertFalse(data["is_live"])
        self.assertIsNone(data["live_bar"])
        self.assertEqual(len(data["dates"]), len(payload["dates"]))
        self.assertEqual(data["dates"][-1], TODAY)

    def test_missing_stale_and_invalid_quotes_fall_back_gracefully(self):
        payload = _make_chart_payload()
        self._write_chart_cache(payload)
        now_cn = datetime(2026, 12, 29, 10, 30, 0, tzinfo=CN_TZ)

        cases = [
            ("missing", {}),
            ("stale_over_120s", {CODE: {"open": 118, "price": 119, "low": 117, "high": 120, "quote_date": TODAY, "quote_time": "20261229102500"}}),
            ("wrong_quote_date", {CODE: {"open": 118, "price": 119, "low": 117, "high": 120, "quote_date": PREV_DAY, "quote_time": "20261229102950"}}),
            ("low_gt_open", {CODE: {"open": 118, "price": 119, "low": 119.5, "high": 120, "quote_date": TODAY, "quote_time": "20261229102950"}}),
            ("zero_open", {CODE: {"open": 0, "price": 119, "low": 0, "high": 120, "quote_date": TODAY, "quote_time": "20261229102950"}}),
            ("high_lt_close", {CODE: {"open": 118, "price": 121, "low": 117, "high": 120, "quote_date": TODAY, "quote_time": "20261229102950"}}),
        ]
        for label, quotes in cases:
            with self.subTest(case=label):
                res, _, _ = self._call_chart(now_cn, live=1, quotes=quotes)
                data = res["data"]
                self.assertFalse(data["is_live"])
                self.assertIsNone(data["live_bar"])
                self.assertEqual(data["dates"], payload["dates"])
                self.assertEqual(data["bars"], payload["bars"])

    def test_hfq_non_day_periods_and_sector_pt_do_not_append_live_bar(self):
        # fq=hfq
        hfq_payload = _make_chart_payload(fq="hfq")
        self._write_chart_cache(hfq_payload, fq="hfq")
        now_cn = datetime(2026, 12, 29, 10, 30, 0, tzinfo=CN_TZ)
        res_hfq, fetch_hfq, _ = self._call_chart(
            now_cn, fq="hfq", live=1,
            quotes={CODE: {"open": 118, "price": 120, "low": 117, "high": 121, "quote_date": TODAY, "quote_time": "20261229102950"}},
        )
        fetch_hfq.assert_not_called()
        self.assertFalse(res_hfq["data"]["is_live"])
        self.assertIsNone(res_hfq["data"]["live_bar"])
        self.assertEqual(res_hfq["data"]["dates"], hfq_payload["dates"])

        # period=week and period=month
        for period in ("week", "month"):
            with self.subTest(period=period):
                agg_payload = _make_chart_payload(count=20)
                with patch("engines.periods.build", return_value=agg_payload):
                    res_p, fetch_p, _ = self._call_chart(now_cn, period=period, live=1)
                fetch_p.assert_not_called()
                self.assertFalse(res_p["data"]["is_live"])
                self.assertIsNone(res_p["data"]["live_bar"])
                self.assertEqual(res_p["data"]["dates"], agg_payload["dates"])

        # pt* sector code
        pt_code = "pt0001"
        pt_payload = _make_chart_payload(code=pt_code)
        self._write_chart_cache(pt_payload, code=pt_code)
        overview_rows = [{"code": pt_code, "data_status": "ok", "as_of": pt_payload["dates"][-1]}]
        with patch.object(integrity, "overview", return_value=({}, overview_rows)):
            res_pt, fetch_pt, _ = self._call_chart(now_cn, code=pt_code, live=1)
        fetch_pt.assert_not_called()
        self.assertFalse(res_pt["data"]["is_live"])
        self.assertIsNone(res_pt["data"]["live_bar"])
        self.assertEqual(res_pt["data"]["dates"], pt_payload["dates"])

    def test_short_or_missing_arrays_remain_aligned_when_live_bar_appended(self):
        payload = _make_chart_payload(count=65)
        # Simulate older/truncated cached arrays
        payload["volumes"] = payload["volumes"][:10]
        payload["turnover"] = None
        payload["pivot_line"] = payload["pivot_line"][:5]
        payload["ma30"] = payload["ma30"][:20]
        del payload["ma60"]
        payload["ma120"] = []
        payload["ma250"] = None
        self._write_chart_cache(payload)

        now_cn = datetime(2026, 12, 29, 10, 30, 0, tzinfo=CN_TZ)
        quote = {
            "open": 116.0,
            "price": 118.0,
            "low": 115.5,
            "high": 118.5,
            "volume": 15000,
            "turnover": 1.9,
            "quote_date": TODAY,
            "quote_time": "20261229102950",
        }
        res, _, _ = self._call_chart(
            now_cn, live=1, quotes={CODE: quote}, skip_turnover=True
        )
        data = res["data"]
        expected_len = len(payload["dates"]) + 1

        self.assertTrue(data["is_live"])
        self.assertEqual(len(data["dates"]), expected_len)
        for key in ("bars", "volumes", "turnover", "pivot_line", "ma30", "ma60", "ma120", "ma250"):
            self.assertEqual(len(data[key]), expected_len, f"{key} should match dates length")
        self.assertEqual(data["volumes"][10:-1], [0] * (expected_len - 11))
        self.assertEqual(data["volumes"][-1], 15000)
        self.assertEqual(data["turnover"][:-1], [None] * (expected_len - 1))
        self.assertEqual(data["turnover"][-1], 1.9)
        self.assertIsNotNone(data["ma30"][-1])
        self.assertIsNotNone(data["ma60"][-1])
        self.assertIsNone(data["ma120"][-1])
        self.assertIsNone(data["ma250"][-1])
        self.assertIsNotNone(data["pivot_line"][-1])

    def test_stale_chart_cache_rebuilds_even_when_market_snapshot_also_lags_or_is_missing(self):
        stale_day = "2026-12-25"
        stale_payload = _make_chart_payload(last_date=stale_day)
        fresh_payload = _make_chart_payload(last_date=PREV_DAY)
        self._write_chart_cache(stale_payload)
        (self.snap_dir / "market.json").write_text(
            json.dumps({"date": stale_day, "generated_at": f"{stale_day} 16:00:00", "coverage": {}}),
            encoding="utf-8",
        )
        if hasattr(main, "_CHART_REBUILD_COOLDOWN"):
            main._CHART_REBUILD_COOLDOWN.clear()

        with patch.object(main, "DATA_DIR", str(self.data_dir)), \
             patch.object(main, "SNAP", str(self.snap_dir)), \
             patch.object(main, "CHARTS", str(self.charts_dir)), \
             patch.object(integrity, "expected_day", return_value=PREV_DAY), \
             patch.object(main, "_build_chart", return_value=fresh_payload) as build_mock:
            got = main._chart_data(CODE, refresh=False, fq="qfq")

        build_mock.assert_called_once_with(CODE, fq="qfq")
        self.assertEqual(got["dates"][-1], PREV_DAY)

        (self.snap_dir / "market.json").unlink()
        if hasattr(main, "_CHART_REBUILD_COOLDOWN"):
            main._CHART_REBUILD_COOLDOWN.clear()
        with patch.object(main, "DATA_DIR", str(self.data_dir)), \
             patch.object(main, "SNAP", str(self.snap_dir)), \
             patch.object(main, "CHARTS", str(self.charts_dir)), \
             patch.object(integrity, "expected_day", return_value=PREV_DAY), \
             patch.object(main, "_build_chart", return_value=fresh_payload) as build_missing_mock:
            got2 = main._chart_data(CODE, refresh=False, fq="qfq")

        build_missing_mock.assert_called_once_with(CODE, fq="qfq")
        self.assertEqual(got2["dates"][-1], PREV_DAY)

    def test_suspended_stock_rebuild_respects_cooldown_and_refresh_bypasses_it(self):
        stale_day = "2026-12-25"
        stale_payload = _make_chart_payload(last_date=stale_day)
        self._write_chart_cache(stale_payload)
        if hasattr(main, "_CHART_REBUILD_COOLDOWN"):
            main._CHART_REBUILD_COOLDOWN.clear()

        with patch.object(main, "DATA_DIR", str(self.data_dir)), \
             patch.object(main, "SNAP", str(self.snap_dir)), \
             patch.object(main, "CHARTS", str(self.charts_dir)), \
             patch.object(integrity, "expected_day", return_value=PREV_DAY), \
             patch.object(main, "_ensure_turnover"), \
             patch.object(main, "_build_chart", return_value=stale_payload) as build_mock:
            got1 = main._chart_data(CODE, refresh=False, fq="qfq")
            got2 = main._chart_data(CODE, refresh=False, fq="qfq")
            got3 = main._chart_data(CODE, refresh=True, fq="qfq")

        self.assertEqual(got1["dates"][-1], stale_day)
        self.assertEqual(got2["dates"][-1], stale_day)
        self.assertEqual(got3["dates"][-1], stale_day)
        self.assertEqual(build_mock.call_count, 2)

    def test_live_bar_overlay_refuses_to_append_onto_gapped_history(self):
        stale_day = "2026-12-25"
        stale_payload = _make_chart_payload(last_date=stale_day)
        now_cn = datetime(2026, 12, 29, 10, 30, 0, tzinfo=CN_TZ)
        quote = {
            CODE: {
                "open": 118.0,
                "price": 120.5,
                "low": 117.2,
                "high": 121.0,
                "prev": 117.5,
                "volume": 35000,
                "turnover": 2.35,
                "quote_date": TODAY,
                "quote_time": "20261229102945",
            }
        }
        with patch.dict(os.environ, {"ASTOCK_CALENDAR": str(self.cal_path)}), \
             patch.object(main, "_fetch_live_quotes", return_value=quote) as fetch_mock:
            overlaid = main._overlay_chart_live_bar(CODE, stale_payload, fq="qfq", live=True, now=now_cn)

        fetch_mock.assert_not_called()
        self.assertFalse(overlaid["is_live"])
        self.assertIsNone(overlaid["live_bar"])
        self.assertEqual(overlaid["dates"], stale_payload["dates"])


if __name__ == "__main__":
    unittest.main()
