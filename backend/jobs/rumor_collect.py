"""市场小作文采集：半小时一轮，多渠道搜传闻/段子/观点文，落审计 inbox。

与 news_websearch（客观资讯增量）并列，是「情绪面/传闻面」独立通道：
  * 采集对象：与二级市场交易相关的传闻、小作文、段子、观点文，无论真假；
  * 强制标注：每条 unverified=True，绝不把传闻写成事实；
  * 热度依据：必须给出互动数 / 跨平台传播证据，不给就判低热；
  * 出处：原文链接 + 媒体/平台名 + 大致发布时间，缺一不可；
  * 复用 websearch_client 的联网搜索调用（与 news_websearch 共用一套）。

落盘只写 inbox/rumors/{day}-{HHMM}.json 审计副本，不碰 news 日文件、
不碰 snapshot（整理由 rumor_digest 统一做），避免污染事实层。

用法（在 backend/ 目录下）：
    python -m jobs.rumor_collect --apply                 # 采集一轮并落审计
    python -m jobs.rumor_collect --date 2026-12-10 --dry-run
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import env_loader  # noqa: E402
env_loader.load_env()

import ai  # noqa: E402
from data_paths import DATA_DIR  # noqa: E402
import websearch_client  # noqa: E402

CN_TZ = timezone(timedelta(hours=8))
INBOX = os.path.join(DATA_DIR, "inbox", "rumors")
TIMEOUT = int(os.environ.get("RUMOR_COLLECT_TIMEOUT") or 300)

# 五类固定口径（与整理 job 共用；写进 prompt 让模型按类归档）
CATEGORIES = ("macro_policy", "industry", "stock", "fund_flow", "regulator")
CATEGORY_CN = {
    "macro_policy": "宏观/政策", "industry": "行业/板块", "stock": "个股传闻",
    "fund_flow": "资金/情绪", "regulator": "监管/其他",
}

# 强制排除：违法违规、涉政治敏感、纯营销、与二级市场无关的过滤在 prompt 里写死。
CHANNELS_HINT = (
    "重点覆盖这些渠道的讨论与传闻：淘股吧、雪球、东方财富股吧、微博、抖音、"
    "微信公众号、知乎、财经媒体评论。用 site: 定向搜索，禁止只依赖单一来源。"
)
RECIPE = (
    "每条查询都必须带上采集日的具体日期 {day_cn}（英文用 {day_en}），"
    "禁止用搜索结果里出现的其它日期替换。"
    "分别搜：\"A股 {day_cn} 传闻 小作文\"、\"{day_cn} 盘后 消息面 传言 辟谣\"、"
    "\"{day_cn} {hot} 概念 传闻\"（hot=当日最热的 2~3 个板块）、"
    "site:tgb.cn {day_cn}、site:xueqiu.com {day_cn} 传闻、"
    "\"{day_cn} 监管 窗口指导 小作文\"、\"美股 {day_cn} 传闻 马斯克 英伟达\"。"
    "热度靠互动证据判断：优先收阅读/评论/转发高的帖子，以及同一传闻在多个平台"
    "同时出现的内容；单一来源、零互动的段子标 low。"
)


def _cfg() -> dict | None:
    return websearch_client.search_config(ai.config())


def _build_prompt(day: str, hot: list[str]) -> str:
    dt = datetime.strptime(day, "%Y-%m-%d")
    day_cn = f"{dt.year}年{dt.month}月{dt.day}日"
    day_en = dt.strftime("%B %d %Y").replace(" 0", " ")
    hot_cn = "、".join(hot[:3]) or "半导体、消费、AI"
    recipe = RECIPE.replace("{day_cn}", day_cn).replace("{day_en}", day_en).replace("{hot}", hot_cn)
    return f"""你是 A 股「市场小作文」采集器。采集日 {day_cn}。
目标是把市场上正在传播、与二级市场交易相关的传闻/小作文/段子/观点文找出来，
供人工判断情绪与发酵方向——不是找事实，所以每条都必须当作【未证实传闻】处理。

采集渠道：{CHANNELS_HINT}
搜索方式：{recipe}

只收与二级市场交易有关联的内容（A股/港股/美股/期货/债券的传闻、消息面帖子、
段子、观点文）。过滤：明显违法违规、涉政治敏感、纯营销广告、与交易完全无关的内容。

按热度从高到低排列，最多 8 条。热度依据（heat_evidence）必须具体：
如「淘股吧热帖 阅读3万/评论210」「雪球+微博+股吧三平台同时出现」「财联社电报后又见微信群截图」，
拿不到互动数就写「单平台传播，无互动数」，heat 标 low。

输出一个 JSON 对象，不要解释文字：
{{"date":"{day}","generated_at":"{day_cn}","window":"采集窗口描述","summary":"本轮小作文整体基调一句话","items":[
{{"title":"传闻原话或最贴切的标题","url":"原文链接","source":"平台/媒体名","time":"YYYY-MM-DD HH:MM",
"category":"macro_policy|industry|stock|fund_flow|regulator","heat":"high|mid|low",
"heat_evidence":"热度依据","summary":"传闻内容客观转述（不判断真假）",
"related":"涉及的板块/个股/主题，自由文本","unverified":true,
"sources":[{{"title":"同标题","url":"同原文链接","time":"同time","snippet":"从搜索结果逐字摘录的摘要"}}]}}
]}}

