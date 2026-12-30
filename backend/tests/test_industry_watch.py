"""纯本地。临时研究目录、虚构消息与可控时钟，不启动主服务或任务调度。"""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from industry_watch import api
from industry_watch.archive import archive, rows, time_cn
from industry_watch.catalog import BATTERY, POWER, SAMPLES, TOPICS
from industry_watch.market import compound, pool, save_quotes
from industry_watch.report import merge_candidates
from industry_watch.service import board

FRI = "2026-12-18T18:00"
MON = "2026-12-21"
EVENING = MON + "T19:00"
CLOSE = MON + "T20:15"
SAMPLE = dict(topic="solid", link="电芯", name="样本甲", code="sz000111", product="电芯A",
              scene="台架测试", project="测试项目", route="全固态", stage="订单披露",
              published=MON + "T16:00", url="https://example.org/test.pdf",
              quote="样本甲（000111）公告全固态电池电芯A取得订单。", fact="测试订单落地",
              effect="验收后再核对收入", risk="项目终止", check="验收进度",
              lower=9, upper=11)


def news(title="全固态电池测试进展", path="a", when="2026-12-20 18:00", **extra):
    return dict(title=title, time=when, source="测试源", url="https://example.org/" + path, **extra)


class Source:
    """模拟主题独立源，断言扫描不依赖持仓或强势行业。"""
    def __init__(self, missing=None):
        self.checked = []
        self.missing = missing

    def news_flash(self):
        return [news("市场概览", "flash", MON+"T18:00")]

    def news_notices(self, code):
        self.checked.append(code)
        if code == self.missing:
            raise RuntimeError("不能写进日志的密钥")
        return []

    def news_stock_timeline(self, code):
        return []


