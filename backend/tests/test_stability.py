import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch, Mock

import integrity
from engines.intraday_alert import _price_conflicts
from jobs import sector_history as sw, system_health as health, structured_news as news
from scheduler import handlers
from jobs import news_judge, rumor_collect

CODE = "pt01801012"
DAY = "2026-12-18"


class Stability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.days = [(date.fromisoformat(DAY)-timedelta(days=i)).isoformat() for i in reversed(range(330))]
        self.bench = {d: 100+i for i, d in enumerate(self.days)}
        self.bars = [dict(open=v, high=v, low=v, close=v, date=d)
                     for d, v in self.bench.items()]

    def test_close_gap_without_fake_prices(self):
        d = self.bars.pop(-8)["date"]
        self.assertIsNone(sw.make(CODE, "测试", self.bars, self.bench, {}))
        row, chart, _ = sw.make(CODE, "测试", self.bars, self.bench, {d: {CODE: self.bench[d]}})
        self.assertEqual(row["filled_dates"], [d])
        self.assertEqual(row["rs60"], 0)
        self.assertFalse(chart["bars"])
        self.assertEqual(chart["dates"][-1], DAY)
        self.assertIsNone(sw.make(CODE, "测试", self.bars, self.bench, {DAY:{CODE:3}}))

    def test_implied_close(self):
        d = self.bars.pop(-8)["date"]
        self.bars[-7].update(change=1, change_pct=round(100/self.bench[d], 2))
        self.assertIsNone(sw.make(CODE, "测试", self.bars, self.bench, {}))
        # 基准与测试行业完全相同时，历史 RS 恰好在 0 上，舍入会改变阶段，必须拒算。
        self.assertIsNone(sw.make(CODE, "测试", self.bars, self.bench, {}, {d}))
        flat = dict.fromkeys(self.days, 100)
        row, chart, _ = sw.make(CODE, "测试", self.bars, flat, {}, {d})
        self.assertEqual(row["implied_dates"], [d])
        self.assertEqual(chart["close"][-8], self.bench[d])
        self.bars[-7]["change_pct"] = -9
        self.assertIsNone(sw.make(CODE, "测试", self.bars, flat, {}, {d}))

    def test_report_mismatched_date(self):
        data = dict(count=1, results=[dict(bargaindate="2020-12-18", swindexcode="801012", closeindex=10)])
        with patch.object(sw.shenwan, "request", return_value=data), self.assertRaises(ValueError):
            sw.report(None, DAY)

    def test_existing_cache_survives_rebuild(self):
        gap = self.bars[-8]["date"]
        raw = self.root/"raw"/"shenwan"/(CODE+".json")
        integrity.publish(raw, dict(code=CODE, source="swsresearch", nodes=self.bars[:-8]+self.bars[-7:]))
        before = raw.read_bytes()
        with patch("integrity.expected_day", return_value=DAY), patch.object(sw.shenwan,"catalog"), \
             patch.object(sw,"report", side_effect=lambda _,d: {CODE:self.bench[d]}) as fetch, patch.object(sw.time,"sleep"):
            for _ in range(2):
                self.assertEqual(sw.prepare(self.root,self.bars,{CODE:"测试"},lambda _:None),1)
            self.assertEqual(fetch.call_count,2)
        self.assertEqual(raw.read_bytes(),before)
        doc = sw.supplement(self.root,DAY)
        self.assertEqual(doc["rows"][CODE]["filled_dates"],[gap])
        old = dict(code=CODE, name="测试", price=self.bench[DAY], data_status="quote_only", source="swsresearch", as_of=DAY)
        self.assertEqual(sw.combine([old],doc)[0]["data_status"],"ok")
        for x in (dict(old,as_of=gap),dict(old,price=10),dict(old,name="另一个")):
            self.assertEqual(sw.combine([x],doc),[x])

    def test_json_structure(self):
        value = '解释\n```json\n{"items":[{"title":"保留,}",},],}\n```'
        self.assertEqual(news.decode(value)["items"][0]["title"],"保留,}")
        for bad in ['{"items":[{"x":1}', '{"items":[4]}', '{}', '{"items":[],"items":[]}',
                    '{"items":[]}{"items":[]}', '[{"items":[]}]', '{"items":[{"x":NaN}]}']:
            self.assertIsNone(news.decode(bad))

    def test_judge_split_retry(self):
        rows = [dict(title="测试",url="https://example.org/"+str(i)) for i in range(2)]
        with patch.object(news_judge,"chat",side_effect=[dict(content="broken"),
                dict(content='{"items":[]}'),dict(content='{"items":[]}')]) as call, \
             patch.object(news_judge,"all_sectors",return_value=[]), \
             patch.object(news_judge,"focus_stocks",return_value=[]), \
             patch.object(news_judge,"focus_sectors",return_value=[]), \
             patch.object(news_judge,"relevant",return_value=(rows,0)):
            _, status = news_judge.judge(DAY, rows, cfg={"model":"mock"})
            self.assertTrue(status["ok"], status)
            self.assertEqual(call.call_count,3)
            self.assertTrue(call.call_args.args[0]["json_object"])

    def test_rumor_bounded_retry(self):
        with patch.object(rumor_collect,"_cfg",return_value={"model":"mock"}), \
             patch.object(rumor_collect,"_hot_from_market",return_value=[]), \
             patch.object(rumor_collect.websearch_client,"call",side_effect=[
                 (None,{"retryable":True}),({"items":[]},{"ok":True})]) as call:
            self.assertTrue(rumor_collect.collect(DAY,dry_run=True)["ok"])
            self.assertEqual(call.call_count,2)

    def test_price_check(self):
        t = datetime(2026,12,18,10,46,16,tzinfo=integrity.CN_TZ)
        q = dict(price=8.76, quote_date=DAY, quote_time="20261218104616", source="tencent")
        alt = dict(q, source="hithink", price=9.5)
        self.assertEqual(_price_conflicts({"x":q},{"x":alt}, t), {"x"})
        for a in (dict(alt,price=8.77),dict(alt,quote_time="20261218104530"),dict(alt,quote_date="2026-12-17")):
            self.assertFalse(_price_conflicts({"x":q},{"x":a},t))

    def test_follow_through(self):
        it = dict(code="one",observe_only=True,time="10:00",returns={"T":-2,"T+1":7},targets={"T+1":"2026-12-21"})
        integrity.publish(self.root/(DAY+".json"),dict(date=DAY,items=[dict(it,time="10:01",returns={"T":10}),it]))
        r=health.performance(self.root,DAY)
        self.assertEqual((r["samples"],r["observe_only"]),(1,1))
        self.assertEqual(r["periods"][0]["mean"],-2)
        self.assertIsNone(r["periods"][1]["win_rate"])
        self.assertEqual(health.performance(self.root,"2026-12-21")["periods"][1]["win_rate"],100)

    def test_health_tasks(self):
        jobs=[j for j in handlers.FIXED_JOBS if j["job_type"]=="system_health"]
        self.assertEqual(len(jobs),3)
        for j in jobs:
            self.assertFalse(j["catchup"])
            self.assertTrue(handlers.h_system_health(j["params"],dict(dry_run=True))["dry_run"])
        q=Mock()
        q.snapshots.return_value={"sh000001":dict(quote_date=DAY,price=3500)}
        self.assertTrue(health.quote_check(DAY,q))
        q.snapshots.return_value={}
        self.assertFalse(health.quote_check(DAY,q))

    def test_backup_and_restore(self):
        import sqlite3
        import zipfile
        from jobs.portfolio_backup import create
        p = self.root/"portfolio"/"holdings.json"
        integrity.publish(p, [{"code": CODE}])
        integrity.publish(self.root/".secrets"/"test.json", {"api_key":"must-not-leak"})
        db = self.root/"astock.db"
        con = sqlite3.connect(db)
        self.addCleanup(con.close)
        con.execute("pragma journal_mode=wal")
        con.execute("create table checks (flag int)")
        con.execute("insert into checks values(42)")
        con.commit()
        for _ in range(2):
            self.assertEqual(create(self.root, DAY, str(db)), 2)
            integrity.publish(p, [])
        archive = next((self.root/"health"/"backups").glob("*.zip"))
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
        with zipfile.ZipFile(archive) as z:
            self.assertEqual(json.loads(z.read("portfolio/holdings.json"))[0]["code"],CODE)
            copy = self.root/"restored.db"
            copy.write_bytes(z.read("astock.db"))
        restored = sqlite3.connect(copy)
        self.addCleanup(restored.close)
        self.assertEqual(restored.execute("select flag from checks").fetchone()[0], 42)
