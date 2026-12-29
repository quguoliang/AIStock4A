"""只从巨潮全文检索取得公告编号。下载端不接受资讯、用户或重定向提供的 URL。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
import html
from io import BytesIO
import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, Request

from .archive import digest
from .catalog import BATTERY, POWER
from .collect import match


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _get(url, limit, timeout=8):
    req = Request(url, headers={
        "Referer": "https://www.cninfo.com.cn/new/fulltextSearch",
        "User-Agent": "Mozilla/5.0", "X-Requested-With": "XMLHttpRequest",
    })
    with build_opener(NoRedirect).open(req, timeout=timeout) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("超过公告读取上限")
    return data


def search(term, today, recent):
    start = today - timedelta(days=14 if recent else 365)
    params = dict(searchkey=term, sdate=start.isoformat(), edate=today.isoformat(),
                  isfulltext="true", sortName="pubdate" if recent else "",
                  sortType="desc" if recent else "", pageNum=1, pageSize=20, type="")
    url = "https://www.cninfo.com.cn/new/fulltextSearch/full?" + urlencode(params)
    try:
        raw = _get(url, 2_000_000)
    except (TimeoutError, URLError, ConnectionError) as exc:
        if isinstance(exc, HTTPError) and exc.code not in (502, 503, 504):
            raise
        time.sleep(0.5)
        raw = _get(url, 2_000_000, timeout=15)
    payload = json.loads(raw)
    if not isinstance(payload, dict) or "announcements" not in payload:
        raise ValueError("公告索引不可用")
    return payload["announcements"] or []


def _clean(text):
    return re.sub(r"\s+", "", html.unescape(re.sub("<[^>]*>", "", str(text or ""))))


@dataclass
class Scan:
    topic_id: int
    filings: list = field(default_factory=list)
    checked: list = field(default_factory=list)
    backlog: dict = field(default_factory=dict)
    gaps: list = field(default_factory=list)
    hits: int = 0
    deferred: int = 0


def _filing(row, by_number, names, topic, today):
    code = by_number.get(str(row.get("secCode")))
    if not code or code in topic["ignored"] or _clean(row.get("secName")) != _clean(names[code]):
        return None
    path = str(row.get("adjunctUrl"))
    m = re.fullmatch(r"finalpage/(\d{4}-\d{2}-\d{2})/(\d{8,20})\.[pP][dD][fF]", path)
    if not m or m[2] != str(row.get("announcementId")) or date.fromisoformat(m[1]) > today:
        return None
    title, snippet = (_clean(row.get(k))[:500] for k in ("announcementTitle", "announcementContent"))
    return dict(code=code, name=names[code], published=m[1], title=title,
                url="https://static.cninfo.com.cn/" + path, snippet=snippet,
                ref=digest([topic["key"], topic["keywords"], topic["exclude"], topic["links"], path, title]))


def _pages(filing):
    from pypdf import PdfReader
    data = _get(filing["url"], 10_000_000)
    if not data.startswith(b"%PDF"):
        raise ValueError("未取得公告正文")
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted or not 0 < len(reader.pages) <= 450:
        raise ValueError("公告不可读")
    # 阅读前两页核对公告主体。不能把附件中的客户、发行人以外的股票当成发布方。
    pages = []
    for page in reader.pages[:min(48, len(reader.pages))]:
        pages.append(re.sub(r"\s+", "", page.extract_text() or "")[:20000])
        if len(pages) == min(2, len(reader.pages)):
            head = "".join(pages)[:3000]
            code = re.search(r"(?:证券|股票|公司)(?:代码|代号)[:：]?(\d{6})(?!\d)", head)
            name = re.search(r"(?:证券|股票|公司)简称[:：]?(.{1,20})", head)
            if (not code or code[1] != filing["code"][2:] or not name
                    or not name[1].startswith(_clean(filing["name"]))):
                return []
    return pages


def _choose_filings(found, topic, checked, today, budget):
    """优先当天披露，同时为积压和已到期重试各保留一个位置。"""
    recent = (today - timedelta(days=2)).isoformat()
    fresh, waiting, retry = [], [], []
    for ref, item in found.items():
        prior = checked.get(ref, {})
        if prior.get("retry"):
            if prior.get("retry_after", "") <= today.isoformat():
                retry.append((prior.get("seen", ""), ref))
            continue
        if prior.get("pending"):
            waiting.append((prior.get("seen", ""), ref))
        relevant = match(topic, item["title"] + "\n" + item["snippet"], False)
        fresh.append((item["published"] < recent, not relevant, prior.get("seen", "9999"), ref))
    fresh.sort(key=lambda value: value[:3])
    retry.sort()
    # 预算很小时先保留一份按时效和匹配度选出的公告。
    order = [ref for *_, ref in fresh[:1]]
    if waiting:
        order.append(min(waiting)[1])
    if retry:
        order.append(retry[0][1])
    order.extend(ref for *_, ref in fresh)
    order.extend(ref for _, ref in retry)
    return set(list(dict.fromkeys(order))[:budget])


def scan(topic, names, now, checked, budget=6):
    """近期检索跟进变化，相关性检索找新公司。优先处理尚未核过的公告。"""
    result = Scan(topic["id"])
    if not names:
        result.gaps.append("缺少 A 股名录")
        return result
    numbers = {code[2:]: code for code in names}
    terms = topic.get("search_queries") or topic["keywords"]
    primary = terms[0]
    if topic.get("search_queries"):
        primary = {BATTERY: "固态电池", POWER: "800V 数据中心"}.get(topic["key"], primary)
    elif len(terms) == 2 and primary.startswith(terms[-1]):
        primary = terms[-1]
    queries = [(primary, True), (primary, False)]
    extra = [s for s in terms if s != primary]
    if extra:
        queries.append((extra[now.date().toordinal() % len(extra)], False))
    found, matched = {}, set()
    # 检索榜单会滚动。保留未完成的公告索引，在下次取数前再次校验路径、主体及订阅。
    for ref, prior in checked.items():
        if prior.get("topic") != topic["key"] or not prior.get("pending"):
            continue
        item = _filing(prior["pending"], numbers, names, topic, now.date())
        if item and item["ref"] == ref:
            found[ref] = item
    # 部分三字行业词（如“机器人”）在全文索引中整词零命中。缩短词干只用于召回。
    fallback = []
    short_term = re.fullmatch(r"[\u4e00-\u9fff]{3}", primary)
    if short_term:
        fallback = [primary[:2] + suffix for suffix in (" 研发", " 订单")]
    elif len(primary) >= 4 and len(queries) == 2:
        fallback = [primary[:len(primary) // 2]]
    primary_count = len(queries)
    for index, (term, recent) in enumerate(queries):
        try:
            for row in search(term, now.date(), recent):
                if not isinstance(row, dict):
                    continue
                item = _filing(row, numbers, names, topic, now.date())
                if item and short_term and index >= primary_count:
                    # 证券简称可能与行业同名。剔除标题的发布方前缀，再核对原订阅词。
                    title = re.sub("^" + re.escape(item["name"]) + "[:：]", "", item["title"])
                    excerpt = title + "\n" + item["snippet"]
                    if not match(topic, excerpt, False):
                        continue
                if item:
                    matched.add(item["ref"])
                    previous = checked.get(item["ref"])
                    if not previous or previous.get("pending") or previous.get("retry"):
                        found.setdefault(item["ref"], item)
        except Exception:
            label = "近期" if recent else "全文"
            result.gaps.append(f"巨潮{label}检索失败（{term}）")
        if index + 1 == primary_count and not matched:
            queries.extend((word, False) for word in fallback if word not in terms)
    result.hits = len(matched)
    if not matched and not result.gaps:
        result.gaps.append("本轮未匹配到名录内公告")
    unreadable = 0
    selected = _choose_filings(found, topic, checked, now.date(), budget)
    for ref, item in found.items():
        attempted = ref in selected
        if attempted:
            try:
                item["pages"] = _pages(item)
                if item["pages"]:
                    result.checked.append(item["ref"])
                else:
                    unreadable += 1
            except Exception:
                unreadable += 1
        else:
            result.deferred += 1
        prior = checked.get(ref, {})
        if not item.get("pages") and (attempted or not prior.get("pending")):
            path = item["url"].removeprefix("https://static.cninfo.com.cn/")
            pending = dict(secCode=item["code"][2:], secName=item["name"], adjunctUrl=path,
                           announcementId=path.split("/")[-1].split(".")[0],
                           announcementTitle=item["title"], announcementContent=item["snippet"])
            failures = prior.get("failures", int(bool(prior.get("retry")))) + int(attempted)
            # 第一次失败允许立即重试。多次失败逐渐延长间隔，避免反复下载不可读原件。
            days = (0, 0, 1, 3, 7, 14, 30)[min(failures, 6)]
            result.backlog[ref] = dict(topic=topic["key"], pending=pending, retry=bool(failures),
                                       failures=failures, retry_after=(now.date() + timedelta(days=days)).isoformat())
        if item.get("pages") or match(topic, item["title"] + "\n" + item["snippet"], False):
            result.filings.append(item)
    if unreadable:
        result.gaps.append(f"{unreadable} 份公告正文或主体未核齐")
    if result.deferred:
        result.gaps.append(f"{result.deferred} 份公告待后续核对")
    return result