class IndustryWatch(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.put("calendar/holidays.json", dict(coverage=["2026-01-01", "2027-12-31"], holidays=[]))
        self.put("snapshot/stock_names.json", dict(items=[dict(code="sz000111", name="样本甲")]))
        guard = patch("socket.socket.connect", side_effect=AssertionError("禁止外部请求"))
        guard.start()
        self.addCleanup(guard.stop)

    def put(self, name, obj):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def run_at(self, clock, action="read", data=None, owner="a", **kw):
        return board(self.root, owner, action, data, now=time_cn(clock), **kw)

    def start(self):
        return self.run_at(FRI, "collect", batch=[])

    def market(self, missing=None):
        stamp = MON + "T16:45:00"
        self.put("snapshot/market.json", dict(date=MON, generated_at=stamp,
                                             indices=[dict(code="sh000300", chg=-1)]))
        members = {e["code"]: dict(code=e["code"], name=e["name"], last_date=MON,
                                    close=10, chg=2 if e["code"]=="sz300450" else 1)
                   for e in SAMPLES if e["code"]}
        members["sz000111"] = dict(code="sz000111", name="样本甲", last_date=MON, close=10, chg=-4)
        if missing:
            members[missing]["last_date"] = "2026-12-18"
        self.put("snapshot/members/pt001.json",
                 dict(as_of=MON, name="测试申万", generated_at=stamp, members=list(members.values())))
        self.put("snapshot/charts/pt001.json", dict(code="pt001", generated_at=stamp, dates=["2026-12-18", MON],
                                                   bars=[[100,100,99,101],[100,103,100,105]]))

    def prepare(self, missing=None, source=None):
        self.start()
        self.market(missing)
        self.run_at(MON+"T17:30", "verify", SAMPLE)
        return self.run_at(EVENING, "collect", provider=source or Source())

    def test_read_only_template_and_failed_first_write(self):
        a = self.run_at(FRI)
        self.assertFalse(a["started"])
        self.assertFalse((self.root/"industry_watch").exists())
        with self.assertRaises(ValueError):
            self.run_at(FRI, "freeze")
        self.assertFalse(self.run_at(FRI)["started"])
        self.assertEqual(len(self.start()["topics"]), 2)

    def test_seeds_have_expanded_chain_coverage_and_disjoint_projects(self):
        # 2026-12-18 不应泄漏 12-23~12-25 披露
        early = self.start()
        self.assertNotIn("sz301031", {r["code"] for r in early["evidence"]})
        # 2026-12-28 完整覆盖所有上下游环节与新核验标的
        info = self.run_at("2026-12-28T08:45", "collect", batch=[], owner="full_catalog")
        codes = {s["code"] for s in SAMPLES if s["code"]}
        self.assertGreaterEqual(len(codes), 44)
        for key, meta in TOPICS.items():
            covered_links = {s["link"] for s in SAMPLES if s["topic"] == key}
            self.assertEqual(covered_links, set(meta["links"]))
        for code, stages in [("sz002882", {"材料小试", "送样"}), ("sz002518", {"客户测试"}), ("sz301031", {"客户验证"})]:
            self.assertEqual({r["stage"] for r in info["evidence"] if r["code"] == code}, stages)
        self.assertEqual(len({e["key"] for e in info["evidence"] if e["code"] == "sz300593"}), 2)
        solid_pool = pool(info["topics"][0], info["evidence"])
        dc_pool = pool(info["topics"][1], info["evidence"])
        self.assertGreaterEqual(len(solid_pool), 22)
        self.assertIn("sh601238", solid_pool)
        self.assertIn("sh603906", solid_pool)
        # 监控覆盖与直接证据分开验收。备电和服务器业务不能替代 800V 证据。
        self.assertEqual(len(info["result"][POWER]["codes"]), 23)
        self.assertEqual(dc_pool, {
            "sz002364", "sz002518", "sz002335", "sh688676", "sz300274", "sz002922",
            "sh688208", "sh603050", "sz301031", "sz002851", "sz300593",
        })
        by_code = {e["code"]: e for e in info["evidence"]}
        self.assertEqual(by_code["sz002594"]["stage"], "研发")
        self.assertEqual(by_code["sz300750"]["stage"], "研发")
        self.assertNotIn("2027", by_code["sz300750"]["fact"])
        self.assertEqual(by_code["sz002733"]["stage"], "关联待核")
        self.assertIn("800A", by_code["sz002706"]["fact"])
        self.assertIn("sh688676", dc_pool)
        self.assertIn("sz301031", dc_pool)
        self.assertIn("sh688208", dc_pool)
        self.assertIn("sh603050", dc_pool)
        self.assertNotIn("sz300932", dc_pool)
        self.assertNotIn("sz300442", dc_pool)

    def test_owner_isolation_subscription_and_versions(self):
        t = self.start()["topics"][0]
        updated = self.run_at(EVENING, "topic", dict(t, active=False, reason="暂停复核"))
        self.assertEqual(len(updated["changes"]), 3)
        with self.assertRaises(ValueError):
            self.run_at(EVENING, "topic", t)
        a = self.run_at(EVENING, "collect", batch=[news()])
        self.assertFalse(a["pending"])
        self.assertEqual([r["key"] for r in a["report"]["topics"]], ["dc800"])
        self.assertTrue(self.run_at(EVENING, owner="b")["topics"][0]["active"])
        custom = self.run_at(EVENING, "topic", dict(name="样本行业",thesis="假设",reason="新建"))
        self.assertEqual(custom["topics"][-1]["keywords"], ["样本行业"])
        self.assertEqual(len(self.run_at(EVENING,"collect",batch=[news("样本行业新进展")])["pending"]),1)

    def test_scene_filter_new_stock_and_unsafe_links(self):
        items = [news("汽车800V平台", "auto"), news("固态硬盘新产品", "ssd"),
                 news("汽车800V。数据中心直流保护研究", "mix"),
                 news("数据中心 ±400V 模块验证", "dc", stocks=[dict(code="sz000111")]),
                 news("数据中心 HVDC 进展", "weak"), dict(news(),url="javascript:alert(1)")]
        a = self.run_at(EVENING, "collect", batch=items)
        self.assertEqual(len(a["pending"]),2)
        dc = next(i for i in a["pending"] if i["codes"])
        self.assertEqual(dc["codes"], ["sz000111"])
        self.assertEqual(dc["topic"], "dc800")
        self.assertTrue(any(r["hit"] == "电压待核" for r in a["pending"]))
        self.assertEqual(a["result"]["solid"]["invalid"], 1)
        self.assertNotIn("sz000111", {e["code"] for e in a["evidence"]})

    def test_discovery_from_names_does_not_promote(self):
        a = self.run_at(EVENING, "collect", batch=[news("样本甲全固态电池研发")])
        self.assertEqual(a["pending"][0]["companies"], [{"code":"sz000111","name":"样本甲"}])
        self.assertNotIn("sz000111", a["result"]["solid"]["codes"])

    def test_month_end_review(self):
        t = self.run_at("2026-12-31T15:00", "collect", batch=[])["topics"][0]
        self.assertEqual((t["review"],t["until"]), ("2027-01-31","2028-12-31"))

    def test_reprints_weekend_and_revisions_keep_first_seen(self):
        self.start()
        weekend = "2026-12-20T19:00"
        a = self.run_at(weekend,"collect",batch=[news(),news(path="copy"),news(path="a?utm_source=r")])
        self.assertEqual(len(a["pending"]),1)
        self.assertEqual(a["report"]["day"],MON)
        with self.assertRaises(ValueError):
            self.run_at(weekend,"freeze")
        edited = news("更正 · 全固态电池测试延期")
        b = self.run_at(EVENING,"collect",batch=[edited,news()])
        self.assertEqual(b["pending"][0]["version"], 2)
        self.assertEqual(b["pending"][0]["first_seen"], a["pending"][0]["seen"])
        self.assertTrue(b["pending"][0]["risk"])
        self.assertEqual(len(b["pending"][0]["history"]),1)
        self.assertEqual(len(b["report"]["topics"][0]["news"]),1)
        self.assertEqual(self.run_at(CLOSE,"collect",batch=[edited])["result"]["solid"]["accepted"],0)

    def test_timezone_old_article_and_late_ingestion(self):
        self.start()
        items = [news(when="2026-12-18T10:15:00Z"),
                 news("全固态电池周末进展", "new", "2026-12-18T12:15:00Z")]
        self.run_at(EVENING, "collect", batch=items)
        self.run_at(CLOSE, "collect", batch=[news("全固态电池晚到线索", "late", MON+"T19:55")])
        today = self.run_at(CLOSE, "freeze")["report"]
        self.assertEqual([r["title"] for r in today["topics"][0]["news"]],["全固态电池周末进展"])
        self.assertFalse(today["candidates"])
        next_report = self.run_at("2026-12-22T20:01","freeze")["report"]
        self.assertTrue(next_report["topics"][0]["news"][0]["late"])
        self.assertIn("迟到待核", next_report["preview"])
        self.assertNotIn("晚到线索", self.run_at("2026-12-23T20:15")["report"]["preview"])

    def test_stale_source_cannot_approve_candidates(self):
        source = Source()
        source.news_flash = lambda: [news("昨天的快讯")]
        self.prepare(source=source)
        self.assertFalse(self.run_at(CLOSE)["report"]["candidates"])

    def test_first_visit_after_close_previews_next_day(self):
        data = self.run_at(CLOSE)
        self.assertEqual(data["report"]["day"],"2026-12-22")
        self.assertEqual(len(data["report"]["topics"]),2)

    def test_reject_questions_mismatches_and_false_orders(self):
        self.start()
        for patch_data in [dict(name="其他公司"), dict(published=MON+"T22:00"),
                           dict(quote="样本甲000111 请问全固态电芯A订单？"),
                           dict(quote="样本甲000111 混合固液电芯A取得订单"),
                           dict(quote="样本甲000111 全固态电芯A尚未获得订单"),
                           dict(topic="dc800",link="整流供电",route="800V",
                                quote="样本甲000111 汽车800V电芯A订单。数据中心其他项目中标。"),
                           dict(topic="dc800",link="整流供电",route="800V",
                                quote="样本甲000111 数据中心800V电芯A测试。其他项目中标。")]:
            with self.subTest(patch_data), self.assertRaises(ValueError):
                self.run_at(EVENING, "verify", dict(SAMPLE, **patch_data))

    def test_verified_stage_revision_preserves_archive(self):
        self.start()
        self.assertTrue(self.run_at(EVENING,"verify",SAMPLE)["result"])
        self.assertFalse(self.run_at(EVENING,"verify",SAMPLE)["result"])
        revised = dict(SAMPLE,stage="撤销", fact="客户终止项目",lower=None,upper=None)
        a = self.run_at(EVENING,"verify",revised)
        self.assertEqual(a["evidence"][0]["previous"],"订单披露")
        self.assertEqual(a["evidence"][0]["version"],2)
        self.assertTrue(a["report"]["topics"][0]["risks"])

    def test_complete_snapshot_independent_sources_and_prior_day_pool(self):
        source = Source()
        self.assertFalse(self.prepare(source=source)["report"]["candidates"])
        expected_checked = len({s["code"] for s in SAMPLES if s["code"] and s["published"] <= FRI[:10]}) + 1
        self.assertEqual(len(set(source.checked)), expected_checked)
        report = self.run_at(CLOSE,"freeze")["report"]
        m = report["topics"][0]["market"]
        solid_count = len({s["code"] for s in SAMPLES if s["topic"] == BATTERY and s["code"]
                           and s["published"] <= FRI[:10]
                           and s["stage"] not in ("关联待核", "撤销", "风险")})
        expected_mean = round((2 + (solid_count - 1) * 1) / solid_count, 4)
        self.assertEqual((m["size"],m["covered"],m["mean"],m["ex_leader"],m["industry"],m["index"]),
                         (solid_count,solid_count,expected_mean,1,3,-1))
        self.assertEqual(m["pool_mode"], "prior_day")
        self.assertIsNone(m["windows"]["5"]["mean"])
        self.assertNotIn("sz000111",[s["code"] for s in m["stocks"]])
        self.assertEqual(report["candidates"][0]["code"],"sz000111")
        self.assertIn("收盘后",report["candidates"][0]["reaction"])
        self.assertIn("9–11",report["preview"])

    def test_failure_scoped_to_topic(self):
        result=self.prepare(source=Source("sz300450"))
        self.assertNotIn("密钥",str(result["result"]))
        report=self.run_at(CLOSE)["report"]
        self.assertTrue(report["topics"][0]["gaps"])
        self.assertFalse(report["topics"][1]["gaps"])
        self.assertFalse(report["candidates"])

    def test_partial_snapshot_no_signal_no_partial_return(self):
        self.prepare("sz300450")
        a = self.run_at(CLOSE)["report"]
        solid_count = len({s["code"] for s in SAMPLES if s["topic"] == BATTERY and s["code"]
                           and s["published"] <= FRI[:10]
                           and s["stage"] not in ("关联待核", "撤销", "风险")})
        dc_count = len({s["code"] for s in SAMPLES if s["topic"] == POWER and s["code"]
                        and s["published"] <= FRI[:10]
                        and s["stage"] not in ("关联待核", "撤销", "风险")})
        self.assertIsNone(a["topics"][0]["market"]["mean"])
        self.assertEqual(a["topics"][0]["market"]["covered"], solid_count - 1)
        self.assertFalse(a["candidates"])
        self.assertEqual(a["topics"][1]["market"]["covered"], dc_count)
        self.put("snapshot/market.json",dict(date=MON,generated_at=MON+"T20:01"))
        self.assertEqual(self.run_at(CLOSE)["report"]["topics"][1]["market"]["covered"],0)

    def test_freeze_idempotence_and_recheck(self):
        self.prepare()
        frozen=self.run_at(CLOSE,"freeze")["report"]
        self.run_at(MON+"T21:00","collect",batch=[
            news("样本甲全固态电池项目取消", "risk", MON+"T20:05",code="sz000111")])
        self.put("snapshot/market.json",{})
        b=self.run_at(MON+"T21:10","freeze")
        self.assertEqual(frozen,b["report"])
        self.assertIn("撤销",b["recheck"][0]["state"])
        self.assertEqual(b["dates"],[MON])
        with archive(self.root,"a",time_cn(CLOSE)) as db:
            self.assertEqual(len(list(rows(db,"daily"))),1)

    def test_no_pre_cutoff_or_missing_calendar_freeze(self):
        self.prepare()
        with self.assertRaises(ValueError):
            self.run_at(EVENING,"freeze")
        self.put("calendar/holidays.json",{})
        with self.assertRaises(ValueError):
            self.run_at(CLOSE,"freeze")
        self.assertFalse(self.run_at(CLOSE)["report"]["candidates"])

    def test_cross_topic_merge_risk_priority_and_limits(self):
        def event(c,lo=9):
            return dict(code=c,blocked=[],lower=lo,upper=12)
        reports=[dict(name="甲",risks=[],analysis=[event("a"),event("b"),event("c"),event("d"),event("e")]),
                 dict(name="乙",risks=[dict(codes=["b"])],analysis=[event("a",10)])]
        result=merge_candidates(reports)
        self.assertEqual([i["code"] for i in result],["a","c","d"])
        self.assertEqual(result[0]["themes"],["甲","乙"])
        self.assertEqual(result[0]["lower"],10)

    def test_return_windows_do_not_skip_gaps(self):
        values=[dict(mean=1,index=0,industry=None)]*20
        self.assertEqual(compound(values)["20"]["mean"],22.019)
        self.assertIsNone(compound(values[:3]+[{}]+values[4:])["5"]["mean"])

    def test_zhongrong_mixed_auto_and_dc_scene_filter_and_verify(self):
        self.put("snapshot/stock_names.json", dict(items=[
            dict(code="sz000111", name="样本甲"),
            dict(code="sz300033", name="同花顺"),
            dict(code="sz301031", name="中熔电气"),
        ]))
        self.start()
        items = [
            news(
                "中熔电气：新能源汽车800V激励熔断器已批量供货，数据中心800V系列熔断器具备商业供货能力，目前处于客户导入阶段",
                "zr1", MON + "T17:00", code="sz301031",
                summary="&ensp;&ensp;同花顺金融研究中心12月23日讯，公司回复数据中心800V熔断器处于客户导入阶段。",
            ),
            news(
                "公司800V高压熔断器在新能源汽车已批量供货，在AI数据中心领域处于客户导入阶段",
                "zr2", MON + "T17:10", code="sz301031",
            ),
            news(
                "中熔电气：激励熔断器领域暂未看到其他竞争对手",
                "zr_auto", MON + "T17:20", code="sz301031",
                summary="800V新能源汽车业务的收入贡献显著高于其他应用。",
            ),
            news(
                "中熔电气出现1笔大宗交易",
                "zr_ths", MON + "T17:30", code="sz301031",
                summary="据同花顺数据中心统计，800V概念受关注，当日成交3.50万股。",
            ),
        ]
        res = self.run_at(EVENING, "collect", batch=items)
        hits = {p["url"].rsplit("/", 1)[-1]: p["hit"] for p in res["pending"]}
        self.assertEqual(hits, {"zr1": "数据中心电压线索", "zr2": "混合场景待核"})
        zr1 = next(p for p in res["pending"] if p["url"].endswith("/zr1"))
        self.assertNotIn("&ensp;", zr1["summary"])
        self.assertEqual(zr1["codes"], ["sz301031"])
        ok = dict(
            SAMPLE, topic="dc800", link="配电保护", product="800V熔断器",
            scene="数据中心直流供电", route="800V", stage="客户验证",
            quote="样本甲（000111）答复：汽车业务已批量供货，数据中心800V熔断器已进入客户导入阶段。",
            lower=None, upper=None,
        )
        self.assertTrue(self.run_at(EVENING, "verify", ok)["result"])
        bad = dict(ok, project="伪关联",
                   quote="样本甲（000111）答复：汽车800V熔断器已批量供货，数据中心业务仍在研究。")
        with self.assertRaises(ValueError):
            self.run_at(EVENING, "verify", bad)

    def test_expanded_provider_and_topic_search_cover_gac_and_out_of_pool(self):
        self.put("snapshot/stock_names.json", dict(items=[
            dict(code="sz000111", name="样本甲"),
            dict(code="sh601238", name="广汽集团"),
            dict(code="sh603050", name="科林电气"),
        ]))

        class RichSource(Source):
            FLASH_TAGS = {"a_share": 21103, "notice": 34843, "us": 21107}

            def __init__(self):
                super().__init__()
                self.flash_tags = []
                self.detail_seqs = []

            def news_flash(self, tag_id=21103, seq="0"):
                self.flash_tags.append(tag_id)
                if tag_id == 21103:
                    return [news("市场快讯", "flash_a", MON + "T18:00")]
                if tag_id == 21107:
                    return [news("海外AI数据中心加速导入800V直流供电", "flash_us", MON + "T18:05")]
                return []

            def news_topics(self, limit=10):
                return [dict(
                    title="固态电池设备招标提速",
                    summary="干法电极与温等静压成为全固态电池核心设备增量。",
                    url="https://example.org/topic1",
                    source_created_at=MON + " 17:30",
                    source="同花顺专题",
                )]

            def news_notices(self, code, limit=20):
                self.checked.append(code)
                if code == "sz002851":
                    return [dict(date=MON, title="投资者关系活动记录表",
                                 url="https://example.org/ir_mg", seq="9001", source="hithink")]
                return []

            def news_notice_detail(self, seq):
                self.detail_seqs.append(seq)
                return dict(summary="公司数据中心800V电源架已向海外客户送样并推进测试。")

            def news_stock_timeline(self, code, size=20):
                return []

        def fake_search(topic_list):
            return [
                news("广汽集团：已实现60Ah以上全固态软包电芯制备，量产仍需验证", "gac", "2026-12-20 22:54"),
                news("中电联：11月算力中心用电指数为276.7 同比增长22.3%", "elec", "2026-12-20 18:11"),
                news("直击科林电气投资者交流会：正开展800V HVDC与SST研发", "kelin", "2026-12-20 11:17",
                     summary="面向AI数据中心推进800V HVDC和固态变压器研发。"),
            ], []

        self.start()
        src = RichSource()
        res = self.run_at(EVENING, "collect", provider=src, web_search=fake_search)
        self.assertEqual(set(src.flash_tags), {21103, 34843, 21107})
        self.assertIn("9001", src.detail_seqs)
        by_topic = {}
        for p in res["pending"]:
            by_topic.setdefault(p["topic"], []).append(p)
        solid_titles = " ".join(p["title"] for p in by_topic.get(BATTERY, []))
        dc_titles = " ".join(p["title"] for p in by_topic.get(POWER, []))
        self.assertIn("广汽集团", solid_titles)
        self.assertIn("固态电池设备招标提速", solid_titles)
        self.assertIn("算力中心用电指数", dc_titles)
        self.assertIn("科林电气", dc_titles)
        self.assertIn("投资者关系活动记录表", dc_titles)
        self.assertIn("海外AI数据中心", dc_titles)
        kelin = next(p for p in by_topic[POWER] if "科林电气" in p["title"])
        self.assertEqual(kelin["codes"], ["sh603050"])
        self.assertNotIn("sh603050", {e["code"] for e in res["evidence"]})

    def test_premarket_intraday_date_logic_and_first_run_reference_view(self):
        # 2026-12-28 (周一) 08:45 盘前首次运行，最近收盘日是 2026-12-25 (周五)
        stocks = {}
        for e in SAMPLES:
            if e["code"]:
                stocks[e["code"]] = dict(
                    code=e["code"], name=e["name"], sector="测试行业", industry=0.5,
                    close=20.0, chg=9.99 if e["code"] == "sz002882" else 0.15,
                    chg5=3.0, chg20=2.0,
                )
        # 14:30 未收盘快照应被拒绝
        save_quotes(self.root, "2026-12-25", dict(
            date="2026-12-25", generated_at="2026-12-25T14:30:00+08:00",
            index=-0.68, index5=-2.20, index20=-3.94, stocks=stocks,
        ))
        pre_bad = self.run_at("2026-12-28T08:45")
        self.assertEqual(pre_bad["report"]["market_day"], "2026-12-25")
        self.assertIsNone(pre_bad["report"]["topics"][0]["market"]["mean"])

        # 2026-12-28 08:40 拉取的 12-25 收盘日线有效
        save_quotes(self.root, "2026-12-25", dict(
            date="2026-12-25", generated_at="2026-12-28T08:40:00+08:00",
            index=-0.68, index5=-2.20, index20=-3.94, stocks=stocks,
        ))
        items = [
            news("广汽集团：已实现60Ah以上全固态软包电芯制备", "gac_wk", "2026-12-27 22:54"),
            news("中熔电气：新能源汽车800V激励熔断器已批量供货，数据中心800V系列熔断器处于客户导入阶段",
                 "zr_prev", "2026-12-23 20:49", code="sz301031"),
        ]
        pre = self.run_at("2026-12-28T08:45", "collect", batch=items)
        rep = pre["report"]
        self.assertEqual(rep["day"], "2026-12-28")
        self.assertEqual(rep["session"], "盘前")
        self.assertEqual(rep["status"], "盘前预览")
        self.assertEqual(rep["market_day"], "2026-12-25")
        self.assertEqual(rep["next"], "2026-12-28")
        self.assertIn("今日开盘条件观察 · 2026-12-28", rep["preview"])
        self.assertNotIn("次日条件观察 · 2026-12-29", rep["preview"])
        self.assertIn("行情截至 2026-12-25 收盘", rep["preview"])
        # 首次运行展示当前名单参考回看，同时严格保留无前一日成分阻塞项
        solid_topic = rep["topics"][0]
        dc_topic = rep["topics"][1]
        self.assertEqual(solid_topic["market"]["pool_mode"], "initial_reference")
        self.assertIsNotNone(solid_topic["market"]["mean"])
        self.assertEqual(solid_topic["market"]["leader"], "金龙羽")
        self.assertEqual(solid_topic["market"]["ex_leader"], 0.15)
        self.assertIsNone(solid_topic["market"]["windows"]["5"]["mean"])
        self.assertEqual(solid_topic["market"]["ref_windows"]["5"]["mean"], 3.0)
        self.assertIn("无前一交易日已核实成分", solid_topic["gaps"])
        self.assertFalse(rep["candidates"])
        self.assertIn("按当前名单回看", rep["preview"])
        # 周末新闻在 news，首跑近一周回看在中熔电气 recent_news
        self.assertEqual(len(solid_topic["news"]), 1)
        self.assertEqual(len(dc_topic["recent_news"]), 1)
        self.assertIn("首跑回看", rep["preview"])
        with self.assertRaises(ValueError):
            self.run_at("2026-12-28T08:45", "freeze")

        # 2026-12-28 10:45 盘中：仍取 12-25 收盘，观察目标转为次日 12-29
        intra = self.run_at("2026-12-28T10:45")["report"]
        self.assertEqual(intra["session"], "盘中")
        self.assertEqual(intra["status"], "盘中预览")
        self.assertEqual(intra["market_day"], "2026-12-25")
        self.assertEqual(intra["next"], "2026-12-29")
        self.assertIn("待 2026-12-28 收盘及 20:00 截止后确认", intra["preview"])

    def test_api_never_accepts_owner_or_send_action(self):
        request=SimpleNamespace(state=SimpleNamespace(user=None),app=SimpleNamespace(state=SimpleNamespace()))
        with patch.object(api,"DATA_PATH",self.root), patch.dict(os.environ,STORAGE_READ="db"):
            self.assertEqual(api.overview(request).status_code,401)
            request.state.user={"owner":"alpha"}
            self.assertEqual(api.update("send",request,{}).status_code,404)
            self.assertEqual(api.update("collect",request,{"owner":"beta"}).status_code,200)
            self.assertTrue(json.loads(api.overview(request).body)["started"])
            request.state.user={"owner":"beta"}
            self.assertFalse(json.loads(api.overview(request).body)["started"])
            self.assertFalse((self.root/"astock.db").exists())
            self.assertEqual({p.name for p in self.root.iterdir()},{"snapshot","calendar","industry_watch"})

    def test_api_live_sync_requires_auth_and_prevents_concurrent_runs(self):
        request = SimpleNamespace(state=SimpleNamespace(user=None), app=SimpleNamespace(state=SimpleNamespace()))
        with patch.object(api, "DATA_PATH", self.root), patch.dict(os.environ, STORAGE_READ="db"):
            self.assertEqual(api.update("sync", request, {}).status_code, 401)
            request.state.user = {"owner": "alpha"}
            lock = api._owner_lock("user:alpha")
            lock.acquire()
            try:
                self.assertEqual(api.update("sync", request, {}).status_code, 409)
            finally:
                lock.release()
            src = Source()
            fake_search = lambda _topics: ([news("广汽集团：全固态电池中试进展", "sync1", "2026-12-20 18:00")], [])
            with patch.object(api, "_live_sync_options",
                              return_value=dict(provider=src, web_search=fake_search, fetch_quotes=False)):
                resp = api.update("sync", request, {"owner": "beta"})
            self.assertEqual(resp.status_code, 200)
            body = json.loads(resp.body)
            self.assertTrue(body["started"])
            self.assertGreaterEqual(body["result"]["solid"]["accepted"], 1)
            request.state.user = {"owner": "beta"}
            self.assertFalse(json.loads(api.overview(request).body)["started"])
            self.assertFalse((self.root / "astock.db").exists())


if __name__ == "__main__":
    unittest.main()
