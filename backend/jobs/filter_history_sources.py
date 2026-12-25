"""只读公开历史资料，保存独立研究缓存；不发送请求到交易、推送或生产服务。"""
import time
from urllib.parse import urlencode
from datetime import datetime, date, timedelta
import json
from jobs.filter_history import (OUT,HD,atomic,assess,code_to_ths)
from risk_review.sources import board_codes,ht,nethttp,iso,num

def query(**params):
    time.sleep(.28)
    url='https://datacenter-web.eastmoney.com/api/data/v1/get?'+urlencode(params)
    payload=nethttp.http_json(url,timeout=8,retry=0)
    result=payload.get("result") or {}
    if not payload.get("success") or result.get("pages",0)>1 or not result.get("data"):
        raise ValueError("缺失或超过一页")
    return result['data']

def reports(keys):
    lo=(date.fromisoformat(min(keys)[:10])-timedelta(days=185)).isoformat()
    hi=max(keys)[:10]
    tickers={code_to_ths(k[11:]) for k in keys}
    group=",".join(f'"{t}"' for t in sorted(tickers))
    fields=("SECUCODE,REPORT_DATE,NOTICE_DATE,TOTALOPERATEREVE,PARENTNETPROFIT,"
            "TOTALOPERATEREVETZ,PARENTNETPROFITTZ")
    rows=query(reportName="RPT_F10_FINANCE_MAINFINADATA",columns=fields,
        filter=f"(SECUCODE in ({group}))(NOTICE_DATE<='{hi}')(REPORT_DATE>='{lo}')",
        pageNumber=1,pageSize=50,sortColumns="REPORT_DATE,NOTICE_DATE",sortTypes="-1,-1",source="HSF10",client="PC")
    result={}
    for k in keys:
        day,code=k.split('_')
        cutoff=(date.fromisoformat(day)-timedelta(days=185)).isoformat()
        for r in rows:
            p,d=iso(r.get('REPORT_DATE')),iso(r.get('NOTICE_DATE'))
            if r["SECUCODE"]!=code_to_ths(code) or not cutoff<=p<=d<=day:
                continue
            if k in result and (p,d)<=(result[k]["period"],result[k]["published"]):
                continue
            rev,net=num(r.get("TOTALOPERATEREVE")),num(r.get("PARENTNETPROFIT"))
            result[k]=dict(period=p,published=d,revenue_yoy=num(r.get("TOTALOPERATEREVETZ")),
                           profit_yoy=num(r.get("PARENTNETPROFITTZ")),margin=100*net/rev if rev and rev>0 and net is not None else None)
    return result

def collect_finance(keys):
    path=OUT/'finance.json'
    result=json.loads(path.read_text()) if path.exists() else {}
    need=sorted(set(keys)-set(result))
    for i in range(0,len(need),12):
        group=need[i:i+12]
        try:
            result.update(reports(group))
            atomic(path,result)
        except Exception as ex:
            print("财报缺口",i,type(ex).__name__)
        if i%75==0:print('财报已核对',len(result))
    print("财报",len(result),'缺',len(set(keys)-set(result)))

def load(name):
    path=OUT/(name+'.json')
    return json.loads(path.read_text()) if path.exists() else {}


def turnover(day,code,m):
    idx='1' if code.startswith('sh') else '0'
    url='https://push2his.eastmoney.com/api/qt/stock/kline/get?'+urlencode(dict(
        secid=idx+'.'+code[2:],fields1='f1,f2,f3',fields2='f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61',
        klt=101,fqt=0,beg=day.replace('-',''),end=day.replace('-','')),safe=',')
    data=nethttp.http_json(url,timeout=6,retry=0)['data']
    row=data['klines'][0].split(',')
    if data["code"]==code[2:] and row[0]==day and abs(float(row[2])-m['price'])<.011:
        return float(row[-1])

def exchange(day,code):
    data=query(reportName='RPT_DAILYBILLBOARD_DETAILSNEW',columns='SECURITY_CODE,TRADE_DATE,EXPLANATION',
               filter=f"(TRADE_DATE='{day}')",pageSize=500,pageNumber=1)
    assert all(iso(x['TRADE_DATE'])==day for x in data)
    return {"count":len(data),"listed":any(x["SECURITY_CODE"]==code[2:] for x in data)}

def live_board(day,code,kind):
    x=ht.dragon_tiger_list(day,kind)
    if x['trade_date']!=day or x['board_type']!=kind:
        return None
    selected=board_codes(x,day,kind)
    items=x["stock_items"]
    matches=[r for r in items if r.get('thscode')==code_to_ths(code)]
    return dict(valid=selected is not None, member=code in selected if selected is not None else None,
        seen=bool(matches) if kind=='org' else any(num(r.get("hot_money_net_value")) is not None for r in matches),
        count=x['count'],no_code=sum(not r.get('thscode') for r in items))

def notices(day,code):
    cutoff=int(datetime.fromisoformat(day+'T23:59:59+08:00').timestamp())
    rows=ht.news_notices(code,limit=35,ctime=str(cutoff))
    return [dict(date=r['date'],title=r['title']) for r in rows if iso(r['date']) and r['date']<=day][:30]

def collect_extra():
    m,f,x=load("inputs"),load("finance"),load("extra")
    for k,v in m.items():
        day,code=k.split('_')
        if code==HD:
            if day not in ('2026-12-11','2026-12-14'): continue
        elif assess(day,dict(v,turnover=10),f.get(k))['score']+(0 if k in f else 20)<40:
            continue
        calls={'turn':lambda:turnover(day,code,v),'board':lambda:exchange(day,code)}
        if code==HD or k in f or v['chg20']>=50:
            calls['notices']=lambda:notices(day,code)
        if day>='2025-12-23':
            for kind in ('all','org'):
                calls[kind]=lambda kind=kind:live_board(day,code,kind)
        target=x.setdefault(k,{})
        for key,fun in calls.items():
            if target.get(key)!=None:continue
            try:
                time.sleep(.25)
                target[key]=fun()
                atomic(OUT/'extra.json',x)
            except Exception as ex:
                print(k,key,type(ex).__name__)
        print(k,target.get('turn'),target.get('board'),len(target.get('notices',[])),target.get('all'))


def collect_details():
    x=load('extra')
    for k,e in x.items():
        if not (e.get('board') or {}).get('listed') or e.get('listed_details'):
            continue
        day,code=k.split('_')
        rows=query(reportName='RPT_DAILYBILLBOARD_DETAILSNEW',columns='ALL',
                   filter=f'(TRADE_DATE=\'{day}\')(SECURITY_CODE="{code[2:]}")',pageSize=50,pageNumber=1)
        assert all(iso(r['TRADE_DATE'])==day and r['SECURITY_CODE']==code[2:] for r in rows)
        e['listed_details']=[{f:r.get(f) for f in ['TURNOVERRATE','EXPLANATION','CLOSE_PRICE']} for r in rows]
        atomic(OUT/'extra.json',x)


if __name__=="__main__":
    collect_finance(load('inputs'))
    collect_extra()
    collect_details()
