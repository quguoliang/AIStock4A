"""离线账户状态联动，使用构造行情，无账户写入。"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from jobs import account_link_study as a
from jobs import harvest_study as h
from strategy_lab.signals import Signal, NO_SELL


class TestGate(TestCase):
    def test_environment_boundaries(self):
        self.assertEqual([a.classify(trend, avg) for trend in (True, False)
                          for avg in (50.001, 50.)], list(a.REGIMES))

    def test_hard_trigger_same_as_original(self):
        check = a.Gate(a.RULES["dd6"], {})
        for m in (1_000_000., 1_120_000.):
            for x in (m, m*.94+1, m*.94, m*.94-1, m*.85):
                self.assertEqual(check(22, 1e6, x, m), h.protecting(h.RULES["brake_half"], 1e6, x, m))

    def test_joint_requires_both_weak_and_drawdown(self):
        for code, regime in enumerate(a.REGIMES):
            test = a.Gate(a.RULES["joint"], {77: regime})
            self.assertFalse(test(77, 1e6, 970001., 1e6))
            self.assertEqual(test(77, 1e6, 970000., 1e6), code == 3)
            self.assertTrue(test(77, 1e6, 940000., 1e6))

    def test_hysteresis_is_per_account(self):
        g = a.Gate(a.RULES["hold"], {})
        self.assertTrue(g(1, 1e6, 930000., 1e6))
        other = a.Gate(a.RULES["hold"], {})
        self.assertFalse(other(2, 1e6, 970000., 1e6))
        self.assertTrue(g(2, 1e6, 970000., 1e6))
        self.assertFalse(g(3, 1e6, 970001., 1e6))

    def test_skip_only_intervenes_on_specified_close(self):
        g = a.Gate(a.RULES["dd6"], {}, {23})
        self.assertEqual([g(t, 1e6, 900000., 1e6) for t in (22, 23, 24)], [True, False, True])

    def test_profit_needs_prior_gain(self):
        g = a.Gate(a.RULES["profit"], {})
        self.assertFalse(g(1, 1e6, 1.05e6, 1.09e6))
        self.assertTrue(g(2, 1e6, 1.05e6, 1.1e6))

    def test_market_returns_use_prior_close(self):
        curve = [dict(day=a.DAYS[100], equity=1.1e6, exposure=50),
                 dict(day=a.DAYS[101], equity=1e6, exposure=5)]
        r = dict(curve=curve, total=0., orders=[dict(原因=a.HALF, 决定日=a.DAYS[100])])
        runs = {k: r for k in a.MAIN}
        rows = list(a.by_market("base", "joint", "全期", runs,
                                {99: a.REGIMES[0], 100: a.REGIMES[3]}))
        self.assertEqual([x["联动减半成交"] for x in rows], [0, 1])
        self.assertAlmostEqual(rows[0]["最差单日"], 10.)
        self.assertAlmostEqual(rows[1]["最差单日"], -9.09091, places=5)
        self.assertEqual(rows[1]["相对固定分批基点"], 0.)

    def test_longest_drawdown(self):
        self.assertEqual(a.longest([0, 1, 1, 0, 1]), 2)
        self.assertEqual(a.longest([]), 0)


class TestCatchUp(TestCase):
    def setUp(self):
        signal = Signal("sz000001", 21, "A", "", 0., 0.)
        self.p = h.Position(signal, 22, 100., 120000., 120096., 1200, 100.)
        self.q = SimpleNamespace(opening=[100.] * 70, close=[100.] * 70, flags=bytearray(70))
        self.st = h.Track()
        strong = h.prev.Signal(1., 1., 2., .9, False, None, None, None, True)
        self.policy = h.prev.Policy(SimpleNamespace(at=Mock(return_value=strong)), h.prev.RULES["base"])

    def close(self, t, price, guard=True, top_up=True, first_only=False):
        p = self.p
        self.q.close[t] = p.last = price
        reason = h.act(self.st, p, t, self.q, self.policy, h.RULES["brake_half"], guard,
                       top_up=top_up, first_only=first_only)
        p.peak = max(price-100, p.peak)
        if reason:
            p.trigger, p.reason = t, reason
        return reason

    def fill(self, t):
        return self.st.open(self.p, t, self.q, .0013)

    def test_add_only_missing_quantity_once_and_keep_second_target(self):
        self.close(22, 110., False)
        self.fill(23)
        self.close(23, 111.)
        self.assertEqual(self.st.requested, 200)
        self.fill(24)
        self.close(24, 114.)
        self.assertIsNone(self.p.trim_at)
        self.close(25, 120., False)
        self.fill(26)
        self.assertEqual([f[2] for f in self.st.fills], [400, 200, 200])
        self.assertEqual(self.p.shares, 400)

    def test_both_thresholds_crossed_goes_directly_to_two_thirds(self):
        self.close(22, 122.)
        self.assertEqual(self.st.requested, 800)
        self.assertEqual(self.st.reason, "第二档止盈")

    def test_first_only_keeps_second_and_skips_midway(self):
        self.close(22, 111., False, first_only=True)
        self.fill(23)
        self.close(23, 114., first_only=True)
        self.assertIsNone(self.p.trim_at)
        self.close(24, 120., first_only=True)
        self.fill(25)
        self.assertEqual([f[2] for f in self.st.fills], [400, 400])

    def test_first_only_in_a_drawdown_still_sells_second(self):
        self.close(22, 111., first_only=True)
        self.fill(23)
        self.close(23, 120., first_only=True)
        self.fill(24)
        self.assertEqual([f[2] for f in self.st.fills], [600, 200])

    def test_original_half_locks_in_and_does_not_reopen(self):
        self.close(22, 110., top_up=False)
        self.fill(23)
        self.close(23, 122., False, top_up=False)
        self.assertEqual(self.p.shares, 600)
        self.assertIsNone(self.p.trim_at)

    def test_full_stop_preempts_pending_catch_up(self):
        self.close(22, 110., False)
        self.fill(23)
        self.close(23, 112.)
        self.q.flags[24] = NO_SELL
        self.assertEqual(self.fill(24), 0)
        self.assertEqual(self.close(24, 91.), "成本止损")
        self.assertEqual(self.fill(25), 0)
        self.assertEqual(self.p.trim_shares, 400)

