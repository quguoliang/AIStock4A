"""行业追踪。默认只读，--daily 按账户执行每日追踪并在交易日盘后自动推送飞书。"""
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
    parser.add_argument("--push", action="store_true", help="触发飞书盘后推送（--daily 默认满足门禁即推送）")
    parser.add_argument("--no-push", action="store_true", help="配合 --daily 时仅采集不推送飞书")
    parser.add_argument("--dry-run-push", action="store_true", help="仅构造飞书预览报文，不实际发送")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--daily", action="store_true", help="扫描本机各独立研究档的活跃主题")
    mode.add_argument("--local", action="store_true", help="归档已有资讯")
    mode.add_argument("--file", type=Path, help="导入主题线索 JSON，格式同 news.items")
    mode.add_argument("--hithink", action="store_true", help="显式联网读取多频道快讯、公告、时间线、主题检索及收盘日线")
    mode.add_argument("--freeze", action="store_true", help="20 点后封存今日预览，重复执行返回原稿")
    mode.add_argument("--day", help="读取历史原稿")
    args = parser.parse_args()
    if args.no_push and not args.daily:
        parser.error("--no-push 仅可与 --daily 一起使用")
    if args.push and (args.no_push or args.dry_run_push):
        parser.error("--push 不能与 --no-push 或 --dry-run-push 同时使用")
    if args.daily:
        from industry_watch.runner import daily
        push_enabled = not (args.no_push or args.dry_run_push)
        summary = daily(DATA_PATH, push=push_enabled)
        if args.dry_run_push:
            from industry_watch.feishu import push_daily
            preview_res = push_daily(DATA_PATH, dry_run=True)
            summary["push"] = {k: v for k, v in preview_res.items() if k != "card"}
        print(json.dumps(summary, ensure_ascii=False))
        if summary["errors"]:
            raise SystemExit(1)
        return
    owner = "user:" + safe_slug(args.owner) if args.owner else "local"
    if args.push or args.dry_run_push:
        from industry_watch.feishu import push_daily
        try:
            res = push_daily(DATA_PATH, owner=owner if args.owner else None,
                             dry_run=args.dry_run_push, day=args.day or "")
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps({k: v for k, v in res.items() if k != "card"}, ensure_ascii=False))
        if not res.get("ok") and not res.get("skipped"):
            raise SystemExit(1)
        return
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
