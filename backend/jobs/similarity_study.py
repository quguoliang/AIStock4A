"""独立离线研究。仅读取冻结日线、收盘信号和研究文件，输出至 reports/similarity_study。

从 backend 运行 ASTOCK_DATA_DIR=<历史数据副本> python -m jobs.similarity_study。
回放使用原研究的成交、费用和风控。相似分组只处理突破候选，保留补充策略。
"""
from __future__ import annotations

from collections import defaultdict
from heapq import nlargest
import json
from random import Random
from statistics import fmean

from engines import compare, similar
from jobs import account_link_study as account
from jobs.filter_history import BASE, DAYS, END, IDX, LONG, read, series, write_csv
from jobs.rebuild_fq_cache import _drift
from jobs.verify_close import _dev
from strategy_lab.signals import NO_BUY, NO_SELL, open_flags

OUT = BASE / "similarity_study"
CUT = "2025-01-01"
WINDOW = 60
THRESHOLD = 75
PRICES = ("open", "close", "low", "high")


def chart_at(code, rows, j, window=WINDOW):
    """只保留信号日及此前的价格。按该日因子换回前复权，量比另预热 19 根。"""
    scale = rows[j]["raw_close"] / rows[j]["close"]
    part = rows[max(0, j - window - 18):j + 1]
    return dict(code=code, dates=[r["date"] for r in part],
                bars=[[round(r[k] * scale, 2) for k in PRICES] for r in part],
                volumes=[r["volume"] for r in part])


def forward(rows, pos, code, i, delay):
    """独立的五开盘间隔收益。买不到则放弃，卖不出则继续等。"""
    start = i + delay
    if start >= len(DAYS):
        return None

    def executable(t, mask):
        j = pos.get(DAYS[t])
        if j is None or j < 1:
            return False
        b = rows[j]
        return not (open_flags(code, b["open"], rows[j-1]["close"], b["raw_open"], DAYS[t]) & mask)

    if not executable(start, NO_BUY):
        return None
    for t in range(start + 5, len(DAYS)):
        if executable(t, NO_SELL):
            a, b = rows[pos[DAYS[start]]], rows[pos[DAYS[t]]]
            return t, round(100 * (b["open"] * .9987 / (a["open"] * 1.0008) - 1), 5)
    return None


def audit_one(code, source, old, rows, pos):
    """只对同一交易日的行情做比较。缺少参考价不视为通过。"""
    day = old[-1]["date"]
    out = dict(代码=code, 缓存=source, 日期=day, 重合根数=0, 原收盘=old[-1]["close"],
               参考收盘="", 末根偏差="", 前段比="", 后段比="", 漂移="", 口径="缺同日参考")
    if day not in pos:
        return out
    j = pos[day]
    factor = rows[j]["raw_close"] / rows[j]["close"]
    ref = [dict(date=x["date"], close=x["close"] * factor) for x in rows[:j+1]]
    n = sum(x["date"] in pos and x["date"] <= day for x in old)
    early, late, bad = _drift(old, ref)
    close = rows[j]["raw_close"]
    out.update(参考收盘=close, 末根偏差=int(_dev(old[-1]["close"], close)), 重合根数=n,
               口径="可核对" if n >= 40 else "仅核末根")
    if n >= 40:
        out.update(前段比=early, 后段比=late, 漂移=int(bad))
    return out


def load_cache():
    raw = BASE.parent / "raw" / "klines.json"
    out = defaultdict(dict)

    def stock(c):
        return c.startswith(("sh", "sz", "bj")) and len(c) == 8 and not c.startswith(("sh000", "sz399"))
    if raw.exists():
        for c, item in json.loads(raw.read_text()).items():
            nodes = item.get("nodes") if isinstance(item, dict) else item
            if stock(c) and nodes:
                out[c]["日线"] = nodes
    for p in (BASE.parent / "snapshot/charts").glob("*.json"):
        if stock(p.stem):
            chart = json.loads(p.read_text())
            nodes = [dict(date=d, close=b[1]) for d, b in zip(chart["dates"], chart["bars"])]
            if nodes:
                out[p.stem]["图表"] = nodes
    return out


