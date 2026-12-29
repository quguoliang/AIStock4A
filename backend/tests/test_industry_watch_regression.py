"""独立临时档案，覆盖连续归档、旧版升级、行情并发及真实误筛的最小用例。"""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from industry_watch.archive import archive, append, project, stamp, time_cn
from industry_watch.catalog import SAMPLES, defaults
from industry_watch.collect import match
from industry_watch.market import fetch_closed_quotes, quotes, save_quotes
from industry_watch.service import board


DAY = "2026-12-25"
DATES = [(date(2026, 11, 23) + timedelta(days=i)).isoformat() for i in range(33) if i % 7 < 5]


def snapshot(day, change, when="15:05", codes=None):
    if codes is None:
        codes = {e["code"] for e in SAMPLES if e["code"]}
    return dict(date=day, generated_at=day + "T" + when, index=change,
                stocks={code: dict(close=20, chg=change, name=code) for code in codes})


def article(title, seq, code="", summary=""):
    return dict(title=title, time=f"{DAY}T16:{seq:02d}", source="测试", code=code,
                url=f"https://example.org/{seq}", summary=summary)


class Regression(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "calendar").mkdir()
        (self.root / "calendar/holidays.json").write_text(json.dumps(
            dict(coverage=["2026-01-01", "2027-12-31"], holidays=[])))
        guard = patch("socket.socket.connect", side_effect=AssertionError("仅离线测试"))
        guard.start()
        self.addCleanup(guard.stop)

    def at(self, when, action="read", **kw):
        return board(self.root, "test", action, now=time_cn(when), **kw)

    def frozen(self, day, change):
        save_quotes(self.root, day, snapshot(day, change))
        return self.at(day + "T20:05", "freeze")["report"]["topics"][0]["market"]

    def test_friday_is_counted_once_even_on_monday_morning(self):
        self.at("2026-11-20T18:00", "collect", batch=[])
        for day in DATES:
            last = self.frozen(day, 5 if day == DAY else 0)
        for clock in ("2026-12-27T13:00", "2026-12-28T08:40", "2026-12-28T10:00"):
            m = self.at(clock)["report"]["topics"][0]["market"]
            for n in ("5", "20"):
                self.assertEqual(m["windows"][n]["mean"], 5)
                self.assertEqual(m["windows"][n]["index"], 5)
            self.assertEqual(m["windows"], last["windows"])

    def test_first_reference_is_not_formal_history(self):
        self.at(DATES[0] + "T16:00", "collect", batch=[])
        for i, day in enumerate(DATES[:21]):
            m = self.frozen(day, 1)
            for n in (5, 20):
                win = m["windows"][str(n)]
                if i < n:
                    self.assertIsNone(win["mean"])
                    self.assertIsNone(win["index"])
                else:
                    self.assertAlmostEqual(win["mean"], (1.01 ** n - 1) * 100, places=3)

    def test_repeated_collect_upgrades_existing_archive_before_first_pull(self):
        with patch("industry_watch.archive.SAMPLES", SAMPLES[:2]):
            self.at(DAY + "T17:00", "collect", batch=[])
        old = self.at(DAY + "T20:01", "freeze")["report"]
        queried = []
        def pull(provider, codes, **kwargs):
            queried.extend(codes)
            return [], []
        with patch("industry_watch.service.pull", pull):
            doc = self.at("2026-12-28T08:00", "collect", provider=object())
        self.assertEqual(set(queried), {e["code"] for e in SAMPLES if e["code"]})
        again = self.at("2026-12-28T09:00", "collect", batch=[])
        self.assertEqual(doc["evidence"], again["evidence"])
        self.assertEqual(old, self.at("2026-12-28T11:00", data={"day": DAY})["report"])
        self.assertTrue(all(e["seen"].startswith("2026-12-28") for e in doc["evidence"][0:-2]))

    def test_upgrade_keeps_preferences_and_manual_override(self):
        old = defaults()
        old["solid"].pop("search_queries")
        old["solid"].update(pins=["sz000111"], ignored=["sz002460"], keywords=["自选关键词"])
        old["dc800"].update(active=False)
        item = next(e for e in SAMPLES if e["code"] == "sz300750")
        now = time_cn("2026-12-21T15:20")
        with patch("industry_watch.archive.defaults", return_value=old), patch(
                "industry_watch.archive.SAMPLES", [dict(item, stage="中试")]):
            with archive(self.root, "test", now, write=True) as db:
                append(db, "evidence", project(item), now,
                       dict(item, kind="review", stage="撤销", fact="人工复核", version=2))
        doc = self.at("2026-12-28T08:00", "collect", batch=[])
        self.assertEqual(doc["topics"][0]["keywords"], ["自选关键词"])
        self.assertEqual(doc["topics"][0]["created"], stamp(now))
        self.assertNotIn("sz002460", doc["result"]["solid"]["codes"])
        self.assertIn("sz000111", doc["result"]["solid"]["codes"])
        self.assertNotIn("dc800", doc["result"])
        self.assertEqual([e["stage"] for e in doc["evidence"] if e["code"] == "sz300750"], ["撤销", "中试"])
        self.assertNotIn("sz300750", {e["code"] for e in doc["report"]["topics"][0]["market"]["stocks"]})

    def test_multi_writer_legacy_and_cutoff(self):
        folder = self.root / "industry_watch/quotes"
        folder.mkdir(parents=True)
        legacy = snapshot(DAY, 1, codes=["sz000111"])
        (folder / (DAY + ".json")).write_text(json.dumps(legacy))
        codes = [f"sz00000{i}" for i in range(8)]
        def write(code):
            save_quotes(self.root, DAY, snapshot(DAY, 2, "18:00", [code]))
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(write, codes))
        save_quotes(self.root, DAY, snapshot(DAY, 3, "20:01", [codes[0]]))
        for when, expected in [("20:00", 2), ("20:03", 3)]:
            rows = quotes(self.root, set(codes + ["sz000111"]), DAY, "2026-12-24",
                          time_cn(DAY + "T" + when))["stocks"]
            self.assertEqual(len(rows), 9)
            self.assertEqual(rows[codes[0]]["chg"], expected)
            self.assertEqual(rows["sz000111"]["chg"], 1)

    def test_do_not_shift_close_when_a_session_is_missing(self):
        bars = [dict(date=day, close=10+i) for i, day in enumerate(DATES)]
        class Fake:
            def stock_bars_batch(self, *a, **kw):
                return dict(sh000300=bars, sz000111=bars[:-2]+bars[-1:],
                            sz000222=bars[:-6]+bars[-5:], sz000333=bars)
        data = fetch_closed_quotes(Fake(), ["sz000111", "sz000222", "sz000333"],
                                   DAY, self.root, time_cn(DAY+"T17:00"))
        self.assertNotIn("sz000111", data["stocks"])
        self.assertIsNone(data["stocks"]["sz000222"]["chg5"])
        self.assertIsNotNone(data["stocks"]["sz000333"]["chg20"])

    def test_context_and_preview_prioritize_material_updates(self):
        t = dict(defaults()["solid"], key="solid")
        self.assertFalse(match(t, "低成本中型固液混合火箭试车", False))
        self.assertTrue(match(t, "车企验证固液混合电芯", False))
        items = [article(f"龙蟠科技固态电池概念盘中涨超{i}%", i, "sh603906") for i in range(3, 10)]
        items += [article("广汽集团：60Ah全固态电芯连续制备", 1, "sh601238"),
                  article("广汽集团：已实现60Ah全固态电芯连续制备", 2, "sh601238"),
                  article("中熔电气：汽车800V已批量交付，数据中心800V仍在客户导入", 3, "sz301031"),
                  article("固液混合火箭试车", 11)]
        doc = self.at("2026-12-28T09:00", "collect", batch=items)
        self.assertFalse(any("火箭" in p["title"] for p in doc["pending"]))
        preview = doc["report"]["preview"]
        self.assertEqual(preview.count("广汽集团"), 1)
        self.assertEqual(preview.count("龙蟠科技"), 1)
        self.assertIn("中熔电气", preview)
        self.assertFalse(doc["report"]["candidates"])

    def test_questions_and_no_sale_pledges_are_not_confirmed_risks(self):
        batch = [
            article("科林电气：董事承诺未来六个月不减持股份", 1, "sh603050",
                    "承诺六个月内不以任何方式减持所持股份。"),
            article("广汽集团：全固态电芯仍在中试", 2, "sh601238",
                    "有投资者提问，是否尚未实现量产？公司回答表示，目前处于中试阶段。"),
            article("科林电气：董事减持计划", 3, "sh603050"),
            article("科林电气：违反不减持承诺", 4, "sh603050"),
        ]
        doc = self.at("2026-12-28T09:00", "collect", batch=batch)
        risks = {e["title"] for e in doc["pending"] if e["risk"]}
        self.assertEqual(risks, {batch[2]["title"], batch[3]["title"]})
        self.assertNotIn("是否尚未", doc["report"]["preview"])
        self.assertIn("目前处于中试阶段", doc["report"]["preview"])

    def test_financing_headline_needs_a_matching_issuer_or_theme(self):
        batch = [article("甲公司完成新一轮融资", 1, summary="乙公司展示数据中心800V直流电源。"),
                 article("丙公司完成新一轮融资", 2, summary="丙公司研发数据中心800V直流电源。")]
        result = self.at("2026-12-28T09:00", "collect", batch=batch)
        self.assertEqual([e["title"] for e in result["pending"]], [batch[1]["title"]])
