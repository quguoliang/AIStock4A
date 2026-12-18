import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import integrity
import pnl
import stops
from datasource import shenwan
from engines import intraday_alert as radar
from jobs import radar_review
from jobs.fetch_members import closed_cache
from jobs.holdings_digest import build

DAY = "2026-12-18"
CODE = "sh600001"


class Repairs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.root = self.data/"snapshot"
        self.now = datetime(2026, 12, 18, 10, 55, 0, tzinfo=integrity.CN_TZ)
        self.hold = dict(code=CODE, cost=8.50, added_at=DAY+"T10:50:00")
        self.buy = dict(key="buy", side="buy", time="10:45:00", code=CODE, price=8.76,
                        ref_price=8.41, grade="A", quality=80, stop=8.07)
        self.warn = dict(kind="stop_warn", time="10:55:00", code=CODE,
                         price=8.66, ref_price=8.41, dist_pct=2.89)
        integrity.publish(self.data/"alerts"/f"intraday-{DAY}.json",
                          dict(date=DAY, items=[self.warn, self.buy]))

    def test_cache_cutoff(self):
        item = dict(as_of=DAY, analyzed=5)
        for stamp, valid in [("14:59:59", False), ("15:30:00", True), ("06:30:00+00:00", False)]:
            self.assertEqual(closed_cache(dict(item, generated_at=DAY+"T"+stamp), DAY), valid)

    def test_tick_boundaries(self):
        for delta, valid in [(-6, False), (-5, True), (120, True), (121, False)]:
            tick = self.now - timedelta(seconds=delta)
            for q in [dict(quote_time=tick.strftime("%Y%m%d%H%M%S")), dict(timestamp=tick.timestamp()*1000)]:
                quote = dict(q, price=8.66, quote_date=DAY)
                self.assertEqual(bool(integrity.fresh_quotes({CODE:quote}, self.now)), valid)
                quote["quote_date"] = "2026-12-17"
                self.assertFalse(integrity.fresh_quotes({CODE:quote}, self.now))

    def test_stop_replay(self):
        with patch("store.load", return_value=[self.hold]), patch("watchstore.load", return_value=[]), \
             patch.object(stops, "DATA_DIR", str(self.data)), patch.object(stops, "load", return_value={}), \
             patch.object(radar, "_load_chart_file", return_value=None), \
             patch.object(radar, "_get_baseline", return_value=None), \
             patch.object(radar, "_market_regime", return_value=dict(date="2026-12-17", stage=2)), \
             patch.object(radar, "load_history", return_value={}), patch.object(radar, "_fetch_quotes") as fetch:
            for tick, price, kind in [("20261218105200", 8.41, None), ("", 8.66, None),
                                      ("20261218105500", 8.66, "stop_warn"),
                                      ("20261218105500", 8.41, "stop_exit")]:
                q = dict(price=price, quote_time=tick, quote_date=DAY, source="tencent")
                fetch.return_value = ({CODE:q}, ["tencent"])
                events = radar.scan_once(push=False, now=self.now, allow_hydrate=False)["candidates"]
                self.assertEqual([x["kind"] for x in events], [kind] if kind else [])
                if kind:
                    self.assertEqual(events[0]["ref_price"], 8.41)
                    self.assertEqual(events[0]["quote_source"], "tencent")

    def test_no_pre_entry_peak(self):
        chart = dict(dates=["2026-12-17"], bars=[[10,10,10,10]])
        self.assertIsNone(stops.compute_one(CODE, self.hold, chart)["peak_close"])
        with patch.object(stops, "DATA_DIR", str(self.data)):
            self.assertEqual(stops.entry_stop(self.hold, DAY)["stop"], 8.41)
            earlier = dict(self.hold, added_at=DAY+"T10:42:00")
            self.assertEqual(stops.entry_stop(earlier, DAY)["stop"], 7.82)

    def test_risk(self):
        self.assertEqual(stops.risk(8.66, 8.41), ("warn", 2.89))
        self.assertEqual(stops.risk(10, 9.7), ("hold", 3.0))
        self.assertEqual(stops.risk(100.01, 97.01), ("warn", 3.0))
        self.assertEqual(stops.risk(8.41, 8.41), ("exit", 0.0))

    def test_true_previous_close(self):
        r = dict(price=14.88, quantity=500, chg=2.2, prev_close=14.56, added_at="2026-12-17")
        self.assertEqual(pnl.row_pnl(r, DAY)["day_pnl"], 160.)

    def test_sector_gap(self):
        days = ["2026-12-16", "2026-12-17", DAY]
        rows = [dict(date=d, open=1, close=1, high=1, low=1) for d in days[1:]]
        self.assertTrue(shenwan.current(rows, days))
        self.assertFalse(shenwan.aligned(rows, days))
        row = dict(price=1, chg=0, data_status="quote_only", rs60=9)
        self.assertIsNone(integrity.sector(row, DAY, DAY)["rs60"])
        self.assertEqual(integrity.sector(row, DAY, DAY)["price"], 1)
        self.assertIsNone(integrity.sector(row, DAY, days[1])["price"])

    def test_drawdown_requires_complete_minutes(self):
        samples = [["202612181458", 0, 10], ["202612181459", 0, 8], ["202612181500", 0, 9]]
        event = dict(time="14:56:00", price=9)
        self.assertEqual(radar_review.drawdown(samples, DAY, event, 9), -20.)
        self.assertIsNone(radar_review.drawdown(samples[::2], DAY, event, 9))
        self.assertIsNone(radar_review.drawdown(samples, DAY, event, 8))

    @patch("integrity.expected_day", return_value=DAY)
    def test_review_and_follow(self, _):
        integrity.publish(self.root/"market.json", dict(date=DAY, batch_id="b"))
        row = dict(self.hold, price=8.54, as_of=DAY, name="测试标的", batch_id="b")
        integrity.publish(self.root/"holdings.json", [row])
        integrity.publish(self.root/"signals.json", [dict(code=CODE, type="buy", date=DAY, last_date=DAY,
                          batch_id="b", close=8.54, grade="B", quality=78, stop=8.03)])
        integrity.publish(self.root/"charts"/(CODE+".json"), dict(dates=[DAY], bars=[[8,8.54,8,9]]))
        integrity.publish(self.data/"portfolio/stops.json",
                          dict(date=DAY, items={CODE:dict(stop=8.41, close=8.54, rule="pivot")}))
        for i in range(2):
            items = radar_review.record(self.data, DAY, fetch=lambda code: [])
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["returns"]["T"], -2.51)
        body = build(self.root, [row], DAY)[0]
        for part in ["10:55:00 接近预警", "8.41", "+1.52%", "A 80分 → 收盘 B 78分", "8.07", "8.03"]:
            self.assertIn(part, body)
        folder = self.data/"portfolio/radar_reviews"
        radar_review.follow(folder, "2026-12-21", {CODE:8.76})
        radar_review.follow(folder, "2026-12-22", {CODE:9.76})
        self.assertEqual(integrity.read(folder/(DAY+".json"))["items"][0]["returns"]["T+1"], 0.)

    @patch("integrity.expected_day", return_value=DAY)
    @patch("integrity.today", return_value=DAY)
    def test_unverified_same_day_close_blocks_publish(self, *_):
        from jobs import fetch_daily as daily
        from unittest.mock import Mock
        src = Mock()
        bar = dict(date=DAY, open=8.22, close=8.54, high=8.89, low=8.2)
        src.fetch_kline.side_effect = [{c: [bar] for c in daily.universe.INDEX_META}, {}]
        with patch.object(daily, "get_source", return_value=src), patch.object(daily, "log"), \
             patch.object(daily, "LOG_DIR", str(self.data)), patch.object(daily, "save_store") as save, \
             patch.object(daily, "load_store", return_value={CODE:[dict(bar, close=8.76)]}), \
             patch.object(daily.universe, "hold_codes", return_value=[CODE]):
            self.assertEqual(daily.main(["--only", CODE, "--no-sentiment"]), 1)
            save.assert_not_called()
            self.assertEqual(src.fetch_kline.call_count, 2)

    def test_follow_uses_benchmark_sessions(self):
        folder = self.data/"radar_reviews"
        path = folder/(DAY+".json")
        entry = dict(code=CODE, price=8.76, targets={"T+1":"2026-12-21"}, returns={})
        integrity.publish(path, dict(date=DAY, items=[entry]))
        radar_review.follow(folder, "2026-12-22", {CODE:8.76}, [DAY, "2026-12-22"])
        self.assertEqual(integrity.read(path)["items"][0]["returns"], {"T+1":0.})

    def test_shenwan_cache_independent(self):
        bar = dict(swindexcode="801971", openindex=1542, maxindex=1550, minindex=1500,
                   closeindex=1529, bargainamount=1, bargainsum=1)
        with self.assertRaises(ValueError):
            shenwan.parse([bar], "801722")
        days = ["2026-12-17", DAY]
        rows = shenwan.parse([dict(bar, bargaindate=d) for d in days], "801971")
        integrity.publish(self.data/"shenwan/pt01801971.json", dict(code="pt01801971", nodes=rows))
        self.assertEqual(shenwan.cached(self.data, "pt01801971", days), rows)
        self.assertFalse(shenwan.cached(self.data, "pt01801971", [DAY,"2026-12-21"]))
