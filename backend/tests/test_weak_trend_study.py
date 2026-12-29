"""独立研究的时序、观察样本、成交和对照口径。"""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from jobs import weak_trend_study as w
from strategy_lab.signals import NO_SELL


def sample(**kw):
    e = w.Evidence(down=1.2, volume=1.0, relative=-3., gap=1., prior_gap=0.,
                   industry=None, corr=None, sector_5d=None, rank_drop=None,
                   sector_excess=None, signal_gap=-.5, support_state="仍在下方",
                   ma_state="未破位")
    return replace(e, **kw)


def tape(n=120):
    return SimpleNamespace(close=[100.] * n, opening=[100.] * n, raw_open=[100.] * n,
                           ma20=[100.] * n, low=[96.] * n, volume=[100.] * n, flags=bytearray(n))


class TrendEvidenceTests(TestCase):
    def test_volume_and_support_use_known_bars(self):
        q = tape()
        q.low[15] = 60  # 截至第25日的十日窗口始于16
        q.low[16] = 94
        q.close[26:30] = [99,0,100,93]
        q.volume[26:30] = [200,0,360,100]
        q.low[29] = 80
        down, total, gap, prev = w.bar_stats(q,25,26,29)
        self.assertAlmostEqual(down, 1.5)
        self.assertAlmostEqual(total, 2.2)
        self.assertAlmostEqual(gap, w.pct(93,94))
        self.assertAlmostEqual(prev, w.pct(100,94))
        q.volume[29] = 0
        with self.assertRaises(ValueError):
            w.bar_stats(q,25,26,29)

    def test_sector_frozen_before_signal_and_no_future_prices(self):
        def get(mutate):
            q = tape()
            v = {k:[float(100 + (k*j)%23) for j in range(120)] for k in range(1,112)}
            for j in range(100):
                q.close[j] = v[1][j]
            if mutate:
                for j in range(96,120):
                    q.opening[j], q.volume[j], q.close[j], q.low[j] = 1.,1e6,1e5,.001
                    for series in v.values():
                        series[j] = 1.
            f = w.Features.__new__(w.Features)
            f.tapes = {"X":q}
            f.ctx = SimpleNamespace(sectors=v, industry=Mock(return_value=1))
            e = f.get("X",90,91,95)
            f.ctx.industry.assert_called_once_with("X",89)
            return e
        self.assertEqual(get(True),get(False))

    def test_price_alone_is_insufficient_and_missing_not_a_veto(self):
        self.assertTrue(sample().confirm())
        self.assertFalse(sample(down=None, gap=-1).confirm())
        self.assertIsNone(sample(down=None).flags["fade"])
        self.assertFalse(sample(down=None,sector_5d=1,rank_drop=25).confirm())
        self.assertTrue(sample(down=None,sector_5d=-1,rank_drop=25).confirm())
        self.assertFalse(sample(relative=-2.99,gap=0.).confirm())
        self.assertTrue(sample(relative=1,gap=-.01).confirm())
        self.assertFalse(w.RULES["joint_signal"].matches(sample(support_state="破位后收回")))
        self.assertTrue(w.RULES["joint_signal_trim"].matches(sample()))
        self.assertEqual(w.support_state([1,-1,0]),"破位后收回")
        self.assertEqual(w.support_state([1,0,2]),"未破位")

    def test_first_touch_outcomes_and_missing_observations(self):
        self.assertEqual(w.outcome(100,[0,100,100.1,92,105]),"先触止损")
        self.assertEqual(w.outcome(100,[100.3,91]),"先修复")
        self.assertEqual(w.outcome(100,[100.3,91],rebound=3.),"先触止损")
        self.assertEqual(w.outcome(100,[99]*10+[104]),"区间震荡")
        self.assertEqual(w.outcome(100,[99]*9+[0]),"未满窗口")

    def test_standardization_excludes_unmatched_groups(self):
        def obs(band, hit, loss):
            return dict.fromkeys(("联合确认","联合且失守信号低点","放量下跌","行业退潮",
                                  "跑输指数","支撑破位"),hit) | dict(
                后续收盘数=10,亏幅分组=band,后十日判定="先触止损" if loss else "先修复",
                原盈亏=-100 if loss else 100)
        rows = ([obs("a","是",True)]*3 + [obs("a","否",False)] +
                [obs("b","是",False),obs("b","否",True),obs("c","是",True)])
        a,b = w.standardized(rows,"test")[:2]
        self.assertEqual(a["笔数"],4)
        self.assertEqual(a["先触止损率"],66.6667)
        self.assertEqual(b["先触止损率"],33.3333)


class TrendExecutionTests(TestCase):
    def simulate(self, kind, closes, suspended=None, locked=None, shares=1000, costs=1.):
        q = tape()
        i = 6
        q.close[i:i+len(closes)] = closes
        if suspended is not None:
            q.close[i+suspended] = q.opening[i+suspended] = 0
        if locked is not None:
            q.flags[i+locked] = NO_SELL
        tr = dict(code="sz000001", signal=w.DAYS[i-1], entry=w.DAYS[i], shares=shares)
        features = Mock()
        features.get.return_value = sample()
        policy = w.Watch(features,w.RULES[kind],costs)
        result = w.pk.fixed_trade(q,tr,policy,end=w.DAYS[i+len(closes)-1])
        return result, features, policy

    def test_halt_not_counted_and_locked_open_waits(self):
        x, f, _ = self.simulate("joint",[98]*9, suspended=2, locked=6)
        self.assertEqual(x["触发日"], w.DAYS[11])
        self.assertEqual(x["退出日"], w.DAYS[13])
        f.get.assert_called_once_with("sz000001",5,6,11)

    def test_earlier_net_gain_excludes_position(self):
        x, f, _ = self.simulate("joint",[100.3]+[97]*7)
        self.assertEqual(x["触发日"],"")
        f.get.assert_not_called()
        y, _, _ = self.simulate("joint",[100.1]+[97]*7)
        self.assertEqual(y["原因"],w.EXIT)
        z, _, _ = self.simulate("joint",[100.3]+[97]*7,costs=2.)
        self.assertEqual(z["原因"],w.EXIT)

    def test_existing_exit_has_priority(self):
        x, f, _ = self.simulate("joint",[98]*4+[92,95])
        self.assertEqual(x["原因"],"成本止损")
        f.get.assert_not_called()

    def test_trim_cannot_be_used_twice(self):
        x, _, p = self.simulate("joint_signal_trim",[97]*5+[111,105,104],shares=1100)
        self.assertEqual(x["减半日"],w.DAYS[11])
        self.assertEqual(x["减半股数"],500)
        self.assertEqual(x["退出日"],w.DAYS[13])
        self.assertEqual(p.events["sz000001",6][1].shares,600)
        y, _, _ = self.simulate("joint_signal_trim",[97]*5+[111,105,104],shares=100)
        self.assertEqual(y["减半股数"],0)
