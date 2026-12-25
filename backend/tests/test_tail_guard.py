"""分歧/炸板过滤对照账户（early-tail-v1 / post_zt_div）单元测试。"""
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from filter_lab import engine, runner, tail_guard
from jobs.paper_dual import add, save_once, version
from risk_review.scoring import assess as risk_assess, post_zt_divergence
from scheduler.calendar import CN_TZ
from strategy_lab.signals import NO_BUY, NO_SELL

X, Y = "sz000001", "sz000002"
FROZEN_VERSION = "ae98836e8fcbb587bb3b7550ca9e19e971b15cb1b00a953eaf9cd1d7d8860457"


def at(day, hour=21):
    return datetime.fromisoformat(day).replace(hour=hour, tzinfo=CN_TZ)


def make_bars(day, *, zha=False, zt_prev=False, vol_mult=1.0, amp_pct=2.0, upper_pct=0.5, n=25):
    """生成严格 <= day 的合法前复权日线，精准控制炸板/涨停后分歧条件。"""
    end = date.fromisoformat(day)
    days = []
    cur = end
    while len(days) < n:
        if cur.weekday() < 5:
            days.append(cur.isoformat())
        cur -= timedelta(days=1)
    days.reverse()

    rows = []
    price = 10.0
    for i, d in enumerate(days):
        base_vol = 1000.0
        if zt_prev and i == len(days) - 2:
            nxt = round(price * 1.10, 2)
            rows.append(dict(date=d, open=price, high=nxt, low=price, close=nxt,
                             volume=base_vol, amount=nxt * base_vol * 100))
            price = nxt
        elif i == len(days) - 1:
            if zha:
                hi = round(price * 1.10, 2)
                cl = round(price * 1.04, 2)
                lo = round(price * 1.00, 2)
                rows.append(dict(date=d, open=price, high=hi, low=lo, close=cl,
                                 volume=base_vol * vol_mult, amount=cl * base_vol * vol_mult * 100))
            else:
                cl = round(price * 1.01, 2)
                hi = round(cl + price * upper_pct / 100.0, 2)
                lo = round(min(price, hi - price * amp_pct / 100.0), 2)
                op = min(price, cl)
                if hi < max(op, cl):
                    hi = max(op, cl)
                if lo > min(op, cl):
                    lo = min(op, cl)
                rows.append(dict(date=d, open=op, high=hi, low=lo, close=cl,
                                 volume=base_vol * vol_mult, amount=cl * base_vol * vol_mult * 100))
        else:
            rows.append(dict(date=d, open=price, high=round(price * 1.01, 2),
                             low=round(price * 0.99, 2), close=price,
                             volume=base_vol, amount=price * base_vol * 100))
    return rows


def risk_doc(day, code=X, tail_risk=None):
    risk = risk_assess(
        day,
        dict(price=10, dist=30, premium=1.05, step=1.05, turnover=4, chg5=5, chg20=10, chg60=15),
        dict(period="2026-09-30", published="2026-10-26", revenue_yoy=12, profit_yoy=15, margin=18),
        dict(notice_day=day, notices=[dict(date=day, title="例行公告")], board_day=day, hot=False, org=False),
        tail_risk=tail_risk,
    )
    return dict(day=day, preview=False, generated=at(day, 17).isoformat(),
                rows=[dict(code=code, **risk)], version="risk-1")


class TailGuardTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.original = self.root / "old"
        self.risks = self.root / "risk"
        self.private = self.root / "new"
        self.rows = []
        self.fetch_bars = Mock(return_value={})
        self.fetch_risk = Mock(return_value=[])

    def close(self, events=(), op=10.0, cl=10.0, flag=0, first_day=None):
        day = self.rows[-1]["next"] if self.rows else (first_day or tail_guard.START)
        session = dict(
            day=day,
            events=[dict(code=c, kind=k, sub="测试", rs=2.0, move=1.0) for c, k in events],
            bench=dict(date=day, open=100, close=101),
            index60=96.0,
            turnover=1.1,
            coverage=5200,
            quotes={X: [op, op, cl, flag], Y: [10.0, 10.0, 10.0, 0]},
        )
        add(self.original, self.rows, "fixture", session, at(day, 20), {})
        return day

    def test_frozen_paper_hash_unchanged(self):
        self.assertEqual(version(), FROZEN_VERSION)

    def test_quiet_opening_and_bundle_isolation_from_filtered(self):
        # 复刻线上 12-21..12-24 空仓窗口：filtered 从 12-22 起，tail_guard 从 12-25 起。
        for day in ("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"):
            session = dict(day=day, bench=dict(date=day, open=10, close=10),
                           index60=15, turnover=0.5, coverage=5000, events=[], quotes={})
            add(self.original, self.rows, "test", session, at(day, 20), {})
        bundle = runner.build_bundle(
            self.rows, self.risks, self.private, at("2026-12-24"), {},
            fetch=self.fetch_risk, tail_fetch=self.fetch_bars,
        )
        self.assertEqual(bundle["rule"], engine.RULE)
        self.assertEqual(len(bundle["days"]), 3)
        tg = bundle["tail_guard"]
        self.assertEqual(tg["rule"], tail_guard.RULE)
        self.assertEqual(tg["start"], "2026-12-25")
        self.assertEqual(tg["closed"], "2026-12-24")
        self.assertTrue(tg["current"]["initial"])
        self.assertEqual(tg["current"]["cash"], 1_000_000)
        self.assertEqual(tg["days"], [])
        self.assertEqual(tg["analysis"]["late"], 0)
        self.assertIsNone(tg["analysis"]["difference"])
        # 已有 private/sessions 完整存在，tail_sessions 尚未写入任何文件。
        self.assertEqual(len(list((self.private / "sessions").glob("*.json"))), 3)
        self.assertFalse((self.private / "tail_sessions").exists())

        # 2026-12-25 首日收盘：仅触发分歧过滤（五维风险分低，不触发 filtered）。
        self.close([(X, "A"), (Y, "early")])
        tr_hit = post_zt_divergence(X, "2026-12-25", make_bars("2026-12-25", zha=True))
        self.assertTrue(tr_hit["hit"])
        save_once(self.risks / "2026-12-25.json", risk_doc("2026-12-25", X, tail_risk=tr_hit))
        self.fetch_bars.return_value = {Y: make_bars("2026-12-25", zha=False)}
        bundle2 = runner.build_bundle(
            self.rows, self.risks, self.private, at("2026-12-25"), {X: "甲", Y: "乙"},
            fetch=self.fetch_risk, tail_fetch=self.fetch_bars,
        )
        # filtered 未拦截 X，而 tail_guard 拦截 X 且未拦截 Y。
        self.assertEqual(len(bundle2["analysis"]["cases"]), 0)
        tg2 = bundle2["tail_guard"]
        self.assertEqual(len(tg2["days"]), 1)
        self.assertEqual(len(tg2["analysis"]["cases"]), 1)
        case = tg2["analysis"]["cases"][0]
        self.assertEqual(case["code"], X)
        self.assertEqual(case["origin"], "report")
        self.assertTrue(case["zha"])
        self.assertEqual(case["status"], "waiting")
        self.assertEqual(tg2["current"]["candidates"][0]["block"], "risk")
        # 两个目录独立冻结，互不覆盖。
        self.assertEqual(sorted(p.stem for p in (self.private / "sessions").glob("*.json")),
                         ["2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25"])
        self.assertEqual(sorted(p.stem for p in (self.private / "tail_sessions").glob("*.json")),
                         ["2026-12-25"])

    def test_direct_bars_fallback_works_without_risk_report(self):
        # 即使当日风险报告缺失（例如龙虎榜接口故障），tail_guard 仍可直接通过日线判定。
        day = self.close([(X, "A"), (Y, "early")])
        self.fetch_bars.return_value = {
            X: make_bars(day, zt_prev=True, vol_mult=2.4),
            Y: make_bars(day, zt_prev=False, vol_mult=1.0),
        }
        res = tail_guard.build(
            self.rows, self.risks, self.private, at(day), {X: "甲", Y: "乙"},
            fetch=self.fetch_bars,
        )
        self.fetch_bars.assert_called_once_with(day, [X, Y])
        checks = {c["code"]: c for c in res["days"][0]["book"]["checks"]}
        self.assertEqual(checks[X]["origin"], "bars")
        self.assertTrue(checks[X]["eligible"])
        self.assertTrue(checks[X]["veto"])
        self.assertEqual(checks[X]["zt3"], 1)
        self.assertGreaterEqual(checks[X]["vr20"], 2.0)
        self.assertEqual(checks[Y]["origin"], "bars")
        self.assertTrue(checks[Y]["eligible"])
        self.assertFalse(checks[Y]["veto"])
        # 二次重放读取冻结快照，不再触发外部行情拉取。
        res2 = tail_guard.build(
            self.rows, self.risks, self.private, at(day), {X: "甲", Y: "乙"},
            fetch=self.fetch_bars,
        )
        self.assertEqual(res, res2)
        self.fetch_bars.assert_called_once()

    def test_missing_or_failed_bars_never_fabricates_veto(self):
        day = self.close([(X, "early")])
        self.fetch_bars.side_effect = RuntimeError("network error")
        res = tail_guard.build(
            self.rows, self.risks, self.private, at(day), {X: "甲"},
            fetch=self.fetch_bars,
        )
        check = res["days"][0]["book"]["checks"][0]
        self.assertEqual(check["origin"], "missing")
        self.assertFalse(check["eligible"])
        self.assertFalse(check["veto"])
        self.assertEqual(res["current"], self.rows[-1]["books"]["early_one"])
        # 事后补到报告也不改写冻结切片。
        frozen = (self.private / "tail_sessions" / (day + ".json")).read_bytes()
        save_once(self.risks / (day + ".json"),
                  risk_doc(day, X, tail_risk=post_zt_divergence(X, day, make_bars(day, zha=True))))
        self.assertEqual(res, tail_guard.build(
            self.rows, self.risks, self.private, at(day), {X: "甲"},
            fetch=self.fetch_bars,
        ))
        self.assertEqual(frozen, (self.private / "tail_sessions" / (day + ".json")).read_bytes())

    def test_severe_avoided_and_attribution(self):
        day = self.close([(X, "early")])
        self.fetch_bars.return_value = {X: make_bars(day, zha=True)}
        r0 = tail_guard.build(self.rows, self.risks, self.private, at(day), {X: "甲", Y: "乙"},
                              fetch=self.fetch_bars)
        self.assertEqual(r0["current"]["candidates"][0]["block"], "risk")
        self.close(op=10.0, cl=10.0)
        self.fetch_bars.return_value = {}
        r1 = tail_guard.build(self.rows, self.risks, self.private, at(self.rows[-1]["input"]["day"]),
                              {X: "甲", Y: "乙"}, fetch=self.fetch_bars)
        self.assertEqual(r1["current"]["holdings"], {})
        for price in (9.0, 8.1, 7.29):
            self.close(op=price, cl=price, flag=NO_SELL | NO_BUY)
        self.close(op=7.2, cl=7.2)
        for _ in range(15):
            self.close()
        res = tail_guard.build(self.rows, self.risks, self.private, at(self.rows[-1]["input"]["day"]),
                               {X: "甲", Y: "乙"}, fetch=self.fetch_bars)
        a = res["analysis"]
        self.assertEqual(a["skipped"]["severe"], 1)
        self.assertEqual(a["skipped"]["ready"], 1)
        self.assertEqual(a["realized"], 1)
        self.assertGreater(a["avoided"], 0)
        self.assertEqual(a["missed"], 0)
        self.assertGreater(a["difference"], 0)

    def test_early_veto_does_not_free_up_an_extra_weekly_pick(self):
        # 2026-12-28 为周一，次日 2026-12-29 同属一周；被分歧过滤跳过后不释放本周埋伏名额。
        day1 = self.close([(X, "early")], first_day="2026-12-28")
        self.fetch_bars.return_value = {X: make_bars(day1, zha=True)}
        tail_guard.build(self.rows, self.risks, self.private, at(day1), {X: "甲", Y: "乙"},
                         start="2026-12-28", fetch=self.fetch_bars)
        day2 = self.close([(Y, "early")])
        res = tail_guard.build(self.rows, self.risks, self.private, at(day2), {X: "甲", Y: "乙"},
                               start="2026-12-28", fetch=self.fetch_bars)
        self.assertEqual(res["current"]["candidates"], [])

    def test_backfill_day_is_marked_late_and_not_vetoed(self):
        day = self.close([(X, "A")])
        self.rows[0]["backfill"] = True
        self.fetch_bars.return_value = {X: make_bars(day, zha=True)}
        res = tail_guard.build(self.rows, self.risks, self.private, at(day), {X: "甲"},
                               fetch=self.fetch_bars)
        self.assertTrue(res["days"][0]["book"]["late"])
        self.assertFalse(res["analysis"]["cases"])
        self.fetch_bars.assert_not_called()

    def test_valid_tail_rejects_malformed_payloads(self):
        good = dict(hit=True, zha=True, zt3=1, vr20=2.5, amp=9.2, upper_sh=3.1, tags=["当日炸板"])
        self.assertTrue(tail_guard.valid_tail(good))
        for bad in (
            dict(hit=1), dict(zha="yes"), dict(zt3=True), dict(zt3=4), dict(zt3=-1),
            dict(vr20=float("nan")), dict(amp=-1.0), dict(upper_sh=None), dict(tags="当日炸板"),
        ):
            self.assertFalse(tail_guard.valid_tail({**good, **bad}))


if __name__ == "__main__":
    unittest.main()
