"""用第六阶段完整历史逐日重放新账本，不向前瞻目录写入历史收益。"""
from collections import Counter
import json

from data_paths import DATA_PATH
from jobs.paper_market import atomic, compute, snapshot
from strategy_lab.history import benchmark
from strategy_lab.paper import accounts, preview


def verify(data):
    root = data/"reports"
    reference = json.loads((root/"multi_strategy/study.json").read_text())
    folder = data/"cache/strategy_lab"
    bench = benchmark(folder/"bench.json",reference["sources"]["end"])
    inputs = compute(folder,bench)
    sessions,seen = [],set()
    count = Counter()
    for i,day in enumerate(bench):
        if day<reference["dates"]["full"][0]:
            continue
        s = snapshot(bench,inputs,i,seen)
        for e in s["events"]:
            seen.add(e["code"])
            count[e["kind"]] += 1
        sessions.append(s)
    paths = {}
    books = accounts(sessions,paths=paths)
    for key,curve in paths.items():
        if curve!=reference["equity"][key]["full"]:
            raise ValueError(f"{key} 第六阶段净值不符")
    if [s["day"] for s in sessions]!=reference["dates"]["full"]:
        raise ValueError("日期不符")
    examples = []
    for i,s in enumerate(sessions[:-1]):
        if s["day"] not in ("2023-06-26","2023-06-27","2023-06-29"):
            continue
        next_day = sessions[i+1]["day"]
        b = accounts(sessions[:i+1],next_day)
        examples.append(preview(s,b,next_day)["payload"])
    report = dict(start=sessions[0]["day"],end=sessions[-1]["day"],n=len(sessions),
                  final={k:v["equity"] for k,v in books.items()},signals=count,examples=examples)
    atomic(root/"robustness/verified.json",report)
    print(report)


if __name__=="__main__":
    verify(DATA_PATH)
