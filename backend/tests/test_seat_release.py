"""合成日线检验。沿用上一轮样本构造器，不依赖本地行情和账户。"""
from dataclasses import replace
from unittest import TestCase

from jobs.seat_release import ARMS,BASE,BREAK,GAIN,TRIM,Replay,unlock
from jobs.seat_release_study import retained
from strategy_lab.signals import Signal,NO_SELL
from test_dynamic_entry import position,sample


class SeatReleaseTest(TestCase):
    def test_full_first_entry_and_no_duplicate_debit(self):
        d,c = sample()
        old = Replay(d,c,BASE).run()
        for arm in ARMS:
            r = Replay(d,c,arm).run()
            self.assertEqual(r.open_log[60,False],old.open_log[60,False])
            self.assertEqual(len(r.audit),len(r.bought))
            self.assertFalse(r.adds)
        r = Replay(d,c,BREAK).run()
        self.assertEqual(r.ctrl.promoted,{60:62})
        self.assertEqual(r.ctrl.overlap,{65:(60,)})
        self.assertEqual(set(r.bought),{60,65})
        self.assertEqual(r.ctrl.entries["a",d.ctx.days[61]],"early")
        self.assertEqual(r.closed[60]["exit"],old.closed[60]["exit"])
        self.assertEqual(r.closed[60]["pnl"],old.closed[60]["pnl"])
        self.assertEqual(r.ctrl.max_extra,1)

    def test_confirmation_uses_only_the_close(self):
        d,c = sample()
        data = d.ctx.tapes["a"]
        p = position()
        data.close[62:65] = [108.,108.01,130.]
        self.assertFalse(unlock(GAIN,p,62,data,101))
        self.assertTrue(unlock(GAIN,p,63,data,101))
        self.assertFalse(unlock(TRIM,p,64,data,101))
        p.trigger = 64
        self.assertFalse(unlock(GAIN,p,64,data,101))
        self.assertFalse(unlock(BREAK,p,64,data,101))

    def test_blocked_trim_cannot_free_seat(self):
        d,c = sample()
        a = d.ctx.tapes["a"]
        a.close[62:69] = [111.]*7
        a.flags[63:66] = bytes([NO_SELL]*3)
        r = Replay(d,c,TRIM).run()
        self.assertEqual(r.ctrl.promoted[60],66)
        self.assertNotIn(65,r.bought)
        gain = Replay(d,c,GAIN).run()
        self.assertEqual(gain.ctrl.promoted[60],62)
        self.assertIn(65,gain.bought)

    def test_small_lot_never_releases_from_intent(self):
        d,c = sample()
        d.ctx.tapes["a"].close[62:70] = [112.]*8
        r = Replay(d,replace(c,capital=200000),TRIM).run()
        self.assertEqual(r.open_log[60,False]["股数"],100)
        self.assertFalse(r.ctrl.promoted)
        self.assertEqual(set(r.bought),{60})

    def test_weekly_quota_and_turnover(self):
        d,c = sample()
        d.picks[63] = {"early":Signal("b",63,"early","埋伏",2,0)}
        r = Replay(d,c,BREAK).run()
        self.assertEqual(r.ctrl.decisions[63],"本周已提名")
        self.assertNotIn(63,r.bought)
        self.assertIn(65,r.bought)

    def test_released_position_still_counts_as_core(self):
        d,c = sample()
        for k in "cfgh":
            d.ctx.tapes[k] = d.ctx.tapes["a"]
            d.core[60]["break"].append(Signal(k,60,"A","趋势",2,0))
        r = Replay(d,c,BREAK).run()
        self.assertEqual(r.ctrl.role_count[65],1)
        self.assertEqual(r.ctrl.decisions[65],"趋势持股超四只")
        self.assertNotIn(65,r.bought)

    def test_skip_never_changes_earlier_equity(self):
        d,c = sample()
        r = Replay(d,c,BREAK).run()
        alt = Replay(d,c,BREAK,skip=(60,)).run()
        self.assertEqual(r.curve[:6],alt.curve[:6])
        self.assertNotIn(65,alt.bought)
        self.assertEqual(retained(alt,alt)["前三保留率"],None)

    def test_trimmed_remainder_and_new_full_lot(self):
        d,c = sample()
        a = d.ctx.tapes["a"]
        a.close[62:69] = [111.]*7
        r = Replay(d,c,TRIM).run()
        self.assertEqual(r.ctrl.promoted[60],63)
        self.assertEqual(r.ctrl.released[60][2],300)
        self.assertEqual(r.ctrl.fraction[65],1)
        self.assertIn(65,r.bought)
        self.assertEqual(r.ctrl.role_count[66],1)
        self.assertEqual(r.ctrl.positions[d.ctx.days[66]][0],1)

