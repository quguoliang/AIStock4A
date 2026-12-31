import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from engines import intraday_alert

CN_TZ = timezone(timedelta(hours=8))
PREV_DAY = "2026-12-29"
TODAY = "2026-12-30"


def _base_cfg(**overrides):
    return {
        **intraday_alert.alert_settings(),
        "enabled": True,
        "interval_sec": 60,
        "market_mode": "confirm_only",
        "market_interval_sec": 180,
        "market_min_grade": "A",
        "market_daily_cap": 5,
        "regime_cap_enabled": False,
        "s4_policy": "observe",
        "capital": 100000.0,
        "daily_summary_enabled": True,
        **overrides,
    }


def _fresh_quote(name: str, price: float, prev: float = 19.5, quote_time: str = "20261230144150") -> dict:
    return {
        "name": name,
        "price": price,
        "prev": prev,
        "open": prev,
        "high": max(price, prev) + 0.1,
        "low": min(price, prev) - 0.1,
        "volume": 5000.0,
        "amount": 980.0,
        "quote_date": TODAY,
        "quote_time": quote_time,
        "source": "tencent",
    }


def _pool_items(count: int) -> list[dict]:
    valid_sub = sorted(intraday_alert.WATCH_SUBS)[0]
    return [
        {
            "code": f"sz{300001 + i:06d}",
            "name": f"样本{i}",
            "sub": valid_sub,
            "last_date": PREV_DAY,
            "next_pivot": 20.0,
            "vol_ma50": 10000.0,
            "close": 19.5,
            "atr20": 0.8,
            "industry": "电子",
        }
        for i in range(count)
    ]


class IntradayAlertCoverageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.snap_dir = self.tmp / "snapshot"
        self.snap_dir.mkdir(parents=True)
        self.alerts_dir = self.tmp / "alerts"
        self.alerts_dir.mkdir(parents=True)
        self.now_confirm = datetime(2026, 12, 30, 14, 42, 0, tzinfo=CN_TZ)
        self.regime = {
            "date": PREV_DAY,
            "stage": 2,
            "is_s4": False,
            "label": "S2",
            "summary": "ok",
            "cap_pct": 80,
            "s2_sectors": [],
        }

    def _write_pool(self, count: int):
        (self.snap_dir / "breakout_watch.json").write_text(
            json.dumps({"items": _pool_items(count)}),
            encoding="utf-8",
        )

    def test_market_pool_partial_coverage_flags_error_and_blocks_confirm_summary(self):
        self._write_pool(100)
        only_one = {"sz300001": _fresh_quote("样本0", 19.6)}
        cfg = _base_cfg()
        with (
            patch.object(intraday_alert, "DATA_DIR", str(self.tmp)),
            patch.object(intraday_alert, "ALERTS_DIR", str(self.alerts_dir)),
            patch.object(intraday_alert, "alert_settings", return_value=cfg),
            patch.object(intraday_alert, "_market_regime", return_value=self.regime),
            patch.object(intraday_alert, "_fetch_quotes_tencent_only", return_value=(only_one, True)),
            patch("store.load", return_value=[]),
            patch("watchstore.load", return_value=[]),
            patch("scheduler.calendar.is_trading_day", return_value=True),
            patch("scheduler.calendar.prev_trading_day", return_value=datetime(2026, 12, 29, tzinfo=CN_TZ).date()),
            patch("notify.configured_channels", return_value=["feishu"]),
        ):
            res = intraday_alert.scan_once(push=False, force_session=False, now=self.now_confirm, include_market=True)

        self.assertEqual(res["market_pool_count"], 100)
        self.assertEqual(res["market_quoted_count"], 1)
        self.assertFalse(res["coverage_ok"])
        self.assertTrue(res["error"])
        self.assertIn("1/100", res["error"])

    def test_market_pool_sufficient_coverage_with_suspended_stocks_passes(self):
        self._write_pool(100)
        quoted_90 = {f"sz{300001 + i:06d}": _fresh_quote(f"样本{i}", 19.6) for i in range(90)}
        cfg = _base_cfg()
        with (
            patch.object(intraday_alert, "DATA_DIR", str(self.tmp)),
            patch.object(intraday_alert, "ALERTS_DIR", str(self.alerts_dir)),
            patch.object(intraday_alert, "alert_settings", return_value=cfg),
            patch.object(intraday_alert, "_market_regime", return_value=self.regime),
            patch.object(intraday_alert, "_fetch_quotes_tencent_only", return_value=(quoted_90, True)),
            patch("store.load", return_value=[]),
            patch("watchstore.load", return_value=[]),
            patch("scheduler.calendar.is_trading_day", return_value=True),
            patch("scheduler.calendar.prev_trading_day", return_value=datetime(2026, 12, 29, tzinfo=CN_TZ).date()),
            patch("notify.configured_channels", return_value=["feishu"]),
        ):
            res = intraday_alert.scan_once(push=False, force_session=False, now=self.now_confirm, include_market=True)

        self.assertEqual(res["market_pool_count"], 100)
        self.assertEqual(res["market_quoted_count"], 90)
        self.assertTrue(res["coverage_ok"])
        self.assertEqual(res["error"], "")

    def test_personal_pool_partial_coverage_flags_error_while_preserving_stop_alerts(self):
        holdings = [{"code": "sh600001", "name": "持仓0", "cost": 10.0, "quantity": 100, "added_at": "2026-12-20"}]
        watchlist = [{"code": f"sz00000{i}", "name": f"自选{i}"} for i in range(1, 10)]
        only_holding_quote = {"sh600001": _fresh_quote("持仓0", 8.5, prev=9.5)}
        cfg = _base_cfg(market_mode="off")
        with (
            patch.object(intraday_alert, "DATA_DIR", str(self.tmp)),
            patch.object(intraday_alert, "ALERTS_DIR", str(self.alerts_dir)),
            patch.object(intraday_alert, "alert_settings", return_value=cfg),
            patch.object(intraday_alert, "_market_regime", return_value=self.regime),
            patch.object(intraday_alert, "_fetch_quotes", return_value=(only_holding_quote, ["tencent"])),
            patch.object(intraday_alert, "_load_chart_file", return_value=None),
            patch.object(intraday_alert, "_get_baseline", return_value=None),
            patch("stops.load", return_value={"date": PREV_DAY, "items": {"sh600001": {"stop": 9.0, "rule": "cost"}}}),
            patch("store.load", return_value=holdings),
            patch("watchstore.load", return_value=watchlist),
            patch("scheduler.calendar.is_trading_day", return_value=True),
            patch("scheduler.calendar.prev_trading_day", return_value=datetime(2026, 12, 29, tzinfo=CN_TZ).date()),
        ):
            res = intraday_alert.scan_once(push=False, force_session=False, now=self.now_confirm, include_market=False)

        self.assertEqual(res["quoted_count"], 1)
        self.assertFalse(res["coverage_ok"])
        self.assertTrue(res["error"])
        self.assertIn("1/10", res["error"])
        self.assertEqual([c["kind"] for c in res["candidates"]], ["stop_exit"])

    def test_monitor_does_not_latch_confirm_or_send_summary_when_coverage_insufficient(self):
        self._write_pool(100)
        only_one = {"sz300001": _fresh_quote("样本0", 19.6)}
        cfg = _base_cfg()
        monitor = intraday_alert.IntradayAlertMonitor()

        def stop_after_wait(_timeout):
            monitor._stop.set()
            return True

        with (
            patch.object(intraday_alert, "DATA_DIR", str(self.tmp)),
            patch.object(intraday_alert, "ALERTS_DIR", str(self.alerts_dir)),
            patch.object(intraday_alert, "alert_settings", return_value=cfg),
            patch.object(intraday_alert, "_now_cn", return_value=self.now_confirm),
            patch.object(intraday_alert, "_market_regime", return_value=self.regime),
            patch.object(intraday_alert, "_fetch_quotes_tencent_only", return_value=(only_one, True)),
            patch.object(monitor._wake, "wait", side_effect=[False, True]),
            patch.object(monitor, "_maybe_send_daily_summary") as summary_mock,
            patch("store.load", return_value=[]),
            patch("watchstore.load", return_value=[]),
            patch("scheduler.calendar.is_trading_day", return_value=True),
            patch("scheduler.calendar.prev_trading_day", return_value=datetime(2026, 12, 29, tzinfo=CN_TZ).date()),
            patch("notify.configured_channels", return_value=["feishu"]),
        ):
            monitor._wake.wait.side_effect = lambda timeout: stop_after_wait(timeout) if monitor.scan_count >= 1 else False
            monitor._loop()

        self.assertEqual(monitor._confirm_scanned_day, "")
        self.assertTrue(monitor.last_error)
        self.assertIn("1/100", monitor.last_error)
        summary_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
