"""合成数据测试，禁止用未来标签参与当日选股。"""
from types import SimpleNamespace
from unittest import TestCase

from jobs.breakout_features import features, CODES
from jobs.breakout_leaders import (H, NO_BUY, POST, POST_KEY, choose, concentration,
                                  flags, label_stats, model, outcome, spaced)


def sample(code="a",day="2024-01-01",slope=2.1):
    return dict(日期=day,代码=code,原版=1,近高=1,精选=1,温和=1,均线斜率=slope,
                当日量比=.72,振幅收缩=.82,二十日涨幅=10,涨幅=1,市场量比=1.11,
                高于六十日线=10,距前高=.5,前高附近天数=10)


class TestBreakoutLeaders(TestCase):
    def test_signal_prefix(self):
        bars = [dict(close=100+i*.1,raw_close=100+i*.1,open=100+i*.1,
                     high=101+i*.1,low=99+i*.1,volume=1500-i) for i in range(300)]
        before = features(bars,299)
        self.assertEqual(before,features(bars+[dict(close=1)],299))
        self.assertEqual(before["前高距今"],1)
        self.assertEqual(before["近二十日突破数"],20)

    def test_spacing_is_based_on_signals(self):
        rows = [sample(day=str(t)) for t in [0,9,39,40,41]]
        chosen = list(spaced(rows,{str(i):i for i in range(42)}))
        self.assertEqual(chosen,[rows[0],rows[3]])

    def test_eligibility_before_ranking(self):
        a,b = sample(slope=1.99),sample("b")
        picked = choose("2024-01-01",[a,b],{},None)
        self.assertIs(picked["精选"],a)
        self.assertIs(picked["均线上行"],b)
        self.assertNotIn("独苗",picked)
        self.assertNotIn(POST_KEY,picked)
        self.assertIs(choose(POST,[a,b],{},[b,b])[POST_KEY],b)

    def test_fallback_does_not_replace_valid_first(self):
        a,b = sample(),sample("b",slope=.3)
        a["精选"]=0
        self.assertEqual(sum(flags(a)),5)
        self.assertIs(choose("2020",[a,b],{},None)["精选补位"],b)
        self.assertIs(choose("2020",[a],{},None)["精选补位"],a)

    def test_maturity_and_case_isolation(self):
        a,b,c = sample(day="0"),sample("b","1"),sample(sorted(CODES)[0],"0")
        idx = {"0":0,"1":1}
        labels = {("a","0"):{"大涨":1}}
        _,n,hits = model([a,c,b],labels,idx,H+1)
        self.assertEqual((n,hits),(1,1))
        labels["b","1"] = {"大涨":0}
        self.assertEqual(model([a,c,b],labels,idx,H+2)[1:],(2,1))

    def test_future_is_not_an_exit_price(self):
        d = list(range(H+2))
        t = SimpleNamespace(opening=[100.]*len(d),close=[99.]*len(d),flags=bytearray(len(d)))
        t.close[2] = 101.
        t.close[H] = 150.
        t.close[H+1] = 220.
        x = outcome(t,0,d,1.)
        self.assertEqual((x["领先日"],x["大涨"],x["翻倍"],x["峰值涨幅"]),(2,1,0,50.))
        t.close[3] = 0.
        self.assertEqual(outcome(t,0,d,1.)["状态"],"缺日线")
        t.flags[1] = NO_BUY
        self.assertEqual(outcome(t,0,d,1.)["状态"],"开盘受阻")
        self.assertIsNone(outcome(t,2,d,1.)["大涨"])

    def test_concentration_denominator(self):
        q = concentration([{"pnl":x} for x in [30,50,20,-10]])
        self.assertEqual((q["前二占比"],q["去前二平仓净利"]),(80.,10.))
        self.assertIsNone(concentration([{"pnl":-1}])["前二占比"])

    def test_opening_gap_is_diagnostic_only(self):
        days = list(range(H+1))
        t = SimpleNamespace(opening=[100.]*(H+1),close=[99.]+[160.]*H,flags=bytearray(H+1))
        labels = {("a","0"):outcome(t,0,days,1.)}
        t.opening[1] = 101.
        labels["b","0"] = outcome(t,0,days,1.)
        t.close[2] = 0.
        labels["c","0"] = outcome(t,0,days,1.)
        stats = label_stats("首选",[sample(c,"0") for c in "abc"],labels)
        self.assertEqual((stats["大涨"],stats["次开未破且大涨"],stats["缺日线"]),(2,1,1))
