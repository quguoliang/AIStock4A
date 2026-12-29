"""收盘特征、决策优先级、成交限制与逐年训练的离线测试。"""
from dataclasses import replace
from math import exp
from random import Random
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from jobs import daily_strength_study as study
from strategy_lab.signals import NO_SELL

DAYS = study.DAYS
STRONG = study.Signal(1., 1., 2., 1., False, None, None, None, True)
WEAK = replace(STRONG, signal_gap=-1., rs=-3.)
SEVERE = replace(WEAK, falling=True, vol=1.2)
FULL = replace(SEVERE, sector="X", drop=25., sector5=-1.)
ENTER = 25


def tape(n=100):
    return SimpleNamespace(close=[100.]*n, opening=[100.]*n, raw_open=[100.]*n,
                           flags=bytearray(n), low=[98.]*n, volume=[100.]*n,
                           ma10=[99.]*n, ma20=[98.]*n)


def replay(signals, key="daily", prices=None, blocked=(), shares=1100, checks=None, omit=None):
    q = tape()
    prices = prices or [99.]*len(signals)
    q.close[ENTER:ENTER+len(prices)] = prices
    for offset in blocked:
        q.flags[ENTER+offset] = NO_SELL
    tr = dict(code="sz000001", entry=DAYS[ENTER], signal=DAYS[ENTER-1], shares=shares)
    inputs = SimpleNamespace(
        at=lambda code,s,i,t: signals[t-i] if t-i<len(signals) else STRONG,
        get=lambda code,s,i,t: SimpleNamespace(flags={}, support_state="仍在下方",
                                               confirm=lambda: t-i in (checks or set())))
    policy = study.Policy(inputs, study.RULES[key], detailed=True, omit=omit)
    alt = study.pk.fixed_trade(q, tr, policy, end=DAYS[ENTER+len(signals)])
    return alt, [(t-ENTER, action) for _,t,action,_,_ in policy.events]


