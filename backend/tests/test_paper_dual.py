from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import json

from jobs.paper_dual import add, close, journal, version
from jobs.paper_market import merge_index
from scheduler.calendar import CN_TZ
from strategy_lab.paper import CAPITAL, accounts, preview
from strategy_lab.robustness import log_path, resample_pair, selection
from strategy_lab.signals import NO_BUY, NO_SELL

X,Y = "sz000001","sz000002"


def session(i,events=(),op=10.,cl=10.,flags=0):
    day = f"2026-12-{21+i}"
    rows = [dict(code=k,kind=kind,sub="测试",rs=2.,move=1.) for k,kind in events]
    return dict(day=day,events=rows,bench=dict(date=day,close=100.,open=99.),coverage=5000,
                turnover=1.2,index60=97.,quotes={X:[op,op,cl,flags],Y:[10.,10.,10.,0]})


class PaperTests(unittest.TestCase):
    def test_separate_cash_and_no_same_day_buys(self):
        s = session(0,[(Y,"A"),(X,"early")])
        b = accounts([s])
        self.assertEqual(b["core"]["cash"],CAPITAL)
        self.assertEqual(len(b["core"]["candidates"]),1)
        self.assertEqual(len(b["early_one"]["candidates"]),2)
        b = accounts([s,session(1)])
        self.assertEqual(list(b["core"]["holdings"]),[Y])
        self.assertEqual(list(b["early_one"]["holdings"]),[Y,X])
        self.assertGreater(b["core"]["cash"],b["early_one"]["cash"])
        self.assertEqual(b,accounts([s,session(1)]))

    def test_order_blocked_and_does_not_chase(self):
        series = [session(0,[(X,"early")]),session(1,flags=NO_BUY)]
        self.assertEqual(accounts(series)["early_one"]["orders"][0]["decision"],"blocked")
        self.assertFalse(accounts(series+[session(2)])["early_one"]["holdings"])

    def test_pending_stop_when_locked_then_filled(self):
        rows = [session(0,[(X,"early")]),session(1,cl=9.),session(2,op=8.1,cl=8.1,flags=NO_SELL)]
        b = accounts(rows)
        m = preview(rows[-1],b,"2026-12-24")
        self.assertIn("仍待成交",m["payload"]["markdown"])
        self.assertEqual(m["payload"]["level"],"warn")
        self.assertEqual(m["delivery"],"preview_only")
        b = accounts(rows+[session(3,op=8.)])
        self.assertEqual(b["early_one"]["closed"],1)
        self.assertEqual(b["early_one"]["fills"][0]["action"],"退出")
        self.assertEqual(b["core"]["equity"],CAPITAL)
        self.assertLess(b["early_one"]["equity"],CAPITAL)

    def test_trim_alert_and_estimated_lots(self):
        rows = [session(0,[(X,"A")]),session(1,cl=11.2)]
        b = accounts(rows)
        self.assertEqual(b["core"]["holdings"][X]["qty"],3100)
        self.assertIn("减仓",preview(rows[-1],b,"2026-12-23")["payload"]["markdown"])
        b = accounts(rows+[session(2,op=11.1,cl=11.)])
        self.assertEqual(b["core"]["holdings"][X]["shares"],3100)

    def test_no_message_on_idle_day_and_backfill(self):
        s = session(0)
        self.assertFalse(preview(s,accounts([s]),"2026-12-22")["would_notify"])
        with tempfile.TemporaryDirectory() as tmp:
            history = []
            add(Path(tmp),history,"test",session(0,[(X,"early")]),datetime(2026,12,22,20,tzinfo=CN_TZ),{})
            self.assertTrue(history[0]["backfill"])
            self.assertFalse(history[0]["webhook"]["would_notify"])

    def test_duplicate_signal_missing_quote_or_date_rejected(self):
        s = session(0,[(X,"early")])
        missing = session(1)
        missing["quotes"].pop(X)
        for rows in ([s,s],[s,missing],[session(0,[(X,"A"),(X,"A")])],[session(0,[(X,"early"),(Y,"early")])]):
            with self.assertRaises(ValueError):
                accounts(rows)

    def test_unchanged_after_rerun_and_refuse_gaps(self):
        now = datetime(2026,12,21,20,tzinfo=CN_TZ)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root/"paper7"
            rule = version()
            records = []
            add(folder,records,rule,session(0),now,{})
            p = folder/"sessions/2026-12-21.json"
            first = p.read_bytes()
            with patch("jobs.paper_dual.prepare",side_effect=AssertionError):
                close(root,now)
            with self.assertRaises(FileExistsError):
                add(folder,[],rule,session(0),now,{})
            self.assertEqual(first,p.read_bytes())
            with self.assertRaises(ValueError):
                add(folder,records,rule,session(2),now.replace(day=23),{})
            with self.assertRaises(ValueError):
                journal(folder,"changed")
            records[0]["books"]["core"]["cash"] -= 1
            p.write_text(json.dumps(records[0]))
            with self.assertRaises(ValueError):
                journal(folder,rule)

    def test_preclose_and_weekend(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("jobs.paper_dual.prepare",side_effect=AssertionError):
                close(Path(tmp),datetime(2026,12,20,19,tzinfo=CN_TZ))
                with self.assertRaises(ValueError):
                    close(Path(tmp),datetime(2026,12,21,14,tzinfo=CN_TZ))

    def test_index_overlap_and_gap(self):
        a,b,c = [session(i)["bench"] for i in range(3)]
        self.assertEqual(merge_index([a],[a,b],b["date"]),[a,b])
        for recent in ([a],[a,c],[dict(a,open=12),b],[b]):
            with self.assertRaises(ValueError):
                merge_index([a],recent,recent[-1]["date"] if recent!=[a] else b["date"])


class RobustnessTests(unittest.TestCase):
    def test_paired_blocks_and_reproducibility(self):
        x = log_path([100,102,98,99,120],100)
        self.assertEqual(resample_pair(x,x,2,100)["high"],0.)
        self.assertEqual(resample_pair(x,x[::-1],2,100),resample_pair(x,x[::-1],2,100))

    def test_leader_only_fitted_to_training_blocks(self):
        r = selection(["2022-01-04","2022-07-01"],{"x":[.1,-.2],"y":[.05,.3]})
        self.assertEqual([v["winner"] for v in r],["x","y"])
        self.assertTrue(all(v["below"] for v in r))
        with self.assertRaises(ValueError):
            selection(["2022-01-04"],{"a":[0.]})


if __name__=="__main__":
    unittest.main()
