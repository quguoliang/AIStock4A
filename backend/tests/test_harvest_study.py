"""离线测试止盈分档、底仓与账户级保护。"""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from jobs import harvest_study as study
from strategy_lab.signals import Signal, NO_SELL

STRONG=study.prev.Signal(1.,1.,2.,.9,False,None,None,None,True)
FLAT=replace(STRONG,above10=False)
WEAK=replace(STRONG,signal_gap=-1.,rs=-3.)


def prepare(n=1200,code="sz000001"):
    position=study.Position(Signal(code,21,"A","",0.,0.),22,100.,100*n,100.08*n,n,100.)
    q=SimpleNamespace(opening=[100.]*80,close=[100.]*80,flags=bytearray(80),raw_open=[100.]*80)
    inputs=SimpleNamespace(at=Mock(return_value=STRONG))
    return study.Track(),position,q,study.prev.Policy(inputs,study.prev.RULES["base"])


def observe(bundle,t,price,key="two3",strength=STRONG,protect=False):
    st,p,q,policy=bundle
    q.close[t]=p.last=price
    policy.inputs.at.return_value=strength
    reason=study.act(st,p,t,q,policy,study.RULES[key],protect)
    if reason:
        p.trigger,p.reason=t,reason
    p.peak=max(p.peak,price-100)
    return reason


