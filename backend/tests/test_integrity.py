"""Run with python -m unittest discover -s tests from backend, no external data needed."""
import math
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import integrity as check
from engines.livermore_key import analyze, pair_trades, trade_signals, trade_stats

DAY = "2026-12-16"
OLD = "2026-12-15"


def bars(prices):
    return [dict(date=(date(2026, 1, 1) + timedelta(days=i)).isoformat(),
                 open=p, high=p+1, low=p-1, close=p, volume=100)
            for i, p in enumerate(prices)]


def signal(rows, i=0, kind="B"):
    return dict(type=kind, date=rows[i]["date"], idx=i, price=rows[i]["close"])


class Quality(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "snapshot"
        self.sent = dict(date=DAY, up=1, down=2, flat=0, total=3, source="test")
        self.market = dict(date=DAY, batch_id="batch", sentiment=self.sent,
                           indices=[{}]*4, coverage={"sectors_total": 1},
                           distribution=[{"stage": 2, "count": 1}])
        self.row = dict(code="pt1", name="test", has_chart=True, stage=2, chg=1)
        self.pool = dict(date=DAY, signals_as_of=DAY, batch_id="batch", window_from=OLD,
                         generated_at=DAY, rules={}, items=[dict(code="x", type="buy",
                         date=DAY, last_date=DAY, close=100, pivot=98, stop=94)])

    def test_calendar(self):
        for h, expected in [(14, OLD), (15, DAY)]:
            now = datetime(2026, 12, 16, h, tzinfo=check.CN_TZ)
            self.assertEqual(check.expected_day(now), expected)

    def test_no_fabricated_sentiment(self):
        for bad in (None, dict(self.sent, source="fallback-constant"),
                    dict(self.sent, total=1), dict(self.sent, date=OLD)):
            self.assertNotIn("up", check.sentiment(bad, DAY))
        self.assertEqual(check.sentiment(self.sent, DAY)["up_ratio"], 33.33)

    def test_legacy_sector(self):
        check.publish(self.root / "market.json", self.market)
        check.publish(self.root / "sectors.json", [self.row])
        check.publish(self.root / "charts/pt1.json", {"dates": [OLD]})
        market, rows = check.overview(self.root)
        self.assertIsNone(rows[0]["stage"])
        self.assertIsNone(rows[0]["chg"])
        self.assertEqual(market["distribution"][0]["count"], 0)
        self.assertFalse(market["s2_list"])

    @patch("integrity.expected_day", return_value=DAY)
    def test_accounting_requires_aligned_batch(self, _):
        self.market["sector_rows"] = [dict(self.row, as_of=DAY)]
        check.publish(self.root / "market.json", self.market)
        self.assertIsNone(check.trade_block(self.root, DAY, self.pool))
        self.assertTrue(check.trade_block(self.root, OLD, self.pool))
        self.pool["batch_id"] = "old"
        self.assertTrue(check.trade_block(self.root, DAY, self.pool))
        self.assertFalse(self.pool["items"][0]["current"])

    def test_signal_states(self):
        for extra, result in [({}, "active"), (dict(close=98), "failed"),
                              (dict(close=94), "stopped"), (dict(last_date=OLD), "unverified"),
                              (dict(price_conflict=True), "conflict"), (dict(close=None), "unknown"),
                              (dict(date="2026-12-01"), "expired"), (dict(status="false_break"), "failed")]:
            self.assertEqual(check.lifecycle(dict(self.pool["items"][0], **extra), DAY, OLD), result)

    def test_bad_bar(self):
        for rows in (bars([0]), bars([math.nan]), bars([1, 2])[::-1],
                     [dict(bars([10])[0], low=20)]):
            self.assertFalse(check.valid_bars(rows))

    def test_failed_write_keeps_snapshot(self):
        file = self.root / "x.json"
        check.publish(file, {"value": 1})
        with self.assertRaises(ValueError):
            check.publish(file, {"value": math.nan})
        self.assertEqual(check.read(file)["value"], 1)

    @patch("integrity.expected_day", return_value=DAY)
    def test_first_publication_and_forward_result(self, _):
        raw = self.root.parent / "raw/klines.json"
        check.publish(raw, {"sh000300": {"nodes": [dict(date=OLD, close=90), dict(date=DAY, close=100)]}})
        history = self.root.parent / "signal_history"
        check.publish(history / f"{OLD}.json", dict(benchmark=90, items=[dict(code="x", type="buy", close=80)]))
        check.assess(self.pool, self.market)
        for price in (100, 120):
            self.pool["items"][0]["close"] = price
            check.archive(self.root, self.pool, self.market, {"x": self.pool["items"][0]})
        self.assertEqual(check.read(history / f"{DAY}.json")["items"][0]["close"], 100)
        self.assertEqual(check.read(history / f"{OLD}-T1.json")["items"][0]["change_pct"], 25)


class Replay(unittest.TestCase):
    def test_stop_without_following_sell(self):
        rows = bars([100, 88, 80])
        sigs = [signal(rows)]
        trades = pair_trades(sigs, rows, .1)
        self.assertEqual(trades[0]["exit"], "stop")
        self.assertEqual(trade_stats(sigs, trades, rows)["cum"], -12)
        stats = trade_stats(sigs, pair_trades(sigs, rows), rows)
        self.assertEqual((stats["cum"], stats["buy_hold"], stats["max_drawdown"]), (-20, -20, -20))
        self.assertIsNone(stats["win_rate"])

    def test_next_open_and_suspension(self):
        rows = bars([99, 100, 85, 80, 82])
        rows[1].update(close=88, low=87)
        rows[2]["volume"] = 0
        rows[3].update(high=80, low=80)
        t = pair_trades([signal(rows)], rows, .1, next_open=True, buy_bps=8, sell_bps=13)[0]
        self.assertEqual((t["buy"]["idx"], t["sell"]["idx"]), (1, 4))
        self.assertLess(t["pnl"], -18)

    def test_no_last_day_fill(self):
        rows = bars([99, 100])
        self.assertEqual(pair_trades([signal(rows, 1)], rows, next_open=True), [])

    def test_confirmations_do_not_move_with_future_bars(self):
        rows = bars([round(100+10*math.sin(i/3)+9*math.sin(i/11), 2) for i in range(150)])
        def signals(data):
            return trade_signals(analyze(data)["records"], data)
        full = signals(rows)
        self.assertTrue(full)
        for n in range(22, len(rows)):
            self.assertEqual(signals(rows[:n]), [s for s in full if s["idx"] < n])


class Evidence(unittest.TestCase):
    def test_missing_quote_is_not_a_flat_or_down_day(self):
        import reasons
        self.assertEqual(reasons.attribute({"quote": {}})["causes"], [])
        self.assertEqual(reasons.attribute({"quote_source": "live_stale",
                         "quote": {"price": 18, "chg": 2}})["confidence"], "low")

    def test_external_cannot_bypass_validation(self):
        from contracts.validate import validate_external_brief
        row = dict(code="x", date=DAY, chg=3)
        rule = dict(confidence="low")
        good = dict(headline="价格变化 [依据:chg]", mode="rule", confidence="high")
        res = validate_external_brief(good, row, rule)
        self.assertTrue(res.ok)
        self.assertEqual(res.normalized["confidence"], "low")
        for bad in (dict(date=OLD), dict(code="z"), dict(headline="无引证"),
                    dict(headline="涨幅 [依据:absent]"),
                    dict(headline="涨幅 98765% [依据:chg]", sources=[dict(snippet="98765%")]),
                    dict(causes=[dict(text="变化", basis="missing")])):
            self.assertFalse(validate_external_brief(dict(good, **bad), row, rule).ok)

    def test_corrected_bar_replaces_old_close(self):
        from jobs.fetch_daily import merge
        existing = {"x": bars([10])}
        existing["x"][0]["turnover"] = 5
        self.assertEqual(merge(existing, {"x": bars([11])}), 1)
        self.assertEqual(existing["x"][0]["close"], 11)
        self.assertEqual(existing["x"][0]["turnover"], 5)
