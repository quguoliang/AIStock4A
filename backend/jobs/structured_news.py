"""只修复 JSON 外层包装和尾逗号，不猜测截断内容或缺失字段。"""
import json
import re


def _no_trailing_commas(s):
    # 跳过完整字符串，保留标题、网址和正文中的原始标点。
    return re.sub(r'"(?:[^"\\]|\\.)*"|,(?=\s*[]}])', lambda m: "" if m[0] == "," else m[0], s)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("重复字段")
        result[key] = value
    return result


def _invalid(_):
    raise ValueError("非有限数字")


def decode(text):
    if not isinstance(text, str) or len(text) > 300000:
        return None
    s = re.sub(r"^\s*<think>.*?</think>", "", text, flags=re.S).strip()
    start = s.find("{")
    if start < 0 or "[" in s[:start]:
        return None
    try:
        s = _no_trailing_commas(s[start:])
        obj, end = json.JSONDecoder(object_pairs_hook=_unique, parse_constant=_invalid).raw_decode(s)
        if not isinstance(obj, dict) or any(c in s[end:] for c in "{}[]"):
            return None
        if not isinstance(obj.get("items"), list) or not all(isinstance(x, dict) for x in obj["items"]):
            return None
        return obj
    except (ValueError, RecursionError):
        return None
