"""独立档案。可见时间由服务端写入，披露时间不能改变历史快照。"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from scheduler.calendar import CN_TZ
from .catalog import BATTERY, POWER, SAMPLES, defaults

CODE = re.compile(r"(?:sz|sh|bj)\d{6}")
DC = re.compile(
    r"(?<!同花顺)(?<!东方财富)(?<!证券时报)(?<!金融界)数据中心|"
    r"智算|算力中心|算力电源|算力用电|算力集群|算力基础设施|ai工厂|"
    r"服务器电源|ai服务器|机柜电源|电源边柜|巴拿马电源|供电架构|"
    r"datacent(?:er|re)|aifactor|ai机柜|aidc\b|open\s*rack|mt\.?\s*diablo",
    re.I,
)
VOLT = re.compile(r"(?<!\d)(?:800(?:v|vdc|伏)|(?:±|\+/-)400(?:v|vdc|伏))", re.I)
AUTO = re.compile("汽车|车载|整车|电驱|充电桩|超充|动力电池|车型|尊界|智界")
BATTERY_CONTEXT = re.compile("电池|锂电|电芯|电极|电解质|电解液|正极|负极|隔膜|极片|电化学|固态产线|电池包")
SOLID = re.compile(r"固态电池|固态电解质|固态电芯|固态锂电|solid.statebatter|"
                   r"(?=.*(?:全固态|半固态|混合固液|固液混合))(?=.*(?:" + BATTERY_CONTEXT.pattern + r"))", re.I)
DANGER = re.compile("取消|澄清|更正|终止|延期|推迟|未通过|否认|无关|减持|撤回|下滑|亏损|辟谣|尚未|不涉及")
COMMERCIAL = ("订单披露", "交付", "验收", "收入确认", "回款")
STAGES = ("关联待核", "业务披露", "研发", "送样", "中试", "客户验证", "招标", *COMMERCIAL, "风险", "撤销")


def stamp(dt):
    return dt.astimezone(CN_TZ).isoformat(timespec="microseconds")


def time_cn(s):
    dt = datetime.fromisoformat(s)
    return dt.astimezone(CN_TZ) if dt.tzinfo else dt.replace(tzinfo=CN_TZ)


def read(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def text(value, limit=120, required=True):
    if not isinstance(value, str) or len(value.strip()) > limit or (required and not value.strip()):
        raise ValueError(f"请填写有效文字，长度上限 {limit} 字")
    return value.strip()


def link_url(url):
    url = text(url, 1200)
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username
            or any(c.isspace() or c in '<>"\\' for c in url)):
        raise ValueError("请填写原文的 HTTP 或 HTTPS 地址")
    return url


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def project(row):
    return digest([row[k] for k in ("topic", "code", "product", "scene", "project", "route")])


@dataclass(frozen=True)
class ArchiveRef:
    """仅供本地调度遍历已建档用户，不保存或反查登录名。"""
    folder: str


def db_path(root, owner):
    folder = owner.folder if isinstance(owner, ArchiveRef) else digest(owner)
    if not re.fullmatch("[0-9a-f]{64}", folder):
        raise ValueError("档案目录无效")
    return Path(root) / "industry_watch" / folder / "archive.sqlite3"


def initialized(root, owner):
    path = db_path(root, owner)
    return path.is_file() and path.stat().st_size > 0


@contextmanager
def archive(root, owner, now, write=False):
    """全新用户只浏览时用内存模板。首次显式写入才启动观察期。"""
    path = db_path(root, owner)
    ephemeral = not write and not initialized(root, owner)
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(":memory:" if ephemeral else path, timeout=8)
    try:
        with db:
            if write or ephemeral:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS log (
                    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL,
                    seen TEXT NOT NULL, body TEXT NOT NULL)""")
                db.execute("CREATE INDEX IF NOT EXISTS lookup ON log(kind,key,id)")
                db.execute("CREATE UNIQUE INDEX IF NOT EXISTS daily ON log(key) WHERE kind='daily'")
                if not db.execute("SELECT 1 FROM log LIMIT 1").fetchone():
                    for k, t in defaults().items():
                        append(db, "topic", k, now, dict(t, reason="初始主题", created=stamp(now)))
                    for item in SAMPLES:
                        if item["published"] <= stamp(now)[:10]:
                            append(db, "evidence", project(item), now, item)
            else:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
            yield db
    finally:
        db.close()


