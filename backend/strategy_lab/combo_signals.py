"""第六阶段的收盘候选。逐日排序不依赖交易结果或未来的信号。"""
from statistics import pstdev

from .signals import Signal

NAMES = {
    "reversal":"超跌回升", "reclaim":"趋势回踩", "defense":"弱市低波",
    "early":"缩量埋伏", "pull":"突破回踩", "sector":"行业转强",
}
# 后三种复用第三阶段的入场条件。行业指数的覆盖不足以支持早期对照。
FROM_TAPE = ("reversal","reclaim","defense")


def scan(code,rows,index,market):
    prices = [r["close"] for r in rows]
    volume = [r["volume"] for r in rows]
    for i in range(274,len(rows)):
        c,prev = prices[i],prices[i-1]
        if not prev < c < 1.05*prev:
            continue
        d = rows[i]["date"]
        t = index[d]
        if code.startswith("bj") and d<"2021-11-15":
            continue
        if index[rows[i-60]["date"]] != t-60:
            continue
        rising,weak,benchmark = market[t]
        move = round((c/prev-1)*100,3)
        if move>=5:
            continue
        rs = 100*(c/prices[i-60]-benchmark)
        if (rising and prev<=.88*prices[i-21] and prev<=sum(prices[i-5:i])/5
                and c>sum(prices[i-4:i+1])/5 and 20*volume[i]>=sum(volume[i-19:i+1])):
            yield Signal(code,t,"reversal",NAMES["reversal"],round(100*(1-prev/prices[i-21]),5),move)
        if rs<=0:
            continue
        ma20 = sum(prices[i-19:i+1])/20
        if (prev <= sum(prices[i-20:i])/20 and c>ma20
                and prev<=.95*max(prices[i-20:i]) and volume[i]*20<sum(volume[i-19:i+1])
                and ma20>sum(prices[i-59:i+1])/60>sum(prices[i-119:i+1])/120):
            yield Signal(code,t,"reclaim",NAMES["reclaim"],round(rs,5),move)
        if (weak and rising and prev<=sum(prices[i-10:i])/10 and c>sum(prices[i-9:i+1])/10
                and c>sum(prices[i-119:i+1])/120):
            vol = pstdev(prices[j]/prices[j-1]-1 for j in range(i-19,i+1))
            yield Signal(code,t,"defense",NAMES["defense"],round(-100*vol,6),move)


def regimes(bench):
    closes = [b["close"] for b in bench.values()]
    return [(c>closes[t-1],c<=sum(closes[t-59:t+1])/60,c/closes[t-60])
            if t>=60 else (False,False,1.) for t,c in enumerate(closes)]


def leaders(sectors,t):
    if t<5:
        return None
    ranks = sorted(((p[t]/p[t-5]-1,k) for k,p in sectors.items()
                    if p[t] and p[t-5]),reverse=True)
    if len(ranks)<110:
        return None
    return {k for r,k in ranks[:10] if r>0}


def rotation(ctx,t,pool):
    # 关联仅算到昨日。没有历史成分股，不能用当前成分倒推。
    if not pool:
        return None
    now,old = leaders(ctx.sectors,t),leaders(ctx.sectors,t-5)
    if now is None or old is None or not now-old:
        return None
    for e in pool[:5]:
        proxy = ctx.industry(e.code,t-1)
        if proxy in now-old:
            return Signal(e.code,t,"sector",proxy,e.rs,e.move)
    return None
