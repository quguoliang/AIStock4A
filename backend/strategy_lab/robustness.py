"""冻结第六阶段规则。比较共同日期的账户收益，保留同日、区间内的相关性。"""
from itertools import combinations
from math import expm1, fsum, log
from random import Random
from statistics import median


def growth(log_return):
    return round(100*expm1(log_return),4)


def log_path(equity,initial):
    return [log(v/p) for v,p in zip(equity,[initial]+equity[:-1],strict=True)]


def resample_pair(a,b,width,draws=5000):
    """成对循环区块抽样，截取至原长度，不独立打散两条曲线。"""
    if len(a)!=len(b) or not 0<width<=len(a):
        raise ValueError("区块长度或交易日不匹配")
    rng = Random(70419+width)
    n = len(a)
    count,tail = divmod(n,width)
    def blocks(x,k):
        ext = x+x
        return [fsum(ext[i:i+k]) for i in range(n)]
    aa,bb,at,bt = blocks(a,width),blocks(b,width),blocks(a,tail),blocks(b,tail)
    differences = []
    for _ in range(draws):
        indices = [rng.randrange(n) for _ in range(count)]
        j = rng.randrange(n)
        differences.append(100*(expm1(sum(aa[i] for i in indices)+at[j])-
                                expm1(sum(bb[i] for i in indices)+bt[j])))
    differences.sort()
    return dict(days=width,draws=draws,low=round(differences[draws//40],3),
                median=round(median(differences),3),high=round(differences[-draws//40-1],3),
                nonpositive=sum(x<=0 for x in differences))


def selection(dates,paths):
    """半年度块对称拆分，仅诊断从全部组合中按累计收益选第一的后果。"""
    blocks = [(d[:4],int(d[5:7])>6) for d in dates]
    keys = sorted(set(blocks))
    if len(keys)%2 or len(keys)<2 or any(len(p)!=len(dates) for p in paths.values()):
        raise ValueError("需相同交易日、偶数个半年度块")
    groups = [[i for i,b in enumerate(blocks) if b==k] for k in keys]
    parts = {k:[fsum(x[i] for i in g) for g in groups] for k,x in paths.items()}
    rows = []
    for train in combinations(range(len(keys)),len(keys)//2):
        test = [i for i in range(len(keys)) if i not in train]
        a = {k:fsum(p[i] for i in train) for k,p in parts.items()}
        b = {k:fsum(p[i] for i in test) for k,p in parts.items()}
        best = min(a,key=lambda k:(-a[k],k))
        rows.append(dict(training=" ".join(str(i+1) for i in train),winner=best,
                         train=growth(a[best]),test=growth(b[best]),below=b[best]<median(b.values()),
                         test_rank=1+sum(v>b[best] for v in b.values())))
    return rows


def diagnostics(report):
    dates = report["dates"]["full"]
    paths = {k:log_path(v["full"],report["results"][k]["full"]["capital"])
             for k,v in report["equity"].items()}
    core = paths.pop("core")
    paths.pop("band")
    variants = {k:[x-y for x,y in zip(v,core,strict=True)] for k,v in paths.items()}
    splits = selection(dates,variants)
    rolling = []
    for year in sorted(set(d[:4] for d in dates))[2:]:
        def performance(k,train):
            return growth(fsum(v for d,v in zip(dates,variants[k]) if (d[:4]<year if train else d[:4]==year)))
        best = min(variants,key=lambda k:(-performance(k,True),k))
        rolling.append(dict(year=year,leader=best,train_relative=performance(best,True),
                            next_relative=performance(best,False),fixed_relative=performance("early_one",False)))
    return dict(n=len(splits),trials=len(variants),below=sum(r["below"] for r in splits),
                nonpositive=sum(r["test"]<=0 for r in splits),
                train_median=median(r["train"] for r in splits),test_median=median(r["test"] for r in splits),
                rolling=rolling,paired=[resample_pair(paths["early_one"],core,n) for n in (20,60,120)]),splits