def append(db, kind, key, now, body):
    db.execute("INSERT INTO log(kind,key,seen,body) VALUES(?,?,?,?)",
               (kind, key, stamp(now), json.dumps(body, ensure_ascii=False, allow_nan=False)))


def rows(db, kind, at=None, key=None, latest=False):
    args = [kind, stamp(at) if at else "9999"]
    query = "SELECT id FROM log WHERE kind=? AND seen<=?"
    if key is not None:
        query += " AND key=?"
        args.append(key)
    if latest:
        query = query.replace("SELECT id", "SELECT MAX(id)") + " GROUP BY key"
    for i, k, seen, body in db.execute(
            f"SELECT id,key,seen,body FROM log WHERE id IN ({query}) ORDER BY id DESC", args):
        yield dict(json.loads(body), id=i, key=k, seen=seen)


def topics(db, at=None):
    return {t["key"]: t for t in reversed(list(rows(db, "topic", at, latest=True)))}


_LEGACY_KEYWORDS = {
    BATTERY: ["固态电池", "固态电解质", "全固态", "固态电芯", "半固态", "混合固液", "固液混合", "solid-state battery"],
    POWER: ["800V", "800伏", "±400V", "HVDC", "Mt. Diablo", "固态变压器", "800 VDC"],
}


def refresh_catalog(db, now):
    """采集时增量升级旧版默认环节和内置资料，保留原稿、人工结论和订阅设置。"""
    current = topics(db)
    builtins = defaults()
    for key, topic in current.items():
        template = builtins.get(key)
        if not template:
            # 老版新主题默认只有三个环节。仅首次保存后从未调整过的默认列表可自动补齐。
            if (topic["links"] == ["上游", "中游", "下游"] and
                    len(list(rows(db, "topic", key=key))) == 1):
                body = {k: v for k, v in topic.items() if k not in ("id", "key", "seen")}
                append(db, "topic", key, now, dict(body, links=[*topic["links"], "待分类"],
                                                   reason="补齐旧版默认追踪环节"))
            continue
        body = {k: v for k, v in topic.items() if k not in ("id", "key", "seen")}
        if "search_queries" not in topic and topic["keywords"] == _LEGACY_KEYWORDS[key]:
            body.update(keywords=template["keywords"], search_queries=template["search_queries"])
        if topic["links"] == template["links"][:-1] and topic["reason"] == "初始主题":
            body["links"] = template["links"]
        if any(topic.get(k) != v for k, v in body.items()):
            append(db, "topic", key, now, dict(body, reason="升级内置追踪范围"))

    # 同一家公司可有多个产品。产品更名时沿用其原档案键，人工复核版本优先。
    slots = Counter(sample_slot(item) for item in SAMPLES)
    latest = {}
    samples = {}
    for row in rows(db, "evidence"):
        latest.setdefault(row["key"], row)
        if row.get("kind") == "sample":
            samples.setdefault(sample_slot(row), set()).add(row["key"])
    for item in SAMPLES:
        if item["topic"] not in current or item["published"] > stamp(now)[:10]:
            continue
        key = project(item)
        slot = sample_slot(item)
        existing = samples.get(slot, set())
        # 有多种接线或产品时只按完整项目键匹配，避免把两条路线合并。
        if key not in latest and slots[slot] == len(existing) == 1:
            key = next(iter(existing))
        old = latest.get(key)
        if old and (old.get("kind") != "sample" or all(old.get(k) == v for k, v in item.items())):
            continue
        if old:
            item = dict(item, version=old.get("version", 1) + 1, previous=old["stage"])
        append(db, "evidence", key, now, item)


