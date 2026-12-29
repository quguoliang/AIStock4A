"""离线撮合边界，完全使用合成的开盘与收盘。"""
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase

from jobs.capture_rules import BASE, HOLD, SPLIT, SWAP, Controller, lead, run_account
from jobs.six_entry_study import Case
from strategy_lab.portfolio import Position
from strategy_lab.signals import Signal, NO_BUY, NO_SELL


def fixture():
    start = date(2024,1,1)
    days = [(start+timedelta(days=i)).isoformat() for i in range(112) if i%7<5]
    def tape():
        return SimpleNamespace(close=[100.]*80,opening=[100.]*80,raw_open=[100.]*80,
                               ma10=[100.]*80,ma20=[100.]*80,flags=bytearray(80))
    a,b = tape(),tape()
    a.close[65] = 99.
    b.close[65] = 120.
    b.opening[66] = b.raw_open[66] = 120.
    ctx = SimpleNamespace(days=days,tapes={"a":a,"b":b})
    picks = [{} for _ in days]
    for i,key in [(60,"a"),(65,"b")]:
        picks[i] = {"early":Signal(key,i,"early","埋伏",5,1)}
    data = SimpleNamespace(ctx=ctx,core=[{"break":[]} for _ in days],picks=picks,
                           pivots={60:101.,65:121.},idx={d:j for j,d in enumerate(days)},
                           bench={d:dict(open=100.,close=100.) for d in days})
    return data,Case("合成",days[60])


class CaptureTest(TestCase):
    def test_blocked_exit_still_occupies_seat(self):
        d,c = fixture()
        d.ctx.tapes["a"].flags[66] = NO_SELL
        r = run_account(d,c,SWAP)
        self.assertIn(65,r.ctrl.swaps)
        self.assertEqual(r.orders[d.ctx.days[65],"b","early"],"sat_full")
        self.assertEqual(r.closed[60]["exit"],d.ctx.days[67])
        self.assertEqual(set(r.bought),{60})

    def test_blocked_replacement_does_not_undo_exit(self):
        d,c = fixture()
        d.ctx.tapes["b"].flags[66] = NO_BUY
        r = run_account(d,c,SWAP)
        self.assertEqual(r.closed[60]["reason"],"弱股替换")
        self.assertEqual(r.orders[d.ctx.days[65],"b","early"],"blocked")
        self.assertEqual(r.ctrl.max_extra,1)

    def test_weak_position_and_history_only(self):
        d,c = fixture()
        a,b = d.ctx.tapes.values()
        a.close[65] = 101.
        self.assertFalse(run_account(d,c,SWAP).ctrl.swaps)
        self.assertAlmostEqual(lead(65,a.close,b.close),19)
        b.close[66] = 1000.
        self.assertAlmostEqual(lead(65,a.close,b.close),19)
        b.close[15] = 0.
        self.assertIsNone(lead(65,a.close,b.close))

    def test_shared_budget_and_half_lots(self):
        d,c = fixture()
        base = run_account(d,c,BASE)
        split = run_account(d,c,SPLIT)
        self.assertEqual((base.ctrl.max_extra,split.ctrl.max_extra),(1,2))
        self.assertEqual(set(split.bought),{60,65})
        unit,used,target = split.ctrl.open_limits[65]
        self.assertLessEqual(used+target,unit)
        self.assertLessEqual(target,unit/2)
        self.assertEqual(base.ctrl.limits[0],split.ctrl.limits[0])
        self.assertEqual(base.ctrl.limits[0],75)

    def test_one_nomination_per_week(self):
        d,c = fixture()
        d.picks[63] = {"early":Signal("b",63,"early","埋伏",1,1)}
        self.assertEqual(run_account(d,c,SPLIT).ctrl.decisions[63],"本周已提名")

    def test_strength_never_changes_cost_stop_timing_or_core(self):
        d,c = fixture()
        ctrl = Controller(d,c,HOLD,())
        tape = d.ctx.tapes["a"]
        tape.ma10[65] = 107.
        tape.ma20[65] = 103.
        p = Position(d.picks[60]["early"],61,100,100000,100080,1000,110,peak=20)
        self.assertEqual(ctrl.exit(p,65,110,6,tape),"")
        self.assertEqual(ctrl.postponed,{60:[65]})
        self.assertEqual(ctrl.exit(p,65,108,6,tape),"峰值回撤")
        self.assertEqual(ctrl.exit(p,65,91,6,tape),"成本止损")
        tape.ma10[65] = 99.
        self.assertEqual(ctrl.exit(p,65,110,6,tape),"峰值回撤")
        tape.ma10[65] = 107.
        p.event.kind = "A"
        self.assertEqual(ctrl.exit(p,65,110,6,tape),"峰值回撤")

    def test_no_future_signal_affects_earlier_curve(self):
        d,c = fixture()
        r = run_account(d,c,SWAP)
        alt = run_account(d,c,SWAP,omit=(65,))
        self.assertEqual(r.curve[:6],alt.curve[:6])
        self.assertIn(65,r.bought)
        self.assertNotIn(65,alt.bought)
