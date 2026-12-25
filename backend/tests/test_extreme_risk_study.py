"""极端风险识别研究单元测试：验证零未来函数、板块涨跌停规则、分歧判定与隔离无副作用。"""
from copy import deepcopy
import inspect
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jobs import extreme_risk_study as mod


def make_bars(n=130, base=10.0, start_year=2024):
    bars = []
    price = base
    for i in range(n):
        m = 1 + (i // 20) % 12
        d = 1 + (i % 20)
        y = start_year + (i // 240)
        bars.append(dict(
            date=f"{y:04d}-{m:02d}-{d:02d}",
            open=price, high=price * 1.01, low=price * 0.99, close=price,
            raw_open=price, raw_close=price, volume=1000.0,
        ))
    return bars


class ExtremeRiskStudyTests(unittest.TestCase):
    def test_zero_lookahead_features_unaffected_by_future_bars(self):
        bars = make_bars(135, base=10.0)
        bars[123]["close"] = bars[123]["raw_close"] = 11.0
        bars[123]["high"] = 11.0
        bars[125]["high"] = 11.9
        bars[125]["close"] = bars[125]["raw_close"] = 11.3
        bars[125]["volume"] = 3000.0
        bench = {b["date"]: 0.002 * ((i % 5) - 2) for i, b in enumerate(bars)}

        f_orig = mod.extract_features("sh600001", bars, 125, bench_rets=bench)
        mutated = deepcopy(bars)
        for k in range(126, len(mutated)):
            mutated[k]["open"] = mutated[k]["high"] = mutated[k]["low"] = mutated[k]["close"] = 1.0
            mutated[k]["raw_open"] = mutated[k]["raw_close"] = 1.0
            mutated[k]["volume"] = 999999.0
        mutated_bench = dict(bench)
        for k in range(125, len(mutated)):
            mutated_bench[mutated[k]["date"]] = -0.09
        f_mut = mod.extract_features("sh600001", mutated, 125, bench_rets=mutated_bench)
        self.assertEqual(f_orig, f_mut)

    def test_limit_up_and_blowoff_respects_board_rules(self):
        prev = dict(date="2024-05-01", close=10.0, raw_close=10.0)
        # 主板 10% 涨停与炸板
        zt_main = dict(date="2024-05-02", open=10.2, high=11.0, low=10.1, close=11.0, raw_close=11.0)
        zha_main = dict(date="2024-05-02", open=10.2, high=11.0, low=10.1, close=10.4, raw_close=10.4)
        self.assertTrue(mod.is_limit_up("sh600001", zt_main, prev))
        self.assertFalse(mod.is_blowoff("sh600001", zt_main, prev))
        self.assertFalse(mod.is_limit_up("sh600001", zha_main, prev))
        self.assertTrue(mod.is_blowoff("sh600001", zha_main, prev))

        # 创业板 2020-08-24 前 10%，之后 20%
        old_prev = dict(date="2020-08-20", close=10.0, raw_close=10.0)
        old_10 = dict(date="2020-08-21", open=10.0, high=11.0, low=10.0, close=11.0, raw_close=11.0)
        new_10 = dict(date="2020-08-25", open=10.0, high=11.0, low=10.0, close=11.0, raw_close=11.0)
        new_20 = dict(date="2020-08-25", open=10.0, high=12.0, low=10.0, close=12.0, raw_close=12.0)
        self.assertTrue(mod.is_limit_up("sz300001", old_10, old_prev))
        self.assertFalse(mod.is_limit_up("sz300001", new_10, old_prev))
        self.assertTrue(mod.is_limit_up("sz300001", new_20, old_prev))

        # 北交所 30%
        bj_20 = dict(date="2024-05-02", open=10.0, high=12.0, low=10.0, close=12.0, raw_close=12.0)
        bj_30 = dict(date="2024-05-02", open=10.0, high=13.0, low=10.0, close=13.0, raw_close=13.0)
        self.assertFalse(mod.is_limit_up("bj920001", bj_20, prev))
        self.assertTrue(mod.is_limit_up("bj920001", bj_30, prev))

    def test_post_zt_div_classification_cases(self):
        clean = dict(
            chg20=12.0, chg60=20.0, chg120=25.0, pos60=0.7, amp=4.0, upper_sh=0.8,
            amp20=3.5, vr20=1.6, vr60=1.5, zt2=0, zt3=0, zt5=0, zt20=0,
            zt_streak2_5d=False, is_zt=False, zha=False, corr_b60=0.45, margin=8.0,
        )
        self.assertEqual(mod.classify_risk("post_zt_div", clean), 1.0)
        self.assertEqual(mod.classify_risk("post_zt_div_half", clean), 1.0)

        # 昨日涨停 + 今日放量 2.3x 且未封板 -> 触发
        div_vol = dict(clean, zt3=1, vr20=2.3)
        self.assertEqual(mod.classify_risk("post_zt_div", div_vol), 0.0)
        self.assertEqual(mod.classify_risk("post_zt_div_half", div_vol), 0.5)

        # 今日炸板 -> 触发
        blowoff = dict(clean, zha=True)
        self.assertEqual(mod.classify_risk("post_zt_div", blowoff), 0.0)

        # 若今日封死涨停(is_zt=True)且未炸板 -> 不按分歧拦截（由买点<5%门槛处理）
        sealed = dict(clean, zt3=2, is_zt=True, vr20=3.0, amp=10.0)
        self.assertEqual(mod.classify_risk("post_zt_div", sealed), 1.0)

        # 康隆达式独立慢涨 -> 命中 kld_indep，不命中 post_zt_div
        kld = dict(clean, chg20=7.1, chg120=83.5, corr_b60=-0.076)
        self.assertEqual(mod.classify_risk("kld_indep", kld), 0.0)
        self.assertEqual(mod.classify_risk("post_zt_div", kld), 1.0)

    def test_study_isolated_from_live_and_push_modules(self):
        src = inspect.getsource(mod)
        for forbidden in ("paper_dual", "paper_cloud", "paper_lab", "autotrade", "feishu", "webhook", "scheduler"):
            self.assertNotIn(forbidden, src)


if __name__ == "__main__":
    unittest.main()