def sample_slot(row):
    """内置项目用稳定标识定位。首次升级时兼容尚无标识的历史样本。"""
    return row["topic"], row["code"] or row["name"], row.get("slot", row["link"])


def save_topic(db, now, data):
    current = topics(db)
    key = text(data.get("key", ""), 48, False)
    old = current.get(key)
    if key and not old:
        raise ValueError("找不到主题")
    if old and old["id"] != data.get("id"):
        raise ValueError("订阅已更新，请刷新后重试")
    if not old and len(current) >= 24:
        raise ValueError("最多 24 个主题")
    name = text(data.get("name"), 36)
    if any(t["name"] == name and k != key for k, t in current.items()):
        raise ValueError("主题名称已使用")
    months = data.get("months", 24)
    if type(months) is not int or not 1 <= months <= 120:
        raise ValueError("观察期为 1 至 120 个月")
    quick = not old and not data.get("thesis")
    thesis = f"跟踪{name}的产品研发、客户验证、商业交付和风险披露。"
    body = dict(name=name, months=months, thesis=text(data.get("thesis", thesis), 500),
                reason=text(data.get("reason", "新增行业" if not old else "调整订阅")),
                created=old["created"] if old else stamp(now),
                active=data.get("active", True), checkpoints=text(data.get("checkpoints", "复核客户验证、订单与回款"), 300))
    if type(body["active"]) is not bool:
        raise ValueError("请检查订阅状态")
    keywords = [name]
    if quick:
        short = re.sub(r"(?:产业链|行业|产业|板块)$", "", name).strip()
        if len(short) >= 2 and short != name:
            keywords.append(short)
    for field, fallback in (("links", ["上游", "中游", "下游", "待分类"]), ("keywords", keywords),
                            ("routes", []), ("exclude", []), ("pins", []), ("ignored", [])):
        items = data.get(field, fallback)
        if not isinstance(items, list) or len(items) > 50:
            raise ValueError("每组最多 50 项")
        body[field] = list(dict.fromkeys(text(v, 40) for v in items))
    if old and old.get("search_queries") and old["keywords"] == body["keywords"]:
        body["search_queries"] = list(old["search_queries"])
    if not body["links"] or not body["keywords"]:
        raise ValueError("至少保留一个环节和一个关键词")
    if (set(body["pins"]) & set(body["ignored"])
            or not all(CODE.fullmatch(c) for c in body["pins"] + body["ignored"])):
        raise ValueError("固定与排除不能重复，代码请用 sz、sh 或 bj 加六位数字")
    key = key or uuid4().hex
    append(db, "topic", key, now, body)
    return key


def clauses(value):
    return [re.sub(r"\s", "", part.lower()) for part in re.split(r"[。！？；;\n]", value) if part.strip()]


def subclauses(value):
    return [re.sub(r"\s", "", part.lower()) for part in re.split(r"[,，、]", value) if part.strip()]


