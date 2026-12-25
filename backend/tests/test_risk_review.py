"""评测仅使用生成的样本，不读取真实组合，不进行外部请求。"""
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scheduler.calendar import CN_TZ
from risk_review import daily, scoring, sources

DAY = "2026-12-21"
CODE = "sz000001"
CLOCK = datetime(2026,12,21,16,40,tzinfo=CN_TZ)
FIN = dict(period="2026-09-30",published="2026-10-24",revenue_yoy=-8,profit_yoy=-42,margin=118)
EVENTS = dict(hot=True,org=True,board_day=DAY,notice_day=DAY,
              notices=[dict(date=DAY,title="股票交易异常波动公告")])
MARKET = dict(price=30,premium=1.25,step=1.5,turnover=20,chg5=38,chg20=60,chg60=65,dist=3)


def ms(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=CN_TZ).timestamp()*1000)


class Scores(unittest.TestCase):
    def test_known_risk_even_if_sources_missing(self):
        obj = scoring.assess(DAY, MARKET, FIN, EVENTS)
        self.assertEqual(obj["level"],"high")
        self.assertEqual(obj["score"],85)
        self.assertEqual(obj["coverage"],90)
        self.assertTrue(obj["enough"])
        self.assertTrue(all(x['score'] <= 20 for x in obj['categories']))
        partial = scoring.assess(DAY, MARKET)
        self.assertEqual(partial["level"],"mid")
        self.assertFalse(partial["enough"])
        self.assertIsNone(partial["categories"][2]["score"])
        self.assertEqual(obj["reasons"][0]["category"],"筹码")

    def test_absent_or_stale_evidence_is_unknown(self):
        obj = scoring.assess(DAY, dict(price=20,turnover=float("nan")),
             dict(FIN,published="2026-12-22"),
             dict(EVENTS,board_day="2026-12-20",notices=[dict(date="2026-12-22",title="风险提示")]),
             dict(date="2026-12-20",profit_rate=100))
        self.assertIsNone(obj["score"])
        self.assertEqual(obj["coverage"],0)
        self.assertEqual(obj["level"],"unknown")
        self.assertFalse(obj["reasons"])
        self.assertEqual(scoring.assess(DAY,dict(price=9,dist=30))["level"],"unknown")

    def test_market_inputs_do_not_consume_future_or_stale_bars(self):
        rows = [dict(open=10,close=10,high=11,low=9,volume=1,amount=1000,
                   date=(date.fromisoformat(DAY)-timedelta(days=n)).isoformat()) for n in range(249,-1,-1)]
        out = scoring.market_data(DAY, rows + [dict(rows[-1],date="2026-12-22",close=8)],{})
        self.assertEqual(out['bars'],250)
        self.assertEqual(out['premium'],1)
        self.assertEqual(out['step'],1)
        self.assertEqual(out['chg60'],0)
        self.assertIsNone(scoring.market_data(DAY,rows[:-1],{})["price"])
        rows[-1]['amount'] = 100
        self.assertNotIn('premium',scoring.market_data(DAY, rows, {}))

    def test_restatement_disclosed_later_excluded(self):
        def report(end,published,n):
            return dict(period_end_ms=ms(end),report_date_ms=ms(published),
                        operating_income=n,parent_holder_net_profit=n/2)
        result = sources.financials([report('2026-09-30','2026-12-22',200),
             report('2026-09-30','2026-10-20',80),report('2025-09-30','2025-10-20',100)], DAY)
        self.assertAlmostEqual(result['revenue_yoy'],-20)
        self.assertEqual(result['margin'],50)

    def test_bulk_disclosure_date_and_source_status(self):
        r = dict(SECUCODE='000001.SZ', REPORT_DATE='2026-09-30',NOTICE_DATE='2026-10-24',
                 TOTALOPERATEREVETZ=5,PARENTNETPROFITTZ=-10,TOTALOPERATEREVE=100,PARENTNETPROFIT=19)
        with patch.object(sources.nethttp,'http_json') as api:
            api.return_value = dict(success=True,result=dict(data=[dict(r,NOTICE_DATE='2026-12-22',
                                                TOTALOPERATEREVETZ=1000),r]))
            self.assertEqual(sources.bulk_finance([CODE],DAY)[CODE]["revenue_yoy"],5)
            self.assertIn('pageSize=50',api.call_args.args[0])
            api.return_value = dict(success=False)
            self.assertRaises(ValueError,sources.bulk_finance,[CODE],DAY)

    def test_incomplete_or_stale_leaderboard(self):
        sample = dict(trade_date=DAY,board_type="all",stock_items=[
            dict(thscode="000001.SZ",hot_money_net_value=-10)],count=1,stock_count=1)
        self.assertEqual(sources.board_codes(sample,DAY,"all"),{CODE})
        self.assertIsNone(sources.board_codes(dict(sample,count=2),DAY,"all"))
        self.assertIsNone(sources.board_codes(sample,"2026-12-22","all"))
        # 深/沪 B 股在同花顺全榜中 thscode 为 None 但计入 stock_count，不应导致整榜作废或混入空代码
        with_b = dict(trade_date=DAY,board_type="all",stock_items=[
            dict(thscode="000001.SZ",ticker="000001",hot_money_net_value=-10),
            dict(thscode=None,ticker="200488",name="ST晨鸣B",hot_money_net_value=125818.77),
            dict(thscode=None,ticker="900901",name="云赛B股",hot_money_net_value=-500),
        ],count=3,stock_count=3)
        self.assertEqual(sources.board_codes(with_b,DAY,"all"),{CODE})
        self.assertEqual(sources.board_codes(dict(with_b,board_type="org"),DAY,"org"),{CODE})
        # 若 A 股条目缺失 thscode，仍须判定为不完整并拒绝
        bad_a = dict(trade_date=DAY,board_type="all",stock_items=[
            dict(thscode="000001.SZ",ticker="000001",hot_money_net_value=-10),
            dict(thscode=None,ticker="000002",hot_money_net_value=-5),
        ],count=2,stock_count=2)
        self.assertIsNone(sources.board_codes(bad_a,DAY,"all"))

    def test_intraday_quote_cannot_be_close(self):
        q = dict(quote_date=DAY,quote_time='20261221145803',price=9)
        self.assertFalse(sources.closing_quote(q,DAY))
        self.assertTrue(sources.closing_quote(dict(q,quote_time='20261221150003'),DAY))

    def test_post_zt_divergence_and_scoring_isolation(self):
        rows = [dict(open=10.0,high=10.1,low=9.9,close=10.0,volume=100.0,amount=100000.0,
                     date=(date.fromisoformat(DAY)-timedelta(days=n)).isoformat()) for n in range(25,-1,-1)]
        self.assertFalse(scoring.post_zt_divergence(CODE, DAY, rows)["hit"])
        # t-2 涨停 + 今日放量 2.5 倍未封板 -> 触发
        div_rows = [dict(r) for r in rows]
        div_rows[-3].update(close=11.0, high=11.0)
        div_rows[-2].update(open=11.0, high=11.2, low=10.8, close=11.0)
        div_rows[-1].update(open=11.0, high=11.4, low=10.9, close=11.2, volume=260.0)
        tr = scoring.post_zt_divergence(CODE, DAY, div_rows)
        self.assertTrue(tr["hit"])
        self.assertIn("近3日涨停", tr["tags"])
        # 未来 K 线不影响当日结果
        future = div_rows + [dict(div_rows[-1], date="2026-12-22", open=1.0, high=1.0, low=1.0, close=1.0, volume=9999.0)]
        self.assertEqual(scoring.post_zt_divergence(CODE, DAY, future), tr)
        # 当日炸板 -> 触发；当日封死涨停 -> 不触发
        zha_rows = [dict(r) for r in rows]
        zha_rows[-1].update(open=10.1, high=11.0, low=10.0, close=10.3)
        self.assertTrue(scoring.post_zt_divergence(CODE, DAY, zha_rows)["zha"])
        self.assertTrue(scoring.post_zt_divergence(CODE, DAY, zha_rows)["hit"])
        sealed = [dict(r) for r in rows]
        sealed[-1].update(open=10.5, high=11.0, low=10.5, close=11.0, volume=300.0)
        self.assertFalse(scoring.post_zt_divergence(CODE, DAY, sealed)["hit"])
        # tail_risk 不改变原五维总分与等级，保持过滤仓冻结口径兼容
        plain = scoring.assess(DAY, MARKET, FIN, EVENTS)
        tagged = scoring.assess(DAY, MARKET, FIN, EVENTS, tail_risk=tr)
        for key in ("score", "level", "coverage", "enough", "categories", "reasons"):
            self.assertEqual(tagged[key], plain[key])
        self.assertEqual(tagged["tail_risk"], tr)


