"""使用构造状态核验恢复时点、预算上限与原风控优先级。"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from jobs import drawdown_recovery_study as s

WEAK = s.previous.REGIMES[-1]


def bare_controller(k, market=None, activate=0):
    n = 65
    ctx = SimpleNamespace(days=s.DAYS[:n])
    data = (ctx, [{"break": []} for _ in range(n)], [{} for _ in range(n)], {}, {})
    return s.Controller(data, s.ALL[k], market or {i: s.STRONG for i in range(n)},
                        {}, False, activate)


class TestRecovery(TestCase):
    def test_original_threshold_and_loss_of_recovery(self):
        rule = s.Recovery(s.RULES["old"])
        self.assertEqual([rule.update(x, True) for x in [0, 6, 5.999, 10, 12]],
                         [.75, .375, .75, .375, .375])

    def test_stairs_use_trailing_high_drawdown_and_forget_past_episode(self):
        rule = s.Recovery(s.RULES["stairs"])
        self.assertEqual([rule.update(x, False) for x in (10, 9, 8, 7, 5, 7)],
                         [.375, .50, .625, .75, .75, .375])
        rule.update(11, True)
        self.assertEqual(rule.update(10, True), .375)
        for _ in range(20):
            rule.update(8, False)
        self.assertEqual(rule.update(8, True), .375)

    def test_market_needs_two_past_closes(self):
        c = bare_controller("market", {0: WEAK, 1: s.STRONG, 2: s.STRONG, 3: WEAK})
        self.assertEqual([c.budget(t, 920000, 1000000) for t in (1, 2, 3, 4)],
                         [345000, 345000, 460000, 345000])

    def test_joint_requires_equity_recovery_too(self):
        r = s.Recovery(s.RULES["joint"])
        self.assertEqual([r.update(d, v) for d, v in [(9, True), (9, True), (8, False),
                          (7, True), (7, True)]], [.375, .375, .375, .375, .625])

    def test_ramp_only_after_drawdown_and_reset_if_worse(self):
        r = s.Recovery(s.RULES["ramp"])
        self.assertEqual(r.update(0, True), .75)
        self.assertEqual(r.update(6, False), .375)
        self.assertEqual([r.update(5.9, True) for _ in range(11)], [.5]*5 + [.625]*5 + [.75])
        r.update(7, True)
        self.assertEqual(r.update(4, False), .5)

    def test_reserve_limits(self):
        r = s.Recovery(s.RULES["reserve"])
        self.assertEqual([r.update(d, True) for d in (6, 8, 10, 12)], [.375, .25, .125, .125])
        r = s.Recovery(s.RULES["early"])
        self.assertEqual([r.update(d, True) for d in (3, 4, 5, 6, 10)], [.75, .625, .50, .375, .375])

    def test_pause_and_lock_override_every_rule(self):
        for k in s.ALL:
            c = bare_controller(k)
            c.pause_until = 2
            self.assertEqual(c.budget(2, 890000., 1e6), 0.)
            self.assertGreater(c.budget(3, 890000., 1e6), 0.)
            c.locked = True
            self.assertEqual(c.budget(4, 890000., 1e6), 0.)

    def test_switch_date_does_not_remove_prior_peak(self):
        c = bare_controller("full", activate=4)
        self.assertEqual(c.budget(3, 920000., 1e6), 345000.)
        self.assertEqual(c.budget(4, 920000., 1e6), 690000.)
        self.assertAlmostEqual(c.room, 50000.)
        self.assertEqual(c.first, s.DAYS[4])

    def test_extra_room_keeps_principal_and_requires_confirmation(self):
        c = bare_controller("room")
        c.budget(1, 890000., 1e6)
        self.assertAlmostEqual(c.room, 20000.)
        c.budget(2, 890000., 1e6)
        self.assertAlmostEqual(c.room, 30000.)
        c.budget(3, 1e6, 1.12e6)
        self.assertAlmostEqual(c.room, 0.)

    def test_single_order_limit_only_after_ten(self):
        c = bare_controller("spread3")
        e = SimpleNamespace(day=1, code="sh600001")
        with patch.object(s.h.pk.research.GuardController, "target",
                          lambda _, e, held, unit, cap, equity: (unit, "")):
            c.budget(2, 905000., 1e6)
            self.assertEqual(c.target(e, {}, 30000., 300000., 905000.)[0], 30000.)
            c.budget(3, 880000., 1e6)
            amount, _ = c.target(e, {}, 30000., 300000., 880000.)
            self.assertAlmostEqual(amount * (1 - .9**3), 10000/3)

    def test_drawdown_not_recovered_at_sample_end(self):
        curve = [{"dd": x} for x in [0, -10, -7, -6, -5.99, -12]]
        self.assertEqual(list(s.drawdown_spells(curve, 10)), [(1, 4), (5, 6)])

    def test_same_seed_misses_same_days(self):
        p = list(s.missed_scenarios(s.LONG, 2))
        self.assertEqual(p, list(s.missed_scenarios(s.LONG, 2)))
        self.assertNotEqual(p[0][1], p[1][1])
        self.assertTrue(all(s.DAYS[i] >= s.LONG for _, dates in p for i in dates))

    def test_interventions_only_after_event(self):
        curve = [dict(day=s.DAYS[s.IDX[s.LONG]+i], dd=-10.1) for i in range(80)]
        dates = dict(s.interventions(curve))
        self.assertEqual(dates["首次十点暂停结束后"], s.IDX[s.LONG]+11)
        self.assertEqual(dates["连续60日回撤至少6%后"], s.IDX[s.LONG]+60)