def rebuild_one(code, rows, j, folder):
    """从冻结日线整段重算，保存研究副本和校验结果。"""
    from engines.chart import chart_payload
    from engines.pivot import scan
    from engines.stage import compute_series
    from jobs.filter_history import BENCH
    ratio = rows[j]["raw_close"] / rows[j]["close"]
    past = [{**r, **{k: r[k]*ratio for k in PRICES}} for r in rows[:j+1]]
    bench = {d: bar["close"] for d, bar in BENCH.items() if d <= past[-1]["date"]}
    seq = compute_series(past, bench, keep=len(past))
    if not seq:
        return
    pivots, signals = scan(past, seq)
    payload = chart_payload(code, code, past, seq, pivots, signals)
    assert payload["dates"][-1] == past[-1]["date"]
    assert not _dev(payload["bars"][-1][1], rows[j]["raw_close"])
    new = [dict(date=d, close=b[1]) for d, b in zip(payload["dates"], payload["bars"])]
    assert not _drift(new, past)[2]
    (folder / f"{code}.json").write_text(json.dumps(payload, ensure_ascii=False))


def prepare():
    ledger = read(BASE / "strategy_lab/earlier/focus5.csv") + read(BASE / "market_effect/signals.csv")
    checks, daily, scores = {}, defaultdict(list), {}
    wanted = defaultdict(set)
    for r in ledger:
        i, c = IDX[r["day"]], r["code"]
        assert (i, c) not in scores
        daily[i].append({"code": c})
        scores[i, c] = int(r["score"])
        wanted[c].add(i)
        checks[i, c] = (IDX[r["sell"]], float(r["net"])) if r["sell"] else None
    cache = load_cache()
    scans = {}
    for p in sorted((BASE.parent / "screener").glob("*.json")):
        if p.stem in IDX:
            i = IDX[p.stem]
            scans[i] = json.loads(p.read_text())["items"]
            for r in scans[i]:
                wanted[r["code"]].add(i)
    charts, outcomes, audit = defaultdict(dict), {}, []
    rebuilt = OUT / "charts"
    rebuilt.mkdir(exist_ok=True)
    for c, rows in series(set(wanted) | set(cache)):
        pos = {r["date"]: j for j, r in enumerate(rows)}
        for kind, old in cache.pop(c, {}).items():
            record = audit_one(c, kind, old, rows, pos)
            audit.append(record)
            if kind == "图表" and (record["漂移"] or record["末根偏差"]):
                rebuild_one(c, rows, pos[record["日期"]], rebuilt)
        for i in wanted[c]:
            j = pos.get(DAYS[i])
            if j is None:
                continue
            charts[i][c] = chart_at(c, rows, j)
            if (i, c) in scores:
                for delay in (1, 2):
                    outcomes[i, c, delay] = forward(rows, pos, c, i, delay)
    for c, types in cache.items():
        for kind, old in types.items():
            audit.append(audit_one(c, kind, old, [], {}))
    write_csv(OUT / "行情核对.csv", audit)
    for key, ref in checks.items():
        # 早期原账本于 2021 年末截断，仅核对当时已知结果；连续研究按实际可卖日补齐。
        result = outcomes[(*key, 1)]
        if result and DAYS[key[0]] <= "2021-12-31" < DAYS[result[0]]:
            result = None
        if result != ref:
            raise ValueError(f"未复现原始信号 {key}, 原记录 {ref}, 重算 {outcomes.get((*key,1))}")
    print(f"复核日线与图表 {len(audit)} 份，逐笔复现 {len(checks)} 条", flush=True)
    for i, pool in scans.items():
        result = similar.scan_pool(pool, charts[i], date=DAYS[i])
        (OUT / f"异动池-{DAYS[i]}.json").write_text(json.dumps(result, ensure_ascii=False))
        print(DAYS[i], result["covered"], result["stats"], flush=True)
        # 固定原缓存股票范围，仅替换已识别漂移的图，分开看复权与覆盖率变化。
        saved, repaired = {}, {}
        replaced = []
        for row in pool:
            c = row["code"]
            if c not in charts[i]:
                continue
            file = BASE.parent / "snapshot/charts" / f"{c}.json"
            if not file.is_file():
                continue
            original = json.loads(file.read_text())
            if original["dates"][-1] != DAYS[i]:
                continue
            saved[c] = repaired[c] = original
            correction = rebuilt / file.name
            if correction.exists() and any(a["代码"] == c and a["缓存"] == "图表" and
                                           (a["漂移"] or a["末根偏差"]) for a in audit):
                repaired[c] = json.loads(correction.read_text())
                replaced.append(c)
        before, after = [similar.scan_pool(pool, cs, date=DAYS[i]) for cs in (saved, repaired)]

        def memberships(result):
            return {m["code"]: sorted(x["code"] for x in group["members"])
                    for group in result["groups"] for m in group["members"]}

        a, b = memberships(before), memberships(after)
        comparison = dict(缓存数=len(saved), 替换数=len(replaced), 原分组=before["stats"],
                          修正分组=after["stats"], 成员关系改变=sum(a.get(c) != b.get(c) for c in saved))
        (OUT / f"同范围复核-{DAYS[i]}.json").write_text(json.dumps(comparison, ensure_ascii=False, indent=2))
    return daily, scores, charts, outcomes


