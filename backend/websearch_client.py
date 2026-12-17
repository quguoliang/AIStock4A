"""公共 LLM 服务端联网搜索调用层。

news_websearch（资讯增量）与 jobs/rumor_collect（市场小作文采集）共用同一套
「DeepSeek deepseek_web_search 工具 → 合法 JSON → 审计信息」逻辑，避免两个
模块各写一份 urllib / tool_calls 解析（用户明确要求公共逻辑提取，不许重复写）。

硬约束（与 news_websearch 原实现一致，别删）：
  * 联网工具只在 deepseek-flash 开放，模型名默认取 LLM_WEBSEARCH_MODEL；
  * 工具返回在 message.server_tool_calls[].calls[] 里，query 在 action.queries，
    来源在 sources；usage 在 usage.server_tool_use；
  * 输出必须是合法 JSON 对象，解析失败返回 (None, info)，由调用方决定降级。

用法：
    cfg = {"base_url":..., "api_key":..., "model":...}
    patch, info = call(cfg, prompt, timeout=180)
    model = search_model()          # 统一取模型名
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

# 联网工具默认按 deepseek-flash + deepseek_web_search，允许环境变量显式覆盖以适配模型与网关差异。
DEFAULT_MODEL = "deepseek-flash"
DEFAULT_TOOL_TYPE = "deepseek_web_search"


def search_model() -> str:
    import os
    return (os.environ.get("LLM_WEBSEARCH_MODEL") or DEFAULT_MODEL).strip()


def search_tool_type() -> str:
    import os
    return (os.environ.get("LLM_WEBSEARCH_TOOL_TYPE") or DEFAULT_TOOL_TYPE).strip()


def search_config(base: dict | None) -> dict | None:
    """把 ai.config() 的 model 覆盖成联网搜索专用模型，不暴露密钥。"""
    if not base:
        return None
    return {**base, "model": search_model()}


def extract_json(text: str) -> dict | None:
    """从模型输出里抠出第一个合法 JSON 对象（兼容 ```json 代码块）。"""
    if not text:
        return None
    t = str(text).strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", t, re.S | re.I)
    if m:
        t = m.group(1)
    else:
        i, j = t.find("{"), t.rfind("}")
        if i >= 0 and j > i:
            t = t[i:j + 1]
    try:
        d = json.loads(t)
    except Exception:
        return None
    return d if isinstance(d, dict) else None


def call(cfg: dict, prompt: str, timeout: int = 180,
         tool_type: str | None = None) -> tuple[dict | None, dict]:
    """一次服务端联网搜索调用；返回 (patch|None, info)。

    info 含 queries / raw_sources / usage / reason，供审计与去重；失败不抛异常，
    由调用方按自身契约决定跳过、降级还是报错。
    """
    url = str(cfg.get("base_url") or "").rstrip("/") + "/chat/completions"
    effective_tool = (tool_type or search_tool_type()).strip()
    body = {
        "model": str(cfg.get("model") or search_model()),
        "messages": [
            {"role": "system", "content": "你只输出合法 JSON，不要代码块，不要解释文字。"},
            {"role": "user", "content": prompt},
        ],
        "tools": [{"type": effective_tool}],
        "thinking": {"type": "disabled"},
        "stream": False,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + str(cfg.get("api_key") or "")},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            doc = json.loads(r.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:300]
        return None, {"ok": False, "reason": f"联网搜索 HTTP {e.code}: {detail}"}
    except Exception as e:
        return None, {"ok": False,
                      "reason": f"联网搜索失败：{type(e).__name__}: {str(e)[:200]}"}

    ch = (doc.get("choices") or [{}])[0]
    content = str((ch.get("message") or {}).get("content") or "")
    tool_calls = (ch.get("message") or {}).get("server_tool_calls") or []
    queries: list[str] = []
    raw_sources: list[dict] = []
    for block in tool_calls:
        for c in block.get("calls") or []:
            act = c.get("action") or {}
            queries.extend([str(q) for q in (act.get("queries") or [])])
            raw_sources.extend([s for s in (c.get("sources") or []) if isinstance(s, dict)])
    usage = (doc.get("usage") or {}).get("server_tool_use") or {}

    patch = extract_json(content)
    if patch is None:
        return None, {"ok": False, "reason": "模型输出不是合法 JSON，本轮不写入",
                      "queries": queries, "raw_sources": raw_sources, "usage": usage}
    info = {"ok": True, "queries": queries, "raw_sources": raw_sources,
            "usage": usage, "finish_reason": ch.get("finish_reason")}
    return patch, info


__all__ = ["DEFAULT_MODEL", "search_model", "search_config", "extract_json", "call"]
