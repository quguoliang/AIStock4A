"""回撤研究补充检查，不依赖任何账户或网络服务。"""
from types import SimpleNamespace
from unittest import TestCase

from jobs import drawdown_recovery_audit as a


def controller(k="old", activate=0, weak=(), cls=a.LateRaise):
    n = 30
    data = (SimpleNamespace(days=a.DAYS[:n]), [{"break": []} for _ in range(n)],
            [{} for _ in range(n)], {}, {})
    market = {t: "弱" if t in weak else a.study.STRONG for t in range(n)}
    return cls(data, a.study.ALL[k], market, {}, False, activate=activate)


class TestLateRaise(TestCase):
    def test_only_raises_wait_and_use_new_equity(self):
        c = controller()
        for t, equity, part in ((1, 980000, .75), (2, 940000, .375), (3, 960000, .375),
                                (4, 970000, .75), (5, 930000, .375)):
            self.assertAlmostEqual(c.budget(t, equity, 1e6), equity * part)

    def test_confirmation_must_still_hold_at_execution(self):
        c = controller("market", weak=(2,))
        self.assertEqual([c.budget(t, 920000, 1e6) for t in range(1, 7)],
                         [345000] * 5 + [460000])

    def test_not_applied_before_switch(self):
        c = controller("ramp", activate=4)
        self.assertEqual(c.budget(1, 920000, 1e6), 345000)
        self.assertEqual(c.budget(2, 960000, 1e6), 720000)
        self.assertEqual(c.budget(3, 920000, 1e6), 345000)
        self.assertEqual(c.budget(4, 960000, 1e6), 360000)
        self.assertEqual(c.budget(5, 960000, 1e6), 480000)

    def test_pause_not_extended_and_lock_never_overridden(self):
        c = controller()
        c.pause_until = 2
        self.assertEqual(c.budget(2, 890000, 1e6), 0)
        self.assertEqual(c.budget(3, 890000, 1e6), 333750)
        c.locked = True
        self.assertEqual(c.budget(4, 990000, 1e6), 0)

    def test_principal_lock_can_precede_ten_percent_trigger(self):
        c = controller()
        c.mark(1, {}, 999703.12, 1100257.71, [])
        self.assertTrue(c.locked)
        self.assertEqual(c.events[-1][1], "盈利后触及本金线")
        self.assertEqual(c.budget(2, 999703.12, 1100257.71), 0.)

    def test_omitting_one_raise_preserves_market_history(self):
        c = controller("market", cls=a.OmitMarketRaise)
        c.omit = 2
        self.assertEqual([c.budget(t, 920000, 1e6) for t in (1, 2, 3)], [345000, 345000, 460000])
        self.assertEqual(c.limits, [37.5, 37.5, 50.])

    def test_no_early_execution_in_any_case(self):
        for cfg in a.TIMING.values():
            lag = cfg.get("lag", 0)
            self.assertIn(lag, (0, 1))
            self.assertIn(lag + cfg.get("extra", 0), (0, 1))
            self.assertIn(cfg.get("delay", 1), (1, 2))


class TestLimits(TestCase):
    @staticmethod
    def limit(n=0, room=100000., unit=62500., code="sh600519"):
        held = {f"sz00000{i}": SimpleNamespace(last=10., price=10., amount=20000.)
                for i in range(n)}
        return a.binding_limit(held, code, "2025-01-02", unit, 20000., room)

    def test_equal_parts_and_single_stock_shock(self):
        self.assertEqual(self.limit(), (62500., "均分"))
        target, key = self.limit(code="sz300001")
        self.assertEqual(key, "单股")
        self.assertAlmostEqual(target * (1 - .8**3), 20000.)

    def test_two_largest_losses_first(self):
        self.assertEqual(self.limit(2, room=10000), (0., "两股"))
        qty, key = self.limit(2, room=12000)
        self.assertEqual(key, "两股")
        self.assertAlmostEqual(qty * .271 + 20000 * .271, 12000)

    def test_system_shock_can_bind_before_two_largest_losses(self):
        self.assertEqual(self.limit(8, room=12000), (0., "全仓"))
        self.assertEqual(self.limit(8, room=13600), (10000., "全仓"))

    def test_day_types_do_not_double_count_mixed_outcomes(self):
        x = dict(预算=37.5, 信号=2, 进入定额=2, 开仓=1, 两股拒绝=1)
        self.assertEqual(a.day_type(x), "有开仓")
        self.assertEqual(a.day_type(dict(x, 开仓=0)), "压力限制未开")
        self.assertEqual(a.day_type(dict(x, 预算=0)), "暂停")
        self.assertEqual(a.day_type(dict(x, 信号=0, 进入定额=0, 开仓=0)), "没有信号")

    def test_wait_measured_at_confirmation_close(self):
        curve = [dict(exposure=x) for x in (8, 11, 10, 9.99, 10, 10, 11, 11, 12)]
        self.assertEqual(a.exposure_wait(curve, 1), 2)
        self.assertEqual(a.exposure_wait(curve), 9)
        self.assertIsNone(a.exposure_wait(curve[:-1]))
        self.assertTrue(a.low(dict(昨日回撤=6, 收盘仓位=9.999)))
        self.assertFalse(a.low(dict(昨日回撤=6, 收盘仓位=10)))

    def test_timing_vs_rule_differences_are_separate(self):
        x = dict(窗口="月起两年", 底仓="base", 卖法="top6", 方案="market", 执行="卖出晚一日",
                 开始="2020-04-01", 最大回撤=10, 压力回撤=12, 相对按时点=-3, 比按时回撤变化点=1,
                 相对同执行原规则点=2, 比同执行原规则回撤变化点=-1)
        rows = [x, dict(x, 开始="2020-05-06", 相对按时点=0, 相对同执行原规则点=0),
                dict(x, 窗口="月起同终点", 相对按时点=4)]
        first, second = a.paired_summary(rows)
        self.assertEqual((first["比按时差"], first["同按时"], first["比同执行原规则好"]), (1, 1, 1))
        self.assertEqual(first["相对按时收益差中位点"], -1.5)
        self.assertEqual(second["相对按时收益差中位点"], 4)
