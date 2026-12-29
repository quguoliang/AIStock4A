"""新仓与原五仓隔离、分歧判断和可成交时点。"""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from filter_lab import profit_guard as pg, tail_guard as tg
from jobs.paper_dual import add, version
from scheduler.calendar import CN_TZ
from strategy_lab.signals import NO_SELL

X, Y = "sz000001", "sz000002"


def at(day):
    return datetime.fromisoformat(day).replace(tzinfo=CN_TZ, hour=21)


class ProfitBookTests(unittest.TestCase):
    def setUp(self):
        cache = TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        self.root = Path(cache.name)
        self.source, self.peer, self.own = (self.root / k for k in ("paper", "filter", "profit"))
        self.risk = self.root / "risk"
        self.rows = []
        self.fetch = Mock(return_value={})
        self.close()

    def close(self, events=(), op=10., close=10., flags=0):
        day = self.rows[-1]["next"] if self.rows else tg.START
        s = dict(day=day, bench=dict(date=day, open=100., close=101.), index60=97., turnover=1.2,
                 coverage=5100, events=[dict(code=c, kind=k, sub="样本", rs=2., move=1.) for c, k in events],
                 quotes={X: [op, op, close, flags], Y: [10., 10., 10., 0]})
        add(self.source, self.rows, "fixture", s, at(day), {})
        self.old = tg.build(self.rows, self.risk, self.peer, at(day), {}, fetch=lambda *_: {})
        return day

    def build(self):
        return pg.build(self.rows, self.peer / "tail_sessions", self.own, self.risk,
                        at(self.rows[-1]["input"]["day"]), {X: "甲", Y: "乙"}, fetch=self.fetch)

    def test_initial_and_no_backfill(self):
        r = self.build()
        self.assertEqual(r["start"], self.rows[-1]["next"])
        self.assertEqual(r["current"]["cash"], 1_000_000)
        self.assertTrue(r["current"]["initial"])
        self.assertEqual(r["days"], [])
        self.assertIsNone(r["analysis"]["difference"])
        self.assertFalse((self.own / "profit_sessions").exists())
        self.assertEqual(version(), "ae98836e8fcbb587bb3b7550ca9e19e971b15cb1b00a953eaf9cd1d7d8860457")

    def test_half_peak_and_locked_next_open(self):
        self.close([(X, "A")])
        self.build()
        self.close(close=10.8)
        r = self.build()
        self.assertEqual(r["current"], self.old["current"])
        self.assertEqual(r["analysis"]["armed"], 1)
        self.close(close=10.4)
        r = self.build()
        self.assertEqual(r["current"]["holdings"][X]["reason"], pg.REASON)
        self.assertEqual(self.old["current"]["holdings"][X]["action"], "")
        self.assertEqual(r["analysis"]["pending"], 1)
        self.assertEqual(r["analysis"]["exits"], 0)
        self.close(op=9.36, close=9.36, flags=NO_SELL)
        self.assertEqual(self.build()["analysis"]["pending"], 1)
        self.close(op=9.8, close=9.8)
        b = self.build()
        self.assertEqual(b["analysis"]["exits"], 1)
        self.assertEqual(b["current"]["fills"][0]["raw_open"], 9.8)
        self.assertLess(b["current"]["equity"], pg.CAPITAL)
        self.assertFalse(b["current"]["holdings"])
        self.fetch.assert_not_called()

    def test_no_trigger_below_threshold_and_original_exit_priority(self):
        self.close([(X, "A")])
        self.close(close=10.49)
        self.close(close=10.1)
        self.assertEqual(self.build()["current"]["holdings"][X]["action"], "")
        self.close(close=10.5)
        self.close(close=10.26)
        self.assertEqual(self.build()["current"]["holdings"][X]["action"], "")
        self.close(close=10.25)
        self.assertEqual(self.build()["current"]["holdings"][X]["reason"], pg.REASON)

    def test_trim_once_then_sell_only_remaining(self):
        self.close([(X, "A")])
        self.close(close=11.2)
        held = self.build()["current"]["holdings"][X]
        self.assertEqual(held["action"], "减仓")
        self.close(op=11.1, close=10.6)
        b = self.build()["current"]
        self.assertEqual(b["fills"][0]["action"], "减仓")
        self.assertEqual(b["holdings"][X]["reason"], pg.REASON)
        self.close(op=10.5)
        sale = self.build()["current"]["fills"][0]
        self.assertEqual(sale["qty"], held["shares"] - b["fills"][0]["qty"])
        self.assertEqual(sale["reason"], pg.REASON)
        self.assertIn(X, self.old["current"]["holdings"])

    def test_protected_existing_peak_stop(self):
        self.close([(X, "early")])
        self.close(close=12.)
        self.close(op=12., close=11.2)
        b = self.build()["current"]
        self.assertEqual(b["holdings"][X]["reason"], "峰值回撤")
        self.assertEqual(b, self.old["current"])


    def test_veto_and_unique_candidate(self):
        # 已有共用证据不请求行情。仅为释放仓位后新出现的候选评估。
        row = self.rows[0]
        day = row["input"]["day"]
        frozen = dict(code=X, source="A", veto=True, origin="report", hit=True)
        peer = dict(checks=[frozen], late=False)
        cands = [dict(code=k, source="A", ceiling=10000., block="") for k in (X, Y)]
        checks, late = pg.checks_for(cands, row, peer, self.risk, at(day), lambda: at(day), self.fetch)
        self.assertFalse(late)
        self.assertEqual(checks[0], frozen)
        self.fetch.assert_called_once_with(day, [Y])
        self.assertFalse(checks[1]["veto"])
        self.assertEqual(checks[1]["origin"], "missing")

    def test_shared_veto_does_not_cause_a_buy(self):
        hit = dict(hit=True, zha=True, zt3=0, vr20=2., amp=10., upper_sh=4., tags=["当日炸板"])
        day = self.rows[-1]["next"]
        pg.save_once(self.risk/(day+".json"), dict(version="risk-1", preview=False, day=day,
                     generated=at(day).isoformat(), rows=[dict(code=X, tail_risk=hit)]))
        self.close([(X, "A")])
        self.build()
        self.close()
        b = self.build()["current"]
        self.assertEqual(b["orders"][0]["decision"], "risk")
        self.assertEqual(b, self.old["current"])
        self.assertEqual(b["cash"], pg.CAPITAL)
        self.fetch.assert_not_called()

    def test_repeat_readonly_peers_and_reject_divergence(self):
        self.close([(X, "A")])
        self.close(close=10.5)
        rows = deepcopy(self.rows)
        def snapshot():
            return {p: p.read_bytes() for d in (self.peer, self.source) for p in d.rglob("*.json")}
        old = snapshot()
        output = self.build()
        saved = {p: p.read_bytes() for p in self.own.rglob("*.json")}
        self.assertEqual(output, self.build())
        self.assertEqual(saved, {p: p.read_bytes() for p in self.own.rglob("*.json")})
        self.assertEqual(self.rows, rows)
        self.assertEqual(old, snapshot())
        self.rows.pop()
        with self.assertRaises(ValueError):
            self.build()
        self.rows = rows
        self.rows[-1]["input"]["coverage"] -= 1
        with self.assertRaises(ValueError):
            self.build()
        self.assertEqual(old, snapshot())