def leaders(groups, scores, i):
    """每组只留当日原始质量分最高者，同分取代码靠前者。代表股只表示走势居中。"""
    for g in groups:
        members = [m["code"] for m in g["members"]]
        lead = min(members, key=lambda c: (-scores[i, c], c))
        yield lead, g["rep"], members


def pairs_study(daily, scores, charts, outcomes):
    # 更宽的候选集合仅做信号层观察，不替代账户收益。
    grouped = []
    for i in sorted(daily):
        if len(daily[i]) < 2:
            continue
        result = similar.scan_pool(daily[i], charts[i], date=DAYS[i])
        for lead, rep, members in leaders(result["groups"], scores, i):
            for delay in (1, 2):
                def net(c):
                    v = outcomes[i, c, delay]
                    return v[1] if v is not None else None
                a = net(lead)
                others = [net(c) for c in members if c != lead and net(c) is not None]
                valid = a is not None and bool(others)
                grouped.append(dict(日期=DAYS[i], 执行=delay, 最高分股=lead, 代表股=rep,
                                    组成=" ".join(members), 最高分股收益=a, 其余成交数=len(others),
                                    其余均值=fmean(others) if others else None,
                                    差值=a-fmean(others) if valid else None))
    write_csv(OUT / "同组对照.csv", grouped)
    summary = []
    for label, start, end in (("全部", LONG, END), ("早期", LONG, "2024-12-31"), ("后段", CUT, END)):
        for delay in (1, 2):
            all_rows = [r for r in grouped if start <= r["日期"] <= end and r["执行"] == delay]
            matched = [r for r in all_rows if r["差值"] is not None]
            by_day = defaultdict(list)
            for r in matched:
                by_day[r["日期"]].append(r["差值"])
            if not matched:
                continue
            summary.append(dict(区间=label, 执行=delay, 总组数=len(all_rows), 可比组=len(matched),
                                可比日=len(by_day), 最高分股=fmean(r["最高分股收益"] for r in matched),
                                其余=fmean(r["其余均值"] for r in matched),
                                等组差=fmean(r["差值"] for r in matched),
                                等日差=fmean(map(fmean, by_day.values())),
                                胜组占比=fmean(100 * (r["差值"] > 0) for r in matched)))
    write_csv(OUT / "同组汇总.csv", summary)
    print("同组分析完成", len(grouped)//2, flush=True)


def group_masks(core, scores, charts):
    masks = {name: set() for name in ("原规则", "质量优先", "代表股", "质量70", "质量80")}
    rows = []
    for i, batch in enumerate(core):
        if len(batch["break"]) < 2:
            continue
        pool = [{"code": e.code} for e in batch["break"]]
        for label, threshold in (("质量优先", THRESHOLD), ("质量70", 70), ("质量80", 80)):
            d = similar.scan_pool(pool, charts[i], date=DAYS[i], threshold=threshold)
            assert not d["excluded"] and d["to"] == DAYS[i]
            for lead, rep, members in leaders(d["groups"], scores, i):
                masks[label].update((i, c) for c in members if c != lead)
                if threshold == THRESHOLD:
                    masks["代表股"].update((i, c) for c in members if c != rep)
                    rows.append(dict(日期=DAYS[i], 质量优先=lead, 代表股=rep,
                                     组成=" ".join(members), 剔除数=len(members)-1))
    write_csv(OUT / "主策略分组.csv", rows)
    return masks


def nearest_filter(core, daily, charts, outcomes):
    """独立探索。用早期已结案的五日样本匹配后段信号，禁止未来标签进入样本库。"""
    library, rejected, log = [], set(), []
    for i in sorted(daily):
        if DAYS[i] >= CUT:
            continue
        prepared, _ = similar._prepared(daily[i], charts[i], WINDOW, DAYS[i])
        for c, s in prepared.items():
            result = outcomes[i, c, 1]
            if result and DAYS[result[0]] < CUT:
                library.append((i, c, s["fp"], s["close_idx"], s["vol"], result))
    for i, batch in enumerate(core):
        if DAYS[i] < CUT or not batch["break"]:
            continue
        pool = [{"code": e.code} for e in batch["break"]]
        targets, _ = similar._prepared(pool, charts[i], WINDOW, DAYS[i])
        for c, s in targets.items():
            # 取不同股票。训练样本的卖出日早于待预测形态的首日。
            cutoff = IDX[s["dates"][0]]
            coarse = nlargest(6, ((compare.pearson(s["fp"], fp), k)
                                  for k, (_, other, fp, _, _, result) in enumerate(library)
                                  if other != c and result[0] < cutoff))
            matches = []
            for _, k in coarse:
                day, other, _, close, vol, result = library[k]
                score = compare.pair_similarity(s["close_idx"], close, s["vol"], vol)["score"]
                if score is not None and score >= THRESHOLD:
                    matches.append((DAYS[day], other, score, result[1]))
            avg = fmean(m[-1] for m in matches) if matches else None
            veto = len(matches) >= 3 and avg <= 0
            if veto:
                rejected.add((i, c))
            log.append(dict(日期=DAYS[i], 代码=c, 匹配数=len(matches), 历史均值=avg, 排除=veto,
                            匹配样本=json.dumps(matches), 实际五日=(outcomes[i, c, 1] or (None, None))[1]))
    write_csv(OUT / "历史形态匹配.csv", log)
    return rejected


EXECUTIONS = {"正常": {}, "仅买晚一天": dict(delay=2), "仅卖晚一天": dict(lag=1),
              "买卖晚一天": dict(delay=2, lag=1), "费用翻倍": dict(costs=2)}
PERIODS = {"全部": (LONG, END), "早期": (LONG, "2024-12-31"), "后段": (CUT, END)}


def filtered(data, rejected):
    ctx, core, picks, feats, names = data
    new = [{"break": [e for e in g["break"] if (i, e.code) not in rejected]}
           for i, g in enumerate(core)]
    return ctx, new, picks, feats, names


def matched_random(replay, repeats=100):
    """每组仍只留一只，固定随机种子。随机对照保留决策日期及当天删股数量。"""
    groups = [(IDX[r["日期"]], r["组成"].split()) for r in read(OUT / "主策略分组.csv")]
    rng = Random(75)
    rows = []
    for k in range(repeats):
        dropped = set()
        for i, members in groups:
            keep = rng.choice(members)
            dropped.update((i, c) for c in members if c != keep)
        for period in ("全部", "后段"):
            for setting in ("正常", "买卖晚一天"):
                run = replay(dropped, *PERIODS[period], **EXECUTIONS[setting])
                rows.append(dict(序号=k, 期间=period, 执行=setting,
                                 收益=run["total"], 回撤=run["dd"]))
    write_csv(OUT / "组内随机对照.csv", rows)


def sensitivity_by_day(replay, mask):
    """每次只撤销一天的分组筛选。重跑完整账户以保留资金占用和风控的后续影响。"""
    rows = []
    for period in ("全部", "后段"):
        start, end = PERIODS[period]
        for setting in ("正常", "买卖晚一天"):
            kwargs = EXECUTIONS[setting]
            ref = replay(set(), start, end, **kwargs)
            full = replay(mask, start, end, **kwargs)
            for i in sorted({t for t, _ in mask if start <= DAYS[t] <= end}):
                restore = {k for k in mask if k[0] == i}
                r = replay(mask - restore, start, end, **kwargs)
                rows.append(dict(期间=period, 执行=setting, 取消筛选日=DAYS[i],
                                 恢复候选=" ".join(sorted(c for _, c in restore)),
                                 收益=r["total"], 回撤=r["dd"],
                                 对原规则收益差=round(r["total"]-ref["total"], 5),
                                 对质量优先收益差=round(r["total"]-full["total"], 5)))
    write_csv(OUT / "单日敏感性.csv", rows)


def account_study(daily, scores, charts, outcomes):
    from jobs.drawdown_recovery_study import get_market
    market = get_market()
    data = account.h.pk.research.prepare_strategy_data()
    inputs = account.h.prev.Inputs(data)
    masks = group_masks(data[1], scores, charts)
    print("主信号", sum(len(g["break"]) for g in data[1]), "剔除", {k: len(v) for k,v in masks.items()}, flush=True)
    masks["历史形态"] = nearest_filter(data[1], daily, charts, outcomes)
    old = {(r["底仓"], r["卖法"], r["情景"]): r for r in
           read(BASE / "drawdown_recovery_study/账户对照.csv") if r["方案"] == "old"}
    ledger, daily_nav, months = [], [], []
    for book, key, label in (("base", "top6", "动态联动"), ("base", "ref", "现有卖法"),
                             ("sparse", "top6", "低频联动")):
        def replay(blocked, start, end, **kwargs):
            return account.replay(filtered(data, blocked), inputs, market, book, key,
                                  start=start, end=end, **kwargs)
        for period, (start, end) in PERIODS.items():
            for setting, kwargs in EXECUTIONS.items():
                ref = replay(set(), start, end, **kwargs)
                if (period in ("全部", "后段") and setting == "正常"):
                    saved = old[book, key, "2020起" if period == "全部" else "2025起"]
                    assert abs(float(saved["累计收益"]) - ref["total"]) < 1e-4
                    assert abs(float(saved["最大回撤"]) - ref["dd"]) < 1e-4
                for rule, mask in masks.items():
                    if rule == "历史形态" and period != "后段":
                        continue
                    r = replay(mask, start, end, **kwargs) if mask else ref
                    df = r["curve"]
                    ledger.append(dict(组合=label, 期间=period, 开始=df[0]["day"], 结束=df[-1]["day"],
                                       执行=setting, 方案=rule, 收益=r["total"], 回撤=r["dd"],
                                       收益差=round(r["total"]-ref["total"], 5),
                                       回撤差=round(r["dd"]-ref["dd"], 5),
                                       开仓=len(r["entries"]), 原有缺席=len(ref["entries"]-r["entries"]),
                                       新增=len(r["entries"]-ref["entries"]),
                                       日均仓位=round(fmean(p["exposure"] for p in df), 4),
                                       锁定=r["blocked"], 期末权益=r["end"]))
                    if label == "动态联动" and setting in ("正常", "买卖晚一天"):
                        daily_nav.extend(dict(期间=period, 方案=rule, 执行=setting, **row) for row in df)
        if label != "动态联动":
            continue
        matched_random(replay)
        sensitivity_by_day(replay, masks["质量优先"])
        # 固定 24 个月，每月第一个交易日起，按全新账户重放，不拼接收益。
        starts = [i for i, d in enumerate(DAYS) if d >= LONG and d[:7] != DAYS[i-1][:7]]
        for a, b in zip(starts, starts[24:]):
            for setting in ("正常", "买卖晚一天"):
                for rule in ("原规则", "质量优先", "代表股"):
                    r = replay(masks[rule], DAYS[a], DAYS[b-1], **EXECUTIONS[setting])
                    months.append(dict(开始=DAYS[a], 结束=DAYS[b-1], 执行=setting,
                                       方案=rule, 收益=r["total"], 回撤=r["dd"]))
    write_csv(OUT / "账户对照.csv", ledger)
    write_csv(OUT / "逐日净值.csv", daily_nav)
    write_csv(OUT / "两年滚动.csv", months)
    print("账户回放完成", len(ledger), "滚动窗口", len(months), flush=True)


def main():
    OUT.mkdir(exist_ok=True)
    data = prepare()
    account_study(*data)
    pairs_study(*data)


if __name__ == "__main__":
    main()
