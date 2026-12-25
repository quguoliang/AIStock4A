import unittest
from datetime import date, timedelta
from types import SimpleNamespace

from strategy_lab.allocation import Control, RULES, Context, RiskTrace, correlation
from strategy_lab.portfolio import Plan, simulate
from strategy_lab.signals import Signal, NO_SELL


class AllocationTests(unittest.TestCase):
    def setUp(self):
        self.days = [(date(2021,1,1)+timedelta(days=i)).isoformat() for i in range(90)]
        self.bench = {d:dict(close=100+i%7,open=100) for i,d in enumerate(self.days)}
        self.stock = "sz000001"
        self.tape = SimpleNamespace(close=[10.]*90,opening=[10.]*90,raw_open=[10.]*90,
                                    flags=bytearray(90),atr=[.3]*90)
        self.ctx = Context(self.bench,{self.stock:self.tape},{})
        self.e = Signal(self.stock,64,"A","S2",1,2,85)

    def ctrl(self,k):
        return Control(RULES[k],self.ctx,1_000_000)

    def test_earned_budget_uses_profit_and_can_fall(self):
        c = self.ctrl("earned")
        self.assertAlmostEqual(c.budget(60,1e6,1e6),600000)
        self.assertAlmostEqual(c.budget(61,1050000,1050000),735000)
        self.assertAlmostEqual(c.budget(62,1200000,1200000),1080000)
        self.assertAlmostEqual(c.budget(63,990000,1200000),594000)

    def test_two_positions_shock_uses_both_not_two_copies_of_largest(self):
        tr = RiskTrace()
        held = {code:SimpleNamespace(price=10,last=10,amount=v)
                for code,v in (("sz000001",100000),("sz300002",50000),("sz000003",10000))}
        tr.close(self.days[65],held,160000,950000,1000000)
        self.assertAlmostEqual(tr.double,100*((950000-27100-24400)/1e6-1))
        self.assertAlmostEqual(tr.system,100*((950000-12800)/1e6-1))

    def test_no_future_quote_in_market_or_proxy(self):
        self.tape.close = [q["close"] for q in self.bench.values()]
        inds = {i:dict(zip(self.days,self.tape.close)) for i in range(110)}
        a = Context(self.bench,{self.stock:self.tape},inds)
        self.assertIsNotNone(a.industry(self.stock,64))
        self.bench[self.days[65]]["close"] = 10
        self.tape.close[65] = 1.
        b = Context(self.bench,{self.stock:self.tape},inds)
        self.assertEqual(a.industry(self.stock,64),b.industry(self.stock,64))
        self.assertEqual(a.regime[:65],b.regime[:65])
        self.assertIsNone(self.ctx.industry(self.stock,64))
        self.assertIsNone(correlation([1]*60,[2]*60))
        self.assertIsNone(correlation(range(49),range(49)))

    def test_concentration_excludes_only_related_positions(self):
        other = "sz000002"
        self.ctx.tapes[other] = self.tape
        self.tape.close = [q["close"] for q in self.bench.values()]
        held = {other:SimpleNamespace(amount=80000,price=10,last=10,event=self.e)}
        c = self.ctrl("cluster")
        self.assertEqual(c.target(self.e,held,75000,900000,1e6)[1],"cluster")
        self.assertEqual(c.target(self.e,held,70000,900000,1e6)[1],"")

    def test_higher_daily_limit_gets_less_capital(self):
        c = self.ctrl("band")
        a,_ = c.target(self.e,{},75000,900000,1e6)
        self.e.code = "sz300001"
        b,_ = c.target(self.e,{},75000,900000,1e6)
        self.assertLess(b,a)
        self.assertAlmostEqual(b*(1-.8**3),20000)
        self.assertAlmostEqual(a*(1-.9**3),20000)

    def test_streak_takes_effect_from_following_day(self):
        c = self.ctrl("streak")
        c.mark(60,{},1e6,1e6,[dict(pnl=-2)]*3)
        for t in range(61,66):
            self.assertEqual(c.budget(t,1e6,1e6),450000)
        self.assertEqual(c.budget(66,1e6,1e6),900000)

    def test_brake_pauses_then_reopens_at_half(self):
        c = self.ctrl("brake")
        p = SimpleNamespace(trigger=None)
        c.mark(60,{self.stock:p},900000,1e6,[])
        self.assertEqual(p.trigger,60)
        self.assertEqual(c.budget(70,900000,1e6),0)
        self.assertEqual(c.budget(71,900000,1e6),405000)
        c.mark(71,{},850000,1e6,[])
        self.assertTrue(c.locked)
        self.assertEqual(c.budget(85,850000,1e6),0)

    def test_profit_floor_is_not_initial_capital_guarantee(self):
        c = self.ctrl("bounded")
        c.mark(60,{},990000,1e6,[])
        self.assertFalse(c.locked)
        c.mark(61,{},1e6,1100000,[])
        self.assertTrue(c.locked)
        self.assertEqual(c.budget(62,1e6,1100000),0)

    def test_no_increase_if_old_positions_consume_buffer(self):
        c = self.ctrl("room")
        cap = c.budget(65,900000,1e6)
        p = SimpleNamespace(price=10,last=10,amount=120000)
        self.assertEqual(c.target(self.e,{"sz000002":p},60000,cap,900000)[1],"headroom")

    def test_blocked_portfolio_liquidation_and_fee(self):
        data = [dict(focus=[]) for _ in self.days]
        data[64]["focus"] = [self.e]
        self.tape.close[65] = 8.8
        self.tape.flags[66:69] = bytes([NO_SELL]*3)
        plan = Plan("case","focus",slots=1,resize=True,extra_fee=5)
        c = self.ctrl("brake")
        a,curve,trades = simulate(plan,{self.stock:self.tape},data,self.bench,self.days[64],
                                  trace=RiskTrace(),sizing=c,exit_policy=lambda *args:"")
        self.assertEqual(trades[0]["reason"],"回撤10%暂停")
        self.assertEqual(trades[0]["exit"],self.days[69])
        self.assertEqual(trades[0]["waited"],3)
        self.assertEqual(curve[4]["count"],1)
        self.assertAlmostEqual(curve[-1]["equity"],1e6-900000*.0021-10)
