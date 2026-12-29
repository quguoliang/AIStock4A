"""行业追踪。默认只读，--daily 按账户执行每日追踪，不投递消息。"""
import argparse
import json
from pathlib import Path

from data_paths import DATA_PATH, safe_slug
from industry_watch.collect import public_topic_search
from industry_watch.service import board


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", help="登录用户的 owner。省略时使用单机匿名档")
    parser.add_argument("--no-web", action="store_true", help="配合 --hithink 时跳过公开财经主题检索")
    parser.add_argument("--no-quotes", action="store_true", help="配合 --hithink 时跳过独立收盘日线拉取")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--daily", action="store_true", help="扫描本机各独立研究档的活跃主题")
    mode.add_argument("--local", action="store_true", help="归档已有资讯")
    mode.add_argument("--file", type=Path, help="导入主题线索 JSON，格式同 news.items")
    mode.add_argument("--hithink", action="store_true", help="显式联网读取多频道快讯、公告、时间线、主题检索及收盘日线")
    mode.add_argument("--freeze", action="store_true", help="20 点后封存今日预览，重复执行返回原稿")
    mode.add_argument("--day", help="读取历史原稿")
    args = parser.parse_args()
    if args.daily:
        from industry_watch.runner import daily
        summary = daily(DATA_PATH)
        print(json.dumps(summary, ensure_ascii=False))
        if summary["errors"]:
            raise SystemExit(1)
        return
    owner = "user:" + safe_slug(args.owner) if args.owner else "local"
    provider = batch = web_search = None
    fetch_quotes = False
    action = "read"
    if args.hithink:
        from datasource import hithink as provider
        if not provider.available():
            parser.error("独立资讯源未配置或不可用")
        if not args.no_web:
            web_search = public_topic_search
        fetch_quotes = not args.no_quotes
    if args.file:
        batch = json.loads(args.file.read_text(encoding="utf-8"))
        if isinstance(batch, dict):
            batch = batch.get("items")
        if not isinstance(batch, list):
            parser.error("需要资讯数组或带 items 数组的对象")
    if args.local or args.file or args.hithink:
        action = "collect"
    if args.freeze:
        action = "freeze"
    try:
        payload = board(
            DATA_PATH, owner, action, {"day": args.day},
            provider=provider, batch=batch, web_search=web_search,
            fetch_quotes=fetch_quotes,
        )
    except ValueError as exc:
        parser.error(str(exc))
    if action == "collect":
        print(json.dumps(payload["result"], ensure_ascii=False))
    print(payload["report"]["preview"])
    for item in payload["recheck"]:
        print(item["code"], item["state"])


if __name__ == "__main__":
    main()
