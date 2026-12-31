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
PREV_DAY = "2026-12-29"
TODAY = "2026-12-30"


def _fake_datetime_cls(fixed_cn_now: datetime):
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return fixed_cn_now.replace(tzinfo=None)
            return fixed_cn_now.astimezone(tz)

    return _FixedDatetime


def _make_market_snapshot(snap_date: str = PREV_DAY) -> dict:
    return {
        "date": snap_date,
        "batch_id": "batch-1229",
        "generated_at": f"{snap_date}T22:52:00",
        "indices": [
            {
                "code": "sh000001",
                "name": "上证指数",
                "price": 3562.50,
                "chg": 0.25,
                "stage": 4,
                "sub": "S4",
                "sub_confirmed": "S4",
                "rs60": 3.0,
                "dev250": -9.3,
                "slope_5w": -0.74,
                "dist52": -16.0,
                "no_data": False,
            },
            {
                "code": "sz399001",
                "name": "深证成指",
                "price": 10317.81,
                "chg": 0.42,
                "stage": 4,
                "sub": "S4",
                "sub_confirmed": "S4",
                "rs60": -10.1,
                "dev250": -24.3,
                "slope_5w": -1.73,
                "dist52": -37.0,
                "no_data": False,
            },
            {
                "code": "sz399006",
                "name": "创业板指",
                "price": 2199.48,
                "chg": 0.23,
                "stage": 4,
                "sub": "S4",
                "sub_confirmed": "S4",
                "rs60": -20.0,
                "dev250": -33.1,
                "slope_5w": -2.28,
                "dist52": -49.7,
                "no_data": False,
            },
            {
                "code": "sh000688",
                "name": "科创50",
                "price": 1216.62,
                "chg": 0.38,
                "stage": 4,
                "sub": "S4",
                "sub_confirmed": "S4",
                "rs60": -12.5,
                "dev250": -20.4,
                "slope_5w": -0.08,
                "dist52": -44.9,
                "no_data": False,
            },
        ],
        "sentiment": {
            "date": snap_date,
            "up": 3364,
            "down": 1876,
            "flat": 144,
            "total": 5384,
            "source": "eastmoney",
        },
        "distribution": [
            {"stage": 1, "name": "Stage 1 筑底", "count": 0},
            {"stage": 2, "name": "Stage 2 上升", "count": 1},
            {"stage": 3, "name": "Stage 3 顶部", "count": 0},
            {"stage": 4, "name": "Stage 4 下跌", "count": 0},
        ],
        "coverage": {"sectors_total": 1},
        "sector_rows": [
            {
                "code": "pt01",
                "name": "半导体",
                "as_of": snap_date,
                "has_chart": True,
                "stage": 2,
                "sub": "S2A",
                "price": 1500.0,
                "chg": 1.2,
            }
        ],
    }


def _make_index_quotes(quote_time: str, quote_date: str = TODAY) -> dict:
    return {
        "sh000001": {
            "name": "上证指数",
            "price": 3548.20,
            "prev": 3562.50,
            "chg": -0.40,
            "quote_date": quote_date,
            "quote_time": quote_time,
        },
        "sz399001": {
            "name": "深证成指",
            "price": 10260.15,
            "prev": 10317.81,
            "chg": -0.56,
            "quote_date": quote_date,
            "quote_time": quote_time,
        },
        "sz399006": {
            "name": "创业板指",
            "price": 2180.10,
            "prev": 2199.48,
            "chg": -0.88,
            "quote_date": quote_date,
            "quote_time": quote_time,
        },
        "sh000688": {
            "name": "科创50",
            "price": 1206.00,
            "prev": 1216.62,
            "chg": -0.87,
            "quote_date": quote_date,
            "quote_time": quote_time,
        },
    }


class MarketLiveOverlayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data_dir = self.root / "data"
        self.snap_dir = self.data_dir / "snapshot"
        self.snap_dir.mkdir(parents=True, exist_ok=True)
        self.cal_path = self.data_dir / "calendar" / "holidays.json"
        self.cal_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_calendar()
        self.market_path = self._write_market()

    def _write_calendar(self, holidays=None, extra_sessions=None):
        self.cal_path.write_text(
            json.dumps({"holidays": holidays or [], "extra_sessions": extra_sessions or []}),
            encoding="utf-8",
        )

    def _write_market(self, payload: dict | None = None) -> Path:
        p = self.snap_dir / "market.json"
        doc = _make_market_snapshot() if payload is None else payload
        p.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        return p

    def _call_market(self, now_cn: datetime, quotes=None):
        fixed_dt = _fake_datetime_cls(now_cn)
        quote_map = {} if quotes is None else quotes
        expected_str = integrity.expected_day(now_cn)
        with patch.object(main, "DATA_DIR", str(self.data_dir)), \
             patch.object(main, "SNAP", str(self.snap_dir)), \
             patch.object(main, "datetime", fixed_dt), \
             patch.object(integrity, "expected_day", return_value=expected_str), \
             patch.dict(os.environ, {"ASTOCK_CALENDAR": str(self.cal_path)}), \
             patch.object(main, "_fetch_live_quotes", return_value=quote_map) as fetch_mock:
            resp = Response()
            res = main.market(resp)
        return res, resp, fetch_mock

    def test_intraday_overlays_all_four_indices_without_mutating_disk_or_stage(self):
        before_bytes = self.market_path.read_bytes()
        now_cn = datetime(2026, 12, 30, 10, 35, 0, tzinfo=CN_TZ)
        quotes = _make_index_quotes("20261230103452")

        res, resp, fetch_mock = self._call_market(now_cn, quotes=quotes)
        data = res["data"]

        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        fetch_mock.assert_called_once_with(["sh000001", "sz399001", "sz399006", "sh000688"])
        self.assertEqual(self.market_path.read_bytes(), before_bytes)

        self.assertEqual(data["date"], PREV_DAY)
        self.assertEqual(data["session_state"], "盘中")
        self.assertTrue(data["indices_live"])
        self.assertEqual(data["indices_quote_date"], TODAY)
        self.assertEqual(data["indices_quote_time"], "10:34")

        by_code = {i["code"]: i for i in data["indices"]}
        self.assertEqual(by_code["sh000688"]["price"], 1206.00)
        self.assertEqual(by_code["sh000688"]["prev_close"], 1216.62)
        self.assertEqual(by_code["sh000688"]["chg"], -0.87)
        self.assertTrue(by_code["sh000688"]["is_live"])
        self.assertEqual(by_code["sh000688"]["quote_time"], "10:34")
        # Confirmed daily stage fields must remain untouched
        self.assertEqual(by_code["sh000688"]["stage"], 4)
        self.assertEqual(by_code["sh000688"]["sub"], "S4")
        self.assertEqual(by_code["sh000688"]["rs60"], -12.5)
        self.assertEqual(by_code["sh000688"]["dev250"], -20.4)

    def test_midday_break_preserves_morning_close_for_star50_and_all_indices(self):
        # User's exact scenario: 2026-12-30 11:46 midday break
        now_cn = datetime(2026, 12, 30, 11, 46, 43, tzinfo=CN_TZ)
        quotes = _make_index_quotes("20261230113004")

        res, _, fetch_mock = self._call_market(now_cn, quotes=quotes)
        data = res["data"]

        fetch_mock.assert_called_once()
        self.assertEqual(data["session_state"], "午休")
        self.assertTrue(data["indices_live"])
        self.assertEqual(data["indices_quote_date"], TODAY)
        self.assertEqual(data["indices_quote_time"], "11:30")

        star50 = next(i for i in data["indices"] if i["code"] == "sh000688")
        self.assertEqual(star50["price"], 1206.00)
        self.assertEqual(star50["chg"], -0.87)
        self.assertTrue(star50["is_live"])

        # Stale early-morning tick (e.g. 10:15) during midday break must be rejected
        stale_res, _, _ = self._call_market(now_cn, quotes=_make_index_quotes("20261230101500"))
        self.assertFalse(stale_res["data"]["indices_live"])
        stale_star50 = next(i for i in stale_res["data"]["indices"] if i["code"] == "sh000688")
        self.assertEqual(stale_star50["price"], 1216.62)

    def test_afternoon_reopen_grace_and_postclose_before_and_after_eod(self):
        # 13:00:08 right after lunch break before first afternoon tick rolls over
        reopen_cn = datetime(2026, 12, 30, 13, 0, 8, tzinfo=CN_TZ)
        res_reopen, _, _ = self._call_market(reopen_cn, quotes=_make_index_quotes("20261230113004"))
        self.assertTrue(res_reopen["data"]["indices_live"])

        # 13:05:00 with stuck 11:30 tick must be rejected as stale
        stuck_cn = datetime(2026, 12, 30, 13, 5, 0, tzinfo=CN_TZ)
        res_stuck, _, _ = self._call_market(stuck_cn, quotes=_make_index_quotes("20261230113004"))
        self.assertFalse(res_stuck["data"]["indices_live"])

        # 15:10 post-close BEFORE 15:30 EOD updates market.json: keeps today's 15:00 close
        post_pre_eod = datetime(2026, 12, 30, 15, 10, 0, tzinfo=CN_TZ)
        res_post, _, fetch_pre = self._call_market(
            post_pre_eod, quotes=_make_index_quotes("20261230150003")
        )
        fetch_pre.assert_called_once()
        self.assertEqual(res_post["data"]["session_state"], "盘后")
        self.assertTrue(res_post["data"]["indices_live"])
        star50 = next(i for i in res_post["data"]["indices"] if i["code"] == "sh000688")
        self.assertEqual(star50["price"], 1206.00)
        self.assertEqual(star50["quote_time"], "15:00")

        # 15:40 post-close AFTER EOD wrote market.json with date == TODAY: zero live fetch
        self._write_market(_make_market_snapshot(snap_date=TODAY))
        post_after_eod = datetime(2026, 12, 30, 15, 40, 0, tzinfo=CN_TZ)
        res_done, _, fetch_after = self._call_market(
            post_after_eod, quotes=_make_index_quotes("20261230150003")
        )
        fetch_after.assert_not_called()
        self.assertFalse(res_done["data"]["indices_live"])
        self.assertEqual(res_done["data"]["date"], TODAY)

    def test_preopen_weekend_and_holiday_do_not_overlay(self):
        quotes = _make_index_quotes("20261230092500")
        # Pre-open 09:25
        pre_cn = datetime(2026, 12, 30, 9, 25, 0, tzinfo=CN_TZ)
        res_pre, _, fetch_pre = self._call_market(pre_cn, quotes=quotes)
        fetch_pre.assert_not_called()
        self.assertFalse(res_pre["data"]["indices_live"])

        # Weekend (Saturday 2026-01-03 10:30)
        sat_cn = datetime(2026, 1, 3, 10, 30, 0, tzinfo=CN_TZ)
        res_sat, _, fetch_sat = self._call_market(sat_cn, quotes=quotes)
        fetch_sat.assert_not_called()
        self.assertEqual(res_sat["data"]["session_state"], "休市")
        self.assertFalse(res_sat["data"]["indices_live"])

        # Configured holiday on 2026-12-30
        self._write_calendar(holidays=[TODAY])
        hol_cn = datetime(2026, 12, 30, 10, 30, 0, tzinfo=CN_TZ)
        res_hol, _, fetch_hol = self._call_market(hol_cn, quotes=quotes)
        fetch_hol.assert_not_called()
        self.assertEqual(res_hol["data"]["session_state"], "休市")
        self.assertFalse(res_hol["data"]["indices_live"])

    def test_holdings_and_watchlist_overlay_midday_and_pre_eod(self):
        now_midday = datetime(2026, 12, 30, 11, 46, 0, tzinfo=CN_TZ)
        rows = [
            {
                "code": "sh688981",
                "name": "中芯国际",
                "price": 90.0,
                "chg": 1.0,
                "as_of": PREV_DAY,
                "cost": 80.0,
                "quantity": 100,
                "stop_dyn": {"stop": 85.0, "close": 90.0, "status": "safe", "distance_pct": 5.56},
            }
        ]
        quote = {
            "sh688981": {
                "price": 88.0,
                "prev": 90.0,
                "quote_date": TODAY,
                "quote_time": "20261230113002",
            }
        }
        with patch.dict(os.environ, {"ASTOCK_CALENDAR": str(self.cal_path)}), \
             patch.object(main, "_fetch_live_quotes", return_value=quote):
            main._overlay_live_quotes(rows, is_holding=True, now=now_midday)

        self.assertTrue(rows[0]["is_live"])
        self.assertEqual(rows[0]["price"], 88.0)
        self.assertEqual(rows[0]["prev_close"], 90.0)
        self.assertEqual(rows[0]["chg"], -2.22)
        self.assertEqual(rows[0]["pnl"], 10.0)
        self.assertEqual(rows[0]["market_value"], 8800.0)
        self.assertEqual(rows[0]["as_of"], TODAY)
        self.assertEqual(rows[0]["quote_time"], "11:30")

    def test_live_bar_endpoint_reports_actual_quote_time_and_is_today(self):
        from datasource.tencent import TencentSource

        midday_cn = datetime(2026, 12, 30, 11, 46, 0, tzinfo=CN_TZ)
        fixed_dt = _fake_datetime_cls(midday_cn)
        snap_today = {
            "sh000001": {
                "name": "上证指数",
                "price": 3548.20,
                "chg": -0.40,
                "quote_date": TODAY,
                "quote_time": "20261230113005",
            }
        }
        with patch.object(main, "datetime", fixed_dt), \
             patch.dict(os.environ, {"ASTOCK_CALENDAR": str(self.cal_path)}), \
             patch.object(TencentSource, "snapshots", return_value=snap_today):
            res = main.live_bar("sh000001", Response())
        self.assertTrue(res["data"]["is_today"])
        self.assertEqual(res["data"]["date"], TODAY)
        self.assertEqual(res["data"]["time"], "11:30")

        # Yesterday's quote on pre-open or weekend must report is_today=False
        snap_prev = {
            "sh000001": {
                "name": "上证指数",
                "price": 3562.50,
                "chg": 0.25,
                "quote_date": PREV_DAY,
                "quote_time": "20261229150003",
            }
        }
        with patch.object(main, "datetime", fixed_dt), \
             patch.dict(os.environ, {"ASTOCK_CALENDAR": str(self.cal_path)}), \
             patch.object(TencentSource, "snapshots", return_value=snap_prev), \
             patch("datasource.hithink.available", return_value=False):
            res_prev = main.live_bar("sh000001", Response())
        self.assertFalse(res_prev["data"]["is_today"])
        self.assertEqual(res_prev["data"]["date"], PREV_DAY)
        self.assertEqual(res_prev["data"]["time"], "15:00")

    def test_stale_snapshot_index_overlay_clears_old_chg_and_prev_close_when_quote_lacks_them(self):
        now_cn = datetime(2026, 12, 30, 10, 30, 0, tzinfo=CN_TZ)
        data = {
            "date": "2026-12-26",
            "indices": [
                {
                    "code": "sh000001",
                    "name": "上证指数",
                    "price": 3300.0,
                    "prev_close": 3250.0,
                    "chg": 1.54,
                    "stage": 2,
                },
                {
                    "code": "sz399001",
                    "name": "深证成指",
                    "price": 10300.0,
                    "prev_close": 10200.0,
                    "chg": 0.98,
                    "stage": 2,
                },
            ],
        }
        raw_quotes = {
            "sh000001": {
                "price": 3180.0,
                "prev": None,
                "chg": None,
                "quote_date": TODAY,
                "quote_time": "20261230102955",
            },
            "sz399001": {
                "price": 10150.0,
                "prev": None,
                "chg": -1.46,
                "quote_date": TODAY,
                "quote_time": "20261230102955",
            },
        }
        with patch.dict(os.environ, {"ASTOCK_CALENDAR": str(self.cal_path)}), \
             patch.object(main, "_fetch_live_quotes", return_value=raw_quotes):
            main._overlay_market_live_indices(data, now=now_cn)

        by_code = {i["code"]: i for i in data["indices"]}
        self.assertEqual(by_code["sh000001"]["price"], 3180.0)
        self.assertIsNone(by_code["sh000001"]["chg"])
        self.assertIsNone(by_code["sh000001"]["prev_close"])
        self.assertTrue(by_code["sh000001"]["is_live"])
        self.assertEqual(by_code["sz399001"]["price"], 10150.0)
        self.assertEqual(by_code["sz399001"]["chg"], -1.46)
        self.assertIsNone(by_code["sz399001"]["prev_close"])

    def test_fetch_live_quotes_falls_back_to_hithink_when_tencent_is_stale_and_preserves_valid_session_quotes(self):
        from datasource.tencent import TencentSource

        stale_tx = {
            "sh000001": {
                "name": "上证指数",
                "price": 3300.0,
                "prev": 3290.0,
                "quote_date": PREV_DAY,
                "quote_time": "20261229150003",
            }
        }
        fresh_ht = {
            "sh000001": {
                "name": "上证指数",
                "price": 3350.0,
                "prev": 3300.0,
                "quote_date": TODAY,
                "quote_time": "20261230102955",
                "source": "hithink",
            }
        }
        trading_now = datetime(2026, 12, 30, 10, 30, 0, tzinfo=CN_TZ)
        main._LIVE_QUOTE_CACHE.clear()
        main._LIVE_QUOTE_FAIL_UNTIL = 0.0
        with patch.object(main, "datetime", _fake_datetime_cls(trading_now)), \
             patch.dict(os.environ, {"ASTOCK_CALENDAR": str(self.cal_path)}), \
             patch.object(TencentSource, "snapshots", return_value=stale_tx), \
             patch("datasource.hithink.available", return_value=True), \
             patch("datasource.hithink.snapshots", return_value=fresh_ht) as ht_mock:
            res = main._fetch_live_quotes(["sh000001"])

        ht_mock.assert_called_once_with(["sh000001"])
        self.assertEqual(res["sh000001"]["quote_date"], TODAY)
        self.assertEqual(res["sh000001"]["price"], 3350.0)
        self.assertEqual(res["sh000001"]["source"], "hithink")

        lunch_now = datetime(2026, 12, 30, 11, 46, 0, tzinfo=CN_TZ)
        valid_lunch_tx = {
            "sh000001": {
                "name": "上证指数",
                "price": 3340.0,
                "prev": 3300.0,
                "quote_date": TODAY,
                "quote_time": "20261230113004",
            }
        }
        main._LIVE_QUOTE_CACHE.clear()
        main._LIVE_QUOTE_FAIL_UNTIL = 0.0
        with patch.object(main, "datetime", _fake_datetime_cls(lunch_now)), \
             patch.dict(os.environ, {"ASTOCK_CALENDAR": str(self.cal_path)}), \
             patch.object(TencentSource, "snapshots", return_value=valid_lunch_tx), \
             patch("datasource.hithink.available", return_value=True), \
             patch("datasource.hithink.snapshots") as ht_lunch_mock:
            res_lunch = main._fetch_live_quotes(["sh000001"])

        ht_lunch_mock.assert_not_called()
        self.assertEqual(res_lunch["sh000001"]["price"], 3340.0)

        post_now = datetime(2026, 12, 30, 15, 10, 0, tzinfo=CN_TZ)
        valid_post_tx = {
            "sh000001": {
                "name": "上证指数",
                "price": 3360.0,
                "prev": 3300.0,
                "quote_date": TODAY,
                "quote_time": "20261230150003",
            }
        }
        main._LIVE_QUOTE_CACHE.clear()
        main._LIVE_QUOTE_FAIL_UNTIL = 0.0
        with patch.object(main, "datetime", _fake_datetime_cls(post_now)), \
             patch.dict(os.environ, {"ASTOCK_CALENDAR": str(self.cal_path)}), \
             patch.object(TencentSource, "snapshots", return_value=valid_post_tx), \
             patch("datasource.hithink.available", return_value=True), \
             patch("datasource.hithink.snapshots") as ht_post_mock:
            res_post = main._fetch_live_quotes(["sh000001"])

        ht_post_mock.assert_not_called()
        self.assertEqual(res_post["sh000001"]["price"], 3360.0)

    def test_live_bar_endpoint_falls_back_to_hithink_when_tencent_quote_is_stale(self):
        from datasource.tencent import TencentSource

        trading_now = datetime(2026, 12, 30, 10, 30, 0, tzinfo=CN_TZ)
        stale_tx = {
            "sh000001": {
                "name": "上证指数",
                "price": 3300.0,
                "chg": 0.25,
                "quote_date": PREV_DAY,
                "quote_time": "20261229150003",
            }
        }
        fresh_ht = {
            "sh000001": {
                "name": "上证指数",
                "price": 3350.0,
                "chg": 1.52,
                "quote_date": TODAY,
                "quote_time": "20261230102955",
                "source": "hithink",
            }
        }
        with patch.object(main, "datetime", _fake_datetime_cls(trading_now)), \
             patch.dict(os.environ, {"ASTOCK_CALENDAR": str(self.cal_path)}), \
             patch.object(TencentSource, "snapshots", return_value=stale_tx), \
             patch("datasource.hithink.available", return_value=True), \
             patch("datasource.hithink.snapshots", return_value=fresh_ht) as ht_mock:
            res = main.live_bar("sh000001", Response())

        ht_mock.assert_called_once_with(["sh000001"])
        self.assertTrue(res["data"]["is_today"])
        self.assertEqual(res["data"]["date"], TODAY)
        self.assertEqual(res["data"]["price"], 3350.0)
        self.assertEqual(res["data"]["time"], "10:29")


if __name__ == "__main__":
    unittest.main()
