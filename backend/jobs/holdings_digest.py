"""交易日收盘复盘。手动运行默认只生成文件，--send 发送到现有提醒渠道。"""
from __future__ import annotations

import argparse
import os
import time
from datetime import datetime

import env_loader
if __name__ == "__main__":
    env_loader.load_env()

import integrity


def pct(value):
    return f"{value:+.2f}%" if value is not None else "缺失"


def clean(name):
    return "".join(c for c in str(name) if c.isalnum() or c in "ⅡⅢ*-")[:22]


def describe(row, chart, sector, day):
    title = f"**{clean(row['name'])} {row['code']}**"
    dates, bars = chart.get("dates", []), chart.get("bars", [])
    if (not dates or dates[-1] != day or len(bars) != len(dates) or not bars
            or bars[-1][1] != row.get("price") or row.get("as_of") != day):
        return title + "\n行情缺失或日期不一致，暂停趋势和价位判断。"
    price = row["price"]
    lines = [title, f"收盘 {price:.2f}（{pct(row.get('chg'))}） · 阶段 {row.get('sub') or '未知'}"]
    changes = [f"{n}日 {pct((price / bars[-1-n][1]-1)*100)}" for n in (5, 20)
               if len(bars) > n and bars[-1-n][1] > 0]
    if changes:
        lines.append("走势　" + " · ".join(changes))
    vols = chart.get("volumes", [])
    if len(vols) >= 6 and all(integrity.positive(v) for v in vols[-6:]):
        ratio = vols[-1] * 5 / sum(vols[-6:-1])
        lines.append(f"量能　成交量为前5日均量的 {ratio:.2f} 倍")
    ma = [(n, (chart.get(f"ma{n}") or [None])[-1]) for n in (30, 60)]
    levels = [f"{n}日线 {v:.2f}（{'上方' if price > v else '下方' if price < v else '持平'}）"
              for n, v in ma if integrity.positive(v)]
    if levels:
        lines.append("均线　" + " · ".join(levels))
    if sector and sector.get("data_status") in ("ok", "quote_only") and sector.get("chg") is not None and row.get("chg") is not None:
        rel = row["chg"] - sector["chg"]
        lines.append(f"行业　{sector['name']} {pct(sector['chg'])} · {sector.get('sub') or '申万收盘，阶段待补'}，个股相对行业 {rel:+.2f} 个百分点")
    else:
        lines.append("行业　" + (sector["name"] + " 指数未通过同日校验" if sector else "缺少同日归属") + "，暂停比较")
    if len(bars) >= 21:
        closes = [b[1] for b in bars[-21:-1]]
        hi, lo = max(closes), min(closes)
        if price > hi:
            text = f"已越过前20日最高收盘 {hi:.2f}，关注回踩能否守住；收回其下则突破未维持"
        elif price < lo:
            text = f"低于前20日最低收盘 {lo:.2f}，关注能否收复，放量续跌则弱势延续"
        else:
            text = f"前20日收盘区间 {lo:.2f}～{hi:.2f}，关注能否放量越过上沿，或收盘跌破下沿"
        lines.append("后续　" + text)
    else:
        lines.append("后续　历史不足21根，暂不判断区间突破")
    return "\n".join(lines)


