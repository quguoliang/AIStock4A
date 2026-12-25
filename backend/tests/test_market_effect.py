import unittest
from types import SimpleNamespace

from strategy_lab.environment import flags, rotation, stock_counts, SINGLES
from strategy_lab.market_eval import annotate_paths, contrast, choose, walk_forward, interval, shuffle_days


def event(day, net, sell=None):
    return dict(day=day, sell=sell or day, net=net, excess=net-.1)


class MarketTests(unittest.TestCase):
    def test_drawdown_uses_only_held_prices_and_actual_exit(self):
        bench = dict.fromkeys("abcdef")
        tape = SimpleNamespace(opening=[1, 10, 10, 10, 11, 6], close=[2, 9, 0, 11, 4, 3])
        rows = [dict(event("a", 9, "e"), code="s", buy="b"),
                dict(event("a", -40, "f"), code="s", buy="c"),
                dict(day="b", net="", code="s", buy="")]
        annotate_paths(rows, {"s":tape}, bench)
        self.assertAlmostEqual(rows[0]["worst_net"], 100*(9*.9987/(10*1.0008)-1), places=5)
        self.assertLess(rows[1]["worst_net"], -60)
        self.assertEqual(rows[2]["worst_net"], "")
        result = contrast(rows[:2], {"a":True})
        counts = result["kept"]
        self.assertEqual((counts["path"], counts["tail"]), (2, 1))
        self.assertEqual(result["rejected"]["path"], 0)
        self.assertIsNone(result["rejected"]["path_pct"])

    def test_missing_data_is_not_a_rejection(self):
        rows = [event("d1", -9), event("d2", -5), event("d2", 8), event("d3", 10)]
        c = contrast(rows, {"d1":False, "d2":True, "d3":None})
        self.assertEqual(c["missing"],1)
        self.assertEqual(c["kept"]["n"],2)
        self.assertEqual(c["rejected"]["tail"],1)
        self.assertEqual(c["loss_avoided"],50)
        self.assertEqual(c["missed"],0)
        self.assertAlmostEqual(c["gain"],3.5)
        self.assertAlmostEqual(c["day_gain"],5.25)

    def test_fixed_gates(self):
        values = dict(board_return=1, break_return=-1, leader_hit=9, index60=-1,
                      up5=49, up_change=-1, volume_ratio=1.1, down5_pct=2, repeated=2)
        rule = flags(values)
        self.assertTrue(rule["feedback"])
        self.assertTrue(rule["combined"])
        self.assertFalse(rule["broad"])
        self.assertFalse(rule["pressure"])
        self.assertIsNone(flags(dict(values, repeated=None))["combined"])
        self.assertIsNone(flags(dict(values, board_return=None))["feedback"])

    def test_sector_rotation_prefix(self):
        dates = list(range(13))
        sectors = {i: {0:10,5:i+1,10:(i+1)**2,11:1} for i in range(124)}
        self.assertEqual(rotation(sectors, dates, 10), (10,124))
        for i in sectors:
            sectors[i][11] = 5000-i
        self.assertEqual(rotation(sectors, dates, 10), (10,124))
        for i in range(15):
            del sectors[i][5]
        self.assertEqual(rotation(sectors, dates, 10), (None,109))
        self.assertEqual(rotation(sectors, dates, 9), (None,0))

    def test_limit_board_lag_and_suspension(self):
        tape = SimpleNamespace(close=[10,11,10.45,0,15], opening=[10,10,11,0,14], raw_open=[10,10,11,0,14])
        stats = stock_counts({"sz000001":tape}, ["2026-05-0"+str(i+1) for i in range(5)])
        self.assertEqual(stats[1]["boards"], 0)
        self.assertEqual(stats[2]["boards"], 1)
        self.assertAlmostEqual(stats[2]["board_pnl"], -5)
        self.assertEqual(stats[3]["n"]+stats[4]["n"],0)

    def test_rolling_selection_cannot_use_future_outcomes(self):
        from datetime import date, timedelta
        d = [(date(2021,1,1)+timedelta(days=i)).isoformat() for i in range(150)]
        gates = {k:dict.fromkeys(d,True) for k in (*SINGLES, "all")}
        gates["trend"] = {day:i%2==0 for i,day in enumerate(d)}
        hist = [event(day, 2 if i%2==0 else -10) for i,day in enumerate(d)]
        self.assertEqual(choose(hist, gates, "2022-01-01"), "trend")
        future = [event(d[0], -30, "2022-01-01") for _ in range(300)]
        self.assertEqual(choose(hist+future, gates, "2022-01-01"), "trend")
        self.assertEqual(choose(future, gates, "2022-01-01"), "all")
        gates["trend"]["2022-01-04"] = False
        choices, keep = walk_forward(hist+future, gates, ["2022-01-04"])
        self.assertEqual(choices, {"2022":"trend"})
        self.assertFalse(keep["2022-01-04"])

    def test_paired_month_intervals(self):
        rows = [event(f"2022-{m:02}-{d:02}", 1 if d==1 else -10)
                for m in range(1,13) for d in (1,2)]
        valid = {r["day"]:r["day"].endswith("01") for r in rows}
        self.assertEqual(interval(rows,valid,100),dict(gain=[5.5,5.5],tail=[-50,-50]))

    def test_placebo_preserves_eligible_counts_and_years(self):
        days = ["2021-12-31", "2022-01-04", "2022-01-05", "2022-01-06",
                "2022-01-07", "2022-01-10", "2023-01-03"]
        data = [dict(focus=[SimpleNamespace(move=m) for m in group])
                for group in [[1], [1, 5], [2], [3, 1], [6], [4], [0]]]
        gate = dict(zip(days, [True, False, True, True, True, None, False]))
        draws = list(shuffle_days(data, days, "2022-01-01", gate, 30))
        self.assertTrue(any(r[days[1]] for r in draws))
        for row in draws:
            self.assertEqual(set(row), {days[1], days[2], days[3], days[6]})
            self.assertNotEqual(row[days[1]], row[days[2]])
            self.assertTrue(row[days[3]])
            self.assertFalse(row[days[6]])

    def test_neutral_returns_and_boundary_are_not_deep_losses(self):
        rows = [event("d1", -8), event("d1", -8.001), event("d2", 0)]
        c = contrast(rows, {"d1":False, "d2":True})
        self.assertEqual(c["rejected"]["tail"], 1)
        self.assertEqual(c["kept"]["wins"], 0)
        self.assertIsNone(c["missed"])
