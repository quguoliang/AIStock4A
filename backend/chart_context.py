"""Read-only overlays for the daily chart. Never poll a provider or run a review here."""
from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path


def _number(value):
    return type(value) in (int, float) and -1e16 < value < 1e16 and math.isfinite(value)


@lru_cache(maxsize=4)
def _benchmark(path, version):
    with path.open(encoding="utf8") as stream:
        nodes = json.load(stream)["sh000300"]["nodes"]
    prices = {}
    for node in nodes:
        price = node.get("close") if node.get("close") is not None else node.get("last")
        if _number(price) and price > 0:
            prices[node["date"]] = price
    return prices


def benchmark(root: Path):
    path = root / "raw/klines.json"
    try:
        return _benchmark(path, path.stat().st_mtime_ns)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def _rows(path, day):
    try:
        doc = json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return []
    if not isinstance(doc, dict) or doc.get("date", day) != day or not isinstance(doc.get("items"), list):
        return []
    return [row for row in doc["items"] if isinstance(row, dict)]


def events(root: Path, code: str):
    result = []
    paths = sorted((root / "alerts").glob("intraday-????-??-??.json"), reverse=True)
    for path in paths[:120]:
        day = path.stem[9:]
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
            continue
        matches = [e for e in _rows(path, day) if e.get("code") == code]
        if not matches:
            continue
        reviews = _rows(root / "portfolio/radar_reviews" / (day + ".json"), day)
        for e in matches:
            time, price = e.get("time"), e.get("price")
            if not isinstance(time, str) or not re.fullmatch(r"[0-9]{2}:[0-9]{2}(:[0-9]{2})?", time):
                continue
            row = {k: str(e.get(k) or "")[:300] for k in ("kind", "side", "label", "reason")}
            row.update(date=day, time=time)
            for field in ("price", "ref_price"):
                if _number(e.get(field)) and e[field] > 0:
                    row[field] = e[field]
            if e.get("side") == "buy" and "price" in row:
                key = e.get("key") or code + "-" + time
                review = next((r for r in reviews if r.get("code") == code and r.get("key") == key
                               and r.get("time") == time and r.get("price") == price), {})
                returns = review.get("returns")
                if isinstance(returns, dict):
                    row["returns"] = {k: returns[k] for k in ("T", "T+1", "T+5", "T+20")
                                      if _number(returns.get(k))}
                    row["observe_only"] = review.get("observe_only") is True
            result.append(row)
    return sorted(result, key=lambda e: (e["date"], e["time"]))
