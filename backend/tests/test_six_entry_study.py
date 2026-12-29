"""独立合成行情，校验信号时点、间隔和事后统计边界。"""
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase

from jobs.six_entry_signals import scan
from jobs.six_entry_study import Case, future_run, replay, scenarios
from strategy_lab.signals import NO_BUY, Signal
from strategy_lab.timing import enrich


def events(closes, volume, fn=scan):
    rows = [dict(date=str(i),close=p,volume=v) for i,(p,v) in enumerate(zip(closes,volume,strict=True))]
    tape = SimpleNamespace(events=[],active=[True]*len(rows))
    fn(tape,"sz000001",rows,{r["date"]:i for i,r in enumerate(rows)},{r["date"]:100. for r in rows})
    return {(x.day,x.kind) for x in tape.events}


class TestEntries(TestCase):
    def test_near_high_reference_and_unchanged_prefix(self):
        p = [90.]*245+[100.]*30
        p[-8],p[-1] = 103.,100.5
        v = [100.]*270+[40.]*5
        self.assertEqual(events(p,v,enrich),{(274,"early")})
        now = events(p,v)
        self.assertIn((274,"early"),now)
        self.assertNotIn((274,"early_tight"),now)
        later = events(p+[110.,120.,130.],v+[300.]*3)
        self.assertEqual(now,{e for e in later if e[0]<=274})

    def test_pull_must_be_dry_and_stable(self):
        p = [98.]*245+[100.]*29+[100.6]
        p[-8] = 105.
        v = [100.]*270+[40.]*5
        methods = {"ma20","ma30","ma60"}
        self.assertEqual({k for _,k in events(p,v)} & methods,methods)
        self.assertFalse({k for _,k in events(p,[100.]*275)} & methods)
        p[-1] = 99.9
        self.assertFalse({k for _,k in events(p,v)} & methods)

    def test_turn_and_first_break(self):
        v = [100.]*275
        p = [100.]*270+[106.]*4+[108.]
        self.assertIn((274,"turn"),events(p,v))
        self.assertNotIn((274,"turn_wide"),events(p,v))
        p = [100.]*274+[102.]
        v[-1] = 160.
        self.assertIn((274,"box"),events(p,v))
        p[-9],v[-9] = 101.,160.
        self.assertNotIn((274,"box"),events(p,v))

    def test_cooldown_before_market_filter(self):
        p = [80.]*245+[100.]*45
        v = [100.]*270+[.75**i*20 for i in range(20)]
        self.assertEqual([274,284],sorted(i for i,k in events(p,v) if k=="early"))

    def test_future_label_requires_complete_and_tradable_window(self):
        tape = SimpleNamespace(flags=bytearray(21),opening=[100.]*21,close=[100.]*20+[125.])
        self.assertEqual(future_run(tape,0),25.)
        self.assertIsNone(future_run(tape,1))
        tape.flags[1] = NO_BUY
        self.assertIsNone(future_run(tape,0))

    def test_only_full_two_year_windows(self):
        cases = list(scenarios())
        self.assertEqual(len({x.name for x in cases}),len(cases))
        pairs = [(x.start,x.until) for x in cases if x.group=="两年"]
        self.assertEqual(len(pairs),57)
        self.assertEqual(pairs[-1],("2024-12-01","2026-12-01"))

    def test_open_after_signal_one_slot_and_original_exit(self):
        days = [(date(2022,1,3)+timedelta(days=i)).isoformat() for i in range(26)]
        tape = SimpleNamespace(opening=[10.]*26,raw_open=[10.]*26,close=[10.]*26,flags=bytearray(26))
        codes = ("sz000001","sz000002")
        market = {d:{"open":100.,"close":100.} for d in days}
        picks = [{} for d in days]
        for i in (0,7):
            picks[i]["early"] = Signal(codes[i//7],i,"early","测试",1.,0.)
        data = SimpleNamespace(bench=market,idx={d:i for i,d in enumerate(days)},
            ctx=SimpleNamespace(days=days,tapes=dict.fromkeys(codes,tape)),
            core=[{"break":[]} for d in days],picks={("ma30","main"):picks})
        r = replay(data,"ma30",Case("测试"))
        self.assertEqual(len(r.buys),1)
        trade, = r.sat
        self.assertEqual((trade["entry"],trade["trigger"],trade["exit"]),(days[1],days[21],days[22]))
        self.assertEqual(trade["reason"],"时间退出")
        self.assertEqual(trade["shares"],6200)