class TestHarvest(TestCase):
    def test_two_tranches_on_original_quantity(self):
        v=prepare()
        st,p,q,_=v
        observe(v,22,110.)
        with self.assertRaises(ValueError):
            st.open(p,22,q,.0013)
        q.opening[23]=112.
        st.open(p,23,q,.0013)
        self.assertEqual((p.shares,p.trim_shares),(800,400))
        observe(v,23,119.99)
        self.assertIsNone(p.trim_at)
        observe(v,24,120.)
        q.opening[25]=121.
        st.open(p,25,q,.0013)
        self.assertEqual((p.shares,p.trim_shares),(400,800))
        observe(v,25,130.)
        self.assertIsNone(p.trim_at)
        self.assertAlmostEqual(p.trim_cash,400*(112+121)*.9987)
        q.opening[27]=124.
        want=p.trim_cash+400*124*.9987-p.debit
        self.assertAlmostEqual(study.finish(p,st,27,True,q,.0013,{})[1],want)

    def test_limits_and_rounding(self):
        _,p,_,_=prepare(1100)
        self.assertEqual(study.sellable(p,1/3),300)
        _,p,_,_=prepare(400,"sh688111")
        self.assertEqual(study.sellable(p,.25),0)
        self.assertEqual(study.sellable(p,.5),200)
        self.assertEqual(study.sellable(p,.75),0)
        _,p,_,_=prepare(100)
        self.assertEqual(study.sellable(p,.5),0)

    def test_gap_past_both_thresholds_places_one_order(self):
        v=prepare()
        observe(v,22,122.)
        self.assertEqual(v[0].requested,800)
        v[0].open(v[1],23,v[2],.0013)
        self.assertEqual(len(v[0].fills),1)

    def test_blocked_order_and_full_exit(self):
        v=prepare()
        st,p,q,_=v
        observe(v,22,110.)
        q.flags[23]=NO_SELL
        self.assertEqual(st.open(p,23,q,.0013),0.)
        self.assertEqual(p.trim_at,22)
        self.assertEqual(observe(v,23,91.),"成本止损")
        self.assertEqual(st.open(p,24,q,.0013),0.)
        self.assertEqual(p.shares,1200)

    def test_strength_release_and_original_peak_guard(self):
        v=prepare()
        observe(v,22,110.,"later")
        self.assertTrue(v[0].waiting)
        self.assertIsNone(v[1].trim_at)
        observe(v,23,112.,"later",FLAT)
        self.assertEqual(v[0].requested,600)
        v=prepare()
        observe(v,22,113.,"later")
        self.assertTrue(observe(v,23,104.,"later"))
        self.assertIsNone(v[1].trim_at)

    def test_dynamic_retention_only_reduces(self):
        v=prepare()
        st,p,q,_=v
        observe(v,22,110.,"core")
        st.open(p,23,q,.0013)
        self.assertEqual(p.shares,900)
        observe(v,23,112.,"core",FLAT)
        self.assertIsNone(p.trim_at)
        observe(v,24,113.,"core",FLAT)
        st.open(p,25,q,.0013)
        self.assertEqual(p.shares,600)
        observe(v,25,114.,"core",WEAK)
        st.open(p,26,q,.0013)
        self.assertEqual(p.shares,300)
        observe(v,26,120.,"core")
        self.assertIsNone(p.trim_at)

    def test_account_guard_confirmation_and_priority(self):
        r=study.RULES["guard"]
        self.assertFalse(study.protecting(r,1e6,1.01e6,1.09e6))
        self.assertFalse(study.protecting(r,1e6,1.08e6,1.10e6))
        self.assertTrue(study.protecting(r,1e6,1.067e6,1.10e6))
        v=prepare()
        observe(v,22,106.,"guard")
        self.assertEqual(observe(v,23,104.,"guard",protect=True),study.RISK)
        v=prepare()
        self.assertEqual(observe(v,22,92.,"guard",protect=True),"成本止损")

    def test_second_tranche_can_wait_until_strength_fades(self):
        v=prepare()
        st,p,q,_=v
        observe(v,22,110.,"late_second")
        st.open(p,23,q,.0013)
        observe(v,23,121.,"late_second")
        self.assertIsNone(p.trim_at)
        observe(v,24,119.,"late_second",FLAT)
        self.assertEqual(p.trim_at,24)
        self.assertEqual(st.requested,400)

    def test_runner_cannot_override_stop(self):
        v=prepare()
        st,p,q,_=v
        observe(v,22,125.,"runner")
        st.open(p,23,q,.0013)
        self.assertFalse(observe(v,23,117.,"runner"))
        self.assertTrue(st.runner)
        st.open(p,24,q,.0013)
        self.assertEqual(p.shares,300)
        self.assertEqual(observe(v,24,90.,"runner"),"成本止损")

    def test_brake_locks_in_the_original_tranche(self):
        v=prepare()
        st,p,q,_=v
        observe(v,22,111.,"brake_half",protect=True)
        st.open(p,23,q,.0013)
        self.assertEqual(p.shares,600)
        observe(v,23,124.,"brake_half")
        self.assertIsNone(p.trim_at)


    def test_brake_and_profit_triggers_are_distinct(self):
        rule=study.RULES["brake_half"]
        self.assertTrue(study.protecting(rule,1e6,940000.,1e6))
        self.assertFalse(study.protecting(rule,1e6,940001.,1e6))
        self.assertFalse(study.protecting(replace(rule,guard=.07),1e6,940000.,1e6))
        self.assertFalse(study.protecting(study.RULES["guard"],1e6,940000.,1e6))

    def test_strict_early_trim_is_not_split_again(self):
        st,p,q,_=v=prepare()
        inputs=SimpleNamespace(at=Mock(return_value=STRONG),
                    get=Mock(return_value=SimpleNamespace(flags={},support_state="仍在下方",confirm=lambda:True)))
        policy=study.prev.Policy(inputs,study.prev.RULES["sparse"])
        v=(st,p,q,policy)
        for t in range(22,27):
            observe(v,t,98.)
        self.assertTrue(st.early)
        self.assertEqual(st.requested,600)
        st.open(p,27,q,.0013)
        observe(v,27,123.)
        self.assertEqual(p.shares,600)
        self.assertIsNone(p.trim_at)

    def test_weak_trend_exit_during_partial_wait(self):
        st,p,q,policy=v=prepare()
        observe(v,22,110.,"two4")
        self.assertEqual(st.requested,300)
        q.flags[23]=NO_SELL
        self.assertEqual(st.open(p,23,q,.0013),0.)
        self.assertTrue(observe(v,23,102.,"two4"))
        self.assertTrue(p.trigger)
        self.assertEqual(st.open(p,24,q,.0013),0.)
        self.assertEqual(p.trim_shares,0)

