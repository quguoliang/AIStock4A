"""可选联网准备。缓存申万二级行业独立收盘序列，供市场轮动研究。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
import math
import ssl
import time

from data_paths import DATA_PATH
from datasource import shenwan
from jobs.sector_history import report


def fill_gaps(folder, codes, end, ctx):
    """仅用申万同日分析报表补市场性缺口，不反推，也不推算行业成立日。"""
    series = {c: json.loads((folder / (c+".json")).read_text())["closes"] for c in codes}
    days = json.loads((folder.parent/"bench.json").read_text())
    for b in days:
        day = b["date"]
        if not "2021-12-13" <= day <= end:
            continue
        missing = [c for c in codes if day not in series[c]]
        if len(missing) < 10:
            continue
        try:
            time.sleep(.6)
            supplement = report(ctx, day)
            for c in missing:
                price = supplement.get("pt01"+c)
                if price and math.isfinite(price) and price > 0:
                    series[c][day] = price
            print(day, sum(day in series[c] for c in codes), flush=True)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print(day, type(exc).__name__, flush=True)
    return series


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    end = args.end.isoformat()
    folder = DATA_PATH / "cache" / "strategy_lab" / "sw_close"
    folder.mkdir(parents=True, exist_ok=True)
    ctx = ssl.create_default_context()
    rows = shenwan.catalog(ctx)["results"]
    codes = sorted({str(row["swindexcode"]) for row in rows})
    if len(codes) < 100 or not all(len(c) == 6 and c.isdigit() for c in codes):
        raise ValueError("申万二级行业目录异常")

    def fetch(code):
        dst = folder / (code+".json")
        if dst.exists() and json.loads(dst.read_text()).get("end") == end:
            return True
        for attempt in range(3):
            time.sleep(.5 + attempt*2)
            try:
                history = shenwan.request(ctx, "trend", swindexcode=code, period="DAY")
                closes = {}
                for r in history:
                    day = date.fromisoformat(r["bargaindate"]).isoformat()
                    if not "2019-01-01" <= day <= end:
                        continue
                    close = float(r["closeindex"])
                    if (str(r["swindexcode"]) != code or day in closes
                            or not math.isfinite(close) or close <= 0):
                        raise ValueError("行业日线异常")
                    closes[day] = close
                if not closes or max(closes) != end:
                    raise ValueError("行业末日不符")
                tmp = dst.with_suffix(".tmp")
                tmp.write_text(json.dumps(dict(code=code, end=end, closes=closes)))
                tmp.replace(dst)
                return True
            except (OSError, TypeError, KeyError, ValueError) as err:
                if attempt == 2:
                    print(code, type(err).__name__, flush=True)
        return False

    with ThreadPoolExecutor(max_workers=3) as pool:
        success = []
        for i, (code, ok) in enumerate(zip(codes, pool.map(fetch, codes)), 1):
            if ok:
                success.append(code)
            if i % 20 == 0:
                print(f"{len(success)} / {i}", flush=True)
    if len(success) != len(codes):
        raise RuntimeError("有行业缺失，请重跑补齐。没有发布新目录。")
    series = fill_gaps(folder, codes, end, ctx)
    tmp = folder / "catalog.tmp"
    tmp.write_text(json.dumps(dict(end=end, codes=codes, series=series)))
    tmp.replace(folder/"catalog.json")
    print(f"{len(codes)} 个行业已保存至 {end}")


if __name__ == "__main__":
    main()