class Publishing(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.base = Path(folder.name)/"market", Path(folder.name)/"reports"
        self.put('snapshot/market.json',dict(date=DAY,batch_id="v1"))
        self.put('portfolio/holdings.json',[dict(code=CODE,name="测试",quantity=321,cost=5)])
        self.put('snapshot/focus_pool.json',dict(date=DAY,batch_id="v1",signals_as_of=DAY,
              items=[dict(code=CODE,type="buy",date="2026-12-14",last_date=DAY)]))
        self.put(f'screener/{DAY}.json',dict(date=DAY,items=[dict(code=CODE,quote_date=DAY)]))
        self.collect = Mock()
        self.collect.return_value.failures = {}
        self.collect.return_value.collect.side_effect = lambda targets,q: [
            {**x,**scoring.assess(DAY, MARKET, FIN, EVENTS)} for x in targets.values()]

    def put(self,p,obj):
        path = self.root/p
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(obj))

    def files(self):
        return {p:p.read_bytes() for p in self.root.rglob('*.json')}

    def publish(self,now=CLOCK,**kwargs):
        return daily.run(self.root,self.base,now,collect=self.collect,**kwargs)

    def test_no_truncation_and_dedup(self):
        items = [dict(code=f"sz{i:06d}",quote_date=DAY) for i in range(1,277)]
        self.put(f'screener/{DAY}.json',dict(date=DAY,items=items))
        _,targets,_ = daily.inputs(self.root,DAY)
        self.assertEqual(len(targets),276)
        self.assertEqual(targets[CODE]["sources"],["held","focus","move"])
        self.assertNotIn("quantity",targets[CODE])

    def test_only_private_output_and_no_duplicate_delivery(self):
        original = self.files()
        send = Mock(return_value={"feishu":{"ok":True}})
        self.publish(send=send)
        report = self.base/'public'/f'{DAY}.json'
        body = report.read_bytes()
        self.publish(send=send)
        self.assertEqual(body,report.read_bytes())
        self.assertNotIn(b'quantity',body)
        self.assertEqual(self.files(),original)
        send.assert_called_once()
        self.collect.assert_called_once()
        self.assertEqual(daily.load(self.base/'public/index.json')['days'],[DAY])

    def test_optional_delivery_held_new_and_supported_only(self):
        self.publish()
        report = daily.load(self.base/"public"/f"{DAY}.json")
        rows = report["rows"]
        self.assertTrue(report["digest"])
        self.assertFalse(daily.summary(rows,{CODE:rows[0]}))
        self.assertFalse(daily.summary([dict(rows[0],enough=False)],{}))
        self.assertFalse(daily.summary([dict(rows[0],sources=["focus"])],{}))
        self.assertFalse((self.base/'private'/f'alert-{DAY}.json').exists())

    def test_preview_not_formal_and_no_push(self):
        send = Mock()
        self.publish(CLOCK+timedelta(days=1),preview=True,send=send)
        self.assertFalse(daily.archive(self.base/'public'))
        self.assertFalse(daily.load(self.base/'public/preview.json')['digest'])
        self.assertEqual(daily.load(self.base/'public/index.json')['latest'],'preview')
        send.assert_not_called()

    def test_inconsistent_input_or_day_change_never_publish(self):
        self.assertEqual(self.publish(CLOCK.replace(hour=11)),"skip")
        self.assertRaises(ValueError,self.publish,clock=lambda:CLOCK+timedelta(days=1))
        self.put('snapshot/market.json',dict(date=DAY,batch_id="v2"))
        self.assertRaises(ValueError,self.publish)
        self.assertFalse(daily.archive(self.base/'public'))

    def test_no_overlapping_data_root(self):
        self.assertRaises(ValueError,daily.run,self.root,self.root/'public',CLOCK)

    def test_official_batch_and_second_day_tracking(self):
        # 用真实采集、计分和归档路径，所有源用同一交易日的本地数据替代。
        with patch.object(sources.ht, "available", return_value=True), \
             patch.object(sources.ht, "stock_bars_batch", return_value={}), \
             patch.object(sources.ht, "dragon_tiger_list", return_value={}), \
             patch.object(sources.ht, "news_notices", return_value=[]), \
             patch.object(sources.ht, "news_stock_timeline", return_value=[
                 dict(date=DAY, title="收盘资讯"),dict(date="2026-12-22", title="次日资讯")]), \
             patch.object(sources.ht, "anomaly_analysis", return_value={CODE:dict(date=DAY,tag="异动测试")}), \
             patch.object(sources.ht, "valuations", return_value={CODE:{"pe_ttm":20}}), \
             patch.object(sources, "bulk_finance", return_value={CODE:FIN}), \
             patch.object(sources, "shareholders", return_value=None), \
             patch("profile.basic", return_value={}), \
             patch.object(sources.TencentSource, "snapshots", return_value={
                 CODE:dict(price=10, turnover=20,quote_date=DAY,quote_time="20261221150000")}):
            self.assertEqual(daily.run(self.root,self.base,CLOCK),"ok")
        first = self.base/"public"/(DAY+".json")
        frozen = first.read_bytes()
        row = daily.load(first)["rows"][0]
        self.assertEqual(row["close"],10)
        self.assertIn("当日资讯 · 收盘资讯",row["context"])
        self.assertNotIn("当日资讯 · 次日资讯",row["context"])
        self.assertIn("同花顺异动 · 异动测试",row["context"])
        self.assertIn("公告",row["categories"][3]["missing"])
        tomorrow = "2026-12-22"
        self.put('snapshot/market.json', dict(date=tomorrow,batch_id="v2"))
        self.put('snapshot/focus_pool.json', dict(date=tomorrow,signals_as_of=tomorrow,batch_id="v2",items=[]))
        self.put(f'screener/{tomorrow}.json',dict(date=tomorrow,items=[]))
        broken = Mock()
        broken.return_value.collect.return_value = []
        with self.assertRaises(ValueError):
            daily.run(self.root,self.base,CLOCK+timedelta(days=1),collect=broken)
        self.assertEqual(daily.load(self.base/'public/index.json')['latest'],DAY)
        self.publish(CLOCK+timedelta(days=1))
        index = daily.load(self.base/"public/index.json")
        self.assertEqual(index["days"],[tomorrow,DAY])
        self.assertEqual(index["held"][CODE][-1][0],DAY)
        self.assertEqual(frozen,first.read_bytes())

