"""板块资金雷达 · 每日盘后一张表（资金流 → 强势股 → 理由）。

设计纪律：
  1. 单日资金流只是噪音，必须把当日 / 近 5 日 / 近 20 日一起摆出来看连续性；
  2. 理由只从本地资讯原文 + 规则生成，没有消息就写「资金驱动 · 无明确催化」，
     绝不编造涨停原因；
  3. 不调用 dragon_tiger()——当天 15:05 后它会把「榜还没出」的空结果永久缓存；
  4. 资金流走 sectorflow.ranking()，它自带东财 → 腾讯 → 磁盘三级回落；
     live=False 时只读磁盘缓存，用于测试与离线重建，绝不发网络请求。

落盘：{DATA_DIR}/radar/flow-radar-{date}.json
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime

from data_paths import DATA_DIR

OUT_DIR = os.path.join(DATA_DIR, "radar")
_ROMAN = re.compile(r"[ⅠⅡⅢⅣⅤ]")
# 硬催化只认「政策 / 业绩 / 订单 / 供给事件」这类可验证事实，
# 产业进展、海外映射、复盘式标题一律归入软催化，避免把情绪叙事包装成硬逻辑。
_HARD_CATS = {"cn_policy", "commodity", "国内政策", "商品/汇率"}
_HARD_KW = re.compile(
    r"政策|补贴|规划|订单|中标|业绩|净利|营收|涨价|提价|减产|停产|"
    r"暂停出口|出口管制|禁运|配额|获批|投产|扩产|收购|重组"
)


def _day(day: str | None = None) -> str:
    d = (day or "").strip()
    if not d:
        try:
            from scheduler.calendar import last_trading_day
            d = last_trading_day().isoformat()
        except Exception:
            d = datetime.now().strftime("%Y-%m-%d")
    return d


def _path(day: str) -> str:
    return os.path.join(OUT_DIR, f"flow-radar-{day}.json")


def _dump(path: str, obj: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _clean(s) -> str:
    return _ROMAN.sub("", str(s or "")).strip()


def _rank_rows(live: bool = True) -> tuple[list[dict], dict]:
    """取板块资金排行。live=True 走三级回落；False 只读磁盘缓存。"""
    from datasource import sectorflow

    if live:
        d = sectorflow.ranking()
        rows = d.get("rows") or []
        meta = {"source": d.get("source"), "stale": bool(d.get("stale")),
                "asof": d.get("asof"), "note": d.get("note") or ""}
    else:
        with open(sectorflow.RANK_CACHE, encoding="utf-8") as fh:
            d = json.load(fh)
        rows = d.get("rows") or []
        meta = {"source": f"{d.get('source')}-file", "stale": True,
                "asof": d.get("saved_at"), "note": "离线模式：只读磁盘资金流缓存"}
    rows = sectorflow.attach_local(rows)
    return rows, meta


def _strength_index(day: str, auto_scan: bool = True) -> tuple[dict, str | None]:
    """按行业聚合 screener 强势股。返回 {归一化行业名: 统计} 与实际使用的日期。

    auto_scan=True（线上模式）时，若当天快照缺失则现场补扫一次——数据来自
    腾讯快照、零东财请求。这是防时序错位的第二道保险：即使 15:52 的定时
    扫描漏跑，或 catchup 补跑时雷达抢在扫描之前，也不会再拿 T-1 强势股。
    offline 重建传 False，保持全程零网络。
    """
    import screener

    d = None
    used = None
    try:
        d = screener.load(day)
        used = day
    except Exception:
        pass
    if not d and auto_scan:
        try:
            scanned = screener.scan()
            # 只接受行情日期确为目标日的快照，避免补跑历史日时误用当天数据
            if (scanned or {}).get("date") == day:
                d, used = scanned, day
        except Exception as e:  # noqa: BLE001
            print(f"[资金雷达] 现场补扫强势股失败：{type(e).__name__}: {e}", flush=True)
    if not d:
        try:
            d = screener.load()
            used = (d or {}).get("quote_date") or (d or {}).get("date")
        except Exception:
            d = None
    out: dict[str, dict] = {}
    for it in (d or {}).get("items") or []:
        ind = _clean(it.get("industry"))
        if not ind:
            continue
        g = out.setdefault(ind, {"strong": 0, "limit": 0, "leaders": []})
        g["strong"] += 1
        chg = float(it.get("chg") or 0)
        if chg >= 9.8:
            g["limit"] += 1
        g["leaders"].append({"code": it.get("code"), "name": it.get("name"), "chg": chg})
    for g in out.values():
        g["leaders"] = sorted(g["leaders"], key=lambda x: x["chg"], reverse=True)[:3]
    return out, used


def _news_index(day: str) -> tuple[dict, dict, str | None]:
    """按板块 code / name 聚合资讯。返回 (by_code, by_name, 实际日期)。"""
    import news

    d = None
    used = None
    try:
        d = news.load(day)
        used = day
    except Exception:
        pass
    if not d:
        try:
            d = news.load()
            used = (d or {}).get("date")
        except Exception:
            d = None
    by_code: dict[str, list[dict]] = {}
    by_name: dict[str, list[dict]] = {}
    heat: dict[str, dict] = {}
    for h in (d or {}).get("sector_heat") or []:
        heat[str(h.get("code") or "").lower()] = h
    for it in (d or {}).get("items") or []:
        # 带上完整原文与来源，前端点「相关资讯」可直接看内容/出处，不再只给一句话
        rec = {"id": it.get("id"), "title": it.get("title"), "impact": it.get("impact"),
               "logic": it.get("logic"), "confidence": it.get("confidence"),
               "category": it.get("category"), "category_name": it.get("category_name"),
               "horizon": it.get("horizon"), "time": it.get("time"),
               "source": it.get("source"), "url": it.get("url"),
               "summary": it.get("summary"), "impact_note": it.get("impact_note"),
               "sources": it.get("sources") or [], "keywords": it.get("keywords") or [],
               "stocks": it.get("stocks") or [], "codes": it.get("codes") or []}
        for s in it.get("sectors") or []:
            c = str(s.get("code") or "").lower()
            if c:
                by_code.setdefault(c, []).append({**rec, "note": s.get("note"), "dir": s.get("dir")})
            n = _clean(s.get("name"))
            if n:
                by_name.setdefault(n, []).append({**rec, "note": s.get("note"), "dir": s.get("dir")})
    return {"by_code": by_code, "by_name": by_name, "heat": heat}, heat, used


def _continuity(main, main5, main20) -> str:
    vals = [v for v in (main, main5, main20) if isinstance(v, (int, float))]
    if len(vals) < 3:
        return "数据不足"
    pos = sum(1 for v in vals if v > 0)
    if pos == 3:
        return "3/3 连续流入"
    if pos == 2 and main > 0:
        return "2/3 偏流入"
    if pos == 1 and main > 0:
        return "仅当日流入"
    if pos == 0:
        return "3/3 持续流出"
    return "资金分歧"


def _position(stage, sub) -> str:
    if stage is None:
        return "位置未知"
    s = int(stage)
    sub = str(sub or "")
    if s == 1:
        return "筑底预热"
    if s == 2:
        return "启动确认" if "突破" in sub else "主升演绎"
    if s == 3:
        return "高位预警"
    return "退潮修复"


def _reason(name: str, main, main_pct, main5, main20, chg, continuity, diverge,
            strong, limit, leaders, hits) -> dict:
    """板块级归因。causes 只写有证据的事实，confidence 按证据强度分档。"""
    def yi(v):
        return "—" if v is None else f"{v / 1e8:+.2f}亿"

    causes = [{
        "type": "资金",
        "text": f"主力净额 {yi(main)}（净占比 {main_pct:+.2f}%），近5日 {yi(main5)}、近20日 {yi(main20)}；{continuity}",
    }]
    leader_txt = "、".join(f"{x['name']} {x['chg']:+.1f}%" for x in (leaders or []) if x.get("name"))
    causes.append({
        "type": "结构",
        "text": (f"板块 {chg:+.2f}%，强势股 {strong} 只、涨停 {limit} 只"
                 + (f"，领涨 {leader_txt}" if leader_txt else "")),
    })
    if diverge:
        causes.append({"type": "背离", "text": diverge})

    good = [h for h in hits if h.get("impact") == "利多"]
    bad = [h for h in hits if h.get("impact") == "利空"]

    def is_hard(h: dict) -> bool:
        if h.get("impact") != "利多" or h.get("confidence") != "高":
            return False
        if str(h.get("category") or "") in _HARD_CATS:
            return True
        if str(h.get("category_name") or "") in _HARD_CATS:
            return True
        text = f"{h.get('title') or ''} {h.get('logic') or ''}"
        return bool(_HARD_KW.search(text))

    hard = [h for h in good if is_hard(h)]
    soft = [h for h in good if not is_hard(h)]

    if hard:
        kind = "hard"
        headline = f"主力持续流入 + 硬催化：{hard[0]['title']}"
    elif soft:
        kind = "soft"
        headline = f"资金流入叠加题材/情绪催化：{soft[0]['title']}"
    elif bad and not good:
        kind = "headwind"
        headline = f"资金流入但消息面偏空：{bad[0]['title']}"
    else:
        lead_an = next((x for x in (leaders or []) if (x.get("anomaly") or {}).get("content") or (x.get("anomaly") or {}).get("keywords")), None)
        if lead_an:
            an = lead_an["anomaly"]
            kw = "、".join((an.get("keywords") or [])[:4])
            snippet = kw or an["content"][:48]
            kind = "soft"
            headline = f"资金流入 · 领涨异动催化（{lead_an.get('name')}：{snippet}）"
            causes.append({
                "type": "异动",
                "text": f"同花顺异动解读（{lead_an.get('name')}）：{an.get('content', '')[:120]}",
            })
        else:
            kind = "flow"
            headline = f"资金驱动 · 无明确催化（{continuity}）"

    if hits:
        top = (hard or soft or bad or hits)[0]
        causes.append({
            "type": "消息",
            "text": f"命中资讯 {len(hits)} 条（利多 {len(good)} / 利空 {len(bad)}）：{top['title']}"
                    + (f" · {top['logic']}" if top.get("logic") else ""),
        })

    if kind == "hard" and continuity.startswith("3/3") and strong >= 3:
        conf = "high"
    elif kind in ("hard", "soft") or continuity.startswith(("3/3", "2/3")):
        conf = "medium"
    else:
        conf = "low"
    return {"headline": headline, "causes": causes[:4], "kind": kind, "confidence": conf}


def build(day: str | None = None, live: bool = True, verbose: bool = False) -> dict:
    """构建某交易日的板块资金雷达并落盘。live=False 时全程零网络。"""
    day = _day(day)
    rows, flow_meta = _rank_rows(live)
    strength, strength_day = _strength_index(day, auto_scan=live)
    nidx, heat, news_day = _news_index(day)

    # 线上模式叠加同花顺领涨股异动解读与热股排名（live=False 全程零网络）
    if live:
        try:
            from datasource import hithink as _ht
            if _ht.available():
                lcodes = list(dict.fromkeys(
                    x["code"] for st in strength.values()
                    for x in (st.get("leaders") or []) if x.get("code")
                ))
                amap = _ht.anomaly_analysis(lcodes) if lcodes else {}
                hmap = {h["code"]: h["rank"] for h in (_ht.hot_stock_list("day", 100) or []) if h.get("code")}
                today_s = datetime.now().strftime("%Y-%m-%d")
                for st in strength.values():
                    for x in st.get("leaders") or []:
                        c = x.get("code")
                        if c in amap and (amap[c].get("date") == day or (not amap[c].get("date") and day == today_s)):
                            x["anomaly"] = {"tag": amap[c].get("tag"),
                                            "keywords": amap[c].get("keywords") or [],
                                            "content": amap[c].get("content") or ""}
                        if c in hmap and day == today_s:
                            x["hot_rank"] = hmap[c]
                flow_meta["anomaly_source"] = "hithink"
        except Exception:
            pass

    out_rows = []
    for r in rows:
        main = r.get("main")
        if main is None:
            continue
        chg = r.get("chg")
        code = str(r.get("code") or "").lower()
        name = r.get("name") or ""
        key = _clean(name)
        hits = list(nidx["by_code"].get(code) or [])
        if not hits:
            hits = list(nidx["by_name"].get(key) or [])
        hits.sort(key=lambda h: (h.get("confidence") == "高", h.get("impact") == "利多"))
        st = strength.get(key) or {}
        continuity = _continuity(main, r.get("main5"), r.get("main20"))
        diverge = None
        if chg is not None:
            if main > 0 and chg < 0:
                diverge = "资金净流入但板块下跌，价格与资金背离，留意统计口径与被动调仓"
            elif main < 0 and chg > 0:
                diverge = "资金净流出但板块上涨，警惕拉高出货或散户驱动"
        out_rows.append({
            "bk": r.get("bk"), "name": name, "code": code or None,
            "local_name": r.get("local_name"), "match": r.get("match"),
            "stage": r.get("stage"), "sub": r.get("sub"), "rs60": r.get("rs60"),
            "position": _position(r.get("stage"), r.get("sub")),
            "chg": chg, "main": main, "main_pct": r.get("main_pct"),
            "main5": r.get("main5"), "main20": r.get("main20"),
            "continuity": continuity, "diverge": diverge,
            "strong_count": st.get("strong", 0), "limit_count": st.get("limit", 0),
            "leaders": st.get("leaders") or [],
            "heat": heat.get(code) or None,
            "news": hits[:4],
            "reason": _reason(name, main, r.get("main_pct") or 0, r.get("main5"),
                              r.get("main20"), chg or 0, continuity, diverge,
                              st.get("strong", 0), st.get("limit", 0),
                              st.get("leaders") or [], hits),
        })
    out_rows.sort(key=lambda x: x["main"], reverse=True)

    out = {
        "date": day,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(out_rows),
        "source": {**flow_meta, "screener": strength_day, "news": news_day},
        "rule": ("单日资金流仅为噪音，须结合 5/20 日连续性与价格背离；理由只取本地资讯原文，"
                 "无消息标「资金驱动 · 无明确催化」；不含龙虎榜（避免当日空榜永久缓存）。"),
        "rows": out_rows,
    }
    _dump(_path(day), out)
    if verbose:
        top = out_rows[:3]
        print(f"[资金雷达] {day} · {len(out_rows)} 个板块 · 资金源 {flow_meta.get('source')}", flush=True)
        for r in top:
            print(f"   {r['name']} {r['main'] / 1e8:+.2f}亿 {r['continuity']} · {r['reason']['headline'][:40]}", flush=True)
    return out


def load(day: str | None = None) -> dict | None:
    """读落盘雷达。day 不传取最近一期。"""
    if day:
        p = _path(day)
        if not os.path.exists(p):
            return None
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    if not os.path.isdir(OUT_DIR):
        return None
    names = sorted((f[:-5] for f in os.listdir(OUT_DIR)
                    if re.fullmatch(r"flow-radar-\d{4}-\d{2}-\d{2}\.json", f)), reverse=True)
    if not names:
        return None
    with open(os.path.join(OUT_DIR, names[0] + ".json"), encoding="utf-8") as fh:
        return json.load(fh)


def dates(limit: int = 20) -> list[str]:
    if not os.path.isdir(OUT_DIR):
        return []
    names = sorted((f[11:-5] for f in os.listdir(OUT_DIR)
                    if re.fullmatch(r"flow-radar-\d{4}-\d{2}-\d{2}\.json", f)), reverse=True)
    return names[:max(1, min(int(limit), 60))]
