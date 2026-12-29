from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from jobs.paper_cloud import action_plan, dispatch
from jobs.paper_dual import add, journal, version
from jobs.paper_lab import build, publish, receipt
from scheduler.calendar import CN_TZ
from strategy_lab.follow import book
from strategy_lab.signals import NO_BUY, NO_SELL
from tests.test_paper_dual import session, X, Y


def when(i,hour=21):
    return datetime(2026,12,21+i,hour,45,tzinfo=CN_TZ)


class LabTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.rows = []
        self.send = Mock(return_value={"feishu":{"ok":True}})
        self.fetch = Mock(return_value={X:dict(code=X, quote_date="2026-12-23", open=10., prev=10., volume=100)})
        self.add(session(0))

    def add(self, s, send=True):
        now = when(int(s["day"][-2:])-21)
        add(self.folder,self.rows,version(),s,now,{})
        if send:
            dispatch(self.folder,self.rows[-1],now,self.send)
        return self.rows[-1]

    def build(self, i, hour=21):
        return build(self.folder, self.rows, when(i,hour), {X:"样本",Y:"未持有"}, self.fetch)

    def test_initial_private_and_no_retroactive_buy(self):
        report = self.build(1,10)
        self.assertEqual(report["current"]["follow"]["cash"],100000.)
        self.assertNotIn("follow",report["days"][0]["books"])
        self.assertEqual(report["names"],{})
        self.fetch.assert_not_called()
        path = self.folder/"report.json"
        publish(path, report)
        self.assertEqual(path.stat().st_mode & 0o777,0o640)
        for private in ["webhook","quotes","payload","rule","credentials","feishu"]:
            self.assertNotIn(private,path.read_text())

    def test_close_warning_uses_accounting_status_with_legacy_fallback(self):
        path = self.folder/"status.json"
        for status,failed in [
            ({"ok":False},True),
            ({"ok":True},False),
            ({"ok":False,"accounting":{"ok":False}},True),
            ({"ok":False,"accounting":{"ok":True},"delivery":{"ok":False}},False),
            ({"ok":True,"accounting":{"ok":True},"cache":{"ok":False}},False),
        ]:
            path.write_text(json.dumps(status))
            self.assertIs(self.build(0)["failed"],failed)

    def test_receipt_pending_and_open_once_reconciled(self):
        r = self.add(session(1,[(X,"early")]))
        self.assertEqual(dispatch(self.folder,r,when(1),self.send),"duplicate")
        prior = self.build(1)["current"]["follow"]
        self.assertFalse(prior["holdings"])
        self.assertEqual(prior["candidates"][0]["code"],X)
        est = prior["candidates"][0]["estimate"]
        self.assertEqual((est["shares"], est["short_lot"], est["min_lot"]), (600, False, 100))
        self.assertEqual(est["amount"], 6000.0)
        self.assertEqual(self.build(2,8)["phase"],"close")
        opened = self.build(2,9)
        self.assertEqual(opened["phase"],"open")
        pos = opened["current"]["follow"]
        self.assertEqual(pos["holdings"][X]["shares"],600)
        self.assertAlmostEqual(pos["cash"],93995.2)
        self.assertEqual(self.build(2,10)["current"]["follow"],pos)
        self.fetch.assert_called_once()
        self.add(session(2,cl=9.))
        closed = self.build(2)
        self.assertEqual(closed["phase"],"close")
        self.assertFalse(closed["days"][-1].get("revised"))
        self.assertEqual(closed["current"]["follow"]["holdings"][X]["action"],"退出")
        self.add(session(3,flags=NO_SELL,cl=8.1))
        self.assertEqual(self.build(3)["current"]["follow"]["count"],1)
        self.add(session(4,op=8.,cl=8.))
        end = self.build(4)
        self.assertEqual(end["current"]["follow"]["fills"][0]["action"],"退出")
        self.assertEqual(end["current"]["follow"]["count"],0)
        self.assertEqual(end["current"]["core"]["equity"],1e6)
        self.assertEqual(end,self.build(4))
        self.assertEqual(self.rows,journal(self.folder,version()))

    def test_no_failed_hidden_or_wrong_day_signals(self):
        r = self.add(session(1,[(X,"early")]),False)
        self.assertEqual(receipt(self.folder,r),("missing",[]))
        self.send.return_value = {"feishu":{"ok":False}}
        with self.assertRaises(RuntimeError):
            dispatch(self.folder,r,when(1),self.send)
        self.assertEqual(receipt(self.folder,r),("unconfirmed",[]))
        self.assertEqual(receipt(self.folder,dict(r,backfill=True)),("backfill",[]))
        path = self.folder/"delivery/2026-12-22-feishu.json"
        info = json.loads(path.read_text())
        path.write_text(json.dumps(dict(info,state="sent",valid_for="2026-12-24")))
        self.add(session(2))
        self.assertFalse(self.build(2)["current"]["follow"]["holdings"])

    def test_second_attempt_after_missing_receipt(self):
        r = self.add(session(1,[(X,"early")]),False)
        self.assertFalse(self.build(1)["current"]["follow"]["candidates"])
        dispatch(self.folder,r,when(1),self.send)
        self.assertEqual(self.build(1)["current"]["follow"]["candidates"][0]["code"],X)

    def test_visible_combo_only(self):
        r = self.add(session(1,[(X,"early"),(Y,"A")]),False)
        picks = []
        action_plan(r,{},combo_orders=picks)
        self.assertEqual([p["code"] for p in picks],[Y,X])
        base = r["books"]["core"]["candidates"]
        base.extend([dict(base[0],code=f"sz00000{i}") for i in (3,4)])
        dispatch(self.folder,r,when(1),self.send)
        self.assertEqual(receipt(self.folder,r),("sent",[dict(code=Y,source="A")]))
        self.assertEqual([x["code"] for x in self.build(1)["current"]["follow"]["candidates"]],[Y])

    def test_stale_open_waits_and_no_chase(self):
        self.add(session(1,[(X,"early")]))
        self.fetch.return_value[X]["quote_date"] = "2026-12-22"
        self.assertEqual(self.build(2,9)["phase"],"waiting")
        self.add(session(2,flags=NO_BUY))
        self.assertEqual(self.build(2)["current"]["follow"]["orders"][0]["decision"],"blocked")
        self.add(session(3))
        self.assertFalse(self.build(3)["current"]["follow"]["holdings"])

    def test_lot_and_reconciliation_change(self):
        self.add(session(1,[(X,"A")]))
        self.build(2,10)
        self.add(session(2,op=100.,cl=100.))
        current = self.build(2)
        self.assertTrue(current["days"][-1]["revised"])
        self.assertEqual(current["current"]["follow"]["orders"][0]["decision"],"lot")
        result = book([session(1,[(X,"A")]),session(2),session(3)],[[dict(code=X,source="A")],[],[]],None)
        self.assertEqual(result["count"],1)
