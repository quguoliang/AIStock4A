"""完全合成报价，覆盖加仓记账、席位转移、重新分配和原版对账。"""
from dataclasses import replace
from datetime import date,timedelta
from types import SimpleNamespace
from unittest import TestCase

from jobs.capture_rules import run_account
from jobs.dynamic_entry import (ADD, BASE, MOVE, PAIR, SPLIT, Book, confirmed, merge, normal_trim,
                                reduce_position)
from jobs.six_entry_study import Case
from strategy_lab.allocation import value
from strategy_lab.portfolio import Position
from strategy_lab.signals import Signal, NO_BUY, NO_SELL


def sample():
    start = date(2024,1,1)
    days = [(start+timedelta(days=i)).isoformat() for i in range(112) if i%7<5]
    def tape():
        return SimpleNamespace(close=[100.]*80,opening=[100.]*80,raw_open=[100.]*80,
                               ma10=[100.]*80,ma20=[100.]*80,flags=bytearray(80))
    a,b = tape(),tape()
    a.close[62] = 103.
    a.opening[63] = a.raw_open[63] = 104.
    b.close[65] = 115.
    b.opening[66] = b.raw_open[66] = 115.
    ctx = SimpleNamespace(days=days,tapes={"a":a,"b":b})
    picks = [{} for _ in days]
    for i,key in [(60,"a"),(65,"b")]:
        picks[i] = {"early":Signal(key,i,"early","埋伏",5,1)}
    data = SimpleNamespace(ctx=ctx,core=[{"break":[]} for _ in days],picks=picks,
                           pivots={60:101.,65:120.},idx={d:j for j,d in enumerate(days)},
                           bench={d:dict(open=100.,close=100.) for d in days})
    return data,Case("测试",days[60])


def position():
    return Position(Signal("a",60,"early","埋伏",1,1),61,100.,60000.,60048.,600,104.,peak=4.)


class DynamicEntryTest(TestCase):
    def test_old_books(self):
        d,c = sample()
        for arm in (BASE,SPLIT):
            ref = run_account(d,c,arm)
            r = Book(d,c,arm).run()
            self.assertEqual(r.curve,ref.curve)
            self.assertEqual(r.orders,ref.orders)

    def test_merge_conserves_cash_and_peak(self):
        p = position()
        paid = merge(p,200,52.,104.,.0008)
        self.assertAlmostEqual(p.debit,60048.+paid)
        self.assertAlmostEqual(value(p),600*104+200*52)
        self.assertAlmostEqual(p.price*(1+p.peak/100),104,delta=.01)
        self.assertEqual(p.entry,61)

    def test_add_no_same_close_fill_and_no_retry(self):
        d,c = sample()
        r = Book(d,c,ADD).run()
        self.assertEqual(r.adds[60],(62,63,"bought"))
        a = r.open_log[60,True]
        self.assertLessEqual(a["同席已用"]+a["新增市值"],a["单份"])
        d.ctx.tapes["a"].flags[63] = NO_BUY
        d.ctx.tapes["a"].close[64] = 105.
        blocked = Book(d,c,ADD).run()
        self.assertEqual(blocked.adds[60],(62,63,"blocked"))
        self.assertNotIn((60,True),blocked.open_log)

    def test_trim_precedes_add(self):
        d,c = sample()
        d.ctx.tapes["a"].close[62] = 112.
        r = Book(d,c,ADD).run()
        self.assertFalse(r.adds)
        self.assertGreater(r.closed[60]["trim_cash"],0)

    def test_shift_and_trim_both_credited(self):
        p = position()
        a = reduce_position(p,200,110,.0013)
        b = normal_trim(p,63,120,.0013)
        self.assertAlmostEqual(p.trim_cash,a+b)
        self.assertEqual(p.shares,200)
        self.assertAlmostEqual(a+b,(110+120)*200*(1-.0013))

    def test_transfer_no_reentry_or_cost_reset(self):
        d,c = sample()
        r = Book(d,c,MOVE).run()
        self.assertEqual(r.ctrl.promoted,{60:62})
        self.assertEqual(r.ctrl.role_count[65],1)
        self.assertEqual(set(r.bought),{60,65})
        self.assertEqual(len(r.ctrl.entries),2)
        self.assertEqual(r.ctrl.entries["a",d.ctx.days[61]],"early")
        self.assertEqual(r.closed[60]["entry"],d.ctx.days[61])
        self.assertEqual(r.ctrl.max_extra,1)
        self.assertEqual(r.ctrl.positions[d.ctx.days[66]][0],1)

    def test_no_lookahead(self):
        d,c = sample()
        arm = replace(MOVE,confirm=2)
        p = position()
        tape = d.ctx.tapes["a"]
        self.assertFalse(confirmed(p,62,tape,101.,arm))
        tape.close[63] = 105.
        self.assertFalse(confirmed(p,62,tape,101.,arm))
        self.assertTrue(confirmed(p,63,tape,101.,arm))
        self.assertEqual(Book(d,c,arm).run().ctrl.promoted[60],63)

    def test_shift_tradeability(self):
        d,c = sample()
        r = Book(d,c,PAIR).run()
        self.assertTrue(r.ctrl.pairs[65][-1])
        self.assertGreater(r.shift[65][1],0)
        d.ctx.tapes["a"].flags[66] = NO_SELL
        no_sell = Book(d,c,PAIR).run()
        self.assertEqual(no_sell.shift[65][1],0)
        self.assertLess(no_sell.open_log[65,False]["新增市值"],r.open_log[65,False]["新增市值"])
        d.ctx.tapes["a"].flags[66] = 0
        d.ctx.tapes["b"].flags[66] = NO_BUY
        no_buy = Book(d,c,PAIR).run()
        self.assertEqual(no_buy.shift[65],r.shift[65])
        self.assertNotIn(65,no_buy.bought)

    def test_transfer_on_entry_retains_source(self):
        d,c = sample()
        d.ctx.tapes["a"].close[61] = 103.
        r = Book(d,c,MOVE).run()
        self.assertEqual(r.ctrl.promoted[60],61)
        self.assertEqual(r.ctrl.entries["a",d.ctx.days[61]],"early")
        self.assertEqual(r.ctrl.positions[d.ctx.days[61]][0],0)

