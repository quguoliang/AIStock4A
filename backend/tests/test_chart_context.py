import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException, Response

import chart_context
import intraday_alert_api

DAY = "2026-12-18"
CODE = "sh601330"


class ChartContextTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.buy = dict(code=CODE, side="buy", key="a", time="10:46:16", price=8.76)
        self.warn = dict(code=CODE, side="sell", kind="stop_warn", time="10:57:26",
                         price=8.66, ref_price=8.41, delivered=["private"])
        self.review = dict(self.buy, observe_only=True, returns={"T": -2.51, "T+1": None, "T+5": 0})
        self.alerts = "alerts/intraday-" + DAY + ".json"
        self.reviews = "portfolio/radar_reviews/" + DAY + ".json"

    def write(self, path, data):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data))

    def test_chronology_and_review_whitelist(self):
        self.write(self.alerts, dict(date=DAY, items=[self.warn, dict(self.buy, code="sz000001"), self.buy]))
        self.write(self.reviews, dict(date=DAY, items=[self.review]))
        a, b = chart_context.events(self.root, CODE)
        self.assertEqual([a["time"], b["time"]], ["10:46:16", "10:57:26"])
        self.assertEqual(a["returns"], {"T": -2.51, "T+5": 0})
        self.assertTrue(a["observe_only"])
        self.assertEqual(b["ref_price"], 8.41)
        self.assertNotIn("returns", b)
        self.assertNotIn("delivered", b)

    def test_review_cannot_cross_event_or_day(self):
        self.write(self.alerts, dict(date=DAY, items=[self.buy]))
        for diff in (dict(price=8.8), dict(time="10:46:17"), dict(key="b"), dict(code="sz000001")):
            self.write(self.reviews, dict(date=DAY, items=[{**self.review, **diff}]))
            self.assertNotIn("returns", chart_context.events(self.root, CODE)[0])
        self.write(self.reviews, dict(date="2026-12-17", items=[self.review]))
        self.assertNotIn("returns", chart_context.events(self.root, CODE)[0])

    def test_benchmark_clean_and_missing(self):
        self.assertEqual(chart_context.benchmark(self.root), {})
        self.write("raw/klines.json", {"sh000300": {"nodes": [
            {"date": DAY, "last": 123}, {"date": "2026-12-17", "close": 0}]}})
        self.assertEqual(chart_context.benchmark(self.root), {DAY: 123})

    def test_route_rejects_unauthorized_and_bad_code(self):
        with patch("intraday_alert_api._require_local", side_effect=HTTPException(403)):
            with self.assertRaises(HTTPException) as caught:
                intraday_alert_api.chart_events(CODE, None, Response())
            self.assertEqual(caught.exception.status_code, 403)
        with patch("intraday_alert_api._require_local"):
            with self.assertRaises(HTTPException) as caught:
                intraday_alert_api.chart_events("../", None, Response())
            self.assertEqual(caught.exception.status_code, 400)
