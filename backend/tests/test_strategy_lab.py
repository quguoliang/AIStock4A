import unittest
from datetime import date, timedelta
from math import sin

from engines.stage import _atr
from strategy_lab.history import adjust
from strategy_lab.signals import Signal, make_tape, open_flags, NO_BUY, NO_SELL, candidates
from strategy_lab.portfolio import Plan, simulate
from strategy_lab.research import outcomes


def series(n):
    bars = []
    for i in range(n):
        p = 20 + 2*sin(i/14) + .025*i
        day = (date(2022, 1, 1)+timedelta(days=i)).isoformat()
        bars.append(dict(date=day, open=p, high=p+.1, low=p-.1, close=p,
                         volume=500 if i % 7 == 0 else 100))
    return bars


class LabTests(unittest.TestCase):
    def test_corporate_action_does_not_rewrite_past(self):
        rows = series(5)
        for b in rows[:3]:
            b.update(open=10, close=10)
        for b in rows[3:]:
            b.update(open=4.5, close=4.5)
        done = adjust(rows, [(rows[3]["date"], 1, 1, 0, 0)])
        self.assertEqual(done[2]["close"], 10)
        self.assertEqual(done[3]["raw_open"], 4.5)
        self.assertAlmostEqual(done[3]["open"], 10)

    def test_prefix_invariance(self):
        rows = adjust(series(500), [])
        self.assertIsNone(_atr(rows, 20, 19))
        days = {b["date"]: i for i, b in enumerate(rows)}
        a, b = [make_tape("sz000001", rows[:n], days, dict.fromkeys(days, 100))
                for n in (440, 500)]
        self.assertTrue(a.events)
        self.assertEqual(a.events, [e for e in b.events if e.day < 440])
        self.assertEqual(a.key_sales, {t for t in b.key_sales if t < 440})

    def setUp(self):
        bars = adjust(series(320), [])
        self.days = [r["date"] for r in bars]
        self.bench = {day: dict(open=10, close=10) for day in self.days}
        self.tape = make_tape("sz000001", bars, {d:i for i,d in enumerate(self.days)},
                              dict.fromkeys(self.days, 10))
        self.tapes = {"sz000001": self.tape}
        self.e = Signal("sz000001", 300, "A", "S2标准", 8, 3, 86, 1, 8, 10)
        self.tape.events = [self.e]
        for t in range(300, 320):
            self.tape.active[t] = 1
            self.tape.close[t] = self.tape.opening[t] = self.tape.raw_open[t] = 10
            self.tape.flags[t] = 0
        self.groups = candidates(self.tapes, 320)

    def replay(self):
        return simulate(Plan("baseline", "focus"), self.tapes, self.groups,
                        self.bench, self.days[300])

    def test_no_chase_after_unfillable_open(self):
        self.assertEqual(open_flags("sz000001", 11, 10, 11), NO_BUY)
        self.tape.flags[301] = NO_BUY
        info, curve, trades = self.replay()
        self.assertEqual((len(trades), info["counts"]["blocked_buy"]), (0, 1))
        self.assertTrue(all(x["count"] == 0 for x in curve))

    def test_t_plus_one_and_sell_lock(self):
        self.tape.close[301] = 9
        self.tape.flags[302] = open_flags("sz000001", 8.1, 9, 8.1)
        self.assertTrue(self.tape.flags[302] & NO_SELL)
        self.tape.opening[303] = 0
        self.tape.opening[304] = 7.5
        info, curve, trades = self.replay()
        tx = trades[0]
        self.assertEqual(tx["entry"], self.days[301])
        self.assertEqual(tx["trigger"], self.days[301])
        self.assertEqual(tx["exit"], self.days[304])
        self.assertEqual(tx["waited"], 2)
        self.assertLess(tx["pct"], -25)
        self.assertAlmostEqual(curve[-1]["equity"], 1e6+tx["pnl"], places=2)

    def test_pending_is_not_realized(self):
        self.tape.close[301] = 9
        for t in range(302,320):
            self.tape.flags[t] = NO_SELL
        info, curve, trades = self.replay()
        self.assertFalse(trades)
        self.assertEqual(info["open"][0]["pending"], "成本止损")
        self.assertEqual(curve[-1]["count"], 1)
        self.assertEqual(outcomes(self.tapes, self.groups, self.bench,
                                  self.days[300])["focus"]["counts"], {"pending": 1})

    def test_does_not_rebuy_old_top60(self):
        self.assertEqual(self.groups[300]["focus"], [self.e])
        self.assertFalse(self.groups[301]["focus"])
        info, _, trades = self.replay()
        self.assertEqual(trades[0]["sessions"], 11)
        self.assertEqual(info["counts"]["signals"], 1)
        self.assertAlmostEqual(trades[0]["pct"], (.9987/1.0008-1)*100, places=4)

    def test_one_slot_blocks_second_order_and_missing_quote_is_carried(self):
        from copy import deepcopy
        other = deepcopy(self.tape)
        other.events[0].code = "sz000002"
        self.tapes["sz000002"] = other
        self.tape.close[302] = 0
        info, curve, trades = simulate(Plan("one", "focus", slots=1),
                                       self.tapes, candidates(self.tapes, 320),
                                       self.bench, self.days[300])
        self.assertEqual(info["counts"]["full"], 1)
        self.assertEqual(info["counts"]["stale_days"], 1)
        self.assertEqual(curve[1]["equity"], curve[2]["equity"])
        self.assertEqual(len(trades), 1)

    def test_daily_guard_and_screen(self):
        self.e.move = 5
        info, curve, _ = simulate(Plan("guard", "focus", quiet=True, guard=True, resize=True),
                                  self.tapes, self.groups, self.bench, self.days[300])
        self.assertEqual(info["counts"]["filter"], 1)
        self.assertTrue(all(not x["count"] for x in curve))

    def test_blocked_buy_runs_before_empty_tail(self):
        self.tape.flags[301] = NO_BUY
        events = []
        report = outcomes(self.tapes, self.groups, self.bench, self.days[300], 20, events)
        self.assertEqual(report["focus"]["counts"], {"skip": 1})
        self.assertEqual(events[0]["buy"], "")

    def test_same_day_comparison_excludes_unpaired_dates(self):
        from strategy_lab.research import matched_days
        rows = [dict(day="d", net=1, move=4), dict(day="d", net=3, move=2),
                dict(day="d", net=-2, move=5), dict(day="e", net=-20, move=1)]
        self.assertEqual(matched_days(rows), dict(days=1, spread=4, positive=100))

    def test_no_sale_until_next_open_after_peak_trail(self):
        self.tape.close[301] = 11.5
        self.tape.close[302] = 10.6
        _, _, trades = self.replay()
        self.assertEqual(trades[0]["reason"], "峰值回撤")
        self.assertEqual(trades[0]["exit"], self.days[303])

    def test_band_change(self):
        self.assertTrue(open_flags("sz300001", 11, 10, 11, "2020-08-21") & NO_BUY)
        self.assertFalse(open_flags("sz300001", 11, 10, 11, "2020-08-24") & NO_BUY)


