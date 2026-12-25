"""手动同步分流。所有行情和子进程均替换为本地夹具。"""
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import integrity
from engines import intraday_pivot
from scheduler.calendar import CN_TZ
import sync_api
import sync_live


def at(h=10, m=43, day=22):
    return datetime(2026,12,day,h,m,tzinfo=CN_TZ)


DATE = "2026-12-22"
CLOSE = "2026-12-21"
CODE = "sz000001"
TICK = dict(price=10.2, prev=10., quote_time="20261222104258", quote_date=DATE,
            volume=1200., low=9.95, high=10.25)
POOL = dict(as_of=CLOSE, items=[dict(code=CODE, name="测试", last_date=CLOSE,
                                     next_pivot=10.1, vol_ma50=100)])
HELD = [dict(code=CODE,name="测试",cost=10.,quantity=100,added_at=CLOSE)]
STOPS = {CODE:dict(stop=10.25,rule="trail")}


class ManualSync(unittest.TestCase):
    def test_session_boundaries(self):
        for now, kind in [(at(9,29),"pause"),(at(9,30),"live"),(at(11,30),"live"),
                          (at(11,31),"pause"),(at(13,0),"live"),(at(14,59),"live"),
                          (at(15,0),"eod"),(at(15,30),"eod"),(at(day=26),"eod")]:
            self.assertEqual(sync_live.window(now.astimezone(timezone.utc))["kind"],kind)
        self.assertEqual(sync_live.window(at())["expected"],CLOSE)
        with patch("scheduler.calendar.is_trading_day",return_value=False):
            with patch("integrity.expected_day",return_value=CLOSE):
                self.assertEqual(sync_live.window(at())["phase"],"休市")

    def test_no_destructive_fallback(self):
        for t in (at(), at(12), at(8), at(16)):
            win = sync_live.window(t)
            with patch("sync_live.window",return_value=win), patch("subprocess.Popen") as popen:
                blocked = {"live":["full","eod","rebuild"],"pause":["quick","full","eod","live","rebuild"],
                           "eod":["live"]}[win["kind"]]
                for mode in blocked:
                    started, why, st = sync_api.SyncRunner().start(mode)
                    self.assertFalse(started)
                    self.assertTrue(why)
                    self.assertFalse(st["running"])
                popen.assert_not_called()

    def test_quick_runs_in_request_and_never_saves_private_prices(self):
        runner = sync_api.SyncRunner()
        def live(win):
            self.assertEqual(win["kind"],"live")
            self.assertTrue(runner.describe()["running"])
            self.assertFalse(runner.start("quick")[0])
            self.assertFalse(runner.cancel()[0])
            return "ok", "刷新完成", {"prices":{CODE:TICK}}
        with patch("sync_live.window",return_value=sync_live.window(at())), \
             patch("sync_live.refresh",side_effect=live), patch("subprocess.Popen") as popen:
            for mode in ("live","quick"):
                started, _, st = runner.start(mode)
                self.assertTrue(started)
                self.assertEqual(st["mode"],"live")
                self.assertEqual(st["live"]["prices"][CODE],TICK)
                self.assertIsNone(st["exit_code"])
                self.assertNotIn(CODE,json.dumps(runner.describe()))
            popen.assert_not_called()

    def test_after_close_original_args_and_scheduler_guard(self):
        runner = sync_api.SyncRunner()
        with patch("sync_live.window",return_value=sync_live.window(at(16))), \
             patch("sync_api._scheduled_close_running",return_value=True) as active, \
             patch("sync_api.subprocess.Popen") as popen, patch("sync_api.threading.Thread"):
            self.assertFalse(runner.start("full")[0])
            popen.assert_not_called()
            active.return_value = False
            for mode, args in [("quick",["--quick"]),("eod",["--skip-research"]),("full",[])]:
                runner = sync_api.SyncRunner()
                self.assertTrue(runner.start(mode)[0])
                self.assertEqual(popen.call_args.args[0][1:],["-m","jobs.eod",*args])

    def test_error_not_stuck(self):
        runner = sync_api.SyncRunner()
        with patch("sync_live.window",return_value=sync_live.window(at())), \
             patch("sync_live.refresh",side_effect=TimeoutError("private data")):
            st = runner.start("quick")[2]
            self.assertEqual(st["status"],"failed")
            self.assertFalse(st["running"])
            self.assertNotIn("private data",str(st))

    def test_real_radar_with_read_only_held_and_watch(self):
        import store, watchstore, stops
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for key,value in [("held",HELD),("watch",[dict(code=CODE)]),("pool",POOL),
                              ("stops",dict(date=CLOSE,items=STOPS))]:
                (root/key).write_text(json.dumps(value))
            before = {p.name:p.read_bytes() for p in root.iterdir()}
            with patch.object(store,"PATH",root/"held"), patch.object(watchstore,"PATH",root/"watch"), \
                 patch.object(intraday_pivot,"WATCH_FILE",root/"pool"), patch.object(stops,"OUT_PATH",root/"stops"), \
                 patch("storage_runtime.state",return_value=dict(mode="files")), \
                 patch("sync_live._snapshots",side_effect=lambda cs:{k:TICK for k in cs}) as source, \
                 patch("notify.send") as send, patch("stops.recompute") as recalc, \
                 patch("engines.intraday_pivot.build_watch_pool") as rebuild:
                result, _, data = sync_live.refresh(sync_live.window(at()),clock=at)
                self.assertEqual(result,"ok")
                self.assertEqual(source.call_args.args[0].count(CODE),1)
                self.assertEqual(data["prices"][CODE]["chg"],2)
                self.assertEqual(data["prices"][CODE]["risk"]["status"],"exit")
                self.assertEqual(data["radar"]["counts"]["triggered"],1)
                self.assertEqual(data["radar"]["stop_alerts"][0]["code"],CODE)
                self.assertEqual(before,{p.name:p.read_bytes() for p in root.iterdir()})
                send.assert_not_called()
                recalc.assert_not_called()
                rebuild.assert_not_called()

    def test_no_stale_or_cross_session_quotes(self):
        with patch("sync_live._read_inputs",return_value=(HELD,[],POOL,STOPS)), \
             patch("sync_live._snapshots") as source:
            for q in [{}, {CODE:dict(TICK,quote_time="20261222103000")},
                      {CODE:dict(TICK,quote_date=CLOSE)}, {CODE:dict(TICK,price=0)}]:
                source.return_value=q
                self.assertEqual(sync_live.refresh(sync_live.window(at()),clock=at)[0],"failed")
            source.return_value={CODE:TICK}
            for later in (at(12),at(15),at(day=23)):
                self.assertIsNone(sync_live.refresh(sync_live.window(at()),clock=lambda:later)[2])
            source.return_value={CODE:TICK,"sh000300":dict(TICK,quote_time="20261221104258")}
            status, _, live = sync_live.refresh(sync_live.window(at()),clock=at)
            self.assertEqual(status,"partial")
            self.assertNotIn("sh000300",live["prices"])

    def test_expired_pool_does_not_generate_signals(self):
        with patch("sync_live._read_inputs",return_value=(HELD,[],dict(POOL,as_of="2026-12-18"),STOPS)), \
             patch("sync_live._snapshots",return_value={CODE:TICK}):
            state, info, data = sync_live.refresh(sync_live.window(at()),clock=at)
            self.assertEqual(state,"partial")
            self.assertIn(CLOSE,info)
            self.assertIsNone(data["radar"])

    def test_failure_detail(self):
        logs=["[FAIL] 沪深300日线为 2026-12-22，应为 2026-12-21，暂停写入盘后行情",
              "[FAIL] 行情或情绪获取失败，保留已发布批次，暂停本次后续任务"]
        reason = sync_api._failure_hint(logs,3)
        self.assertIn(CLOSE,reason)
        self.assertIn(DATE,reason)

    def test_normal_radar_still_processes_existing_stops(self):
        with patch.object(intraday_pivot,"_load_watch",return_value=POOL), \
             patch.object(intraday_pivot,"_session_clock",return_value=(240,"closed","盘后")), \
             patch("integrity.expected_day",return_value=CLOSE), patch("store.load",return_value=HELD), \
             patch("stops.load",return_value=dict(date=CLOSE,items=STOPS)), \
             patch("datasource.tencent.TencentSource.snapshots",return_value={CODE:dict(TICK,quote_date=integrity.today())}):
            data=intraday_pivot.scan_live(enrich_hithink=False)
            self.assertEqual(data["counts"]["triggered"],1)
            self.assertEqual(data["stop_alerts"][0]["status"],"exit")
