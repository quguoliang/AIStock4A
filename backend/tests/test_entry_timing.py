from datetime import date, timedelta
from types import SimpleNamespace
import unittest

from jobs.entry_timing import equal_horizon
from strategy_lab.portfolio import Plan, simulate
from strategy_lab.signals import Signal, NO_BUY, NO_SELL
from strategy_lab.timing import Trace, enrich, schedules, filtered, summary, quarters, join_blocks, resample


class TimingTests(unittest.TestCase):
    def test_quarter_drawdown_retains_order_and_cross_quarter_peak(self):
        days = ["2022-03-30","2022-03-31","2022-04-01","2022-06-30"]
        prices = [98,120,90,150]
        blocks = quarters(days,prices,100)
        self.assertEqual(len(blocks),2)
        total,dd = join_blocks(blocks)
        self.assertAlmostEqual(total,50)
        self.assertAlmostEqual(dd,25)
        self.assertAlmostEqual(join_blocks(blocks[:1])[1],2)
        self.assertEqual(resample(days,prices,100,100),resample(days,prices,100,100))

    def setUp(self):
        self.days = [(date(2020,1,1)+timedelta(days=i)).isoformat() for i in range(310)]
        self.bench = {d:dict(open=100,close=100) for d in self.days}
        self.seq = {d:i for i,d in enumerate(self.days)}
        self.code = "sz000001"
        self.source = Signal(self.code, 280, "A", "S2", 10, 2, 84)
        self.rows = [dict(date=d,close=10.,volume=100.,low=9.8) for d in self.days]
        self.rows[280].update(close=10.2,volume=200.)
        self.rows[281].update(close=10.1,low=10.,volume=70.)
        self.rows[282].update(close=10.3,low=10.1,volume=120.)

    def entries(self, n, anchor=True):
        tape = SimpleNamespace(active=[1]*n,events=[self.source] if anchor else [])
        enrich(tape,self.code,self.rows[:n],self.seq,dict.fromkeys(self.days,100))
        return [e for e in tape.events if e.kind!="A"]

    def test_no_follow_up_leaks_back_to_breakout(self):
        self.assertFalse(self.entries(281))
        events = self.entries(283)
        self.assertEqual([(e.kind,e.day,e.origin) for e in events],
                         [("pull",281,280),("again",282,280)])
        self.assertEqual(self.entries(282),events[:1])
        self.assertEqual(self.entries(306),events)

    def test_failed_or_suspended_breakout_cannot_relaunch(self):
        self.rows[281]["close"] = 9.99
        self.assertFalse(self.entries(283))
        self.rows[281]["close"] = 10.1
        self.seq[self.days[281]] = 282
        self.assertFalse(self.entries(283))

    def test_precursor_when_no_future_breakout(self):
        for i in range(214,274):
            self.rows[i]["close"] = 9.5 if i < 250 else 9.9
        for i in range(270,275):
            self.rows[i]["volume"] = 40.
        self.rows[274]["close"] = 9.85
        self.rows[279]["close"] = 8.
        before = self.entries(275,False)
        self.assertEqual([(e.kind,e.day) for e in before],[("early",274)])
        self.assertEqual(before,self.entries(280,False))

    def test_pool_and_market_checked_on_correct_day(self):
        follow = self.entries(283)
        raw = [dict(focus=[]) for _ in self.days]
        raw[281]["pull"] = [follow[0]]
        self.assertFalse(schedules(raw)[281]["pull"])
        raw[280]["focus"] = [self.source]
        stream = schedules(raw)
        gate = {self.days[281]:True}
        self.assertTrue(filtered(stream,self.days,gate,280)[281]["pull"])
        self.assertFalse(filtered(stream,self.days,gate,281)[281]["pull"])
        self.assertFalse(filtered(stream,self.days,gate,280)[280]["break"])

    def test_equal_horizon_cash_and_delayed_sale(self):
        tape = SimpleNamespace(opening=[10.]*310,flags=bytearray(310))
        tape.flags[301] = NO_SELL
        tape.opening[302] = 11.
        entries = {(self.code,280),(self.code,305)}
        follow = {(self.code,280):self.entries(282)[0]}
        def compare(events):
            return equal_horizon(entries,events,{self.code:tape},self.days)
        self.assertEqual(compare({})["wait"],0)
        self.assertEqual(compare(follow)["matched"],1)
        self.assertEqual(compare(follow)["excluded"],1)
        self.assertGreater(compare(follow)["wait"],9)
        tape.flags[282] = NO_BUY
        self.assertEqual(compare(follow)["matched"],0)
        self.assertEqual(compare(follow)["wait"],0)

    def test_exit_lag_and_position_shock(self):
        prices = [10.]*310
        tape = SimpleNamespace(opening=prices.copy(),raw_open=prices.copy(),close=prices,
                               flags=bytearray(310))
        prices[281] = 9.
        tape.flags[283] = NO_SELL
        stream = [dict() for _ in self.days]
        stream[280]["break"] = [self.source]
        trace = Trace()
        plan = Plan("day","break",resize=True)
        ac,curve,tx = simulate(plan,{self.code:tape},stream,self.bench,self.days[280],
                               trace=trace,exit_lag=1)
        self.assertEqual(tx[0]["exit"],self.days[284])
        self.assertEqual(tx[0]["waited"],2)
        info = summary(plan,ac,curve,tx,trace,stream[:280]+[
            {"break":r.get("break",[])} for r in stream[280:]],280,310)
        self.assertAlmostEqual(trace.invested, 145000)
        self.assertAlmostEqual(info["shock_dd"],100*((994960-45000*(1-.9**3))/1e6-1), places=4)
        self.assertAlmostEqual(info["efficiency"],-105*1e6/145000,places=2)
