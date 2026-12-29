"""独立主题检索。自动同步和手动联网共享采集入口，离线导入仅留存线索。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import html
import inspect
import json
import re
from urllib.parse import parse_qsl, quote, urlencode, urlsplit
import urllib.request

from scheduler.calendar import CN_TZ
from .archive import (AUTO, BATTERY_CONTEXT, CODE, DANGER, DC, VOLT, append, clauses, digest, link_url,
                      read, rows, stamp, subclauses, text, time_cn, topics)
from .catalog import BATTERY, POWER

_WEAK_SOLID = {"全固态", "半固态", "混合固液", "固液混合", "温等静压"}
_QUESTION = re.compile(r"有投资者|投资者提问|请问|[?？]")
_ANSWER = re.compile(r"(?:公司(?:回答|答复|回复|回应)(?:表示|称)?|[\u4e00-\u9fff]{2,8}回应称)[，,:：]?")
_NO_SALE = re.compile(r"不(?:会|再|拟)?(?:以任何方式|通过任何方式)?减持")
_FUNDING_COMPANY = re.compile(r"^([\u4e00-\u9fffA-Za-z0-9]{2,14}?)(?:完成|获得|宣布|获投|获数|再获)")


def statement(summary):
    """只有提问、没有公司回答的摘要不能用来认定公司事实。"""
    if not _QUESTION.search(summary):
        return summary.strip()
    parts = _ANSWER.split(summary, maxsplit=1)
    return parts[1].strip() if len(parts) == 2 else ""


def risk_text(content):
    if "承诺" in content and not re.search("违[反约背]|未履行|解除|豁免|撤销", content):
        return _NO_SALE.sub("", content)
    return content


def off_topic(item):
    """隔离跨行业同名词及标题与摘要主体不同的融资快讯，保留原始历史。"""
    title, summary = item["title"], item["summary"]
    body = title + "\n" + summary
    if item.get("version", 1) > 1:
        return False
    if item["hit"] == "公司风险" and _NO_SALE.search(body):
        return not _COMPANY_RISK.search(risk_text(body)) and not DANGER.search(risk_text(body))
    if item.get("risk"):
        return False
    if "融资" in title and item["topic"] in (POWER, BATTERY):
        subject = _FUNDING_COMPANY.match(title)
        context = (DC.search(title) or VOLT.search(title)) if item["topic"] == POWER else BATTERY_CONTEXT.search(title)
        if subject and not context and subject[1] not in summary:
            return True
    return (item["topic"] == BATTERY and item["hit"] == "主题线索"
            and ("混合固液" in body or "固液混合" in body) and not BATTERY_CONTEXT.search(body))

_NOTICE_DETAIL_HINT = re.compile(
    "投资者|调研|问答|互动|合同|中标|项目|订单|进展|澄清|异动|问询|减持|终止|延期|半年度报告|年度报告"
)
_COMPANY_RISK = re.compile("取消|澄清|更正|终止|减持|亏损|辟谣|立案|处罚|退市|违约|异常波动")
_ASCII_TOKEN = re.compile(r"^[a-z0-9.+/-]+$")
_FLASH_ORDER = ("a_share", "notice", "anomaly", "us", "hk")
_HTML_TAG = re.compile(r"<[^>]+>")
_MEDIA_BYLINE = re.compile(
    r"同花顺金融研究中心\d*月?\d*日?讯?|据?同花顺(?:数据中心|iFinD|财经)|"
    r"东方财富(?:Choice数据|研究中心|证券)|证券时报网?|第一财经|界面新闻|每日经济新闻"
)


def norm(value):
    return "".join(ch for ch in value.casefold() if ch.isalnum())


def canonical(url):
    parts = urlsplit(url)
    args = [(k, v) for k, v in parse_qsl(parts.query)
            if not k.startswith("utm_") and k not in ("spm", "from", "ref", "share_token")]
    return parts.netloc.lower() + parts.path.rstrip("/") + "?" + urlencode(sorted(args))


def observation_ok(topic, name, line, source):
    """同名产品、第三方研报和否认性描述保留在线索区，不建立公司观察档。"""
    if source == "本地行业成分":
        return True
    if re.search(r"不涉及|未涉及|不属于|未从事|未开展|未布局|未参与|没有.{0,5}业务|取消|终止|解除.{0,10}协议|"
                 r"证券(?:研报|指出|预计|认为|表示)|研究报告指出|研报指出|市场空间|市场规模|请问|[?？]", line):
        return False
    if source == "资讯线索":
        if re.search(r"有望|预计|行业观点|行业研报|政策脉络|建议关注|投资建议|评级|看好|研报|机构策略", line):
            return False
        # 仅接受明确的企业主语。通用词作股票简称时需代码或明确的公司署名。
        if not re.search(r"(?:^|[，,:：\s])" + re.escape(name) +
                         r"(?=[（(:：]|公告|表示|披露|发布|回应|称|已|在|与|正|的|拟|将|获|完成|签署|研发|推出)", line):
            return False
        if not re.search(r"公司|订单|出货|交付|送样|量产|研发|已研制|开发|中试|主营|生产|投产|项目|"
                         r"签约|签署|扩产|客户|验证|布局|销售|收入|产品|供货|招标|中标|合作|产能", line):
            return False
    if topic == POWER and AUTO.search(line):
        return any(DC.search(s) and VOLT.search(s) and not AUTO.search(s) for s in subclauses(line))
    return True


def visible_record(row):
    return (row.get("kind") != "auto" or row.get("grade") != "C"
            or observation_ok(row["topic"], row["name"], row["fact"], row.get("source")))


def members(db, t, at=None):
    codes = set(t["pins"])
    codes.update(row["code"] for row in rows(db, "evidence", at, latest=True)
                 if row["topic"] == t["key"] and row["code"] and row["link"] in t["links"]
                 and visible_record(row))
    return sorted(codes.difference(t["ignored"]))


def _has_term(line, term):
    tok = term.lower().replace(" ", "")
    if not tok:
        return False
    if _ASCII_TOKEN.fullmatch(tok):
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(tok) + r"(?![a-z0-9])", line))
    return tok in line


def _has_any(line, terms):
    return any(_has_term(line, s) for s in terms)


def match(t, content, known):
    """按句与分句识别场景。保留汽车与数据中心并列的混合线索，防误筛也防概念混入。"""
    if known and _COMPANY_RISK.search(risk_text(content)):
        return "公司风险"
    excl = t.get("exclude") or []
    kws = t.get("keywords") or []
    if t["key"] == POWER:
        hard_excl = [s for s in excl if not AUTO.search(s)]
        best = ""
        for sentence in clauses(content):
            if hard_excl and _has_any(sentence, hard_excl):
                continue
            for sub in subclauses(sentence):
                if AUTO.search(sub) or _has_any(sub, excl):
                    continue
                if DC.search(sub) and _has_any(sub, kws):
                    if VOLT.search(sub):
                        return "数据中心电压线索"
                    best = best or "电压待核"
            if DC.search(sentence) and _has_any(sentence, kws):
                if AUTO.search(sentence) or _has_any(sentence, excl):
                    best = best or "混合场景待核"
                elif VOLT.search(sentence):
                    return "数据中心电压线索"
                else:
                    best = best or "电压待核"
        return best

    for sentence in clauses(content):
        terms = kws
        if t["key"] == BATTERY and not BATTERY_CONTEXT.search(sentence):
            terms = [s for s in kws if s not in _WEAK_SOLID]
        for sub in subclauses(sentence):
            if _has_any(sub, excl):
                continue
            if _has_any(sub, terms):
                return "主题线索"
        if not _has_any(sentence, excl) and _has_any(sentence, terms):
            return "主题线索"
    return ""


def local_items(root):
    for path in sorted((root / "news").glob("????-??-??.json")):
        doc = read(path)
        if not isinstance(doc, dict) or not isinstance(doc.get("items"), list):
            yield None
            continue
        yield from doc["items"]


def name_index(root):
    """只从公开证券名录识别池外线索，名称命中不能建立供货或商业关系。"""
    doc = read(root / "snapshot" / "stock_names.json")
    if not isinstance(doc, dict):
        return {}
    return {row["code"]: row["name"] for row in doc.get("items") or []
            if isinstance(row, dict) and CODE.fullmatch(str(row.get("code")))
            and isinstance(row.get("name"), str) and len(row["name"]) >= 3}


def _call_opt(fn, *args, **kwargs):
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*args)
    accepted = {k: v for k, v in kwargs.items() if k in sig.parameters}
    return fn(*args, **accepted)


def _notice_summary(detail):
    if not isinstance(detail, dict):
        return ""
    parts = []
    for k in ("summary", "abstract", "ai_summary", "content", "interpretation", "brief"):
        v = detail.get(k)
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
    data = detail.get("data")
    if isinstance(data, dict):
        for k in ("summary", "abstract", "content"):
            v = data.get(k)
            if isinstance(v, str) and v.strip():
                parts.append(v.strip())
    return " ".join(parts)[:800]


def _normalize_topic_item(row):
    if not isinstance(row, dict):
        return None
    title = str(row.get("title") or row.get("name") or "").strip()
    url = row.get("url") or row.get("link_url") or row.get("jump_url")
    when = row.get("source_created_at") or row.get("source_updated_at") or row.get("create_time") or row.get("time")
    if not title or not url or not when:
        return None
    summary = str(row.get("summary") or row.get("description") or "").strip()
    chain = row.get("propagation_chain")
    if isinstance(chain, str) and chain.strip():
        summary = (summary + " " + chain.strip()).strip()
    return dict(title=title, url=url, time=str(when), summary=summary[:800],
                source=str(row.get("source") or "同花顺专题"), code="", channel="news_topics")


def public_topic_search(topic_list, *, per_query=20, timeout=12):
    """公开财经主题检索（东财相关性检索 + 新浪滚动）。"""
    items, failures = [], []
    seen_urls = set()
    queries = []
    for t in topic_list or []:
        qs = t.get("search_queries") or t.get("keywords", [])[:4]
        for q in qs:
            if q and q not in queries:
                queries.append(q)

    # 1. 东方财富 CMS 相关性检索（sort=default，避免 sort=time 被全站无关快讯淹没）
    for q in queries:
        try:
            param = {
                "uid": "", "keyword": q, "type": ["cmsArticleWebOld"],
                "client": "web", "clientType": "web", "clientVersion": "curr",
                "param": {"cmsArticleWebOld": {"searchScope": "default", "sort": "default",
                                               "pageIndex": 1, "pageSize": per_query,
                                               "preTag": "", "postTag": ""}},
            }
            url = ("https://search-api-web.eastmoney.com/search/jsonp?cb=cb&param="
                   + quote(json.dumps(param, ensure_ascii=False)))
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/",
            })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace").strip()
            body = raw[raw.find("(") + 1 : raw.rfind(")")]
            rows_em = ((json.loads(body).get("result") or {}).get("cmsArticleWebOld")) or []
            for a in rows_em:
                u = str(a.get("url") or "").strip()
                if not u or u in seen_urls:
                    continue
                seen_urls.add(u)
                title = _HTML_TAG.sub("", str(a.get("title") or "")).strip()
                summary = _HTML_TAG.sub("", str(a.get("content") or a.get("summary") or "")).strip()
                when = str(a.get("date") or "").strip()
                if title and when:
                    items.append(dict(
                        title=title, summary=summary[:800], url=u, time=when,
                        source=str(a.get("mediaName") or a.get("source") or "东方财富检索"),
                        code="", channel="topic_search",
                    ))
        except Exception:
            failures.append(f"topic_search {q}")

    # 2. 新浪财经滚动全量（一次请求覆盖全市场最新行业动态）
    try:
        req = urllib.request.Request(
            "https://feed.mix.sina.com.cn/api/roll/get?pageid=153&lid=2516&num=50&page=1",
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        for a in ((data.get("result") or {}).get("data")) or []:
            u = str(a.get("url") or "").strip()
            if not u or u in seen_urls:
                continue
            ts = a.get("ctime")
            if isinstance(ts, (int, float)) or (isinstance(ts, str) and ts.isdigit()):
                when = datetime.fromtimestamp(float(ts), CN_TZ).strftime("%Y-%m-%d %H:%M")
            else:
                when = str(a.get("time") or "").strip()
            title = _HTML_TAG.sub("", str(a.get("title") or "")).strip()
            summary = _HTML_TAG.sub("", str(a.get("intro") or a.get("summary") or "")).strip()
            if title and when:
                seen_urls.add(u)
                items.append(dict(
                    title=title, summary=summary[:800], url=u, time=when,
                    source=str(a.get("media_name") or "新浪财经"),
                    code="", channel="topic_search",
                ))
    except Exception:
        failures.append("topic_search sina_roll")
    return items, failures


def pull(provider, codes, topic_list=None, web_search=None, now=None):
    """按公司取公告与时间线，另扫多频道快讯、热门专题和公开主题检索以发现池外公司。"""
    result, failed = [], []
    web_pool = ThreadPoolExecutor(max_workers=1) if callable(web_search) else None
    web_future = web_pool.submit(web_search, topic_list or []) if web_pool else None
    try:
        flash_tags = getattr(provider, "FLASH_TAGS", None)
        if isinstance(flash_tags, dict) and flash_tags:
            tag_ids = [flash_tags[k] for k in _FLASH_ORDER if k in flash_tags]
            if not tag_ids:
                tag_ids = list(flash_tags.values())
            any_flash = False
            for tid in tag_ids:
                try:
                    items = _call_opt(provider.news_flash, tag_id=tid)
                    if not isinstance(items, list):
                        raise ValueError()
                    if items:
                        any_flash = True
                    for row in items:
                        result.append(dict(row, code="", time=row.get("time") or row.get("date"),
                                           channel="news_flash"))
                except Exception:
                    failed.append(f"news_flash {tid}")
            if not any_flash and not any(f.startswith("news_flash") for f in failed):
                failed.append("快讯为空")
        else:
            try:
                items = provider.news_flash()
                if not isinstance(items, list):
                    raise ValueError()
                for row in items:
                    result.append(dict(row, code="", time=row.get("time") or row.get("date"),
                                       channel="news_flash"))
                if not items:
                    failed.append("快讯为空")
            except Exception:
                failed.append("news_flash")

        if hasattr(provider, "news_topics"):
            try:
                for row in _call_opt(provider.news_topics, limit=10) or []:
                    normed = _normalize_topic_item(row)
                    if normed:
                        result.append(normed)
            except Exception:
                failed.append("news_topics")

        detail_fn = getattr(provider, "news_notice_detail", None)
        detail_budget = 20
        ref_day = (now or datetime.now(CN_TZ)).date()
        recent_floor = (ref_day - timedelta(days=14)).isoformat()

        for code in codes:
            for method, kw in (("news_notices", {"limit": 20}), ("news_stock_timeline", {"size": 20})):
                try:
                    items = _call_opt(getattr(provider, method), code, **kw)
                    if not isinstance(items, list):
                        raise ValueError()
                    for row in items:
                        item = dict(row, code=code, time=row.get("time") or row.get("date"),
                                    channel=method)
                        if (method == "news_notices" and callable(detail_fn) and detail_budget > 0
                                and not item.get("summary") and item.get("seq")
                                and str(item.get("time") or "")[:10] >= recent_floor
                                and _NOTICE_DETAIL_HINT.search(str(item.get("title") or ""))):
                            detail_budget -= 1
                            try:
                                summary = _notice_summary(detail_fn(item["seq"]))
                                if summary:
                                    item["summary"] = summary
                            except Exception:
                                pass
                        result.append(item)
                except Exception:  # 单只缺口不阻断其他公司，避免在日志里暴露凭据
                    failed.append(f"{method} {code}")

        if web_future is not None:
            try:
                extra_items, extra_failed = web_future.result()
                for row in extra_items or []:
                    result.append(dict(row, code=row.get("code") or "",
                                       time=row.get("time") or row.get("date"),
                                       channel=row.get("channel") or "topic_search"))
                failed.extend(extra_failed or [])
            except Exception:
                failed.append("topic_search")
    finally:
        if web_pool is not None:
            web_pool.shutdown(wait=False)

    return result, failed


def _clean_text(raw_val, limit):
    cleaned = re.sub(r"\s+", " ", html.unescape(str(raw_val or ""))).strip()
    return text(cleaned, limit)


def clean(raw, now):
    title = _clean_text(raw.get("title"), 500)
    url = link_url(raw.get("url"))
    when = text(raw.get("time") or raw.get("published"), 50)
    dt = time_cn(when)
    if dt > now:
        raise ValueError("未来消息")
    summary = re.sub(r"\s+", " ", html.unescape(str(raw.get("summary") or ""))).strip()[:800]
    codes = [raw.get("code")] + [s.get("code") for s in raw.get("stocks") or [] if isinstance(s, dict)]
    return dict(title=title, url=url, source=text(raw.get("source")), summary=summary,
                published=stamp(dt) if len(when) > 10 else when,
                codes=sorted({s for s in codes if isinstance(s, str) and CODE.fullmatch(s)}))


def collect(db, root, now, retrieval=None, batch=None, scans=None, trigger=""):
    """first_seen 一律用当前采集时刻。标题相同的转载合并，同址修订保留原版。"""
    active = [t for t in topics(db).values() if t["active"]
              and (scans is None or t["key"] in scans)]
    known = {t["key"]: members(db, t) for t in active}
    names = {r["code"]: r["name"] for r in rows(db, "evidence") if r["code"]}
    catalogue = name_index(root)
    names.update({c: catalogue[c] for t in active for c in t["pins"] if c in catalogue})
    source = "本地资讯" if batch is None else "独立导入"
    items = list(local_items(root) if batch is None else batch)
    failures = []
    fresh_flash = False
    if retrieval:
        source = "主题检索"
        queried, fetched, failures = retrieval
        items.extend(fetched)
    past = list(rows(db, "news"))
    by_url, by_title, fingerprints = {}, {}, set()
    for event in reversed(past):
        by_url[event["topic"], canonical(event["url"])] = event
        by_title[event["topic"], norm(event["title"])] = event
        fingerprints.add((event["topic"], event["fingerprint"]))
    bad = 0
    accepted = {}
    for raw in items:
        try:
            item = clean(raw, now)
        except (ValueError, TypeError, AttributeError, OverflowError):
            bad += 1
            continue
        if (retrieval and raw.get("channel") == "news_flash"
                and item["published"] >= stamp(now)[:10] + "T15:00"):
            fresh_flash = True
        content = item["title"] + "\n" + statement(item["summary"])
        url = canonical(item["url"])
        signature = digest([url, norm(item["title"]), norm(item["summary"])])
        for t in active:
            key = t["key"]
            if (key, signature) in fingerprints:
                continue
            codes = set(item["codes"])
            codes.update(c for c, n in names.items() if n in content or c[2:] in content)
            if codes and codes.issubset(t["ignored"]):
                continue
            codes.difference_update(t["ignored"])
            hit = match(t, content, codes.intersection(known[key]))
            old = by_url.get((key, url))
            if not hit and not old:
                continue
            scan_text = _MEDIA_BYLINE.sub("", content)
            codes.update(c for c, n in catalogue.items() if n in scan_text)
            if codes and codes.issubset(t["ignored"]):
                continue
            codes.difference_update(t["ignored"])
            title_key = (key, norm(item["title"]))
            if not old and title_key in by_title:
                continue
            event = dict(item, topic=key, codes=sorted(codes), channel=raw.get("channel", ""),
                         companies=[{"code": c, "name": catalogue.get(c) or names.get(c) or ""}
                                    for c in sorted(codes)],
                         hit=hit or "原文变更", fingerprint=signature,
                         risk=bool(old or DANGER.search(risk_text(content))),
                         version=(old["version"] + 1 if old else 1),
                         first_seen=old["first_seen"] if old else stamp(now))
            if off_topic(event):
                continue
            append(db, "news", digest([key, url]), now, event)
            by_url[key, url] = by_title[title_key] = event
            fingerprints.add((key, signature))
            accepted[key] = accepted.get(key, 0) + 1
    result = {}
    if scans is not None:
        from .automation import apply_scan
        events = list(rows(db, "news", latest=True))
    subscriptions = {t["key"]: t for t in active}
    for key, codes in known.items():
        gaps = [f for f in failures
                if not CODE.fullmatch(f.split()[-1]) or f.split()[-1] in codes]
        if retrieval and not set(codes).issubset(queried):
            gaps.append("采集期间成分变化")
        if retrieval and not fresh_flash:
            gaps.append("缺少当日盘后快讯")
        stats = {}
        if scans is not None:
            scan = scans[key]
            stats = apply_scan(db, root, subscriptions[key], scan, catalogue, now, events)
            gaps.extend(scan.gaps)
            source = trigger or "联网同步"
            if set(members(db, subscriptions[key])) - set(codes):
                gaps.append("新发现公司将于下次同步跟踪个股资讯")
        run = dict(source=source, scanned=len(items), accepted=accepted.get(key, 0),
                   invalid=bad, gaps=gaps, codes=codes,
                   healthy=bool(retrieval and not gaps and not bad and fetched), **stats)
        append(db, "run", key, now, run)
        result[key] = run
    return result
