import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

from strategy_lab.allocation import Context, RULES
from strategy_lab.combo import Shared, MODES, attribution, standalone, workload
from strategy_lab.combo_signals import rotation, scan
from strategy_lab.exit_rules import RULES as EXITS
from strategy_lab.portfolio import Plan, simulate
from strategy_lab.signals import Signal, NO_BUY, NO_SELL


class SharedTests(unittest.TestCase):
    def setUp(self):
        self.days = [(date(2024,1,1)+timedelta(days=i)).isoformat() for i in range(20)]
        self.bench = {day:dict(open=100.,close=100.) for day in self.days}
        self.x,self.y,self.z = "sz000001","sz000002","sz000003"
        self.tapes = {k:SimpleNamespace(opening=[10.]*20,close=[10.]*20,raw_open=[10.]*20,
                                        flags=bytearray(20)) for k in (self.x,self.y,self.z)}
        self.ctx = Context(self.bench,self.tapes,{})
        self.core = [{"break":[]} for _ in self.days]
        self.picks = [{} for _ in self.days]

    def add(self,t,k,code):
        e = Signal(code,t,k,k,0.,1.)
        if k=="A":
            self.core[t]["break"].append(e)
        else:
            self.picks[t][k] = e

    def run_book(self,m="weekly",missed=(),delay=1):
        rule = RULES["bound75"]
        c = Shared(rule,self.ctx,1e6,self.core,self.picks,("early","pull"),MODES[m],delay)
        a,curve,tx = simulate(Plan("test","break",resize=True,delay=delay),self.tapes,c.stream,
                              self.bench,self.days[0],sizing=c,exit_policy=EXITS["d20_trim"],
                              missed_exits=missed)
        return c,a,curve,tx

    def test_priority_dedup_and_no_leak_between_accounts(self):
        self.add(0,"A",self.x)
        self.add(0,"early",self.x)
        self.add(0,"pull",self.y)
        c,_,curve,_ = self.run_book()
        self.assertEqual([e.code for e in c.stream[0]["break"]],[self.x,self.y])
        self.assertEqual(len(self.core[0]["break"]),1)
        self.assertEqual([r["count"] for r in curve[:2]],[0,2])
        self.assertEqual(len(c.alerts),1)
        self.assertEqual(self.run_book("idle")[0].max_extra,0)

    def test_failed_open_does_not_release_weekly_alert(self):
        for i,code in [(0,self.x),(1,self.y),(7,self.y),(14,self.z)]:
            self.add(i,"early",code)
        self.tapes[self.x].flags[1] = NO_BUY
        c,a,_,_ = self.run_book("one")
        self.assertEqual(list(c.alerts),[self.days[0],self.days[7]])
        self.assertEqual(c.max_extra,1)
        self.assertEqual(a["counts"]["blocked_buy"],1)
        self.assertEqual(self.run_book("weekly")[0].max_extra,2)

    def test_delayed_open_cannot_overfill_satellite(self):
        self.add(6,"early",self.x)
        self.add(7,"early",self.y)
        c,a,_,_ = self.run_book("one",delay=2)
        self.assertEqual(c.max_extra,1)
        self.assertEqual(a["counts"]["sat_full"],1)

    def test_sell_alert_repeats_when_late_and_blocked(self):
        self.add(0,"early",self.x)
        self.tapes[self.x].close[1] = 8.
        self.tapes[self.x].flags[3] = NO_SELL
        c,_,_,tx = self.run_book(missed={1})
        self.assertEqual(tx[0]["trigger"],self.days[1])
        self.assertEqual(tx[0]["exit"],self.days[4])
        self.assertEqual(list(c.alerts),self.days[:4])

    def test_merge_with_trim_and_count_extra_exit_days(self):
        self.add(0,"A",self.x)
        self.add(1,"early",self.y)
        self.add(2,"early",self.z)
        self.tapes[self.x].close[2:] = [11.2]*18
        self.tapes[self.z].close[3] = 9.
        c,_,_,tx = self.run_book("digest",missed={2})
        self.assertNotIn(self.days[1],c.alerts)
        self.assertEqual(c.alerts[self.days[2]]["extra"],self.z)
        self.assertIn("减仓",c.alerts[self.days[3]]["exits"])
        self.assertIn("退出",c.alerts[self.days[3]]["exits"])
        self.assertEqual(tx[0]["code"],self.z)
        w = workload(c.alerts,{self.days[0],self.days[2]},self.days)
        self.assertEqual((w["extra_days"],w["extra_exit"],w["max_week"]),(1,1,1))

    def test_breakdown_and_calendar_alignment(self):
        b = [dict(day=i,count=n,equity=v) for i,(n,v) in enumerate([(1,100),(1,98),(1,102)])]
        c = [dict(r,equity=r["equity"]+i+1) for i,r in enumerate(b)]
        info = attribution(c,b,100.,1.)
        self.assertEqual([info[k] for k in ("gain_idle","gain_loss","gain_other","equal")],[1.,1.,1.,5.])
        with self.assertRaises(ValueError):
            standalone(c,b[::-1],100.)

    def test_rotation_uses_yesterday_and_rejects_sparse_coverage(self):
        paths = {str(i):[100.]*11 for i in range(110)}
        paths["0"][-1] = 105.
        ctx = SimpleNamespace(sectors=paths,industry=Mock(return_value="0"))
        p = [Signal(self.x,10,"early","",0.,2.)]
        self.assertEqual(rotation(ctx,10,p).code,self.x)
        ctx.industry.assert_called_once_with(self.x,9)
        paths["1"][-1] = 0.
        self.assertIsNone(rotation(ctx,10,p))

    def test_reversal_uses_only_prefix_and_skips_pre_listing(self):
        rows = [dict(date=(date(2019,1,1)+timedelta(days=i)).isoformat(),close=p,volume=1)
                for i,p in enumerate([100.]*270+[80.]*5+[83.,120.])]
        idx = {r["date"]:i for i,r in enumerate(rows)}
        regime = [(True,False,1.)]*len(rows)
        a = list(scan(self.x,rows[:-1],idx,regime))
        self.assertEqual([e.kind for e in a],["reversal"])
        rows[-1]["close"] = .5
        self.assertEqual(a,list(scan(self.x,rows,idx,regime)))
        self.assertEqual([],list(scan("bj830001",rows,idx,regime)))
