"""擒龙验证与断板跟踪。所有行情、缓存和交易日历均隔离。"""
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from engines import dragon, dragon_tracking as track, regwatch
from jobs import backfill_dragon_score_items, dragon_daily, dragon_review


CODE = "sh600001"
POOL = "2026-12-11"  # 周五
DAY = "2026-12-14"   # 周一


class DragonTests(unittest.TestCase):
    def enter_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.root = root
        self.enter_patch(patch.dict(os.environ, ASTOCK_CALENDAR=str(root / "calendar.json")))
        self.enter_patch(patch.multiple(dragon, DRAGON_DIR=root / "dragon", DATA_DIR=str(root),
                                         SENTIMENT_FILE=root / "sentiment.json"))
        self.enter_patch(patch.multiple(regwatch, CACHE=root / "k.json",
                                         _MEM={"mtime": None, "data": {}}))
        self.snapshots = self.enter_patch(patch("datasource.tencent.TencentSource.snapshots",
                                                 return_value={}))
        self.fetch = self.enter_patch(patch("datasource.tencent.TencentSource.fetch_kline",
                                             side_effect=AssertionError("unexpected network")))
        self.enter_patch(patch("datasource.hithink.available", return_value=False))
        self.enter_patch(patch.object(regwatch, "annotate"))
        self.enter_patch(patch("datasource.evidence.fund_flow", return_value={}))
        self.enter_patch(patch("datasource.evidence.dragon_tiger", return_value={}))
        self.zt = self.enter_patch(patch("datasource.evidence.zt_pool", return_value={}))

    def save(self, kind, day, **data):
        dragon._dump(dragon._path(kind, day), data)

    def test_height_breadth_and_verification_day(self):
        items = [dict(code=c, lbc=h, hybk="旧题材", quote=dict(turnover=12, quote_date=POOL))
                 for c, h in zip("abcdef", [1, 2, 1, 1, 1, 3])]
        items[-1]["hybk"] = "甲"
        self.save("pool", POOL, items=items)
        self.zt.return_value = {
            "a": dict(lbc=2, hybk="甲"), "b": dict(lbc=3, hybk="甲"),
            "c": dict(lbc=2, hybk="乙"), "d": dict(lbc=2, hybk="丙"),
            "e": dict(lbc=2, hybk="丙"),
        }
        self.snapshots.return_value = {
            "a": dict(price=10, turnover=5, quote_date=DAY),
            "b": dict(price=11, turnover=6, quote_date=POOL),
        }
        dragon._dump(self.root / "cache/sectorflow_rank.json",
                     dict(saved_at=DAY + " 15:20:00", rows=[dict(name="甲", main=1e8)]))
        dragon._dump(dragon.SENTIMENT_FILE, dict(date=POOL, up=1, down=10, limit_up=1))
        v = dragon.verify_day(POOL, DAY)
        rows = {r["code"]: r for r in v["items"]}
        self.assertEqual(v["confirm_min"], 65)
        self.assertEqual(v["sentiment"]["regime"], "unknown")
        self.assertEqual([rows[c]["score_detail"]["height"] for c in "abcdef"],
                         [13, 21, 16, 16, 16, 18])
        self.assertEqual(rows["a"]["metrics"]["theme_height"], 3)
        self.assertEqual(rows["a"]["metrics"]["theme_limits"], 2)
        self.assertEqual(rows["a"]["metrics"]["sector_main_net"], 1e8)
        self.assertEqual(rows["a"]["metrics"]["turnover"], 5)
        rebuilt = backfill_dragon_score_items._rebuild(rows["a"], {"items": items}, [], True)
        self.assertEqual(rebuilt["parts"], rows["a"]["score_detail"])
        self.assertIsNone(rows["b"]["metrics"]["turnover"])
        self.assertEqual(dragon._sector_rank(POOL), [])
        self.assertEqual(rows["f"]["status"], "retired")
        for r in rows.values():
            self.assertEqual(r["score"], sum(r["score_detail"].values()))
        dragon._dump(dragon.SENTIMENT_FILE, dict(date=DAY, up=1, down=10, limit_up=1))
        ice = dragon.verify_day(POOL, DAY)
        self.assertEqual(ice["counts"]["observe"], 6)
        self.zt.return_value = {}
        with self.assertRaises(ValueError):
            dragon.verify_day(POOL, DAY)
        self.assertEqual(dragon.load_verdict(POOL), ice)

    def test_close_only_uses_available_quote_and_prior_four_sessions(self):
        self.save("pool", POOL, items=[dict(code=CODE, lbc=1)])
        self.save("pool", DAY, items=[dict(code="wrong")])
        days = track._dates(POOL, 4)
        history = dict(d=days + [DAY], c=[10] * 4 + [99])
        regwatch._save_cache({CODE: history})
        snap = dict(price=9.98, prev=10, high=10.2, vol_ratio=.8, volume=500,
                    quote_time="20261214144512", quote_date=DAY)
        self.snapshots.return_value = {CODE: snap}
        out = dragon.intraday_check("close", DAY)
        self.assertEqual(out["pool_date"], POOL)
        r = out["items"][0]
        self.assertTrue(r["dip"]["hit"])
        self.assertEqual(r["dip"]["ma5"], 9.996)
        self.assertEqual(r["volume"], 500)
        self.fetch.assert_not_called()
        self.snapshots.return_value = {CODE: dict(snap, quote_time="20261214150131")}
        self.assertEqual(dragon.intraday_check("close", DAY), out)
        prior = days[::-1]
        for change in [dict(vol_ratio=1), dict(vol_ratio=0), dict(price=10), dict(price=9.8),
                       dict(price=10.01), dict(quote_time="20261214144459"), dict(prev=10.05),
                       dict(vol_ratio=float("nan")), dict(quote_date=POOL)]:
            with self.subTest(change=change):
                self.assertFalse(dragon._dip_check(dict(snap, **change), history, DAY, prior)["hit"])
        self.assertFalse(dragon._dip_check(snap, dict(d=days[1:], c=[10]*3), DAY, prior)["hit"])
        for s in [{}, dict(snap, high=0), dict(snap, quote_date=POOL)]:
            self.snapshots.return_value = {CODE: s}
            row = dragon.intraday_check("mid", DAY)["items"][0]
            self.assertEqual(row["state"], "unknown")
            self.assertIsNone(row["dip"])

    def test_rebound_and_intraday_match_pool_and_trade_dates(self):
        prev = "2026-12-10"
        self.save("pool", POOL, items=[])
        self.save("pool", "2026-12-16", items=[])
        self.save("verdict", POOL, pool_date=POOL, verified_on=DAY,
                  items=[dict(code=CODE, status="confirmed", advanced=True, score=70)])
        self.save("intraday", DAY, slots=dict(mid=dict(pool_date=prev, trade_date=DAY),
                  open=dict(pool_date=POOL, trade_date=DAY), close=dict(pool_date=POOL, trade_date=POOL)))
        for date, expected in [(POOL, True), (prev, False)]:
            self.save("verdict", prev, pool_date=prev, verified_on=date,
                      items=[dict(code=CODE, status="retired", advanced=False, score=55)])
            d = dragon.current(POOL)
            self.assertEqual(list(d["intraday"]), ["open"])
            self.assertTrue(d["historical"])
            self.assertIs(d["confirmed"][0]["rebound"], expected)
            cell = dragon.evolution()["stocks"][0]["cells"][POOL]
            self.assertEqual(cell["status"], "rebound" if expected else "confirmed")
        self.snapshots.assert_not_called()
        self.assertNotIn("rebound", dragon.load_verdict(POOL)["items"][0])

    def test_legacy_bar_cache_upgrades_only_when_requested(self):
        old = dict(d=[DAY], c=[10.0])
        regwatch._save_cache({CODE: old})
        self.assertEqual(regwatch.ensure_bars([CODE], DAY)[CODE], old)
        regwatch.ensure_bars([CODE], DAY, allow_fetch=False, require_ohlcv=True)
        self.fetch.assert_not_called()
        self.fetch.side_effect = None
        bar = dict(date=DAY, open=9.9, close=10, high=11, low=9, volume=120)
        self.fetch.return_value = {CODE: [bar]}
        node = regwatch.ensure_bars([CODE], DAY, require_ohlcv=True)[CODE]
        self.assertEqual(track._bars(node, [DAY])[0]["v"], 120)
        self.fetch.return_value = {CODE: [dict(bar, date=POOL)]}
        self.assertEqual(regwatch.ensure_bars([CODE], "2026-12-15")[CODE], node)

    @staticmethod
    def bars(days, volume=60):
        # 首板前高 10，首板收盘 10.5，次日起三日守稳，未来五天单独计价。
        close = [9.8] * (len(days) - 9) + [10.5, 10.08, 10.1, 10.18, 10, 10.1, 10.2, 10.3, 10.5]
        return dict(d=days, c=close, o=close.copy(), h=[max(10, x) for x in close],
                    l=[min(9.98, x) for x in close],
                    v=[100] * (len(days) - 8) + [volume] * 3 + [99999] * 5)

    def test_three_sessions_frozen_samples_and_forward_only_outcomes(self):
        days = track._dates("2026-12-18", 40)
        start, d1, d2, d3 = days[-9:-5]
        base = dict(code=CODE, status="observe", prev_lbc=1, now_lbc=0, advanced=False,
                    on_limit=False, score=59)
        rows = [base, dict(base, code="control"), dict(base, code="multi", prev_lbc=3),
                dict(base, code="missing"), dict(base, code="advanced", advanced=True),
                dict(base, code="unsealed", prev_lbc=0), dict(base, code="sealed", on_limit=True)]
        self.save("verdict", start, pool_date=start, verified_on=d1, items=rows,
                  sentiment=dict(regime="ice", ice=True))
        cache = {CODE: self.bars(days), "control": self.bars(days, 110),
                 "multi": self.bars(days), "missing": self.bars(days)}
        cache["missing"]["d"] = [x if x != d1 else "gap" for x in days]
        regwatch._save_cache(cache)
        for age, date in enumerate([d1, d2, d3], 1):
            data = track.build(date, allow_fetch=False)
            by_code = {r["code"]: r for r in data["items"]}
            self.assertEqual(set(by_code), set(cache))
            r = by_code[CODE]
            self.assertEqual(r["day"], age)
            self.assertEqual(r["phase"], "断板守住平台" if age == 1 else "缩量回踩")
            self.assertTrue(r["reclaimed"])
            self.assertTrue(r["backfilled"])
            self.assertEqual(r["bars"][-1]["date"], date)
            self.assertEqual(r["volume_ratio"], .6)
            self.assertIs(r["sample"], True if age == 3 else None)
            self.assertIs(by_code["control"]["sample"], False if age == 3 else None)
            self.assertIsNone(by_code["multi"]["sample"])
            self.assertNotIn("platform", by_code["multi"])
            self.assertEqual(by_code["missing"]["phase"], "数据不足")
            self.assertTrue(r["ice"])
        cache[CODE]["v"][-8] = 999
        cache["missing"] = self.bars(days)
        again = track.build(d3, allow_fetch=False)["items"]
        self.assertEqual(len(again), 4)
        self.assertEqual(next(x for x in again if x["code"] == CODE), r)
        self.assertTrue(next(x for x in again if x["code"] == "missing")["sample"])
        self.assertFalse(track.build(days[-2], allow_fetch=False)["outcomes"])
        settled = track.build(days[-1], allow_fetch=False)
        self.assertFalse(settled["items"])
        self.assertEqual(len(settled["outcomes"]), 3)
        for outcome in settled["outcomes"]:
            self.assertEqual(outcome["net_pct"], 4.8)
            self.assertEqual(outcome["low_pct"], -0.2)
            self.assertTrue(outcome["backfilled"])
            self.assertEqual(outcome["signal_date"], d3)
        cache[CODE]["c"][-1] = 1
        self.assertEqual(track.build(days[-1], allow_fetch=False)["outcomes"], settled["outcomes"])
        view = track.summary(d3)
        self.assertNotIn("outcomes", view)
        for row in view["items"]:
            self.assertNotIn("bars", row)
            self.assertNotIn("sample", row)
            self.assertEqual([x["date"] for x in row["trail"]], [d1, d2, d3])
        self.fetch.assert_not_called()

    def test_outcome_excludes_unpriced_or_limit_days(self):
        days = track._dates("2026-12-18", 40)
        item = dict(code=CODE, pool_date=days[-9], sample=False, score=45, regime="normal")
        for issue in ["open_limit", "exit_limit", "missing"]:
            node = self.bars(days)
            if issue == "open_limit":
                node["o"][-5] = node["h"][-5] = 11.20
            elif issue == "exit_limit":
                node["c"][-1] = node["l"][-1] = 9.27
            else:
                node["v"][-2] = 0
            outcome = track._outcome(item, node, days[-6:])
            self.assertIsNone(outcome["net_pct"])
            self.assertEqual(outcome["state"], issue)

    def test_preclose_daily_cache_is_ineligible_and_can_be_refreshed(self):
        days = track._dates(DAY, 40)
        node = dict(self.bars(days), at=DAY + " 14:50")
        regwatch._save_cache({CODE: node})
        self.assertFalse(track._bars(node, days))
        regwatch.ensure_bars([CODE], DAY, require_ohlcv=True)
        self.fetch.assert_called_once()
        self.assertFalse(track._bars(node, days))
        node["at"] = DAY + " 15:45"
        self.assertEqual(len(track._bars(node, days)), 40)

    def test_on_time_capture_and_repeated_code_keep_separate_episodes(self):
        days = track._dates("2026-12-18", 40)
        first, second, d3 = days[-9], days[-7], days[-6]
        item = dict(code=CODE, status="retired", prev_lbc=1, now_lbc=0,
                    on_limit=False, advanced=False, score=52)
        for pool, date in [(first, days[-8]), (second, d3)]:
            self.save("verdict", pool, pool_date=pool, verified_on=date, items=[item],
                      score_version=2, sentiment={"regime": "normal"},
                      pool_built_at=pool + " 15:48:00", built_at=date + " 15:46:00")
        regwatch._save_cache({CODE: self.bars(days)})
        with patch.object(track, "datetime") as clock:
            clock.now.return_value = datetime.fromisoformat(d3 + "T15:50:00+08:00")
            data = track.build(d3, allow_fetch=False)
        self.assertEqual({(r["pool_date"], r["day"]) for r in data["items"]},
                         {(first, 3), (second, 1)})
        self.assertTrue(all(not x["backfilled"] for x in data["items"]))
        result = track.build(days[-1], allow_fetch=False)
        self.assertEqual(len(result["outcomes"]), 1)
        self.assertEqual(dragon_review.review()["缩量回踩"]["计价状态"], {"priced": 1})

    def test_job_does_not_freeze_before_close_and_does_not_require_a_new_pool(self):
        with (patch.object(dragon_daily, "datetime") as clock,
              patch.object(dragon_daily, "latest_known_trade_date", return_value=DAY),
              patch("builtins.print"), patch.object(track, "build", return_value={"items": [], "outcomes": []}) as build):
            clock.now.return_value = datetime(2026, 12, 14, 14, 45)
            dragon_daily.main(["--date", DAY, "--skip-pool"])
            build.assert_not_called()
            clock.now.return_value = datetime(2026, 12, 14, 15, 45)
            dragon_daily.main(["--date", DAY, "--skip-pool"])
            build.assert_called_once_with(DAY)

    def test_review_matches_scores_and_weights_dates_not_row_counts(self):
        def priced(hit, value, **kwargs):
            return dict(dict(signal_date=DAY, sample=hit, score=55, regime="normal",
                             score_version=2, limit=.1, state="priced", backfilled=False,
                             net_pct=value), **kwargs)
        outcomes = [priced(True, 3), priced(True, 5), priced(False, 1),
                    priced(False, 33, score=56), priced(False, 33, limit=.2),
                    priced(False, 33, backfilled=True), priced(True, None, state="missing")]
        self.save("tracking", "2026-12-21", version=1, cost_pct=.2, outcomes=outcomes)
        self.save("tracking", "2026-12-22", version=1, cost_pct=.2, outcomes=[
            priced(True, -1, signal_date="2026-12-15"), priced(False, 0, signal_date="2026-12-15")])
        report = dragon_review.review()
        self.assertEqual(report["可配对的观察日数"], 2)
        self.assertEqual(report["配对命中数"], 3)
        self.assertEqual(report["配对日等权差_百分点"], 1.0)
        self.assertEqual(report["排除补录数"], 1)
        self.assertEqual(report["缩量回踩"]["计价状态"], {"priced": 3, "missing": 1})


if __name__ == "__main__":
    unittest.main()
