"""独立检验买回时序、可成交性、成本、上限和收益归因。"""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from jobs import rebuy_study as rb
from strategy_lab.signals import Signal, NO_BUY

CODE="sz000001"
GOOD=rb.Recovery(102.,100.,98.,101.,101.,1.,.95,2.,-5.,(False,)*4,True)


def position(n=1000, code=CODE):
    p=rb.Position(Signal(code,22,"A","",0.,0.),23,100.,100.*n,100.08*n,n,100.,peak=12.)
    got=rb.trim_once(p,25,100.,.0013)
    leg=rb.Leg(rb.EARLY,25,p.trim_shares,100.*p.trim_shares,got)
    q=SimpleNamespace(close=[102.]*40,opening=[105.]*40,raw_open=[105.]*40,flags=bytearray(40))
    q.opening[23]=q.raw_open[23]=100.
    q.opening[25]=q.raw_open[25]=100.
    return p,q,leg


def order(p,q,leg,t=26,cap=1e6,cash=1e6,fraction=1.):
    return leg.order(p,q,t,budget=cap,cash=cash,fee=.0008,fraction=fraction)


class BuybackTests(TestCase):
    def test_missing_relative_never_counts_as_strength(self):
        self.assertTrue(replace(GOOD,rel=None).judge("recover"))
        self.assertTrue(replace(GOOD,sector=None).judge("sector"))
        self.assertTrue(replace(GOOD,slip=1.).judge("sector"))
        self.assertTrue(replace(GOOD,allowed=False).judge("floor"))
        self.assertTrue(replace(GOOD,price=99.).judge("floor"))
        self.assertTrue(replace(GOOD,volume=1.).judge("calm"))
        self.assertTrue(replace(GOOD,previous=102.).judge("high"))
        self.assertFalse(GOOD.judge("recover"))

    def test_rolling_features_do_not_see_future(self):
        def snapshot(after):
            data=rb.Inputs.__new__(rb.Inputs)
            n=50
            q=SimpleNamespace(bar_close=[100.]*n,bar_open=[100.]*n,opening=[100.]*n,
                    close=[100.]*n,raw_close=[100.]*n,low=[97.]*n,high=[102.]*n,
                    ma20=[98.]*n,ma10=[99.]*n,volume=[150.]*n)
            q.close[28],q.bar_close[28]=102.,102.
            q.volume[29],q.high[29],q.close[29]=after,after,after
            data.tapes={CODE:q}
            data.ctx=SimpleNamespace(industry=Mock(return_value=None))
            x=data.signal(CODE,22,23,25,28)
            self.assertEqual(x.previous,100.)
            self.assertTrue(x.allowed)
            return x
        self.assertEqual(snapshot(1.),snapshot(99999.))

    def test_window_and_exit_priority(self):
        p,q,leg=position()
        proxy=SimpleNamespace(signal=Mock(return_value=GOOD))
        for key,t in (("normal",25),("wait",25),("recover",30)):
            leg.observe(p,q,t,proxy,rb.RULES[key],None)
        self.assertIsNone(leg.signal)
        p.trigger=26
        leg.observe(p,q,26,proxy,rb.RULES["recover"],None)
        proxy.signal.assert_not_called()
        p.trigger=None
        leg.observe(p,q,29,proxy,rb.RULES["recover"],None)
        self.assertEqual(leg.signal,29)
        with self.assertRaises(ValueError):
            order(p,q,leg,29)
        p.trigger=29
        with self.assertRaises(ValueError):
            order(p,q,leg,30)

    def test_two_closes_need_continuity(self):
        p,q,leg=position()
        proxy=SimpleNamespace(signal=Mock(return_value=GOOD))
        q.close[26]=0.
        for t in (25,26,27):
            leg.observe(p,q,t,proxy,rb.RULES["second"],None)
            self.assertIsNone(leg.signal)
        leg.observe(p,q,28,proxy,rb.RULES["second"],None)
        self.assertEqual(leg.signal,28)

    def test_open_locked_or_capital_shortage(self):
        for flag,cash,limit in ((NO_BUY,1e6,1e6),(0,10500.,1e6),(0,1e6,10499.)):
            p,q,leg=position()
            q.flags[26]=flag
            leg.signal=25
            self.assertEqual(order(p,q,leg,cap=limit,cash=cash),0.)
            self.assertIsNone(leg.filled)
            self.assertEqual(p.amount,50000.)
        p,q,leg=position(code="sh688101")
        leg.signal=25
        self.assertEqual(order(p,q,leg,cap=20999.),0.)

    def test_buyback_and_exit_cash_are_independent_of_stop_anchor(self):
        p,q,leg=position()
        leg.signal=25
        paid=order(p,q,leg)
        self.assertAlmostEqual(paid,500*105*1.0008)
        self.assertEqual((p.entry,p.price,p.peak,p.trim_day),(23,100.,12.,25))
        q.opening[28]=120.
        row,pnl=rb.ticket(p,q,28,True,leg,.0013,{})
        delta=500*120*.9987-paid
        self.assertAlmostEqual(pnl,(500*100+500*120)*.9987-100080.+delta)
        self.assertEqual(row["买回净盈亏"],round(delta,2))
        self.assertEqual(row["未减仓收益"],rb.rate(120000.*.9987,100080.))
        with self.assertRaises(ValueError):
            order(p,q,leg,27)

    def test_adjusted_shares_and_lots(self):
        p,q,leg=position()
        leg.signal=25
        q.raw_open[26]=52.5
        order(p,q,leg,fraction=.5)
        self.assertEqual(leg.qty,500)
        self.assertAlmostEqual(p.amount,75000.)
        p.last=107.
        row,_=rb.ticket(p,q,26,False,leg,.0013,{})
        self.assertEqual(row["买回净盈亏"],round(250*107.-leg.debit,2))

    def test_threshold_transitions(self):
        def case(before,actual,full,closed=True):
            return dict(减后不买收益=before,净收益=actual,未减仓收益=full,
                        退出日="2025-09-10" if closed else "",买回净盈亏=1.)
        r=rb.crossing([case(12.,20.,25.),case(22.,15.,16.),case(12.,21.,28.,False)])
        self.assertEqual((r["减仓跌出"],r["其中买回恢复"],r["全部新跌出"]),(1,1,1))


    def test_existing_position_consumes_single_name_allowance(self):
        p,q,_=position()
        ctx=SimpleNamespace(tapes={CODE:q},days=rb.DAYS)
        ctrl=rb.Control(rb.pk.RULES["bound75"],ctx,1e6)
        cap=ctrl.budget(26,1e6,1e6)
        self.assertAlmostEqual(rb.buy_budget(ctrl,{CODE:p},p,26,25,cap,1e6,105.),10000.)
        self.assertAlmostEqual(rb.buy_budget(ctrl,{CODE:p},p,26,25,0.,1e6,105.),0.)

    def test_cannot_order_if_no_signal(self):
        p,q,leg=position()
        with self.assertRaises(ValueError):
            order(p,q,leg)

    def test_pnl_attribution_handles_new_and_displaced_entries(self):
        def item(code,pnl,extra=0.):
            return dict(股票=code,买入日="2025-05-12",净盈亏=pnl,买回净盈亏=extra)
        d=rb.decompose([item("a",90,12),item("c",30,10)], [item("a",70),item("b",10)])
        self.assertEqual(d,dict(买回直接贡献=22,同买点其他变化=8,新开仓原持股收益=20,缺席原交易影响=-10))
        self.assertEqual(sum(d.values()),40)