def build(root, holdings, day):
    market, sectors = integrity.overview(root)
    if market.get("date") != day or not market.get("batch_id") or day != integrity.expected_day():
        raise RuntimeError("行情未对齐，暂停日报")
    rows = {r["code"]: r for r in integrity.read(root / "holdings.json", [])
            if r.get("batch_id") == market["batch_id"]}
    history = integrity.read(root.parent / "alerts" / f"intraday-{day}.json", {})
    portfolio = root.parent / "portfolio"
    stops = integrity.read(portfolio / "stops.json", {})
    review = integrity.read(portfolio / "radar_reviews" / f"{day}.json", {})
    radar = {e["key"]: e for e in review.get("items", [])} if (
        review.get("batch_id") == market["batch_id"] and review.get("date") == day) else {}
    if history.get("date", day) != day:
        history = {}
    mapping = {}
    for sector in sectors:
        members = integrity.read(root / "members" / (sector["code"] + ".json"), {})
        if members.get("generated_at"):
            from jobs.fetch_members import closed_cache
            if not closed_cache(members, day):
                continue
        for m in members.get("members", []):
            if m.get("last_date") == day:
                mapping.setdefault(m["code"], sector)
    indices = " · ".join(f"{r['name']} {pct(r.get('chg'))}" for r in market.get("indices", []) if not r.get("no_data"))
    sent = market["sentiment"]
    head = f"**{day} 持仓复盘**\n{indices or '指数数据不足'}"
    if sent["status"] == "ok":
        head += f"\n上涨 {sent['up']} 家 · 下跌 {sent['down']} 家 · 平盘 {sent['flat']} 家"
    else:
        head += "\n市场情绪数据不可用"
    pages, page = [], head
    for item in holdings:
        code = item["code"]
        row = rows.get(code) or dict(code=code, name=item.get("name") or code)
        chart = integrity.read(root / "charts" / (code + ".json"), {})
        block = describe(row, chart, mapping.get(code), day)
        events = [e for e in history.get("items", []) if e.get("code") == code
                  and e.get("side") == "buy" and integrity.positive(e.get("price"))]
        warnings = sorted((e for e in history.get("items", []) if e.get("code") == code
                           and e.get("kind") in ("stop_warn", "stop_exit", "sell_breakdown")
                           and integrity.positive(e.get("price")) and integrity.positive(e.get("ref_price"))),
                          key=lambda e: e.get("time", ""))
        for e in warnings:
            desc = {"stop_warn": "接近预警", "stop_exit": "触及止损", "sell_breakdown": "放量破位"}[e["kind"]]
            block += f"\n盘中　{e['time']} {desc} {e['price']:.2f}，参考线 {e['ref_price']:.2f}"
            if e.get("dist_pct") is not None:
                block += f"（{pct(e['dist_pct'])}）"
        current = row.get("as_of") == day and integrity.positive(row.get("price"))
        st = stops.get("items", {}).get(code, {})
        if current and stops.get("date") == day and st.get("close") == row["price"] and integrity.positive(st.get("stop")):
            from stops import risk, RULE_NAMES
            status, dist = risk(row["price"], st["stop"])
            label = {"exit": "已触线", "warn": "接近", "hold": "未触线"}[status]
            block += f"\n持仓动态止损　{st['stop']:.2f}（{RULE_NAMES.get(st.get('rule'), '动态')}），收盘距离 {pct(dist)} · {label}"
        if events and current:
            first = min(events, key=lambda e: e.get("time", ""))
            change = (row["price"] / first["price"] - 1) * 100
            label = "仅观察" if not (first.get("sizing") or {}).get("shares") else "突破提醒"
            block += f"\n雷达　{first.get('time', '')} {label} {first['price']:.2f}，收盘较提醒价 {change:+.2f}%"
            if integrity.positive(first.get("ref_price")):
                block += "，收盘仍在突破位上方" if row["price"] > first["ref_price"] else "，收盘未守住突破位"
            rec = radar.get(first.get("key"), {})
            if rec.get("close") == row["price"] and rec.get("price") == first["price"]:
                score = f"{rec['grade']} {rec['quality']}分" if rec.get("grade") else "未知"
                final = f"{rec['eod_grade']} {rec['eod_quality']}分" if rec.get("eod_grade") else "无同日可比信号"
                block += f"\n评分　盘中 {score} → 收盘 {final}"
                block += f"\n触发后分钟收盘最大回撤　{pct(rec.get('drawdown_pct'))}"
                if rec.get("reference_stop"):
                    block += f"\n突破测算止损 {rec['reference_stop']:.2f}"
                if rec.get("technical_stop"):
                    block += f" · 盘后技术止损 {rec['technical_stop']:.2f}"
        if page != head and len((page + "\n\n" + block).encode()) > 2400:
            pages.append(page)
            page = head
        page += "\n\n" + block
    if holdings:
        pages.append(page)
    return pages


def deliver(folder, pages, channels, send):
    """按渠道和分片记录成功回执。同一日重跑只重试失败的分片。"""
    receipt = folder / "sent.json"
    done = integrity.read(receipt, {})
    success = bool(channels)
    for i, body in enumerate(pages, 1):
        remaining = [c for c in channels if f"{c}-{i}" not in done]
        if not remaining:
            continue
        result = send(f"[AIStock4A] 持仓复盘 {folder.name}（{i}/{len(pages)}）", body, channels=remaining)
        for channel in remaining:
            if result.get(channel, {}).get("ok"):
                done[f"{channel}-{i}"] = True
                integrity.publish(receipt, done)
            else:
                success = False
        if i < len(pages):
            time.sleep(1)
    return success


def main():
    import notify
    import storage_runtime
    import store
    from data_paths import DATA_PATH
    storage_runtime.install_from_env()
    parser = argparse.ArgumentParser()
    parser.add_argument("--send", action="store_true")
    args = parser.parse_args()
    now = datetime.now(integrity.CN_TZ)
    day = now.date().isoformat()
    if now.hour < 15 or day != integrity.expected_day(now):
        raise RuntimeError("仅在交易日收盘后执行")
    folder = DATA_PATH / "portfolio" / "daily_reports" / day
    folder.mkdir(parents=True, exist_ok=True)
    lock = folder / "sending.lock"
    try:
        lock.touch(exist_ok=False)
    except FileExistsError:
        raise RuntimeError("同日日报正在执行，请检查任务状态")
    try:
        pages = integrity.read(folder / "pages.json") if (folder / "sent.json").exists() else None
        if pages is None:
            pages = build(DATA_PATH / "snapshot", store.load(), day)
            integrity.publish(folder / "pages.json", pages)
        print(f"[持仓复盘] {day} 共 {len(pages)} 页")
        if pages and args.send and os.getenv("HOLDINGS_DIGEST_PUSH", "1") != "0":
            if not deliver(folder, pages, notify.configured_channels(), notify.send):
                raise RuntimeError("渠道未配置或部分推送失败，检查后可重跑")
    finally:
        lock.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
