from contextlib import ExitStack
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import notify
from jobs import paper_cloud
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


@unittest.skipUnless(os.name=="posix","云端任务使用 POSIX 文件锁")
class CloudStatusTests(unittest.TestCase):
    """只调用临时目录里的编排逻辑，收盘、账本读取、缓存和发送均使用替身。"""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.folder = self.data/"paper7"
        self.folder.mkdir()
        self.now = datetime(2026,12,21,20,45,tzinfo=CN_TZ)
        self.row = sample([session(0,[(X,"A")])])
        (self.data/"market").write_text("offline")
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ,{"CREDENTIALS_DIRECTORY":tmp.name}))
        stack.enter_context(patch.object(notify,"SECRET_FILE",""))
        clock = stack.enter_context(patch.object(paper_cloud,"datetime"))
        clock.now.return_value = self.now
        self.close = stack.enter_context(patch.object(paper_cloud,"close"))
        self.journal = stack.enter_context(patch.object(paper_cloud,"journal",return_value=[self.row]))
        self.cache = stack.enter_context(patch.object(paper_cloud,"extend_cache",return_value=False))
        self.config = stack.enter_context(patch.object(notify,"load_config",return_value={"feishu":{
            "webhook":"https://open.feishu.cn/open-apis/bot/v2/hook/example"}}))
        self.send = stack.enter_context(patch.object(notify,"send",return_value={"feishu":{"ok":True}}))

    def status(self):
        status = paper_cloud.run(self.data,self.now)
        self.assertEqual(json.loads((self.folder/"status.json").read_text()),status)
        return status

    def test_quiet_cache_failure_publishes_once_without_leaking_details(self):
        self.journal.return_value = [sample([session(0)])]
        self.cache.side_effect = MemoryError("private detail")
        with patch.object(paper_cloud,"atomic",wraps=paper_cloud.atomic) as write:
            status = self.status()
        write.assert_called_once_with(self.folder/"status.json",status)
        self.assertTrue(status["ok"])
        self.assertEqual(status["state"],"quiet")
        self.assertEqual(status["accounting"],dict(ok=True,state="recorded"))
        self.assertEqual(status["delivery"],dict(ok=True,state="quiet"))
        self.assertEqual(status["cache"],dict(ok=False,state="failed",error="MemoryError"))
        self.assertNotIn("private detail",json.dumps(status))
        self.send.assert_not_called()
        self.assertFalse((self.folder/"delivery").exists())

    def test_cache_failure_keeps_successful_receipt(self):
        self.cache.side_effect = [OSError(),True]
        first = self.status()
        self.assertEqual(first["delivery"],dict(ok=True,state="sent"))
        self.assertFalse(first["cache"]["ok"])
        receipt = self.folder/"delivery/2026-12-21-feishu.json"
        saved = receipt.read_bytes()
        (self.folder/"sessions").mkdir()
        (self.folder/"sessions/2026-12-21.json").touch()
        second = self.status()
        self.assertEqual(second["accounting"]["state"],"verified")
        self.assertEqual(second["delivery"]["state"],"duplicate")
        self.assertEqual(second["cache"],dict(ok=True,state="merged"))
        self.assertEqual(receipt.read_bytes(),saved)
        self.send.assert_called_once()

    def test_unconfirmed_delivery_is_never_resent(self):
        self.send.side_effect = TimeoutError
        for _ in range(2):
            status = self.status()
            self.assertFalse(status["ok"])
            self.assertTrue(status["accounting"]["ok"])
            self.assertEqual(status["delivery"],dict(ok=False,state="unconfirmed",error="RuntimeError"))
            self.assertEqual(status["cache"],dict(ok=True,state="not_due"))
        self.send.assert_called_once()

    def test_delivery_config_and_cache_errors_are_independent(self):
        self.config.side_effect = ValueError("secret")
        self.cache.side_effect = OSError
        status = self.status()
        self.assertFalse(status["ok"])
        self.assertTrue(status["accounting"]["ok"])
        self.assertEqual(status["delivery"]["error"],"ValueError")
        self.assertEqual(status["cache"]["error"],"OSError")
        self.assertNotIn("secret",json.dumps(status))
        self.send.assert_not_called()

    def test_close_failure_or_stale_journal_skips_both(self):
        self.close.side_effect = [OSError(),None]
        self.journal.return_value = [sample([session(1)])]
        for error in ("OSError","ValueError"):
            status = self.status()
            self.assertFalse(status["ok"])
            self.assertEqual(status["accounting"],dict(ok=False,state="failed",error=error))
            for stage in ("delivery","cache"):
                self.assertEqual(status[stage],dict(ok=None,state="skipped"))
        self.config.assert_not_called()
        self.send.assert_not_called()
        self.cache.assert_not_called()

    def test_holiday_audit_and_lock_contention_do_not_run_stages(self):
        import fcntl
        holiday = paper_cloud.run(self.data,self.now.replace(day=20))
        self.assertEqual(holiday["state"],"holiday")
        with patch.object(paper_cloud,"audit") as audit:
            audit_status = paper_cloud.run(self.data,self.now,audit_only=True)
        audit.assert_called_once()
        self.assertEqual(audit_status["state"],"audit_only")
        self.assertEqual(json.loads((self.folder/"audit.json").read_text()),audit_status)
        with (self.folder/"job.lock").open("a+b") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                paper_cloud.run(self.data,self.now)
        self.assertEqual(json.loads((self.folder/"status.json").read_text()),holiday)
        self.close.assert_not_called()
        self.send.assert_not_called()
        self.cache.assert_not_called()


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
                                FROM unnest(?) x(d),range(5001) r(i)) TO ? (format parquet)""",
                               [dates,str(target/(name+".parquet"))])
            original = full.read_bytes()
            with self.assertRaises(ValueError):
                extend_cache(d,"2026-12-18")
            with patch.object(Path,"replace",side_effect=OSError), self.assertRaises(OSError):
                extend_cache(d,days[-1])
            self.assertEqual(full.read_bytes(),original)
            self.assertFalse(list(target.glob("merge-*")))
            self.assertTrue(extend_cache(d,days[-1]))
            merged = full.read_bytes()
            self.assertFalse(extend_cache(d,days[-1]))
            self.assertEqual(full.read_bytes(),merged)
            counts = duckdb.execute("""SELECT count(*), count(*) FILTER (
                                WHERE (file_row_number<5001) != (date_ms=epoch_ms(timestamp '2026-12-14')))
                                FROM read_parquet(?, file_row_number=true)""",[str(full)]).fetchone()
            self.assertEqual(counts,(30006,0))
            groups = duckdb.execute("SELECT num_row_groups FROM parquet_file_metadata(?)",[str(full)]).fetchone()[0]
            self.assertGreater(groups,1)

    def test_invalid_delta_leaves_original_cache_intact(self):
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
            inc = target/"daily-k-10d.parquet"
            duckdb.execute("""COPY (SELECT epoch_ms(timestamp '2026-12-18') date_ms,'old' thscode)
                              TO ? (FORMAT PARQUET)""",[str(full)])
            original = full.read_bytes()
            for dates,count in (([21,22,23,24,25],999),([21,22,23,24,25],1002),([21,22,23,24,26],1001)):
                duckdb.execute("""COPY (SELECT epoch_ms(timestamp '2026-12-01' + (d-1)*interval '1 day') date_ms,
                                (i%1001)::varchar thscode FROM unnest(?) x(d),range(?) r(i))
                                TO ? (FORMAT PARQUET)""",[dates,count,str(inc)])
                with self.assertRaisesRegex(ValueError,"缺口或重复"):
                    extend_cache(d,"2026-12-25")
                self.assertEqual(full.read_bytes(),original)
                self.assertFalse(list(target.glob("merge-*")))