class DailyStrengthTests(TestCase):
    def test_risk_votes_and_missing_sector(self):
        self.assertEqual(FULL.flags(), (True, True, True, True))
        self.assertEqual(replace(FULL, ma_gap=-1., sector5=None).flags(), SEVERE.flags())
        self.assertFalse(replace(FULL, falling=False).flags()[2])
        self.assertFalse(replace(FULL, rs=None).flags()[1])
        self.assertFalse(replace(FULL, sector5=0.).flags()[3])
        self.assertFalse(replace(STRONG, rs=None).strong(STRONG.flags()))

    def test_known_at_close(self):
        def signal(future):
            q = tape()
            q.volume[31] = 120.
            q.close[31] = 97.
            q.close[26] = 102.
            if future:
                q.close[32], q.volume[32], q.low[32] = 800., 2e6, 1.
            f = study.Inputs.__new__(study.Inputs)
            f.tapes = {"X":q}
            f.ctx = SimpleNamespace(industry=Mock(return_value=None))
            x = f.at("X",24,25,31)
            f.ctx.industry.assert_called_once_with("X",23)
            self.assertAlmostEqual(x.vol,1.2)
            self.assertAlmostEqual(x.rs,study.old.pct(97,102) - study.old.pct(
                study.BENCH[DAYS[31]]["close"],study.BENCH[DAYS[26]]["close"]))
            return x
        self.assertEqual(signal(False),signal(True))

    def test_reset_and_one_trim_then_exit(self):
        result,events = replay([WEAK,STRONG,WEAK,WEAK,SEVERE,SEVERE])
        self.assertEqual(events,[(3,study.TRIM),(5,study.SELL)])
        self.assertEqual(result["减半日"],DAYS[ENTER+4])
        self.assertEqual(result["减半股数"],500)
        self.assertEqual(result["退出日"],DAYS[ENTER+6])

    def test_missing_bar_not_an_observation_and_limit_down_blocks_sale(self):
        result,events = replay([WEAK,STRONG,WEAK,WEAK,STRONG],
                               prices=[99.,0.,98.,98.,99.], blocked=(3,))
        self.assertEqual(events,[(2,study.TRIM)])
        self.assertEqual(result["减半日"],DAYS[ENTER+4])

    def test_pending_partial_overridden_and_no_repeat_while_blocked(self):
        result,events = replay([WEAK,WEAK,FULL,FULL],blocked=(2,3))
        self.assertEqual(events,[(1,study.TRIM),(2,study.SELL)])
        self.assertEqual(result["减半股数"],0)
        self.assertEqual(result["退出日"],DAYS[ENTER+4])

    def test_original_exits_have_priority(self):
        for prices in ([92.], [106.,102.]):
            result,events = replay([STRONG]*(len(prices)-1)+[FULL],prices=prices)
            self.assertEqual(events,[])
            self.assertTrue(result["原因"] and result["原因"]!=study.RISK_EXIT)
        self.assertFalse(replay([WEAK,WEAK],shares=100)[1])
        self.assertEqual(replay([FULL],shares=100)[1],[(0,study.SELL)])

    def test_delay_only_until_cap_or_first_deterioration(self):
        for last,price in ((STRONG,115.),(WEAK,109.)):
            result,events = replay([STRONG,STRONG,last],"strong",[110.,111.,price])
            self.assertEqual(events,[(0,study.WAIT),(2,study.RESUME)])
            self.assertEqual(result["减半日"],DAYS[ENTER+3])

    def test_strict_eligibility_and_profit(self):
        signals = [WEAK]*7
        self.assertFalse(replay(signals,"sparse",checks={5})[1])
        self.assertEqual(replay(signals,"window",checks={5})[1],[(5,study.TRIM)])
        self.assertEqual(replay(signals,"sparse",checks={4})[1],[(4,study.TRIM)])
        prices = [101.]+[99.]*6
        self.assertFalse(replay(signals,"sparse",prices,checks={4})[1])
        self.assertEqual(replay([FULL],"sparse",[101.])[1],[(0,study.SELL)])
        self.assertFalse(replay([FULL],"sparse",[101.],omit=("sz000001",ENTER))[1])

    def test_fit_ignores_current_and_future_exits_and_weights_trades(self):
        history = [("2022-12-30", [((1.,2.),2.)]*6)]*40
        self.assertIsNone(study.fit(history,"2023"))
        history += [("2022-10-01", [((3.,3.),4.)])]*40
        model = study.fit(history,"2023")
        self.assertAlmostEqual(model["bias"],3.)
        self.assertEqual(model,study.fit(history+[("2023-01-01",[((2.,2.),1e7)])],"2023"))
        self.assertGreater(study.predict(model,(3.,3.)),study.predict(model,(1.,2.)))

    def test_sell_label_matches_remaining_shares_only(self):
        q = tape()
        tr = dict(exit=DAYS[32],trim_day=DAYS[29],trim_shares=500,shares=1000)
        q.flags[27] = NO_SELL
        q.opening[28:33] = [105.,110.,99.,100.,90.]
        self.assertAlmostEqual(study.sell_advantage(tr,q,26),5*.9987)
        self.assertAlmostEqual(study.sell_advantage(tr,q,29),9*.9987)
        self.assertAlmostEqual(study.sell_advantage(tr,q,31),0.)

    def test_block_drawdowns_match_daily_replay_with_tail(self):
        path = [.08,-.09,-.07,.03,.06,-.01]
        for width in (2,4):
            rng = Random(70419+width)
            expected = []
            for _ in range(20):
                equity = high = 1.
                dd = 0.
                for size in [width]*(len(path)//width) + [len(path)%width]:
                    start = rng.randrange(len(path))
                    for r in (path+path)[start:start+size]:
                        equity *= exp(r)
                        high = max(high,equity)
                        dd = max(dd,100*(1-equity/high))
                expected.append(dd)
            actual = study.resampled_drawdowns(path,width,20)
            for a,b in zip(actual,sorted(expected),strict=True):
                self.assertAlmostEqual(a,b)

