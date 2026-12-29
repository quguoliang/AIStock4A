"""在合成数据上测试前高与均线的独立筛选、间隔、选参和重抽样。"""
from collections import defaultdict
from types import SimpleNamespace
from unittest import TestCase

from jobs.entry_position_signals import BASE, WIDE, GRID, Zone, distance_bucket, eligible, scan, select
from jobs.entry_position_study import CASES, EFF, RET, adjacent, choose, reality


def event(code,offset=20.,bucket=3):
    return Zone(code,0,"zone","测试",1.,2.,bucket=bucket,offset=offset,dry=True)


def history(close,vol):
    rows = [dict(date=str(i),close=p,low=p-.5,high=p+.5,volume=v)
            for i,(p,v) in enumerate(zip(close,vol,strict=True))]
    tape = SimpleNamespace(events=[],active=[True]*len(rows))
    scan(tape,"sz000001",rows,{r["date"]:i for i,r in enumerate(rows)},
         {r["date"]:100. for r in rows})
    return tape.events


class TestPosition(TestCase):
    def test_boundaries(self):
        self.assertEqual(distance_bucket(100,100),1)
        self.assertEqual(distance_bucket(97,100),3)
        self.assertEqual(distance_bucket(96.9999,100),4)
        self.assertEqual(distance_bucket(90,100),10)
        self.assertIsNone(distance_bucket(89.99,100))
        self.assertIsNone(distance_bucket(100.01,100))
        self.assertIn((3,20),set(eligible(event("a"))))
        self.assertNotIn((3,15),set(eligible(event("a"))))

    def test_new_top_and_independent_cooldown(self):
        seen = defaultdict(dict)
        a,b = event("a",42),event("b",12)
        picks,counts = select([a,b],seen,0,True)
        self.assertIs(picks[BASE],a)
        self.assertIs(picks[3,15],b)
        self.assertEqual(counts[BASE],2)
        picks,_ = select([event("a",10),b],seen,5,True)
        self.assertNotIn(BASE,picks)
        self.assertEqual(picks[3,15].code,"a")
        self.assertNotIn((3,20),select([b],seen,9,True)[0])
        self.assertIn((3,20),select([b],seen,10,True)[0])

    def test_fine_checks_do_not_expand_the_search(self):
        a = event("a",offset=19,bucket=1)
        a.gap = .7
        keys = set(eligible(a))
        self.assertIn((.75,20),keys)
        self.assertNotIn((.5,20),keys)
        self.assertNotIn((.75,15),keys)
        self.assertNotIn((.75,20),GRID)
        self.assertIn((1,20),GRID)

    def test_inactive_session_consumes_spacing(self):
        seen = defaultdict(dict)
        self.assertFalse(select([event("a",bucket=4)],seen,0,False)[0])
        picks,_ = select([event("a")],seen,1,True)
        self.assertIn(BASE,picks)
        self.assertNotIn(WIDE,picks)

    def test_no_lookahead(self):
        p = [90.]*245+[100.]*29+[100.5]
        p[-8] = 103.
        v = [100.]*270+[40.]*5
        now = history(p,v)
        self.assertEqual(len(now),1)
        self.assertEqual(now[0].bucket,3)
        self.assertIn(BASE,set(eligible(now[0])))
        self.assertEqual(now,[e for e in history(p+[60.,150.],v+[300.]*2) if e.day<=274])

    def test_selection_avoids_isolated_peak_and_lock(self):
        table = {k:{RET:1.,EFF:1.,"最大回撤":8.,"停止开仓":False} for k in GRID}
        peak = (6,20)
        table[peak].update({RET:90.,EFF:2.})
        self.assertEqual(choose(table,False),peak)
        self.assertEqual(choose(table,True),BASE)
        for k in adjacent((4,10)):
            table[k].update({RET:3.,EFF:2.})
        self.assertEqual(choose(table,True),(4,10))
        table[peak]["停止开仓"] = True
        self.assertNotEqual(choose(table,False),peak)

    def test_train_test_and_neighbors(self):
        self.assertEqual(len(GRID),80)
        self.assertEqual(len(adjacent((1,5))),3)
        self.assertEqual(len(adjacent((4,10))),5)
        self.assertEqual(len(CASES),len({x.name for x in CASES}))
        for c in CASES:
            if c.group=="训练":
                self.assertEqual(int(c.name[-4:])+1,int(c.until[:4]))

    def test_identical_paths_have_no_edge(self):
        paths = {k:[0.,.02,-.01]*10 for k in GRID}
        self.assertEqual(reality(paths,7,10)["单侧校正值"],1.)
