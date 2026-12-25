from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import notify
from jobs.paper_cloud import dispatch, action_plan, sizing_hint
from scheduler.calendar import CN_TZ
from strategy_lab.paper import accounts, preview
from tests.test_paper_dual import session, X, Y


def sample(days):
    b = accounts(days)
    day = days[-1]["day"]
    nxt = day[:-2]+str(int(day[-2:])+1)
    return dict(books=b,input=days[-1],backfill=False,next=nxt,webhook=preview(days[-1],b,nxt))


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.now = datetime(2026,12,21,20,45,tzinfo=CN_TZ)
        self.row = sample([session(0,[(X,"A"),(Y,"early")])])
        self.send = Mock(return_value={"feishu":{"ok":True}})

    def test_quiet_including_status_only(self):
        x = sample([session(0)])
        self.assertEqual(dispatch(self.folder,x,self.now,self.send),"quiet")
        x["webhook"]["would_notify"] = True
        self.assertEqual(dispatch(self.folder,x,self.now,self.send),"quiet")
        for b in self.row["books"].values():
            b["count"] = 12
        self.assertEqual(dispatch(self.folder,self.row,self.now,self.send),"quiet")
        self.send.assert_not_called()

    def test_stale_backfill_and_mismatched_schedule(self):
        for day in (self.now.replace(day=22),self.now.replace(hour=14)):
            with self.assertRaises(ValueError):
                dispatch(self.folder,self.row,day,self.send)
        with self.assertRaises(ValueError):
            dispatch(self.folder,dict(self.row,backfill=True),self.now,self.send)
        with self.assertRaises(ValueError):
            dispatch(self.folder,dict(self.row,next="2026-12-25"),self.now,self.send)
        self.send.assert_not_called()

    def test_one_receipt_per_day_and_channel(self):
        self.assertEqual(dispatch(self.folder,self.row,self.now,self.send),"sent")
        self.assertEqual(dispatch(self.folder,self.row,self.now,self.send),"duplicate")
        self.send.assert_called_once()
        options = self.send.call_args.kwargs
        self.assertEqual(options["channels"],["feishu"])
        self.assertEqual(options["markdown"].count(X),1)
        self.assertIn("组合 埋伏",options["markdown"])
        self.assertIn("模拟账户",options["title"])
        self.assertEqual(json.loads(next((self.folder/"delivery").glob("*.json")).read_text())["state"],"sent")

    def test_uncertain_result_not_repeated(self):
        self.send.side_effect = TimeoutError
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                dispatch(self.folder,self.row,self.now,self.send)
        self.send.assert_called_once()

    def test_exit_has_priority(self):
        row = sample([session(0,[(X,"early")]),session(1,[(Y,"A")],cl=9.)])
        p = action_plan(row,{X:"样本甲"})
        self.assertTrue(p["markdown"].startswith("组合 退出 样本甲"))
        self.assertEqual(p["level"],"warn")

    def test_10w_sizing_hint_and_tail_risk_warning_in_card(self):
        h_ok = sizing_hint("sz000001", 6250.0, 10.0)
        self.assertEqual((h_ok["shares"], h_ok["amount"], h_ok["short_lot"]), (600, 6000.0, False))
        h_short = sizing_hint("sh688001", 6250.0, 40.0)
        self.assertTrue(h_short["short_lot"])
        self.assertEqual((h_short["min_lot"], h_short["short_reason"]), (200, "ceiling"))
        h_cash = sizing_hint("sz000001", 6250.0, 10.0, available_cash=500.0)
        self.assertEqual((h_cash["short_lot"], h_cash["short_reason"]), (True, "cash"))
        orders = []
        p = action_plan(self.row, {X:"样本甲", Y:"样本乙"}, combo_orders=orders,
                        tail_risks={Y: dict(hit=True, tags=["当日炸板", "振幅13.3%"])})
        self.assertEqual(p["markdown"].count(Y), 1)
        self.assertIn("10万参考约", p["markdown"])
        self.assertIn("涨停分歧/炸板(当日炸板/振幅13.3%)", p["markdown"])
        self.assertEqual(orders, [dict(code=X, source="A"), dict(code=Y, source="early")])

    def test_real_adapter_mocked_transport(self):
        with patch.object(notify,"load_config",return_value={"feishu":{"webhook":
                "https://open.feishu.cn/open-apis/bot/v2/hook/example","secret":""}}), \
             patch.object(notify,"_post_json",return_value=(200,{"code":0})) as post:
            self.assertEqual(dispatch(self.folder,self.row,self.now,notify.send),"sent")
            self.assertEqual(post.call_args.args[1]["msg_type"],"interactive")
            post.assert_called_once()


class CloudDataTests(unittest.TestCase):
    def test_cloud_close_then_repeated_close(self):
        from jobs.paper_dual import close, journal, version, add
        from jobs.paper_market import atomic
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            now = datetime(2026,12,22,20,45,tzinfo=CN_TZ)
            folder = data/"paper7"
            add(folder,[],version(),session(0,[(X,"early")]),now.replace(day=21),{})
            cache = data/"cache/paper7"
            atomic(cache/"stamp.json",dict(day="2026-12-22",retrieved=now.isoformat()))
            data2 = session(1,[(Y,"A")],cl=9.)
            quotes = {k:SimpleNamespace(close=[10.,9.]) for k in (X,Y)}
            reader = Mock(return_value=(quotes,[],[],{},[]))
            with patch("jobs.paper_dual.prepare",return_value=(cache,{"2026-12-21":{},"2026-12-22":{}})), \
                 patch("jobs.paper_dual.snapshot",return_value=data2):
                close(data,now,market_reader=reader)
                close(data,now,market_reader=reader)
            self.assertEqual(reader.call_count,1)
            rows = journal(folder,version())
            self.assertEqual(len(rows),2)
            self.assertEqual(rows[-1]["books"]["early_one"]["orders"][0]["decision"],"bought")
            self.assertFalse(rows[-1]["books"]["core"]["holdings"])
            send = Mock(return_value={"feishu":{"ok":True}})
            self.assertEqual(dispatch(folder,rows[-1],now,send),"sent")
            self.assertTrue(send.call_args.kwargs["markdown"].startswith("组合 退出"))

    def test_append_only_validated_new_days(self):
        try:
            import duckdb
        except ImportError:
            self.skipTest("需要离线研究依赖 duckdb")
        from jobs.paper_stream import extend_cache
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            target = d/"raw/market_dumps"
            target.mkdir(parents=True)
            full = target/"daily-k.parquet"
            days = ["2026-12-14","2026-12-15","2026-12-16","2026-12-17","2026-12-18","2026-12-21"]
            for name,dates in (("daily-k",days[:1]),("daily-k-10d",days)):
                duckdb.execute("""COPY (SELECT epoch_ms(d::timestamp) AS date_ms,i::varchar thscode
                                FROM unnest(?) x(d),range(1001) r(i)) TO ? (format parquet)""",
                               [dates,str(target/(name+".parquet"))])
            with self.assertRaises(ValueError):
                extend_cache(d,"2026-12-18")
            self.assertTrue(extend_cache(d,days[-1]))
            self.assertFalse(extend_cache(d,days[-1]))
            self.assertEqual(duckdb.execute("SELECT count(*) FROM read_parquet(?)",[str(full)]).fetchone()[0],6006)
