"""对同一主题和证券保存一条可回溯的机器判断。普通资讯只能进入观察级。"""
from __future__ import annotations

import re
from datetime import timedelta

from .archive import (AUTO, COMMERCIAL, DANGER, DC, SOLID, VOLT, append, digest, read, rows, stamp)
from .catalog import BATTERY, POWER
from .collect import _has_term, match, off_topic, statement, visible_record

_RISK = re.compile(r"不涉及|未涉及|没有.{0,6}(?:业务|技术|产品|订单)|未开展|未取得.{0,4}订单|"
                   r"无(?:相关|任何).{0,6}(?:业务|产品|订单)|未从事|终止|取消|解除.{0,10}协议|撤回|未通过|停止|暂停|延期|推迟")
_UNCERTAIN = re.compile(r"未|不|无|否|计划|将|预计|预测|意向|拟|目标|有望|可能|尚|如果|假设|争取|"
                        r"有待|有意|希望|可用于|力争|展望|争议|传闻|风险|潜在|提问|是否|请问|问[:：]|[?？]")
_OTHER = re.compile(r"同行|竞争对手|其他公司|该公司|该企业|对方|贵公司|客户已|客户的|供应商已|"
                    r"有限公司|行业内|据报道|据悉|投资者|市场规模|下游企业|上游企业")
_STAGES = (
    ("回款", r"已(?:经)?(?:收到.{0,12}货款|完成回款)"),
    ("收入确认", r"已(?:经)?(?:确认.{0,12}收入|实现.{0,12}(?:销售|营业)收入)"),
    ("验收", r"已(?:经)?(?:完成|通过).{0,8}验收"),
    ("订单披露", r"(?:已|成功)(?:经)?(?:获得|获取|拿到|收到|取得|签订|中标).{0,18}(?:订单|供货合同|销售合同)|已中标.{1,20}项目"),
    ("交付", r"已(?:经)?(?:(?:实现|开始|完成).{0,12})?(?:批量|正式|规模化)?(?:交付|供货|出货)(?!合同|协议|计划|能力)"),
    ("客户验证", r"(?:已通过|正进行|进入|已完成).{0,6}客户验证"),
    ("中试", r"中试|试生产|试制|试产"),
    ("送样", r"送样|送检"),
    ("研发", r"研发|研制|开发|攻关|开发出|研究开发"),
    ("业务披露", r"主营(?:业务)?|主要从事|专业从事|从事|已应用于|已具备|已建成|已投产|已量产|生产并销售|主要产品|业务产品以|业务仍?处于|业务订单需求"),
)
_LINKS = (
    ("材料", r"电解质|材料|正极|负极|隔膜|电解液"),
    ("工艺设备", r"设备|产线|压机|涂布机"),
    ("电池系统", r"电池包|电池系统|BMS"),
    ("下游应用", r"整车|装车|汽车制造"),
    ("电芯", r"电芯|电池制造|固态电池产品"),
    ("配电保护", r"连接器|熔断器|断路器|继电器|开关"),
    ("备电", r"备电|电容器|备用电源"),
    ("机柜与板端", r"机柜|板端|电源模块"),
    ("整流供电", r"整流|变压器|直流电源|电源柜"),
    ("平台需求", r"园区|算力运营"),
    ("上游", r"矿|原料|材料|零部件|元器件|核心部件|芯片|传感器|配件|零件"),
    ("下游", r"运营|终端|集成服务|用户|示范应用|整车|部署"),
    ("中游", r"设备|制造|生产|集成|模组|系统|整机|产线|产品"),
)


def _link(t, line):
    for link, pattern in _LINKS:
        if link in t["links"] and re.search(pattern, line, re.I):
            return link
    return "待分类" if "待分类" in t["links"] else None


def _direct(t, line):
    if not match(t, line, False):
        return False
    if t["key"] == POWER:
        return DC.search(line) and VOLT.search(line) and not AUTO.search(line)
    return t["key"] != BATTERY or SOLID.search(line)


