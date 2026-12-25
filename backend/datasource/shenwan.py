"""申万宏源研究所发布的二级行业日线。只使用整段独立序列，不拼接东财点位。"""
import gzip
import hashlib
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import integrity

BASE = "https://www.swsresearch.com/institute-sw/api/index_publish/"
ISSUER = "https://cacerts.digicert.com/GeoTrustG2TLSCNRSA4096SHA2562022CA1.crt"
CERT_SHA256 = "05dc9edc0fddfa975a1432ef806ec780078b5362ad45af76db15c907630db25d"


def request(ctx, endpoint, **params):
    base = BASE.replace("index_publish", "index_analysis") if endpoint == "index_analysis_report" else BASE
    url = base + endpoint + "/?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, context=ctx, timeout=12) as response:
        raw = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
    doc = json.loads(raw)
    if str(doc.get("code")) != "200":
        raise ValueError("申万接口返回异常")
    return doc["data"]


def catalog(ctx):
    try:
        return request(ctx, "current", page=1, page_size=200, indextype="二级行业")
    except urllib.error.URLError as exc:
        if not isinstance(exc.reason, ssl.SSLCertVerificationError):
            raise
        # 部分节点只发送站点证书。仅补齐指定中间证书，仍验证域名和系统根证书。
        with urllib.request.urlopen(ISSUER, timeout=10) as response:
            der = response.read()
        if hashlib.sha256(der).hexdigest() != CERT_SHA256:
            raise ValueError("中间证书指纹不一致")
        ctx.load_verify_locations(cadata=der)
        return request(ctx, "current", page=1, page_size=200, indextype="二级行业")


def aligned(bars, days):
    return (len(bars) >= 276 and len(days) >= 61 and integrity.valid_bars(bars)
            and [b["date"] for b in bars[-61:]] == days[-61:])


def current(bars, days):
    # 日涨跌幅仅依赖最后两个交易日。历史缺口仍禁止计算阶段。
    return (len(days) >= 2 and len(bars) >= 2 and integrity.valid_bars(bars)
            and [b["date"] for b in bars[-2:]] == days[-2:])


def parse(rows, code):
    result = []
    for item in rows[-500:]:
        if str(item["swindexcode"]) != code:
            raise ValueError("申万指数代码不符")
        result.append(dict(date=item["bargaindate"], open=float(item["openindex"]),
                           high=float(item["maxindex"]), low=float(item["minindex"]),
                           close=float(item["closeindex"]),
                           change=float(item["hike"]) if item.get("hike") is not None else None,
                           change_pct=float(item["markup"]) if item.get("markup") is not None else None,
                           volume=round(float(item["bargainamount"])*1e6, 2),
                           amount=round(float(item["bargainsum"])*1e8, 2)))
    return result


def cached(root, pt, days):
    doc = integrity.read(Path(root) / "shenwan" / (pt + ".json"), {})
    bars = doc.get("nodes") or []
    return bars if doc.get("code") == pt and current(bars, days) else []


def refresh(root, targets, days, log=print):
    pending = {pt: name for pt, name in targets.items() if not cached(root, pt, days)}
    if not pending:
        return 0
    ctx = ssl.create_default_context()
    names = {"pt01"+x["swindexcode"]: x["swindexname"] for x in catalog(ctx)["results"]}
    count = failures = 0
    for pt, name in pending.items():
        if names.get(pt) != name:
            log(f"[申万] {pt} 名称不匹配，跳过")
            continue
        try:
            bars = parse(request(ctx, "trend", swindexcode=pt[-6:], period="DAY"), pt[-6:])
            if not current(bars, days):
                raise ValueError(f"末日 {bars[-1]['date'] if bars else '缺失'} 或交易日序列不符")
            integrity.publish(Path(root)/"shenwan"/(pt+".json"),
                              dict(code=pt, name=name, source="swsresearch", nodes=bars))
            count += 1
            failures = 0
            if count % 10 == 0:
                log(f"[申万] 已核验 {count}/{len(pending)} 个行业")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            log(f"[申万] {pt} {type(exc).__name__} {str(exc)[:95]}")
            failures += 1
            if failures >= 3:
                break
        time.sleep(.3)
    return count


def refresh_history(root, targets, days, log=print):
    """补申万整段历史。保留官方同日行情，拒绝错码、不完整或收盘价不符的替代序列。"""
    from datasource import tushare
    if not tushare.available():
        return
    failures = 0
    for pt, name in targets.items():
        if not (pt.startswith("pt01") and len(pt) == 10 and pt[4:].isdigit()):
            continue
        prior = cached(root, pt, days)
        if aligned(prior, days):
            continue
        symbol = pt[-6:] + ".SI"
        try:
            rows = tushare.call("sw_daily", {"ts_code": symbol,
                                "start_date": tushare._start_date(500), "end_date": days[-1].replace("-", "")})
            if not rows or any(r.get("ts_code") != symbol for r in rows):
                raise ValueError("申万代码不一致")
            bars = tushare._bars(rows)
            if not aligned(bars, days) or (prior and abs(bars[-1]["close"] - prior[-1]["close"]) > .1):
                log(f"[申万] {pt} 历史不完整或收盘价不符")
                continue
            for b in bars:
                b["volume"] *= 10000
                if b["amount"] is not None:
                    b["amount"] *= 10000
            integrity.publish(Path(root)/"shenwan"/(pt+".json"),
                              dict(code=pt, name=name, source="tushare-sw", nodes=bars))
            failures = 0
        except Exception as exc:
            log(f"[申万] {pt} 备源失败 {type(exc).__name__}")
            failures += 1
            if failures >= 3:
                break
