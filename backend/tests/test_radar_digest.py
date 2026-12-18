import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import integrity
from engines.intraday_alert import _observe_breakouts, _build_feishu_batch_card, CN_TZ
from jobs.holdings_digest import deliver, build


class Radar(unittest.TestCase):
    def setUp(self):
        self.event = dict(side="buy", group="market", key="key", code="sh600001", name="测试标的",
                          price=8.76, chg=6.7, ref_price=8.5, actual_vol_ratio=.66,
                          proj_vol_ratio=2, reason="观察", phase="alert",
                          sizing=dict(shares=0, note="持仓上限"))
        self.now = datetime(2026, 12, 18, 10, 40, tzinfo=CN_TZ)

    def observe(self, state, minute, delay=0):
        n = self.now + timedelta(minutes=minute)
        q = {"quote_time": (n - timedelta(minutes=delay)).strftime("%Y%m%d%H%M%S")}
        return _observe_breakouts([self.event.copy()], state, n, 180, {"sh600001": q})

    def test_duration_and_watch_only(self):
        ready, state = self.observe({}, 0)
        self.assertFalse(ready)
        ready, state = self.observe(state, 3)
        self.assertFalse(ready)
        ready, state = self.observe(state, 6)
        self.assertEqual(ready[0]["samples"], 3)
        card = _build_feishu_batch_card(ready, "10:46", "测试", is_sell=False, is_s4=True, app_url="")
        self.assertIn("仅观察", card["header"]["title"]["content"])
        self.assertNotIn("买点提醒", json.dumps(card, ensure_ascii=False))

    def test_repeat_and_dropout(self):
        _, state = self.observe({}, 0)
        _, state = self.observe(state, 1, 1)
        self.assertEqual(state["key"]["samples"], 1)
        self.assertEqual(self.observe(state, 4, 3), ([], {}))
        self.assertEqual(_observe_breakouts([], state, self.now, 180, {}), ([], {}))
        self.assertFalse(self.observe(state, 20)[0])

    def test_exit_immediate(self):
        sell = dict(side="sell")
        self.assertEqual(_observe_breakouts([sell], {}, self.now, 180, {})[0], [sell])


class Digest(unittest.TestCase):
    def test_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            def send(title, body, channels):
                calls.append(channels)
                return {c: {"ok": len(calls)>1 or c=="feishu"} for c in channels}
            channels = ["feishu", "wecom"]
            for i in range(3):
                self.assertEqual(deliver(Path(tmp), ["复盘"], channels, send), i > 0)
            self.assertEqual(calls, [channels, ["wecom"]])

    @patch("integrity.expected_day", return_value="2026-12-18")
    def test_privacy_and_coverage(self, _):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "snapshot"
            day = "2026-12-18"
            row = dict(batch_id="batch", as_of=day, price=10, chg=2, name="样本", cost=12345,
                       quantity=98765, code="sh600001", sub="S2")
            integrity.publish(root/"holdings.json", [row])
            integrity.publish(root/"market.json", dict(date=day, batch_id="batch",
                sector_rows=[dict(code="pt1", name="测试行业", sub="S2", stage=2, chg=1,
                                  as_of=day, has_chart=True)]))
            integrity.publish(root/"members/pt1.json", dict(members=[dict(code=row["code"],last_date=day)]))
            integrity.publish(root/"charts/sh600001.json", dict(dates=[day]*21, bars=[[9,10,9,10]]*21))
            integrity.publish(root.parent/"alerts"/f"intraday-{day}.json",
                dict(items=[dict(side="buy", code=row["code"], price=11, ref_price=10.5, time="10:46")]))
            text = build(root, [row, dict(code="sz000001", name="缺行情")],day)[0]
            for part in ["未守住突破位", "测试行业", "+1.00 个百分点", "后续", "暂停趋势"]:
                self.assertIn(part, text)
            for secret in ["12345","98765","成本","盈亏","股数"]:
                self.assertNotIn(secret, text)
