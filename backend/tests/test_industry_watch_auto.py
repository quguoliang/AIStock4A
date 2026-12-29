"""机器证据与调度隔离。全套使用临时档案和模拟原文，禁止外部请求。"""
import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from industry_watch import api, disclosures, runner
from industry_watch.archive import archive, rows, time_cn
from industry_watch.automation import inspect_filing
from industry_watch.catalog import defaults
from industry_watch.disclosures import Scan
from industry_watch.market import pool
from industry_watch.service import board
from jobs import industry_watch_timer
from scheduler import handlers
from scheduler.core import Scheduler

NOW = time_cn("2026-12-26T19:10")
CODE = "sz000111"
NAME = "样本甲"
URL = "https://static.cninfo.com.cn/finalpage/2026-12-23/1234567890.PDF"


def filing(line, day="2026-12-23"):
    return dict(code=CODE, name=NAME, title="样本甲公告", snippet="液冷设备项目", published=day,
                url=URL, pages=["证券代码：000111证券简称：样本甲", line])


def raw_filing():
    return dict(secName=NAME, secCode="000111", announcementId="1234567890",
                adjunctUrl="finalpage/2026-12-23/1234567890.PDF", announcementTitle="液冷设备项目公告")


def scan_for(*filings):
    return lambda t, *_: Scan(t["id"], filings=list(filings)) if t["name"] == "液冷" else Scan(t["id"])