硬约束 1：unverified 必须为 true——这是小作文，不是新闻，禁止写成「据悉已确认」的事实语气。
硬约束 2：每条必须有 url / source / time（原文发布时间），缺任一项就不要输出该条。
硬约束 3：title / summary 里的数字必须能在 sources[].snippet 里逐字找到，不许自己编数。
硬约束 4：time 统一换算成北京时间（UTC+8，格式 YYYY-MM-DD HH:MM），不得早于 {day_cn} 前 1 天；
旧传闻翻炒不算增量，宁可返回 items: []。
硬约束 5：没有实质内容就返回 items: []，不要用旧梗或无关段子填空。
硬约束 6：category 只能取上述五类之一，不许自造分类。"""


def _hot_from_market(day: str) -> list[str]:
    """从当天 focus_pool / market 快照取最热板块名，作为检索词锚点。"""
    hot: list[str] = []
    try:
        fp = os.path.join(DATA_DIR, "snapshot", "focus_pool.json")
        d = json.load(open(fp, encoding="utf-8"))
        from collections import Counter
        c = Counter(x.get("industry") for x in d.get("items") or [] if x.get("industry"))
        hot += [k for k, _ in c.most_common(3)]
    except Exception:
        pass
    if not hot:
        hot = ["半导体", "消费", "AI"]
    return hot


def write_raw(day: str, patch: dict | None, info: dict) -> str | None:
    """审计副产物：记下本轮搜了哪些词、用了哪些来源、最终 patch。"""
    try:
        os.makedirs(INBOX, exist_ok=True)
        stamp = datetime.now(CN_TZ).strftime("%H%M")
        path = os.path.join(INBOX, f"{day}-{stamp}.json")
        payload = {
            "date": day,
            "generated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
            "model": websearch_client.search_model(),
            "kind": "rumor_collect",
            "queries": info.get("queries") or [],
            "raw_sources": info.get("raw_sources") or [],
            "usage": info.get("usage") or {},
            "reason": info.get("reason") or "",
            "patch": patch,
        }
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return path
    except Exception:
        return None


def collect(day: str, dry_run: bool = False) -> dict:
    """采集一轮；返回含 patch 的结果字典。失败/无内容不落业务数据。"""
    cfg = _cfg()
    if not cfg:
        return {"ok": False, "skip": True, "reason": "未配置 LLM 联网搜索（需 llm.json 或 env Key）",
                "patch": None}
    hot = _hot_from_market(day)
    prompt = _build_prompt(day, hot)
    import time
    deadline = time.monotonic() + min(320, TIMEOUT)
    patch, info = websearch_client.call(cfg, prompt, timeout=min(TIMEOUT, 200))
    remaining = int(deadline - time.monotonic())
    if not patch and info.get("retryable") and remaining > 20:
        patch, info = websearch_client.call(
            cfg, prompt + "\n本次最多返回两条。没有可靠原始链接就返回 {\"items\":[]}。只输出完整 JSON。",
            timeout=remaining)
        info["retried"] = True
    raw_path = write_raw(day, patch, info) if not dry_run else None
    if patch is None:
        return {"ok": False, "skip": False, "raw_file": raw_path,
                "reason": info.get("reason") or "联网检索未产出 patch",
                "queries": info.get("queries") or [], "patch": None}
    # 归一化：强制 unverified、过滤非法条目、砍掉超过 8 条
    items = []
    for it in patch.get("items") or []:
        if not isinstance(it, dict):
            continue
        if not (str(it.get("url") or "").startswith(("http://", "https://"))
                and str(it.get("source") or "").strip()
                and str(it.get("time") or "").strip()
                and str(it.get("title") or "").strip()):
            continue
        it["unverified"] = True
        if it.get("category") not in CATEGORIES:
            it["category"] = "regulator"
        if it.get("heat") not in ("high", "mid", "low"):
            it["heat"] = "low"
        it["fetched_by"] = "rumor_collect"
        items.append(it)
    patch["date"] = day
    patch["items"] = items[:8]
    patch["source_of_truth"] = (
        "以上为公开渠道流传的传闻/小作文转述，均未经证实，"
        "仅用于观察市场情绪与发酵方向，不构成事实陈述或买卖建议。"
    )
    if not items:
        return {"ok": True, "skip": True, "raw_file": raw_path,
                "reason": "本轮无实质小作文增量", "queries": info.get("queries") or [],
                "kept": 0, "patch": None}
    return {"ok": True, "skip": False, "raw_file": raw_path,
            "queries": info.get("queries") or [], "kept": len(items),
            "usage": info.get("usage") or {}, "patch": patch}


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    import argparse
    ap = argparse.ArgumentParser(description="市场小作文采集（半小时一轮，落审计 inbox）")
    ap.add_argument("--date", default=None, help="YYYY-MM-DD，默认北京时间今天")
    ap.add_argument("--dry-run", action="store_true", help="不写审计副本")
    a = ap.parse_args()
    day = a.date or datetime.now(CN_TZ).strftime("%Y-%m-%d")
    res = collect(day, dry_run=a.dry_run)
    patch = res.pop("patch", None)
    out = {**res, "date": day, "kind": "rumor_collect",
           "items": len((patch or {}).get("items") or [])}
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
