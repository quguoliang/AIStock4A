from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

import framework
import framework_collect
import framework_report
import profile
import risk_analysis


class TestUpstreamProfileAndFramework(unittest.TestCase):
    def test_profile_schema_and_deducted_yoy(self):
        self.assertEqual(profile.SCHEMA, 4)
        sample = {
            "result": {
                "data": [
                    {
                        "REPORT_DATE": "2026-09-30 00:00:00",
                        "REPORT_DATE_NAME": "2026三季报",
                        "SECURITY_NAME_ABBR": "测试股份",
                        "TOTALOPERATEREVE": 12.5e8,
                        "TOTALOPERATEREVETZ": 18.4,
                        "PARENTNETPROFIT": 2.4e8,
                        "PARENTNETPROFITTZ": 25.1,
                        "KCFJCXSYJLR": 2.1e8,
                        "KCFJCXSYJLRTZ": 22.8,
                        "ROEJQ": 11.2,
                        "EPSJB": 0.65,
                        "BPS": 6.1,
                        "XSMLL": 34.5,
                        "MGJYXJJE": 0.88,
                    }
                ]
            }
        }
        seen_urls: list[str] = []

        def fake_get(url: str, gbk: bool = False, retry: int = 1):
            seen_urls.append(url)
            return json.dumps(sample)

        with patch.object(profile, "_get", side_effect=fake_get):
            fin = profile.finance("sz002432")
        self.assertTrue(seen_urls)
        self.assertIn("KCFJCXSYJLRTZ", seen_urls[0])
        self.assertIn("pageSize=16", seen_urls[0])
        self.assertEqual(fin["latest"]["deducted"], 2.1)
        self.assertEqual(fin["latest"]["deducted_yoy"], 22.8)

    def test_vwap_units_tushare_and_hithink_fallback_match(self):
        # 20 bars at 10.0 RMB (vol=1000 手 -> 100,000 股 -> 1,000,000 元 = 1000 千元)
        # 20 bars at 12.0 RMB (vol=1000 手 -> 100,000 股 -> 1,200,000 元 = 1200 千元)
        ts_bars = (
            [{"date": f"2026-10-{i:02d}", "open": 10, "high": 10.2, "low": 9.8,
              "close": 10.0, "volume": 1000.0, "amount": 1000.0} for i in range(1, 21)]
            + [{"date": f"2026-11-{i:02d}", "open": 12, "high": 12.2, "low": 11.8,
                "close": 12.0, "volume": 1000.0, "amount": 1200.0} for i in range(1, 21)]
        )
        ht_bars = [dict(r, amount=r["amount"] * 1000.0) for r in ts_bars]  # 同花顺为「元」

        with patch("datasource.tushare.stock_bars", return_value=ts_bars):
            v_ts = framework_collect.collect_vwap("sz002432")
        self.assertEqual(v_ts["phase1_vwap"], 10.0)
        self.assertEqual(v_ts["phase2_vwap"], 12.0)
        self.assertEqual(v_ts["vwap_ratio"], 1.2)
        self.assertEqual(v_ts["structure"], "阶梯式")

        with patch("datasource.tushare.stock_bars", return_value=[]), \
             patch("datasource.hithink.available", return_value=True), \
             patch("datasource.hithink.stock_bars", return_value=ht_bars):
            v_ht = framework_collect.collect_vwap("sz002432")
        self.assertEqual(v_ht, v_ts)

    def test_collect_anomaly_adapter_and_date_guard(self):
        hit = {
            "sz002432": {
                "code": "sz002432",
                "name": "九安医疗",
                "tag": "涨停",
                "content": "公司业绩超预期带动走强",
                "keywords": ["业绩预增", "医疗器械"],
                "date": "2026-12-24",
            }
        }
        with patch("datasource.hithink.available", return_value=True), \
             patch("datasource.hithink.anomaly_analysis", return_value=hit):
            # 同日命中
            res = framework_collect.collect_anomaly("sz002432", "2026-12-24")
            self.assertEqual(len(res), 1)
            self.assertEqual(res[0]["tag"], "涨停")
            self.assertEqual(res[0]["kw"], ["业绩预增", "医疗器械"])
            # 防止未来异动串入早先历史评测日
            self.assertEqual(framework_collect.collect_anomaly("sz002432", "2026-12-20"), [])
            # 超过 5 天前的旧异动不串入
            self.assertEqual(framework_collect.collect_anomaly("sz002432", "2026-12-31"), [])

    def test_collect_news_adapter(self):
        rows = [{"date": "2026-12-24 14:30:00", "title": "订单增长公告"}]
        with patch("datasource.hithink.available", return_value=True), \
             patch("datasource.hithink.news_stock_timeline", return_value=rows):
            out = framework_collect.collect_news("sz002432")
        self.assertEqual(out, [{"title": "订单增长公告", "time": "2026-12-24 14:30:00"}])

    def test_estimate_chip_and_end_to_end_framework_pipeline(self):
        bars = [
            {"date": f"2026-08-{i:02d}", "open": 10.0 + i * 0.05, "high": 10.3 + i * 0.05,
             "low": 9.8 + i * 0.05, "close": 10.1 + i * 0.05, "volume": 50000.0, "amount": 52000.0}
            for i in range(1, 31)
        ]
        with patch.object(framework_collect, "_stock_bars", return_value=bars), \
             patch.object(profile, "basic", return_value={"float_mktcap": 100.0, "price": 11.6}):
            chip = framework_collect.estimate_chip("sz002432", days=30)
        self.assertEqual(chip["source"], "local_estimate")
        self.assertGreater(chip["chipAvgCost"], 9.5)
        self.assertLess(chip["chipAvgCost"], 12.5)
        self.assertGreaterEqual(chip["chipProfitRate"], 0.0)
        self.assertLessEqual(chip["chipProfitRate"], 100.0)

        raw = {
            "quote": {"sz002432": {"name": "测试股", "price": 12.0, "circulating_market_cap": 100.0,
                                   "pe_ratio": 25.0, "turnover_rate": 4.2, "chg_5d": 8.0, "chg_20d": 15.0,
                                   "chg_60d": 22.0, "chg_ytd": 30.0, "high_52week": 12.5}},
            "shareholder": {"sz002432": {"top10Shareholders": [
                {"name": "全国社保基金一一二组合", "holdPct": 6.5},
                {"name": "易方达蓝筹精选混合型证券投资基金", "holdPct": 5.2},
            ], "controller_names": []}},
            "chip": {"sz002432": chip},
            "finance": {"sz002432": [{"TORGrowRate": 20.0, "NPParentCompanyYOY": 28.0,
                                      "NetProfitRatio": 15.0, "NPParentCompanyOwners": 5e8,
                                      "NPDeductNonRecurringPL": 4.6e8, "NPParentCompanyOwnersTTM": 5e8}]},
            "lhb": {"sz002432": []},
            "anomaly": {"sz002432": [{"tag": "涨停", "kw": ["业绩"], "content": "业绩超预期"}]},
            "vwap": {"sz002432": {"phase1_vwap": 10.2, "phase2_vwap": 11.5, "vwap_ratio": 1.127, "structure": "集中式"}},
            "notice": {"sz002432": []},
            "news": {"sz002432": [{"title": "业绩预增", "time": "2026-12-24"}]},
        }
        data = framework_report.build_input("sz002432", raw)
        fw_input = {k: v for k, v in data.items() if not k.startswith("_")}
        fr = framework.classify(fw_input)
        rk = risk_analysis.analyze_risk({**fw_input, "lhb": data["_lhb"]})
        md = framework_report.render_report("sz002432", data, fr, rk)
        self.assertIn("结论层", md)
        self.assertIn("近 40 日两阶段成交均价", md)
        self.assertIn(fr["conclusion"]["base_framework"], ("institution", "manipulator", "hybrid"))
        self.assertIn(rk["risk_level"], ("low", "mid", "high"))