class AutoWatch(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "snapshot").mkdir()
        (self.root / "snapshot/stock_names.json").write_text(json.dumps({
            "items": [dict(code=CODE, name=NAME), dict(code="sz000112", name="样本乙")]
        }))
        guard = patch("socket.socket.connect", side_effect=AssertionError("禁止联网"))
        guard.start()
        self.addCleanup(guard.stop)
        self.owner = "user:test"
        self.topic = self.create(self.owner)

    def create(self, owner):
        return board(self.root, owner, "topic", {"name": "液冷"}, now=NOW)["topics"][-1]

    def collect(self, *filings, delta=1, batch=None, **kw):
        return board(self.root, self.owner, "collect", now=NOW + timedelta(minutes=delta),
                     disclosure_scan=scan_for(*filings), batch=batch, **kw)

    def auto(self, doc):
        return [e for e in doc["evidence"] if e["kind"] == "auto"]

    def current(self):
        with archive(self.root, self.owner, NOW) as db:
            return pool(self.topic, list(rows(db, "evidence", latest=True)))

    def test_name_only_start_background_and_per_owner_guard(self):
        self.assertEqual(self.topic["keywords"], ["液冷"])
        self.assertTrue(self.topic["initializing"])
        self.assertIn("待分类", self.topic["links"])
        request = SimpleNamespace(state=SimpleNamespace(user={"owner": "new"}),
                                  app=SimpleNamespace(state=SimpleNamespace()))
        options = dict(disclosure_scan=scan_for(filing("公司液冷设备已完成交付。")))
        with patch.object(api, "DATA_PATH", self.root), patch.object(runner, "live_options", return_value=options):
            response = api.update("topic", request, {"name": "液冷", "owner": "test"})
            self.assertEqual(response.status_code, 200)
            asyncio.run(response.background())
            doc = json.loads(api.overview(request).body)
            self.assertFalse(doc["topics"][-1]["initializing"])
            self.assertEqual(len(doc["runs"]), 1)
            self.assertEqual(self.auto(doc)[0]["grade"], "A")
            self.assertFalse(self.auto(board(self.root, self.owner)))
            with runner.sync_lock(self.root, "user:new"):
                self.assertEqual(api.update("sync", request, {}).status_code, 409)

    def test_legacy_default_links_upgrade_once_but_respect_later_edits(self):
        original = ["上游", "中游", "下游"]
        old = board(self.root, self.owner, "topic",
                    dict(name="旧行业", links=original, pins=[CODE]), now=NOW)["topics"][-1]
        upgraded = self.collect()["topics"][-1]
        self.assertEqual(upgraded["links"], [*original, "待分类"])
        self.assertEqual(upgraded["pins"], [CODE])
        self.assertEqual(upgraded["created"], old["created"])
        self.assertEqual(self.collect(delta=2)["topics"][-1]["id"], upgraded["id"])
        board(self.root, self.owner, "topic", dict(upgraded, links=original, reason="手动移除待分类"),
              now=NOW + timedelta(minutes=3))
        self.assertEqual(self.collect(delta=4)["topics"][-1]["links"], original)

    def test_news_cannot_claim_a_grade_even_with_spoofed_metadata(self):
        raw = dict(time="2026-12-26 17:00", title="样本甲：液冷设备已获得订单", code=CODE, source="巨潮",
                   channel="news_notices", grade="A", url=URL, pages=["公司液冷设备已获得订单"])
        doc = self.collect(batch=[raw])
        self.assertEqual(self.auto(doc)[0]["grade"], "C")
        self.assertFalse(self.current())
        self.assertEqual(doc["result"][self.topic["key"]]["discovered"], 1)
        again = self.collect(batch=[raw])
        self.assertEqual(len(self.auto(again)), 1)
        self.assertIn(CODE, again["result"][self.topic["key"]]["codes"])
        self.assertFalse(doc["report"]["candidates"])
        self.assertTrue(doc["pending"])

    def test_generic_names_negative_and_commentary_remain_news(self):
        titles = ["样本甲证券指出，液冷市场规模扩大", "样本甲：未从事液冷业务", "液冷、样本甲相关行业有何变化",
                  "样本甲：液冷行业政策脉络清晰，预计设备招标提速", "样本甲：公司未参与液冷标准制定"]
        batch = [dict(time="2026-12-26 17:00", title=s, code=CODE, source="测试", url=URL+str(i))
                 for i, s in enumerate(titles)]
        doc = self.collect(batch=batch)
        self.assertFalse(self.auto(doc))
        self.assertEqual(len([r for r in doc["pending"] if r["topic"] == self.topic["key"]]), len(titles))

    def test_local_industry_members_are_observations_only(self):
        folder = self.root / "snapshot" / "members"
        folder.mkdir()
        (folder/"_index.json").write_text(json.dumps({"pt01":dict(name="液冷")}))
        (folder/"pt01.json").write_text(json.dumps(dict(name="液冷", as_of="2026-12-25",
                                  members=[dict(name=NAME, code=CODE)])))
        row = self.auto(self.collect())[0]
        self.assertEqual((row["grade"], row["source"]), ("C", "本地行业成分"))
        self.assertFalse(self.current())

    def test_history_order_grades_downgrade_and_recovery(self):
        first = self.collect(filing("公司正在研发液冷设备。"))
        ev = self.auto(first)[0]
        self.assertEqual((ev["grade"], ev["link"]), ("B", "中游"))
        self.assertEqual(ev["url"], URL+"#page=2")
        self.assertIn(CODE, self.current())
        a = filing("公司已获得液冷设备订单。", "2026-12-24")
        self.assertEqual(self.auto(self.collect(a, delta=2))[0]["grade"], "A")
        self.assertEqual(len(self.auto(self.collect(a, delta=3))), 2)
        risk = filing("公司已终止液冷设备项目。", "2026-12-25")
        down = self.auto(self.collect(risk, a, delta=4))
        self.assertEqual(down[0]["grade"], "风险")
        self.assertEqual(down[0]["previous"], "订单披露")
        self.assertFalse(self.current())
        self.assertEqual(self.auto(self.collect(a, delta=5)), down)
        recovered = self.collect(filing("公司液冷设备已完成交付。", "2026-12-26"), delta=6)
        self.assertEqual(self.auto(recovered)[0]["version"], 4)
        self.assertEqual(self.auto(recovered)[0]["first_seen"], ev["first_seen"])
        self.assertIn(CODE, self.current())
        self.assertFalse(recovered["report"]["candidates"])

    def test_context_and_negation(self):
        line = "随着终端设施建设加速，公司液冷设备已完成交付。"
        self.assertEqual(self.auto(self.collect(filing(line)))[0]["link"], "中游")
        for line in ["公司预计液冷设备将取得订单。", "投资者提问：公司液冷设备已取得订单？",
                     "其他公司液冷设备已获得订单。", "公司研发电池，其他公司液冷设备已取得订单。",
                     "公司客户已获得液冷设备订单。", "公司没有披露液冷设备相关信息。",
                     "公司拟签订液冷设备供货合同。", "公司液冷设备尚未获得订单。"]:
            decision = inspect_filing(self.topic, filing(line))
            self.assertTrue(decision is None or decision[0] == "风险", line)
        dc = dict(defaults()["dc800"], key="dc800")
        self.assertIsNone(inspect_filing(dc, filing("公司车载800V产品已完成交付。")))
        self.assertIsNone(inspect_filing(dc, filing("公司数据中心HVDC电源已完成交付。")))
        self.assertEqual(inspect_filing(dc, filing("公司数据中心800V电源已完成交付。"))[0], "交付")

    def test_manual_priority_and_pause(self):
        e = self.auto(self.collect(filing("公司研发液冷设备。")))[0]
        manual = dict(e, stage="撤销", quote="样本甲（000111）液冷项目撤销。", published="2026-12-25T10:00")
        board(self.root, self.owner, "verify", manual, now=NOW + timedelta(minutes=2))
        high = filing("公司已获得液冷订单。", "2026-12-26")
        doc = self.collect(high, delta=3)
        self.assertEqual(doc["evidence"][0]["kind"], "review")
        self.assertFalse(self.current())
        board(self.root, self.owner, "topic", dict(self.topic, active=False), now=NOW + timedelta(minutes=4))
        self.assertNotIn(self.topic["key"], self.collect(high, delta=5)["result"])

    def test_real_adapter_issuer_validation_retry_and_dedup(self):
        good = raw_filing()
        bad = [dict(good, secName="样本乙"), dict(good, adjunctUrl="https://bad.invalid/a.pdf"),
               dict(good, adjunctUrl="finalpage/2027-01-01/1234567890.PDF"), dict(good, secCode="000112")]
        with patch.object(disclosures, "search", return_value=[*bad, good]), \
             patch.object(disclosures, "_pages", side_effect=[[], ["公司已完成液冷设备交付。"]]) as read:
            def sync(i):
                return board(self.root, self.owner, "collect", now=NOW + timedelta(minutes=i),
                             disclosure_scan=disclosures.scan, only_topic=self.topic["key"])
            self.assertEqual(self.auto(sync(1))[0]["grade"], "C")
            self.assertEqual(self.auto(sync(2))[0]["grade"], "A")
            self.assertEqual(len(self.auto(sync(3))), 2)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(read.call_args.args[0]["url"], URL)

    def test_short_industry_empty_search_uses_full_term_for_admission(self):
        topic = board(self.root, self.owner, "topic", {"name": "机器人"}, now=NOW)["topics"][-1]
        issuer = dict(raw_filing(), secName="机器人", secCode="000112",
                      announcementTitle="机器人：股东大会", announcementContent="机器设备")
        unrelated = dict(raw_filing(), announcementTitle="机器设备采购订单")
        good = dict(raw_filing(), announcementTitle="公司研发工业机器人设备")
        with patch.object(disclosures, "search", side_effect=[[], [], [issuer, unrelated], [good]]) as search:
            scan = disclosures.scan(topic, {CODE: NAME, "sz000112": "机器人"}, NOW, {}, budget=0)
        self.assertEqual([c.args[0] for c in search.call_args_list], ["机器人", "机器人", "机器 研发", "机器 订单"])
        self.assertEqual([f["title"] for f in scan.filings], [good["announcementTitle"]])
        self.assertEqual((scan.hits, scan.deferred), (1, 1))
        with patch.object(disclosures, "search", return_value=[good]) as search:
            disclosures.scan(topic, {CODE: NAME}, NOW, {}, budget=0)
            self.assertEqual(search.call_count, 2)

    def test_denial_in_search_excerpt_is_not_a_company_lead(self):
        item = dict(filing(""), pages=[], snippet="本次产品不属于液冷设备")
        self.assertFalse(self.auto(self.collect(item)))

    def test_pdf_matching_and_extraction(self):
        reader = SimpleNamespace(is_encrypted=False, pages=[Mock()])
        with patch("pypdf.PdfReader", return_value=reader), patch.object(disclosures, "_get", return_value=b"%PDF-1.4"):
            for s in ("证券代码：000112证券简称：样本甲", "证券代码：000111证券简称：样本乙"):
                reader.pages[0].extract_text.return_value = s
                self.assertFalse(disclosures._pages(filing("")))
            reader.pages[0].extract_text.return_value = "公司代码：000111 公司简称：样本甲"
            self.assertTrue(disclosures._pages(filing("")))

    def test_search_retries_transient_timeout_once(self):
        with patch.object(disclosures, "_get", side_effect=[TimeoutError(), b'{"announcements":[]}']) as get, \
                patch.object(disclosures.time, "sleep"):
            self.assertEqual(disclosures.search("液冷", NOW.date(), True), [])
            self.assertEqual(get.call_count, 2)

    def test_queued_filing_survives_search_rolloff_and_rechecks_issuer(self):
        names = {CODE: NAME}
        with patch.object(disclosures, "search", return_value=[raw_filing()]):
            scan = disclosures.scan(self.topic, names, NOW, {}, budget=0)
            self.assertEqual(scan.deferred, 1)
            backlog = {k: dict(v, seen=NOW.isoformat()) for k, v in scan.backlog.items()}
        with patch.object(disclosures, "search", return_value=[]), patch.object(
                disclosures, "_pages", return_value=["公司已完成液冷设备交付。"]) as pages:
            later = disclosures.scan(self.topic, names, NOW + timedelta(days=1), backlog)
            self.assertEqual(len(later.checked), 1)
            self.assertFalse(later.backlog)
            disclosures.scan(self.topic, {CODE: "改名公司"}, NOW, backlog)
            pages.assert_called_once()

    def test_new_filings_cannot_starve_the_queue(self):
        today = NOW.date()
        found = {str(i): dict(title="液冷设备公告", snippet="", published=today.isoformat()) for i in range(10)}
        for ref in ("old", "retry", "cooling"):
            found[ref] = dict(title="旧文", snippet="", published="2026-10-09")
        queued = dict(seen="2026-12-20", pending={"secCode": "000111"})
        checked = {"old": queued, "retry": dict(queued, retry=True),
                   "cooling": dict(queued, retry=True, retry_after="2026-12-27")}
        picked = disclosures._choose_filings(found, self.topic, checked, today, 6)
        self.assertEqual(len(picked), 6)
        self.assertTrue({"0", "old", "retry"}.issubset(picked))
        self.assertNotIn("cooling", picked)

    def test_unreadable_document_retries_later_without_losing_its_queue_entry(self):
        def attempt(prior, now):
            return disclosures.scan(self.topic, {CODE: NAME}, now, prior)
        with patch.object(disclosures, "search", return_value=[raw_filing()]), \
                patch.object(disclosures, "_pages", side_effect=[[], [], ["公司研发液冷设备。"]]) as reader:
            prior = attempt({}, NOW).backlog
            retry = attempt(prior, NOW).backlog
            self.assertEqual(next(iter(retry.values()))["retry_after"], "2026-12-27")
            delayed = attempt(retry, NOW)
            self.assertFalse(delayed.checked)
            self.assertEqual(delayed.deferred, 1)
            self.assertEqual(reader.call_count, 2)
            self.assertEqual(len(attempt(retry, NOW + timedelta(days=1)).checked), 1)

    def test_daily_uses_existing_hashes_only_and_ignores_paused_and_foreign(self):
        other = self.create("user:other")
        board(self.root, "user:other", "topic", dict(other, ignored=[CODE]), now=NOW)
        (self.root/"industry_watch"/"not-an-account").mkdir()
        options = dict(disclosure_scan=scan_for(filing("公司已获得液冷设备订单。")))
        with patch.dict(os.environ, AUTH_REQUIRED="1"), patch.object(runner, "live_options", return_value=options):
            stats = runner.daily(self.root, now=NOW)
        self.assertEqual((stats["archives"], stats["topics"], stats["discovered"], stats["errors"]), (2, 6, 1, 0))
        self.assertFalse(self.auto(board(self.root, "user:other", now=NOW)))
        self.assertTrue(self.auto(board(self.root, self.owner, now=NOW)))
        self.assertFalse(board(self.root, "local", now=NOW)["started"])

    def test_scheduler_weekend_dry_run_and_catchup(self):
        job = next(j for j in handlers.FIXED_JOBS if j["id"] == "industry_watch")
        self.assertTrue(job["all_days"])
        self.assertEqual(job["cron"], "10 19 * * *")
        s = Scheduler.__new__(Scheduler)
        s.eod_cron = ""
        j = next(j for j in s._fixed_defs() if j["id"] == "industry_watch")
        self.assertNotEqual(s._run_key(j, NOW), s._run_key(j, NOW+timedelta(days=1)))
        s._fixed_defs = lambda: [j]
        s.state = Mock()
        s.state.has_success.return_value = s.state.failed_recently.return_value = False
        s._run = Mock()
        with patch("scheduler.core.datetime", wraps=__import__("datetime").datetime) as clock:
            clock.now.return_value = NOW - timedelta(minutes=1)
            s.run_catchup()
            s._run.assert_not_called()
            clock.now.return_value = NOW + timedelta(minutes=1)
            s.run_catchup()
            s._run.assert_called_once_with("industry_watch", trade_date="2026-12-26")
        with patch.object(handlers, "_subprocess") as run:
            self.assertTrue(handlers.h_industry_watch({}, {"dry_run": True})["dry_run"])
            run.assert_not_called()
            handlers.h_industry_watch({}, {"dry_run": False})
            self.assertEqual(run.call_args.args[:2], ("jobs.industry_watch", ["--daily"]))

    def test_independent_timer_respects_switches_and_never_resets_the_day(self):
        with patch.dict(os.environ, SCHEDULER_ENABLED="0"), patch("env_loader.load_env"), \
             patch("scheduler.core.Scheduler") as factory:
            industry_watch_timer.main()
            factory.assert_not_called()
            os.environ["SCHEDULER_ENABLED"] = "1"
            scheduler = factory.return_value
            scheduler._all_defs.return_value = {"industry_watch": dict(job_type="industry_watch", cron="10 19 * * *")}
            scheduler.dry_run = True
            industry_watch_timer.main()
            scheduler._run.assert_not_called()
            scheduler.dry_run = False
            scheduler._due_today.return_value = False
            industry_watch_timer.main()
            scheduler._run.assert_not_called()
            scheduler._due_today.return_value = True
            scheduler._run.return_value = {"ok": True, "skipped": "duplicate"}
            industry_watch_timer.main()
            scheduler._run.assert_called_once_with("industry_watch")
            scheduler.start.assert_not_called()

    def test_pending_retrieval_does_not_revive_a_paused_subscription(self):
        def pause(t, *_):
            board(self.root, self.owner, "topic", dict(t, active=False), now=NOW)
            return Scan(t["id"], filings=[filing("公司液冷产品已完成交付。")])
        doc = board(self.root, self.owner, "collect", now=NOW + timedelta(minutes=1),
                    disclosure_scan=pause, only_topic=self.topic["key"])
        self.assertFalse(doc["result"])
        self.assertFalse(self.auto(doc))
