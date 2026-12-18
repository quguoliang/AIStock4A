"""EOD 自动交易步骤：A 档买点建仓 + 全部持仓止损（模拟记账）。

用法：
    python -m jobs.autotrade_daily                 # 正式跑（受 enabled 开关控制）
    python -m jobs.autotrade_daily --dry-run       # 只看会买/会卖什么，不落盘
    python -m jobs.autotrade_daily --date 2026-12-10
    python -m jobs.autotrade_daily --buy-only / --sell-only

设计要点：
  * 两步都各自读 enabled：开关关着时直接跳过，EOD 无条件调本 job 也安全；
  * 建仓在 ⑦ 关注池之后（要用当天 A 档买点），止损在 ⑧ 盈亏快照之后
    （收益率基于 ② 的收盘价快照）；这里一次跑完两步，内部顺序仍是先买后卖；
  * 新建仓当天不在 ② 的 holdings.json 里 → 没有收盘价 → 止损阶段自动跳过，
    符合「当天建仓、次日才开始盯止损」的逻辑。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import env_loader  # noqa: E402
env_loader.load_env()

import autotrade  # noqa: E402
import autotrade_config  # noqa: E402
import storage_runtime  # noqa: E402

# db 档：store.add/remove 与 pnl.record_realized 写文件后要自动同步回 SQLite
storage_runtime.install_from_env()


def main() -> dict:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--buy-only", action="store_true")
    ap.add_argument("--sell-only", action="store_true")
    ap.add_argument("--owner", default="default",
                    help="以哪个用户的身份执行（db 档决定读哪份配置/持仓；默认 default=admin）")
    args = ap.parse_args()

    # 后台任务没有 HTTP 请求上下文：显式把 owner 注入 contextvar，
    # 后续 autotrade_config / autotrade / store / pnl 的读写都落到这个 owner。
    if args.owner and args.owner != "default":
        import auth
        _tok = auth.current_owner.set(args.owner)
    else:
        _tok = None
    try:
        return _run(args)
    finally:
        if _tok is not None:
            auth.current_owner.reset(_tok)


def _run(args) -> dict:
    cfg = autotrade_config.load()
    out = {"date": args.date or autotrade.market_date(),
           "enabled": bool(cfg.get("enabled")), "dry_run": args.dry_run}
    if not cfg.get("enabled") and not args.dry_run:
        autotrade.log(f"[自动交易] 开关关闭，跳过（date={out['date']}）")
        out["skipped"] = "disabled"
        print(json.dumps(out, ensure_ascii=False))
        return out

    # 先处理跨日未确认的换仓提案（过期归档），再跑当天建仓/退出
    out["swap_expire"] = autotrade.expire_swap(out["date"], dry_run=args.dry_run)
    if not args.sell_only:
        out["buy"] = autotrade.buy_a_grade(out["date"], dry_run=args.dry_run)
    if not args.buy_only:
        out["sell"] = autotrade.check_and_sell(out["date"], dry_run=args.dry_run)
    print(json.dumps(out, ensure_ascii=False))
    return out


if __name__ == "__main__":
    result = main()
    if any(isinstance(part, dict) and part.get("ok") is False for part in result.values()):
        raise SystemExit(1)