def _sentences(pages):
    for page_num, page in enumerate(pages, 1):
        for s in re.split(r"[。；;！\n]", page):
            if 4 <= len(s) <= 420:
                yield page_num, s


def inspect_filing(t, f):
    """先核主体，再在原文同一分句中核业务、动作和语气，否认或终止优先。"""
    best = None
    for page, sentence in _sentences(f.get("pages", [])):
        if not _direct(t, sentence):
            continue
        for part in re.split("[，,]", sentence):
            if not _direct(t, part) or _OTHER.search(part):
                continue
            subject = re.match(r"^(?:截至目前|目前|报告期内|其中|同时|答[:：]|[0-9、.（）()])*"
                               r"(?:本公司|公司|" + re.escape(f["name"]) + r")", part)
            if not subject or re.search(r"提问|是否|请问|问[:：]|[?？]", sentence):
                continue
            # 限定本公司自己的项目，排除并列业务、不相干客户的订单和另一主体的陈述。
            if re.search(r"客户|供应商|合作方|子公司|参股|控股|投资的|对外投资|采购自|购买|拟收购|公司于.{0,10}投资", part.replace("客户验证", "")):
                continue
            if _RISK.search(part) and not re.search("如|若|可能|避免|不存在|未发生|没有发生", part):
                return ("风险", part, page)
            if _UNCERTAIN.search(sentence) or DANGER.search(sentence) or re.search(r"澄清|更正|终止|撤销", f["title"]):
                continue
            for stage, pattern in _STAGES:
                if not re.search(pattern, part):
                    continue
                if stage in COMMERCIAL and re.search("招标|采购|买方|框架|样品|意向|实验室|合作协议|以及|分别|、|同时|其他业务|有能力|具备", part):
                    continue
                if not best or (stage in COMMERCIAL and best[0] not in COMMERCIAL):
                    best = (stage, part, page)
                break
    return best


def _record(t, code, name, published, url, quote, source, stage="关联待核", page=None):
    link = _link(t, quote)
    # 自定义环节无法归类时保留线索，不把企业硬塞进任意环节。
    if not link:
        return None
    grade = ("风险" if stage == "风险" else "C" if stage == "关联待核"
             else "A" if stage in COMMERCIAL else "B")
    why, check = {
        "A": ("公告正文披露商业进展，未推算金额或利润", "跟踪交付、验收、收入确认与回款"),
        "B": ("公告正文披露相关业务或技术进展", "跟踪客户验证与正式商业披露"),
        "C": ("仅发现行业关联，尚无充分直接证据", "继续核对发布主体、产品和实际业务"),
        "风险": ("公告正文存在否认、终止或延期等信号", "跟踪澄清、更正与恢复公告"),
    }[grade]
    term = next((kw for kw in sorted(t["keywords"], key=len, reverse=True)
                 if _has_term(quote.lower(), kw)), t["name"])
    route = next((s for s in t["routes"] if s in quote), "路线待核")
    return dict(topic=t["key"], kind="auto", grade=grade, name=name, code=code, link=link,
                scene=t["name"], product=term, project="自动行业追踪", route=route, stage=stage,
                source=source, url=url + (f"#page={page}" if page else ""), published=published,
                quote=quote[:500], fact=quote[:500], effect=why, check=check,
                risk="原文可能更正，项目范围及持续性仍需跟踪")


def _observations(t, events, names, now):
    floor = (now.date() - timedelta(days=30)).isoformat()
    for e in events:
        if (e["topic"] != t["key"] or e["published"][:10] < floor or e["risk"]
                or off_topic(e) or len(e["codes"]) != 1):
            continue
        code = e["codes"][0]
        name = names.get(code)
        if not name or code in t["ignored"]:
            continue
        for _, line in _sentences([e["title"], statement(e["summary"])]):
            if (name in line and match(t, line, False) and not re.search(r"提问|请问|是否|[?？]", line)):
                yield _record(t, code, name, e["published"], e["url"], line, "资讯线索")
                break


