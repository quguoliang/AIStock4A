from datetime import date, timedelta
from types import SimpleNamespace
import unittest

from strategy_lab.signals import Signal, NO_SELL
from strategy_lab.portfolio import Position, Plan, simulate, trim_once
from strategy_lab.exit_eval import fixed_entry, time_review
from strategy_lab.exit_rules import RULES, quotes
from strategy_lab.timing import Trace


class ExitTests(unittest.TestCase):
    def setUp(self):
        start = date(2024,1,5)
        self.days = [(start+timedelta(days=i)).isoformat() for i in range(40)]
        self.idx = {d:i for i,d in enumerate(self.days)}
        self.bench = {d:dict(open=10,close=10) for d in self.days}
        self.e = Signal("sz000001",0,"A","S2",12,2,83)
        self.p = Position(self.e,1,10,50000,50040,5000,10)
        self.q = SimpleNamespace(close=[10.]*40,opening=[10.]*40,raw_open=[10.]*40,
                        flags=bytearray(40),bull=[True]*40,atr=[.2]*40,ma10=[10.]*40,ma20=[10.]*40)
        self.data = [dict(focus=[self.e])]+[dict(focus=[]) for _ in range(39)]

    def run_case(self,key,lag=0):
        return simulate(Plan(key,"focus",resize=True),{self.e.code:self.q},self.data,
                        self.bench,self.days[0],trace=Trace(),exit_policy=RULES[key],exit_lag=lag)

    def test_time_is_rechecked_after_day_ten(self):
        self.q.close[11] = 10.3
        self.q.close[12] = 10.29
        t = self.run_case("base")[2][0]
        self.assertEqual((t["trigger"],t["exit"]),(self.days[12],self.days[13]))
        self.assertEqual(self.run_case("d20")[2][0]["trigger"],self.days[21])
        self.assertFalse(self.run_case("loss")[2])

    def test_calendar_and_session_days(self):
        self.assertEqual(RULES["base"](self.p,7,10,10,self.q),"时间退出")
        self.assertFalse(RULES["sessions"](self.p,7,10,10,self.q))
        self.assertFalse(RULES["grace"](self.p,7,10,10,self.q))
        self.assertTrue(RULES["grace"](self.p,16,10,20,self.q))
        self.assertTrue(RULES["loss"](self.p,7,9.99,10,self.q))

    def test_hard_stop_precedes_any_other_exit(self):
        self.p.peak = 15
        for key,policy in RULES.items():
            self.assertEqual(policy(self.p,20,9.19,19,self.q),"成本止损",key)

    def test_original_trailing_boundary(self):
        self.p.peak = 8
        self.assertFalse(RULES["off"](self.p,20,10,19,self.q))
        self.p.peak = 9
        self.assertEqual(RULES["off"](self.p,20,10.1,19,self.q),"峰值回撤")
        self.assertFalse(RULES["loose"](self.p,8,10.1,7,self.q))
        self.assertEqual(RULES["loose"](self.p,20,10.1,19,self.q),"时间退出")

    def test_sell_half_only_once_at_next_unblocked_open(self):
        q = self.q
        q.close[1:5] = [11.,11.2,11.3,10.]
        q.flags[2] = NO_SELL
        q.opening[3] = q.raw_open[3] = 12
        q.opening[5] = q.raw_open[5] = 9
        ac,curve,trades = self.run_case("trim")
        t = trades[0]
        self.assertEqual(t["trim_day"],self.days[3])
        self.assertEqual(t["trim_shares"],2500)
        self.assertEqual(t["shares"],5000)
        self.assertEqual(t["exit"],self.days[5])
        self.assertAlmostEqual(t["pnl"],(30000+22500)*.9987-50040)
        self.assertAlmostEqual(curve[-1]["equity"],1e6+t["pnl"])
        self.assertEqual(ac["counts"]["trimmed"],1)
        result = fixed_entry(RULES["trim"],self.e,t,q,self.idx,self.days,list(map(date.fromisoformat,self.days)))
        self.assertEqual(result,(t["pnl"],t["exit"],t["reason"]))

    def test_trim_then_open_account_reconciles(self):
        self.q.close[1:] = [11.]*39
        a,c,tx = self.run_case("trim",1)
        self.assertFalse(tx)
        self.assertAlmostEqual(c[-1]["equity"],1e6+a["open"][0]["pnl"])
        self.assertAlmostEqual(a["open"][0]["pnl"],25000*.9987+27500-50040)
        self.assertEqual(c[2]["exposure"],c[1]["exposure"])
        self.assertLess(c[3]["exposure"],c[2]["exposure"])

    def test_stop_supersedes_a_blocked_trim(self):
        self.q.close[1:3] = [11.,8.]
        self.q.flags[2] = NO_SELL
        t = self.run_case("trim")[2][0]
        self.assertEqual((t["trim_shares"],t["reason"]),(0,"成本止损"))

    def test_lot_limits(self):
        self.p.shares = 100
        self.assertFalse(trim_once(self.p,4,10,.0013))
        self.p.shares = 300
        self.p.event.code = "sh688001"
        self.assertFalse(trim_once(self.p,4,10,.0013))

    def test_follow_up_uses_actual_exit_date(self):
        self.q.flags[12] = NO_SELL
        self.q.flags[18] = NO_SELL
        self.q.opening[19] = 11.
        tx = self.run_case("base")[2]
        result,rows = time_review(tx,{self.e.code:self.q},self.days)
        self.assertEqual(rows[0]["day5"],self.days[19])
        self.assertEqual(result["all"]["5"]["avg"],10)

    def test_technical_inputs_do_not_change_with_future_bars(self):
        rows = [dict(date=i,open=10.,raw_open=10.,high=11.,low=9.,close=10.) for i in range(300)]
        before = quotes(self.e.code,rows,{i:i for i in range(300)},[True]*300)
        rows[299]["high"]=30.
        after = quotes(self.e.code,rows,{i:i for i in range(300)},[True]*300)
        self.assertEqual(before.atr[:299],after.atr[:299])
        self.assertEqual(before.atr[298],2)
        self.assertEqual(after.atr[299],2.95)