class DelayTests(unittest.TestCase):
    def test_lunch_late_and_incomplete(self):
        from jobs.radar_review import minute_review
        day = "2026-12-17"
        rows = [[f"20261217{m//60:02d}{m%60:02d}", 0, 11] for m in range(681,901)
                if m <= 690 or m > 780]
        event = dict(time="11:20:40", price=10)
        dd, observed = minute_review(rows, day, event, 11)
        self.assertEqual(dd, 0)
        self.assertEqual(observed["5"], dict(time="11:26", close=11, change_pct=10))
        self.assertEqual(observed["15"]["time"], "13:01")
        self.assertEqual(observed["30"]["time"], "13:01")
        self.assertEqual(minute_review(rows[:-1], day, event, 11), (None, {}))
        self.assertEqual(minute_review(rows, day, event, 12), (None, {}))
        self.assertEqual(minute_review(rows, day, dict(time="14:55:05", price=10), 11)[1], {})

    def test_first_alert_group_and_idempotency(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import integrity
        from jobs.radar_review import record
        day = "2026-12-17"
        rows = [[f"2026121714{m:02d}", 0, 11] for m in range(20, 60)]+[["202612171500",0,11]]
        with tempfile.TemporaryDirectory() as temp, patch("integrity.expected_day", return_value=day):
            data = Path(temp)
            integrity.publish(data/"snapshot"/"market.json", dict(date=day, batch_id="batch"))
            codes = ["sz000001", "sz000002"]
            integrity.publish(data/"snapshot"/"holdings.json", [
                dict(code=code, as_of=day, batch_id="batch", price=11) for code in codes])
            integrity.publish(data/"alerts"/f"intraday-{day}.json", dict(date=day,items=[
                dict(code=codes[i%2], side="buy", price=10, time=f"14:2{i}:00",
                     sizing=dict(shares=100 if i==0 else 0)) for i in range(3)]))
            calls = []
            first = record(data, day, lambda code: calls.append(code) or rows)
            self.assertEqual(calls, codes)
            self.assertEqual(first, record(data, day, lambda _: self.fail("重复请求")))
            obj = integrity.read(data/"portfolio"/"radar_reviews"/f"{day}.json")
            for group in ("sized", "observe_only"):
                self.assertEqual(obj["delay_summary"][group]["15"],
                                 dict(total=1, covered=1, mean_change_pct=10))
