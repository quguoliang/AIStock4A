"""对照实验使用虚构标的及冻结时钟，所有数据都在临时目录。"""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from filter_lab import comparison, engine, runner
from jobs.paper_dual import add, save_once
from risk_review.scoring import assess
from scheduler.calendar import CN_TZ
from strategy_lab.signals import NO_BUY, NO_SELL

X, Y = "sz000001", "sz000002"
START = engine.START


def at(day, hour=21):
    return datetime.fromisoformat(day).replace(hour=hour,tzinfo=CN_TZ)


def sample(code=X, premium=1.31, step=1.4):
    risk = assess(START,dict(price=10,dist=3,premium=premium,step=step,turnover=26,chg5=31,chg20=55,chg60=72),
        dict(period="2026-09-30",published="2026-10-26",revenue_yoy=-4,profit_yoy=-30,margin=22),
        dict(notice_day=START,notices=[dict(date=START,title="异常波动公告")],board_day=START,hot=True,org=False))
    return dict(code=code,**risk)


def report():
    return dict(day=START,preview=False,generated=at(START,17).isoformat(),rows=[sample()],version="risk-1")


class Study(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.original = self.root/"old"
        self.risks = self.root/"risk"
        self.private = self.root/"new"
        self.rows = []
        self.fetch = Mock(return_value=[])

    def close(self,events=(),op=10.,cl=10.,flag=0):
        day = self.rows[-1]["next"] if self.rows else START
        session = dict(day=day,events=[dict(code=c,kind=k,sub="测试",rs=2.,move=1.) for c,k in events],
                       bench=dict(date=day,open=100,close=101),index60=96.,turnover=1.1,coverage=5200,
                       quotes={X:[op,op,cl,flag],Y:[10.,10.,10.,0]})
        add(self.original,self.rows,"fixture",session,at(day,20),{})
        return day

    def build(self,now=None):
        return runner.build(self.rows,self.risks,self.private,now or at(self.rows[-1]["input"]["day"]),
                            {X:"甲",Y:"乙"},fetch=self.fetch)

    def feed(self,doc=None):
        save_once(self.risks/(START+".json"),doc if doc is not None else report())

    def start(self):
        self.close([(X,"A"),(Y,"early")])
        self.feed()
        result = self.build()
        self.assertEqual(result["analysis"]["cases"][0]["status"],"waiting")
        return result

    def test_quiet_opening(self):
        seed = []
        day = "2026-12-21"
        add(self.original,seed,"test",dict(day=day,bench=dict(date=day,open=10,close=10),
            index60=15,turnover=.5,coverage=5000,events=[],quotes={}),at(day),{})
        result=runner.build(seed,self.risks,self.private,at(START),{})
        self.assertTrue(result["current"]["initial"])
        self.assertEqual(result["current"]["cash"],1_000_000)
        self.assertIsNone(result["analysis"]["difference"])
        self.assertFalse(result["days"])
        self.rows = seed
        self.close([(X,"early")])
        self.close()
        result = self.build()
        self.assertEqual(result["current"],self.rows[-1]["books"]["early_one"])
        self.assertEqual(len(result["days"]),2)

    def test_other_constraints_prevent_attribution(self):
        self.start()
        self.close(op=1000,cl=1000)
        r=self.build()
        self.assertEqual(r["analysis"]["cases"][0]["status"],"no_fill")
        # 假设原组合有足够现金买一手，过滤仓撤掉风险拦截后仍买不到。
        row=deepcopy(self.rows[-1])
        row["books"]["early_one"]["fills"].append(dict(code=X,source="A",action="买入"))
        blocked=runner.blocked_anyway([d["input"] for d in self.rows],
            [r["days"][0]["book"]["checks"]],r["current"],row)
        self.assertEqual(blocked,[dict(code=X,source="A")])

    def test_no_filter_exact_parity_with_holding_trim_blocked_exit(self):
        self.close([(X,"A"),(Y,"early")])
        self.close(cl=11.2)
        self.close(op=11.1,cl=10)
        self.close(op=9,cl=9,flag=NO_SELL)
        self.close(op=8.1,cl=8.1)
        before = deepcopy(self.rows)
        result = self.build()
        for d, row in zip(result["days"],self.rows):
            for k,v in d["book"].items():
                if k not in ("checks","late","exits"):
                    self.assertEqual(v,row["books"]["early_one"][k])
        self.assertEqual(result["current"],self.rows[-1]["books"]["early_one"])
        self.assertEqual(result["analysis"]["late"],4)
        self.assertEqual(before,self.rows)
        self.fetch.assert_not_called()

    def test_gap_down_and_locked_loss_only_when_ref_sold(self):
        r = self.start()
        self.assertEqual(r["current"]["candidates"][0]["block"],"risk")
        self.close(cl=11.)
        self.assertEqual(set(self.build()["current"]["holdings"]),{Y})
        for price in [9.90,8.91,8.02]:
            self.close(op=price,cl=price,flag=NO_SELL|NO_BUY)
        stats=self.build()["analysis"]
        self.assertEqual(stats["cases"][0]["locked"],3)
        self.assertEqual(stats["realized"],0)
        self.assertEqual(stats["skipped"]["ready"],0)
        self.close(op=8.0,cl=8.0)
        stats=self.build()["analysis"]
        self.assertGreater(stats["avoided"],0)
        self.assertEqual(stats["avoided"],-self.rows[-1]["books"]["early_one"]["fills"][0]["pnl"])
        self.assertEqual(stats["realized"],1)
        self.assertEqual(stats["missed"],0)
        for _ in range(15):
            self.close()
        stats=self.build()["analysis"]
        self.assertEqual(stats["skipped"]["severe"],1)
        self.assertEqual(stats["skipped"]["ready"],1)

    def test_winner_with_trim_is_one_missed_profit(self):
        self.start()
        self.close(cl=12)
        self.close(op=12,cl=12.3)
        self.close(op=11.8,cl=11)
        self.close(op=11,cl=11)
        for _ in range(16):
            self.close()
        r=self.build()
        a=r["analysis"]
        self.assertEqual(a["realized"],1)
        self.assertEqual(a["ref"]["trades"],2)
        self.assertGreater(a["missed"],0)
        self.assertEqual(a["original"]["winners"],1)
        self.assertEqual(a["skipped"]["winners"],1)
        self.assertEqual(a["skipped"]["severe"],0)
        self.assertEqual(a["avoided"],0)
        self.assertLess(a["difference"],0)

    def test_never_bought_is_not_avoided(self):
        self.start()
        self.close(op=11.,cl=11.,flag=NO_BUY)
        a=self.build()["analysis"]
        self.assertEqual(a["cases"][0]["status"],"no_fill")
        self.assertEqual(a["skipped"]["total"],0)
        self.assertEqual(a["avoided"],0)

    def test_data_absent_never_rewrites_entry_after_report_arrives(self):
        self.close([(X,"early")])
        r=self.build()
        path=self.private/"sessions"/(START+".json")
        frozen=path.read_bytes()
        self.feed()
        self.assertEqual(r,self.build())
        self.close()
        self.assertIn(X,self.build()["current"]["holdings"])
        self.assertEqual(frozen,path.read_bytes())

    def test_supplement_only_unlisted_and_same_day(self):
        self.close([(X,"early")])
        self.feed(dict(report(),rows=[]))
        self.fetch.return_value=[sample()]
        r=self.build()
        self.fetch.assert_called_once_with(self.private,START,[X])
        self.assertEqual(r["analysis"]["cases"][0]["origin"],"supplement")
        self.assertEqual(r["current"]["candidates"][0]["block"],"risk")
        self.build()
        self.fetch.assert_called_once()

    def test_reject_shifted_sources_and_backfill(self):
        self.close([(X,"A")])
        self.feed()
        self.rows[0]["backfill"]=True
        r=self.build()
        self.assertFalse(r["analysis"]["cases"])
        self.assertTrue(r["days"][0]["book"]["late"])
        self.rows[0]["input"]["turnover"]=.1
        self.assertRaises(ValueError,self.build)

    def test_early_veto_does_not_free_up_an_extra_weekly_pick(self):
        self.close([(X,"early")])
        self.feed()
        self.build()
        self.close([(Y,"early")])
        self.assertEqual(self.build()["current"]["candidates"],[])

    def test_only_frozen_and_timely_reports(self):
        doc=report()
        self.assertIn(X,engine.official(doc,START,at(START)))
        for bad in (dict(preview=True),dict(version="new"),dict(day="2026-12-21"),
                    dict(generated=at(START,22).isoformat()),dict(generated=START+"T19:00:00"),
                    dict(rows=[sample(),sample()])):
            self.assertIsNone(engine.official({**doc,**bad},START,at(START)))

    def test_insufficient_and_boundary(self):
        c=dict(code=X,source="A")
        risk=sample()
        self.assertTrue(engine.assess(c,risk,"report","")["veto"])
        for change in (dict(coverage=79),dict(enough=False),dict(score=None),dict(score=float("nan")),
                       dict(score=59),dict(level="mid"),dict(categories=[])):
            self.assertFalse(engine.assess(c,{**risk,**change},"report","")["veto"])
        risk=sample(premium=1.0,step=1.0)
        self.assertEqual(risk["score"],60)
        self.assertTrue(engine.assess(c,risk,"report","")["veto"])

    def test_no_future_leak_and_missing_quotes_do_not_create_samples(self):
        self.start()
        self.close(cl=12)
        for _ in range(19):
            self.close()
        inputs=[x["input"] for x in self.rows]
        inputs[5]["quotes"][X]=[0,0,0,0]
        stats=comparison.window(inputs,1,X)
        self.assertFalse(stats["winner"])
        self.assertFalse(stats["ready"])
        self.assertEqual(stats["missing"],1)

