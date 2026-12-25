"""上游选择性同步的回归用例。只读写临时目录，不依赖外部行情或真实密钥。"""
import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import autotrade
import config_api
import data_paths
import pnl
import stops
from datasource import hithink, shenwan, tushare
from jobs import fetch_news, fetch_sector_klines as sector

DAY = "2026-12-18"
CODE = "sh600001"


class Sync(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enter(patch.multiple(pnl, DIR=tmp.name, REALIZED_PATH=tmp.name + "/ledger.json",
                                  HISTORY_PATH=tmp.name + "/history.json"))

    def enter(self, ctx):
        self.addCleanup(ctx.stop)
        return ctx.start()

    def sale(self, **kw):
        return pnl.record_realized(CODE, "样本", 14.88, 14, 500, date=DAY, group="分组", **kw)

    def test_sold_only(self):
        self.sale(prev_close=14.56)
        s = pnl.summarize([], DAY)
        self.assertEqual((s["day_pnl"], s["day_pct"], s["day_base"]), (160, 2.2, 7280))
        self.assertEqual((s["covered"], s["market_value"], s["all_total"]), (0, 0, 440))
        self.assertEqual(s["groups"][0]["day_pct"], 2.2)
        self.assertEqual(pnl.summarize([], "2026-12-21")["day_pnl"], 0)
        rec = pnl.record([], DAY)
        self.assertTrue(rec["items"][0]["sold"])
        self.assertEqual(pnl.stats()["monthly"][0]["pnl"], 160)
        self.assertEqual(pnl.calendar("2026-12")["month_pnl"], 160)

    def test_reentry_and_legacy(self):
        self.assertIsNone(self.sale()["day_pnl"])
        self.sale(buy_date=DAY, prev_close=14.56)
        s = pnl.summarize([dict(code=CODE, price=12, prev_close=11, cost=13, quantity=100,
                                added_at=DAY, group="分组")], DAY)
        self.assertEqual((s["day_pnl"], s["day_base"], s["day_pct"]), (340, 8300, 4.1))
        self.assertEqual(s["groups"][0]["day_pnl"], 340)

    def test_auto_realized(self):
        self.enter(patch.object(autotrade, "SNAP", str(self.root)))
        meta = dict(batch_id="test", date=DAY)
        (self.root/"market.json").write_text(json.dumps(meta))
        row = dict(code=CODE, price=14.88, prev_close=14.56, as_of=DAY, batch_id="test")
        (self.root/"holdings.json").write_text(json.dumps([row]))
        self.enter(patch.object(autotrade.store, "load", return_value=[
            dict(code=CODE, cost=14, quantity=500, added_at="2026-12-15")]))
        self.enter(patch.object(autotrade.store, "remove"))
        priced = autotrade._holdings_with_price()[0][0]
        autotrade._close_position(priced, DAY, "test", {})
        self.assertEqual(pnl.load_realized()[0]["day_pnl"], 160)

    def test_stop_source(self):
        self.enter(patch.object(stops, "_load_json", return_value={}))
        self.enter(patch("integrity.read", return_value={"date": DAY}))
        self.enter(patch.object(stops, "_chart", return_value={"dates": [DAY]}))
        self.enter(patch.object(stops, "compute_one", return_value=dict(
            stop=9, close=10, rule="test", status="ok")))
        self.assertIn(CODE, stops.recompute(holdings=[dict(code=CODE)], save=False)["items"])
        self.assertFalse(stops.recompute(holdings=[], save=False)["items"])

    def test_secret_save_and_clear(self):
        folder = self.root / ".secrets"
        h, t = str(folder / "hithink.json"), str(folder / "tushare.json")
        self.enter(patch.multiple(config_api, HITHINK_FILE=h, TUSHARE_FILE=t,
                                  LLM_FILE=str(folder/"llm.json"), SEARCH_FILE=str(folder/"search.json")))
        self.enter(patch.object(config_api, "_check_local"))
        self.enter(patch.object(config_api.ops_config, "write_snapshot"))
        self.enter(patch.object(hithink, "SECRET_FILE", h))
        self.enter(patch.object(data_paths, "DATA_DIR", str(self.root)))
        self.enter(patch.dict(os.environ, HITHINK_FINANCE_API_KEY="oldH", TUSHARE_TOKEN="oldT"))
        key = "test-secret-1234567890"
        config_api.save(None, {"tushare": {"token": key}, "hithink": {"api_key": key}})
        self.assertNotIn(key, str(config_api._state()))
        self.assertEqual((hithink._api_key(), tushare._token()), (key, key))
        self.assertEqual(Path(t).stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(list(folder.iterdir())), 2)
        config_api.save(None, {"clear": ["tushare.token", "hithink.api_key"]})
        self.assertEqual((hithink._api_key(), tushare._token()), ("oldH", "oldT"))

    def test_sector_alignment(self):
        days = [(date.fromisoformat(DAY)-timedelta(days=i)).isoformat() for i in reversed(range(280))]
        bars = [dict(date=d, open=100, high=100, low=100, close=100) for d in days]
        self.assertEqual(sector.checked_merge(bars[:-1], bars[-1:], days), bars)
        self.assertIsNone(sector.checked_merge(bars[:-3], bars[-1:], days))
        self.assertIsNone(sector.checked_merge([], bars[:-1], days))
        bad = dict(bars[-2], open=50, high=50, low=50, close=50)
        self.assertIsNone(sector.checked_merge(bars, [bad, bars[-1]], days))
        rows = [dict(b, trade_date=b["date"].replace("-", ""), ts_code="801039.SI",
                     vol=20, amount=50) for b in bars]
        self.enter(patch.object(tushare, "available", return_value=True))
        self.enter(patch.object(tushare, "call", return_value=rows))
        self.assertFalse(tushare.sector_index_bars("BK1000"))
        shenwan.refresh_history(self.root, {"pt01801039": "样本"}, days)
        self.assertEqual(shenwan.cached(self.root, "pt01801039", days)[-1]["amount"], 500000)
        for r in rows:
            r["ts_code"] = "BK1000.DC"
        self.assertEqual(tushare.sector_index_bars("BK1000")[-1]["volume"], .2)

    def test_topics(self):
        self.enter(patch.object(hithink, "available", return_value=True))
        flash = dict(title="行业快讯", time=DAY, url="https://example.org/test")
        self.enter(patch.object(hithink, "news_flash", return_value=[flash]))
        topic = dict(name="行业专题", link_url=flash["url"], source_created_at=DAY)
        mock = self.enter(patch.object(hithink, "news_topics", return_value=[topic]))
        got = fetch_news._hithink_flash("行业", 10, "同花顺")
        self.assertEqual([x["title"] for x in got], ["行业专题"])
        mock.side_effect = TimeoutError
        self.assertEqual(len(fetch_news._hithink_flash("行业", 10, "同花顺")), 1)

    def test_db_stop_recompute_and_sync(self):
        import storage_runtime
        from db import SqliteRepository, bridge
        cfg = storage_runtime.config_for_test(path=":memory:", read_from="db", backend="sqlite")
        repo = SqliteRepository(cfg)
        self.addCleanup(repo.close)
        self.enter(patch.object(stops, "OUT_PATH", str(self.root / "portfolio" / "stops.json")))
        self.enter(patch.object(stops, "STORE_PATH", str(self.root / "absent.json")))
        self.enter(patch("integrity.read", return_value={"date": DAY}))
        self.enter(patch.object(stops, "_chart", return_value={"dates": [DAY]}))
        self.enter(patch.object(stops, "compute_one", return_value=dict(
            stop=9, close=10, rule="test", status="ok")))
        original = stops.recompute
        self.addCleanup(storage_runtime.uninstall)
        info = storage_runtime.install(cfg=cfg, src=str(self.root), repo=repo, force=True)
        self.assertTrue(info["repo_ready"])
        bridge.db_holdings_put(dict(code=CODE, cost=10), repo)
        self.assertIn(CODE, stops.load(force=True)["items"])
        self.assertIn(CODE, bridge.db_stops_get(repo)["items"])
        storage_runtime.uninstall()
        self.assertIs(stops.recompute, original)

    def test_incremental_fallback_retains_unrelated_data(self):
        import contextlib
        import io
        from datasource import sectorflow
        pt = "pt01801039"
        days = [(date.fromisoformat(DAY)-timedelta(days=i)).isoformat() for i in reversed(range(280))]
        bars = [dict(date=d, open=100, high=100, low=100, close=100) for d in days]
        raw = dict(sh000300={"nodes": bars}, other={"custom": 1, "nodes": []})
        raw[pt] = dict(nodes=bars[:-1], tag="keep")
        files = dict(KLINE_FILE=raw, META_FILE={pt: dict(name="行业")}, MAP_FILE={"map": {pt: "BK1411"}})
        for key, data in files.items():
            path = self.root / key
            path.write_text(json.dumps(data))
            self.enter(patch.object(sector, key, str(path)))
        self.enter(patch.multiple(sector, LOG_DIR=str(self.root), RAW=str(self.root)))
        self.enter(patch("integrity.expected_day", return_value=DAY))
        self.enter(patch.object(sectorflow, "upstream_state", return_value={"blocked": True}))
        self.enter(patch.object(sectorflow, "sector_snapshot", side_effect=TimeoutError))
        self.enter(patch.object(tushare, "available", return_value=True))
        backup = self.enter(patch.object(tushare, "sector_index_bars", return_value=bars))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(sector.main(["--source", "auto"]), 0)
        backup.assert_called_once()
        new = json.loads(Path(sector.KLINE_FILE).read_text())
        self.assertEqual(new[pt]["nodes"][-1]["date"], DAY)
        self.assertEqual(new[pt]["tag"], "keep")
        self.assertEqual(new["other"], raw["other"])
        self.assertEqual(new["sh000300"], raw["sh000300"])
        original = os.stat(sector.KLINE_FILE)
        Path(sector.KLINE_FILE).write_text('{"other": "updated"}')
        with self.assertRaises(RuntimeError):
            sector.save_store({pt: bars}, {pt}, original)
        self.assertEqual(json.loads(Path(sector.KLINE_FILE).read_text()), {"other": "updated"})