def _sector_members(root, t, names, now):
    """只接纳精确匹配的本地行业成分。行业标签不证明产品或供货。"""
    folder = root / "snapshot" / "members"
    index = read(folder / "_index.json")
    if not isinstance(index, dict):
        return
    for sector, info in index.items():
        if (not isinstance(info, dict) or not re.fullmatch(r"pt\d+", sector)
                or info.get("name") not in t["keywords"]):
            continue
        doc = read(folder / (sector + ".json"))
        if not isinstance(doc, dict) or doc.get("name") != info["name"]:
            continue
        day = str(doc.get("as_of") or "")
        if not (now.date() - timedelta(days=30)).isoformat() <= day <= now.date().isoformat():
            continue
        for row in doc.get("members") or []:
            code = row.get("code") if isinstance(row, dict) else None
            if not code or code in t["ignored"] or code not in names or names[code] != row.get("name"):
                continue
            yield _record(t, code, names[code], day, "",
                          f'{names[code]}出现在本地{doc["name"]}行业成分表（{sector}）。',
                          "本地行业成分")


def apply_scan(db, root, t, scan, names, now, events):
    """只在归档事务内合并；旧版本、人工判断和既有原稿保持不变。"""
    stats = dict(checked=len(scan.checked), discovered=0, changes=0, deferred=scan.deferred)
    if scan.topic_id != t["id"]:
        scan.gaps.append("订阅已调整，等待重新检索")
        return stats
    for ref in scan.checked:
        append(db, "checked", ref, now, {"topic": t["key"]})
    for ref, pending in scan.backlog.items():
        append(db, "checked", ref, now, pending)
    existing = {}
    manual = set()
    seeds = {}
    for e in rows(db, "evidence", latest=True):
        if e["topic"] != t["key"]:
            continue
        if e["kind"] == "auto" and visible_record(e):
            existing[e["code"]] = e
        elif e["kind"] == "review":
            manual.add(e["code"])
        elif e["kind"] == "sample":
            seeds[e["code"]] = max(seeds.get(e["code"], ""), e["published"])
    candidates = list(_observations(t, events, names, now))
    candidates.extend(_sector_members(root, t, names, now))
    for f in scan.filings:
        if (names.get(f["code"]) != f["name"] or f["code"] in t["ignored"]
                or f["published"] > stamp(now)):
            continue
        verified = inspect_filing(t, f)
        if verified:
            stage, sentence, page = verified
            source = "巨潮公告原文"
        else:
            sentence = f["title"] + " " + f["snippet"]
            if not match(t, sentence, False):
                continue
            stage, page, source = "关联待核", None, "巨潮公告检索"
        candidates.append(_record(t, f["code"], f["name"], f["published"], f["url"],
                                  sentence, source, stage, page))
    # 同日冲突取保守判断。弱线索不覆盖直接证据，历史资料不倒推后来结论。
    rank = {"C": 0, "B": 1, "A": 2, "风险": 3}
    def order(row):
        strength = 3 if row["grade"] != "C" else {"巨潮公告检索": 2, "资讯线索": 1}.get(row["source"], 0)
        return (strength, row["published"][:10], rank[row["grade"]], row["published"])
    best = {}
    for item in filter(None, candidates):
        code = item["code"]
        if (not visible_record(item) or code in manual
                or (code in seeds and (item["grade"] == "C" or item["published"] < seeds[code]))):
            continue
        if code not in best or order(item) > order(best[code]):
            best[code] = item
    for code, item in best.items():
        old = existing.get(code)
        if old and (order(item) <= order(old) or
                    (item["source"] == old["source"] == "本地行业成分" and old["fact"] == item["fact"])):
            continue
        item.update(previous=old["stage"] if old else "", version=(old["version"] if old else 0) + 1,
                    first_seen=old["first_seen"] if old else stamp(now))
        append(db, "evidence", digest(["auto", t["key"], code]), now, item)
        stats["changes"] += 1
        stats["discovered"] += int(not old and code not in seeds)
    return stats