class TestMainRoutesWhenFastApiAvailable(unittest.TestCase):
    def test_framework_and_ua_routing(self):
        try:
            import main as app_main
            import data_paths
        except Exception as exc:
            self.skipTest(f"FastAPI/pydantic_core unavailable in this interpreter: {exc}")

        from types import SimpleNamespace

        def fake_req(ua="", query=None, cookies=None):
            return SimpleNamespace(
                headers={"user-agent": ua},
                query_params=query or {},
                cookies=cookies or {},
            )

        # 1. 路由分流：默认走 React 响应式工作台（不存在时回退），?view=mobile 返回 mobile.html，?legacy=1 保留经典 UA 分流
        r_desk = app_main.index(fake_req("Mozilla/5.0 (Macintosh; Intel Mac OS X)"))
        self.assertTrue(str(r_desk.path).endswith("index.html"))
        self.assertIn("User-Agent", r_desk.headers.get("vary", ""))

        r_mob_legacy = app_main.index(fake_req("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile", query={"legacy": "1"}))
        self.assertTrue(str(r_mob_legacy.path).endswith("mobile.html"))

        r_override = app_main.index(fake_req("Mozilla/5.0 (iPhone) Mobile", query={"legacy": "1", "view": "desktop"}))
        self.assertTrue(str(r_override.path).endswith("index.html"))

        r_cookie = app_main.index(fake_req("Mozilla/5.0 (iPhone) Mobile", query={"legacy": "1"}, cookies={"astock_view": "desktop"}))
        self.assertTrue(str(r_cookie.path).endswith("index.html"))

        r_preview = app_main.index(fake_req("Mozilla/5.0 (Macintosh)", query={"view": "mobile"}))
        self.assertTrue(str(r_preview.path).endswith("mobile.html"))

        # 2. /api/framework/{code} 读写与路径校验
        with tempfile.TemporaryDirectory() as tmp:
            tdir = os.path.join(tmp, "reports", "framework_traces")
            os.makedirs(tdir, exist_ok=True)
            with open(os.path.join(tdir, "sz002432_2026-12-23.json"), "w", encoding="utf-8") as f:
                json.dump({"eval_date": "2026-12-23", "framework": {}, "risk": {}}, f)
            with open(os.path.join(tdir, "sz002432_2026-12-24.json"), "w", encoding="utf-8") as f:
                json.dump({"eval_date": "2026-12-24", "framework": {}, "risk": {}}, f)
            with patch.object(app_main, "DATA_DIR", tmp):
                r_miss = app_main.framework_eval("sh600519")
                self.assertFalse(r_miss["data"]["exists"])

                r_hit = app_main.framework_eval("sz002432")
                d = r_hit["data"]
                self.assertTrue(d["exists"])
                self.assertEqual(d["trace_date"], "2026-12-24")
                self.assertEqual(d["dates"], ["2026-12-24", "2026-12-23"])

                r_hist = app_main.framework_eval("sz002432", date="2026-12-23")
                self.assertEqual(r_hist["data"]["trace_date"], "2026-12-23")

                with self.assertRaises(data_paths.BadParam):
                    app_main.framework_eval("sz002432", date="../etc")


if __name__ == "__main__":
    unittest.main()