def verify(db, now, data):
    """手工复核入口。外部提交不能指定机器等级或伪造公告来源。"""
    topic = text(data.get("topic"))
    t = topics(db).get(topic)
    if not t or not t["active"]:
        raise ValueError("请先启用主题")
    item = {field: text(data.get(field), 500 if field in ("fact", "quote") else 120)
            for field in ("link", "name", "code", "product", "scene", "project", "route",
                          "stage", "published", "fact", "quote", "effect", "risk", "check")}
    if item["link"] not in t["links"] or item["stage"] not in STAGES:
        raise ValueError("环节或阶段无效")
    code = item["code"]
    if not CODE.fullmatch(code) or code in t["ignored"]:
        raise ValueError("证券代码无效或已排除")
    quoted = item["quote"]
    if (item["name"] not in quoted or not re.search(r"(?<!\d)" + code[2:] + r"(?!\d)", quoted)
            or item["product"] not in quoted or re.search(r"提问|请问|[?？]|投资者问", quoted)):
        raise ValueError("请摘录含公司名、证券代码、产品的公告正文或公司答复，勿用提问")
    stage = item["stage"]
    prod_norm = re.sub(r"\s", "", item["product"].lower())
    lines = [line for line in clauses(quoted) if prod_norm in line]
    if stage not in ("关联待核", "风险", "撤销"):
        if topic == POWER:
            matched = []
            for s in lines:
                subs = [sub for sub in subclauses(s) if prod_norm in sub and DC.search(sub) and VOLT.search(sub) and not AUTO.search(sub)]
                if subs:
                    matched.extend(subs)
                elif DC.search(s) and VOLT.search(s) and not AUTO.search(s):
                    matched.append(s)
            lines = matched
            if "±400" in item["route"]:
                lines = [s for s in lines if "±400" in s or "+/-400" in s]
            elif "800" in item["route"]:
                lines = [s for s in lines if re.search("800(v|vdc|伏)", s)]
        if topic == BATTERY:
            lines = [s for s in lines if SOLID.search(s)]
            if "全固态" in item["route"]:
                lines = [s for s in lines if "全固态" in s and not re.search("半固态|固液", s)]
        if not lines:
            raise ValueError("产品、应用与路线缺少同一句直接证据，请标为关联待核")
        if stage in COMMERCIAL:
            terms = {"订单披露": "订单|签约|中标|签订", "交付": "交付|出货", "验收": "验收",
                     "收入确认": "确认收入|收入确认", "回款": "回款|收款"}
            if (not any(re.search(terms[stage], s) for s in lines)
                    or DANGER.search(quoted) or re.search("意向|预计|拟签|可能|未获|没有|并未|未签|仅送样|未取得|未收到|无相关", quoted)):
                raise ValueError("商业阶段需要对应产品的明确进展，计划、否定或争议信息仅供复核")
    published = item["published"]
    if len(published) < 16 or time_cn(published) > now:
        raise ValueError("请核对精确到分钟的发布时间")
    item.update(topic=topic, kind="review", url=link_url(data.get("url")),
                published=stamp(time_cn(published)))
    for field in ("customer", "share", "margin", "valuation", "capacity", "planned", "shipment", "due"):
        if data.get(field):
            item[field] = text(data[field])
    if item.get("due"):
        datetime.strptime(item["due"], "%Y-%m-%d")
    if data.get("lower") or data.get("upper"):
        lo, hi = float(data.get("lower") or 0), float(data.get("upper") or 0)
        if stage not in COMMERCIAL or not 0 < lo < hi < 1e6:
            raise ValueError("仅商业进展可附观察区间，请核对上下界")
        item.update(lower=lo, upper=hi)
    if data.get("source_id"):
        source = next((r for r in rows(db, "news", latest=True) if r["id"] == data["source_id"]
                       and r["topic"] == topic), None)
        if not source:
            raise ValueError("线索已更新，请刷新")
        if source["risk"] and stage not in ("风险", "撤销", "关联待核"):
            raise ValueError("风险线索请先按风险、撤销或关联待核留档")
        item.update(source_id=source["id"], first_seen=source["first_seen"])
    key = project(item)
    # 若内置项目在升级时修正了产品名或技术路线，仍将复核写入原版本链。
    key = next((e["key"] for e in rows(db, "evidence", latest=True)
                if project(e) == key), key)
    previous = list(rows(db, "evidence", key=key))
    fields = set(item) - {"source_id", "first_seen"}
    if any(all(r.get(k) == item[k] for k in fields) and
           not set(r).difference(fields, {"id", "key", "seen", "first_seen", "version", "previous", "source_id"})
           for r in previous):
        return False
    item.setdefault("first_seen", stamp(now))
    item.update(version=len(previous)+1, previous=previous[0]["stage"] if previous else "")
    append(db, "evidence", key, now, item)
    return True
