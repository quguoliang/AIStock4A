"""为离线回放建立沪深300日历。只在显式运行时联网，校验跨源重叠收盘。"""
import argparse
from datetime import date, timedelta
import json

from data_paths import DATA_PATH


def collect(end, start_year, ths, tencent):
    # 同花顺最多回看近五年。先取四年，腾讯逐年覆盖预热期及最早交叉年份。
    bars = ths.stock_bars("sh000300", limit=1000, end=end)
    if not bars or bars[-1]["date"] != end:
        raise ValueError("同花顺沪深300未覆盖完整截至日")
    first = date.fromisoformat(bars[0]["date"])
    extra = ths.stock_bars("sh000300", limit=203, end=(first+timedelta(days=27)).isoformat())
    store = {b["date"]: b for b in extra+bars}
    cross = date.fromisoformat(min(store)).year
    matched = 0
    for y in range(cross, start_year-1, -1):
        url = f"{tencent.KLINE_URL}?param=sh000300,day,{y}-01-01,{y}-12-31,400,qfq"
        raw = tencent._get_json(url, retry=1)["data"]["sh000300"]
        previous = tencent._bars(raw.get("day") or raw.get("qfqday") or [])
        if len(previous) < 200 or any(not b["date"].startswith(f"{y}-") for b in previous):
            raise ValueError(f"腾讯沪深300日线覆盖异常 {y}")
        for b in previous:
            day = b["date"]
            if day in store:
                if abs(store[day]["close"]-b["close"]) > .011:
                    raise ValueError(f"沪深300收盘冲突 {day}")
                matched += 1
            store.setdefault(day, b)
    if matched < 1:
        raise ValueError("基准没有可交叉核对的交易日")
    return [store[d] for d in sorted(store)], matched


def main():
    import env_loader
    env_loader.load_env()
    from datasource import hithink, tencent

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end", required=True)
    parser.add_argument("--start-year", type=int, default=2019)
    args = parser.parse_args()
    path = DATA_PATH / "cache" / "strategy_lab" / "bench.json"
    bars, matched = collect(args.end, args.start_year, hithink, tencent)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(bars), encoding="utf-8")
    tmp.replace(path)
    print(f"{len(bars)} 个基准交易日，跨源比对通过 {matched} 日。")


if __name__ == "__main__":
    main()
