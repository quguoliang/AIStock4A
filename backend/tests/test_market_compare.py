"""价格口径、比对与相似分组的离线回归。"""
from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException, Response
import compare_plans
import owner_kv
import similar_curves
from datasource import base, tencent, tushare
from engines import compare, periods, similar
from engines.chart import fq_break_date
from jobs import fetch_daily, verify_close

A, B, C = "sh600001", "sz000001", "bj920001"
DAYS = [(date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(151)]


def chart(code, n=120, factor=1.0):
    prices = [(10 + i*.02 + (i % 7)*.1)*factor for i in range(n)]
    return dict(code=code, dates=DAYS[:n], bars=[[v]*4 for v in prices],
                turnover=[1]*n, volumes=[i%11+5 for i in range(n)])


def bars(n, price=10):
    return [dict(date=d, open=price, close=price, low=price, high=price, volume=100)
            for d in DAYS[:n]]


class Prices(unittest.TestCase):
    def test_factor_failure_does_not_leak_raw_data(self):
        def fake(api, *args):
            if api == "adj_factor":
                return [{"trade_date": "20240101", "adj_factor": 1}]
            return [dict(trade_date=d.replace("-", ""), open=10, close=10, low=10,
                         high=10, vol=100) for d in DAYS[:2]]
        with patch.object(tushare, "call", side_effect=fake):
            self.assertFalse(tushare.stock_bars(A, fq="qfq"))
            self.assertFalse(tushare.stock_bars(A, fq="hfq"))
            self.assertEqual(len(tushare.stock_bars(A, fq="bfq")), 2)

    def test_qfq_hfq_anchor_and_unadjusted(self):
        def fake(api, *args):
            if api == "adj_factor":
                return [{"trade_date": "20240101", "adj_factor": 1},
                        {"trade_date": "20240102", "adj_factor": 2}]
            return [dict(trade_date=d.replace("-", ""), open=v, close=v, low=v, high=v, vol=1)
                    for d, v in zip(DAYS, [20, 10])]
        with patch.object(tushare, "call", side_effect=fake):
            for fq, prices in (("qfq", [10,10]), ("hfq", [20,20]), ("bfq", [20,10])):
                self.assertEqual([x["close"] for x in tushare.stock_bars(A, fq=fq)], prices)

    def test_no_unadjusted_fallback(self):
        with patch.object(tencent, "_sina_only_until", [0]), \
             patch.object(tencent, "_get_json", return_value={"data": {A: {"day": []}}}), \
             patch.object(tencent, "_sina_kline", return_value=bars(70)) as sina, \
             patch.object(tushare, "available", return_value=False):
            src = tencent.TencentSource()
            for fq in ("qfq", "hfq"):
                self.assertFalse(src.fetch_kline([A], fq=fq))
            sina.assert_not_called()
            self.assertTrue(src.fetch_kline([A], fq="bfq")[A])

    def test_incremental_history_price_shift_vs_one_bar(self):
        before = bars(96)
        after = bars(97)[37:]
        after[-2]["close"] = 11
        self.assertFalse(fetch_daily.basis_changed(before, after))
        self.assertTrue(fetch_daily.basis_changed(before, bars(97, 9)[37:]))

    def test_gaps_and_distinct_extra_caches(self):
        rows = bars(75)
        rows[-1] = bars(75, 6)[-1]
        self.assertEqual(fq_break_date(DAYS[:75], [[x["close"]]*4 for x in rows], A), DAYS[74])
        def primary(codes, limit, fq):
            return {A: rows}
        with patch.object(tushare, "available", return_value=False), \
             patch("datasource.hithink.available", return_value=False):
            self.assertEqual(base.clean_fq_bars(A, 75, primary, "bfq")[1], "primary")
            self.assertEqual(base.clean_fq_bars(A, 75, primary, "qfq")[1], "unclean")
        with tempfile.TemporaryDirectory() as tmp, patch.object(periods, "DATA_DIR", tmp), \
             patch.object(periods, "EXTRA_KLINE", tmp + "/raw/klines_extra.json"), \
             patch.object(periods, "_raw_all", return_value={}), patch.object(periods, "CHARTS", tmp):
            for fq, v in (("bfq", 20), ("hfq", 12), ("qfq", 9)):
                periods._save_extra(A, bars(80, v), fq)
            for fq, v in (("bfq", 20), ("hfq", 12), ("qfq", 9)):
                self.assertEqual(periods._candidates(A, fq)[0][0][-1]["close"], v)

    def test_date_guard_and_cache_only_fix(self):
        d = chart(B)
        day = d["dates"][-1]
        price = {"close": 13, "high": 14, "low": 10, "open": 11}
        with tempfile.TemporaryDirectory() as tmp, patch.object(verify_close, "CHARTS", tmp), \
             patch.object(verify_close, "KLINE_FILE", tmp + "/raw-file"):
            f = Path(tmp) / f"{B}.json"
            f.write_text(json.dumps(d))
            (Path(tmp) / f"{B}_hfq.json").write_text(json.dumps(chart(B, factor=2)))
            self.assertEqual(verify_close.chart_cache_codes(), [B])
            self.assertFalse(verify_close.patch_chart_last(B, price, DAYS[1]))
            self.assertEqual(verify_close.fix_fq_siblings({B:price}, day, {B}), 1)
            self.assertEqual(json.loads((Path(tmp)/f"{B}_hfq.json").read_text())["bars"][-1][1], 26)
            self.assertTrue(verify_close.patch_chart_last(B, price, day))
            self.assertEqual(json.loads(f.read_text())["bars"][-1], [11, 13, 10, 14])
            store = {A: {"nodes": bars(120)}}
            self.assertEqual(verify_close.fix_raw(store, {A:price}, DAYS[2], {A}), 0)
            self.assertEqual(verify_close.fix_raw(store, {A:price}, day, {A}), 1)
            self.assertEqual(store[A]["nodes"][-1]["high"], 14)

    def test_only_alternate_chart_stale_and_dry_run_never_writes(self):
        price = dict(close=13, high=14, low=10, open=11)
        store = {"sh000300": bars(120)}
        with tempfile.TemporaryDirectory() as tmp, patch.object(verify_close, "CHARTS", tmp), \
             patch.object(verify_close, "load_store", return_value=store), \
             patch.object(verify_close, "fetch_quotes", return_value={B: price}), \
             patch.object(verify_close, "log"), patch("integrity.expected_day", return_value=DAYS[119]), \
             patch.object(verify_close, "rebuild_chart") as rebuild:
            alt = Path(tmp) / f"{B}_bfq.json"
            alt.write_text(json.dumps(chart(B)))
            before = alt.read_bytes()
            self.assertEqual(verify_close.main([]), 1)
            self.assertEqual(alt.read_bytes(), before)
            self.assertEqual(verify_close.main(["--fix"]), 0)
            self.assertEqual(json.loads(alt.read_text())["bars"][-1], [11, 13, 10, 14])
            self.assertEqual(verify_close.main([]), 0)
            rebuild.assert_not_called()

    def test_stale_sentiment_preserves_last_good_file(self):
        src = SimpleNamespace(fetch_sentiment=lambda: dict(date=DAYS[0], source="hithink"))
        with patch("jobs.fetch_daily.time.sleep"), patch("jobs.fetch_daily.log"), \
             patch("integrity.publish") as write:
            self.assertFalse(fetch_daily.fetch_sentiment_with_retry(src, DAYS[1], None))
            write.assert_not_called()


class Compare(unittest.TestCase):
    def test_real_prices_and_relative_ranges(self):
        data = {A: chart(A), B: chart(B, factor=2)}
        d = compare.compare(data, [A, B])
        self.assertEqual(len(d["axis"]), 60)
        self.assertEqual(d["series"][0]["close_idx"], d["series"][1]["close_idx"])
        self.assertNotEqual(d["series"][0]["ohlc_raw"], d["series"][1]["ohlc_raw"])
        self.assertGreater(d["similarity"][0]["score"], 95)
        dates = {A: {"from": DAYS[0], "to": DAYS[70]},
                 B: {"from": DAYS[40], "to": DAYS[99]}}
        r = compare.compare(data, [A, B], "relative", dates)
        self.assertEqual((r["axis"][0], len(r["axis"])), ("T0", 71))
        self.assertEqual(r["series"][1]["dates"][0], DAYS[40])
        self.assertEqual(r["series"][1]["ohlc_raw"][-1], "-")

    def test_missing_day_no_invention(self):
        cs = {A: chart(A, 80), B: chart(B, 80)}
        for k in ("dates", "bars", "turnover", "volumes"):
            cs[B][k].pop(65)
        d = compare.compare(cs, [A, B])
        self.assertIsNone(d["series"][1]["close_idx"][45])
        self.assertEqual(d["similarity"][0]["valid"], 59)
        batch = similar.scan_pool([dict(code=c) for c in cs], cs, date=DAYS[79])
        self.assertEqual(batch["pairs"][0], d["similarity"][0])

    def test_as_of_scan_excludes_future_and_missing_days(self):
        pool = [dict(code=c) for c in [A,B,C]]
        short = {A: chart(A, 90), B: chart(B, 90), C: chart(C, 89)}
        later = {**short, A: chart(A), B: chart(B)}
        later[A]["bars"][90] = [1200]*4
        result = similar.scan_pool(pool, later, date=DAYS[89])
        self.assertEqual(result, similar.scan_pool(pool, short, date=DAYS[89]))
        self.assertEqual(result["to"], DAYS[89])
        self.assertEqual(result["stats"]["grouped"], 2)
        self.assertEqual(result["excluded"][0]["code"], C)

    def test_validation_and_nonoverlapping_dates(self):
        for codes in ([A,A], [A,"../cache"], [f"sh{i:06d}" for i in range(9)]):
            with self.assertRaises(compare.CompareParamError):
                compare.validate_params(codes)
        with self.assertRaises(ValueError):
            similar.validate_similar_params(threshold="nan")
        self.assertIsNone(compare.pair_similarity([2]*40+[None]*40, [None]*40+[2]*40)["score"])

    def test_storage_and_anon_isolation(self):
        req = SimpleNamespace(state=SimpleNamespace(user={"owner": "alice"}))
        with tempfile.TemporaryDirectory() as tmp, patch.object(owner_kv, "DIR", tmp), \
             patch.object(owner_kv, "_db_mode", return_value=False):
            saved = compare_plans.save_plan(dict(name="A+B", codes=[A, B], window=120), req)["saved"]
            self.assertEqual(compare_plans.list_plans(req)["plans"][0]["window"], 120)
            self.assertEqual(compare_plans.list_plans()["plans"], [])
            self.assertEqual(compare_plans.delete_plan(saved["id"], req)["plans"], [])
        with patch.object(owner_kv, "_db_mode", return_value=True):
            with self.assertRaises(PermissionError):
                compare_plans.list_plans()

    def test_compare_routes_and_scan_without_download(self):
        import main
        day = DAYS[119]
        payload = {A:chart(A), B:chart(B)}
        with patch.object(main, "_chart_data", side_effect=lambda c, **kw: payload[c]), \
             patch.object(main, "_meta", return_value={}):
            res = main.compare_api(None, Response(), A+","+B, from_date=None, to_date=None)
            self.assertEqual(res["data"]["meta"]["resolved"], [A, B])
            with self.assertRaises(HTTPException):
                main.compare_api(None, Response(), A, from_date=None, to_date=None)
        with tempfile.TemporaryDirectory() as tmp, patch.object(similar_curves, "OUT", Path(tmp)), \
             patch.object(similar_curves, "_last_scan", 0), patch.object(main, "_meta", return_value={}), \
             patch("screener.load", return_value=dict(date=day, items=[{"code":c} for c in [A,B,C]])), \
             patch.object(similar_curves, "_read_chart", side_effect=lambda c, dt: payload.get(c)), \
             patch.object(tencent.TencentSource, "fetch_kline") as fetch:
            r = main.compare_similar_scan({"date":day,"fill_limit":0})
            self.assertEqual(r["data"]["current"]["covered"], 2)
            r = main.compare_similar_get(Response(), day, "80")
            self.assertEqual(r["data"]["current"]["stats"]["grouped"], 2)
            self.assertEqual(similar_curves.load(day)["threshold"], 75)
            fetch.assert_not_called()
