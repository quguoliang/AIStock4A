"""自动交易公共逻辑（模拟记账，不接券商）：A 档买点建仓 + 持仓退出 + 满仓换仓。

方案 B（均衡闭环）：
  1. 资金卡口：max_positions 只数上限 + max_total_amount 金额上限，先到先得；
  2. 出口：成本止损 / 峰值回撤止盈（带门槛）/ 时间止损，三类清仓；
  3. 换仓：满仓时新 A 档与持仓最弱者比较，生成提案；
     swap_reminder=true  出提案等用户确认（跨交易日未确认则失效）；
     swap_reminder=false 直接执行换仓。
  4. 冷却：清仓后 cooldown_days 天内不再建同票。

复用点抽出来避免重复：
  * _close_position() 清仓结转（pnl.record_realized + store.remove + peaks.pop）
  * _holdings_with_price() 持仓 × 收盘快照 × 收益率，一次算好供止损/换仓共用
  * focus_close() 收盘价解析（focus_pool 的 close/price 字段不一）

峰值口径：收益率 = (现价 − 成本) / 成本 × 100（百分点）。
  回撤止盈：历史峰值 > peak_trail_min_gain 且 收益率 ≤ 峰值 − stop_loss_pct。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta

from data_paths import DATA_DIR

import autotrade_config
import pnl
import store

DIR = os.path.join(DATA_DIR, "portfolio")
PEAKS_PATH = os.path.join(DIR, "autotrade_peaks.json")
SWAP_PATH = os.path.join(DIR, "autotrade_swap.json")
LOG_PATH = os.path.join(DIR, "autotrade.log")
SNAP = os.path.join(DATA_DIR, "snapshot")


# ---------------------------------------------------------------- 工具
def _num(v):
    try:
        if v is None or isinstance(v, bool):
            return None
        x = float(v)
        return x if x == x and abs(x) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _atomic_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def log(msg: str) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    try:
        os.makedirs(DIR, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


def market_date() -> str:
    """以 market.json 的日期为准，避免周末/节假日用自然日建错分组。"""
    try:
        with open(os.path.join(SNAP, "market.json"), encoding="utf-8") as f:
            d = json.load(f).get("date")
        if d:
            return str(d)[:10]
    except Exception:
        pass
    return datetime.now().strftime("%Y-%m-%d")


def group_for(day: str) -> str:
    """12-10 买点：用 MM-DD，跨月不重名。"""
    return f"{day[5:7]}-{day[8:10]}买点"


# ---------------------------------------------------------------- 收盘价
import integrity


def focus_close(item: dict) -> float | None:
    """关注池买点的收盘价：close 优先，price 兜底（个别票 price 回填为空）。"""
    for k in ("close", "price"):
        v = _num(item.get(k))
        if v and v > 0:
            return v
    return None


def _snapshot_rows() -> dict[str, dict]:
    """data/snapshot/holdings.json 的现价表（EOD ② 刚产出的收盘快照）。"""
    p = os.path.join(SNAP, "holdings.json")
    if not os.path.exists(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            rows = json.load(f)
    except Exception:
        return {}
    market = integrity.read(os.path.join(SNAP, "market.json"), {})
    out = {}
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        if not market.get("batch_id") or r.get("batch_id") != market["batch_id"] or r.get("as_of") != market.get("date"):
            continue
        v = _num(r.get("price"))
        if v and v > 0 and r.get("code"):
            out[str(r["code"])] = dict(r, price=v)
    return out


def snapshot_price_map() -> dict[str, float]:
    return {code: row["price"] for code, row in _snapshot_rows().items()}


# ---------------------------------------------------------------- 峰值
NS_PEAKS = "autotrade_peaks"


def load_peaks() -> dict[str, float]:
    import owner_kv
    d = owner_kv.kv_get(NS_PEAKS, {})
    return {str(k): float(v) for k, v in d.items() if isinstance(d, dict)
            and _num(v) is not None}


def save_peaks(peaks: dict[str, float]) -> None:
    import owner_kv
    owner_kv.kv_set(NS_PEAKS, peaks)


# ---------------------------------------------------------------- 公共：持仓估值
def _holdings_with_price() -> tuple[list[dict], list[str]]:
    """持仓 × 收盘快照 → 带 rate/amount/age_days 的列表；无报价代码单列。

    供止损与换仓共用同一份估值，避免两处各算一遍导致候选不一致。
    """
    quotes = _snapshot_rows()
    rows, no_price = [], []
    for r in store.load():
        code = str(r.get("code") or "")
        quote = quotes.get(code, {})
        price = quote.get("price")
        cost, qty = _num(r.get("cost")), _num(r.get("quantity"))
        if price is None or not cost or cost <= 0 or not qty or qty <= 0:
            no_price.append(code)
            continue
        rate = (price - cost) / cost * 100.0
        added = str(r.get("added_at") or "")[:10]
        age = None
        if added:
            try:
                age = (datetime.now().date() - datetime.fromisoformat(added).date()).days
            except Exception:
                age = None
        rows.append({"code": code, "name": r.get("name") or code, "price": price,
                     "prev_close": quote.get("prev_close"),
                     "cost": cost, "quantity": qty, "rate": round(rate, 2),
                     "amount": round(cost * qty, 2), "age_days": age,
                     "group": r.get("group"), "added_at": added})
    return rows, no_price


def _close_position(r: dict, day: str, reason: str, peaks: dict[str, float]) -> dict:
    """清仓结转公共函数：写已实现盈亏 + 删持仓 + 清峰值（db 档自动同步）。"""
    code = str(r["code"])
    pnl.record_realized(code, r.get("name"), r["price"], r["cost"], r["quantity"],
                        date=day, buy_date=r.get("added_at") or "", group=r.get("group"),
                        prev_close=r.get("prev_close"))
    store.remove(code)
    peaks.pop(code, None)
    return {"code": code, "name": r.get("name") or code, "price": r["price"],
            "cost": r["cost"], "quantity": r["quantity"], "rate": r.get("rate"),
            "peak": r.get("peak"), "reason": reason}


def _cooldown_codes(day: str, days: int) -> set[str]:
    """清仓后 days 个自然日内不再建仓的代码集合（从已实现台账反查）。"""
    if days <= 0:
        return set()
    try:
        base = datetime.fromisoformat(day).date()
    except Exception:
        base = datetime.now().date()
    out = set()
    for e in pnl.load_realized():
        ds = str(e.get("date") or "")[:10]
        if not ds or not e.get("code"):
            continue
        try:
            elapsed = (base - datetime.fromisoformat(ds).date()).days
        except Exception:
            continue
        if 0 <= elapsed < days:
            out.add(str(e["code"]))
    return out


# ---------------------------------------------------------------- 换仓提案
NS_SWAP = "autotrade_swap"


def load_swap() -> dict:
    import owner_kv
    d = owner_kv.kv_get(NS_SWAP, {})
    return d if isinstance(d, dict) else {}


def save_swap(obj: dict) -> None:
    import owner_kv
    owner_kv.kv_set(NS_SWAP, obj)


def clear_swap() -> None:
    import owner_kv
    owner_kv.kv_delete(NS_SWAP)


def _swap_candidate(day: str, picks: list[dict], held_rows: list[dict],
                    cfg: dict) -> dict | None:
    """满仓时挑一对换仓候选：新 A 档质量分最高者 vs 持仓收益率最弱者。

    只在「新票质量分 > 最弱持仓质量分代理」时生成——持仓没有质量分字段，
    用收益率作弱者代理：最弱持仓 rate < time_stop_min_gain 才值得换，
    避免把正常盈利的持仓换掉、无谓抬高换手。
    """
    if not picks or not held_rows or not bool(cfg.get("swap_enabled", True)):
        return None
    thr_gain = float(cfg.get("time_stop_min_gain", 3.0))
    weakest = min(held_rows, key=lambda r: r["rate"])
    if weakest["rate"] >= thr_gain:
        return None
    new = max(picks, key=lambda x: _num(x.get("quality")) or 0)
    amount = autotrade_config.effective_amount_per_stock(cfg)
    price = focus_close(new)
    if not price:
        return None
    qty = int(amount / price // 100) * 100
    if qty < 100:
        return None
    return {
        "date": day, "status": "pending",
        "reason": f"满仓换仓：最弱持仓 {weakest['code']} 收益 {weakest['rate']:+.2f}% "
                  f"< {thr_gain:g}%，新 A 档 {new.get('code')} 质量分 "
                  f"{new.get('quality')} 更优",
        "out": weakest,
        "in": {"code": store.norm_code(str(new.get("code") or "")),
               "name": new.get("name") or str(new.get("code") or ""),
               "price": price, "quantity": qty,
               "amount": round(qty * price, 2),
               "quality": _num(new.get("quality")),
               "group": group_for(day)},
    }


def apply_swap(day: str | None = None, decision: str | None = None,
               dry_run: bool = False) -> dict:
    """执行/处理换仓提案。

    decision=None 按配置走：swap_reminder=false 直接换；true 只保留提案等确认。
    decision='accept' 执行；='dismiss' 丢弃并锁定当日；='auto' 仅适用于当日有效提案。
    """
    cfg = autotrade_config.load()
    day = day or market_date()
    plan = load_swap()
    if not plan or plan.get("status") != "pending":
        return {"ok": True, "date": day, "action": "none", "reason": "无待处理提案"}
    if decision is None:
        decision = "auto" if not bool(cfg.get("swap_reminder", True)) else "hold"

    if decision == "dismiss":
        plan["status"] = "dismissed"
        plan["decided_on"] = day
        if not dry_run:
            save_swap(plan)
        return {"ok": True, "date": day, "action": "dismissed", "plan": plan}

    if decision == "hold":
        return {"ok": True, "date": day, "action": "hold", "plan": plan}

    # accept / auto：卖出 out、买入 in
    out_r, in_r = plan.get("out") or {}, plan.get("in") or {}
    peaks = load_peaks()
    pool = integrity.read(os.path.join(SNAP, "focus_pool.json"), {})
    reason = integrity.trade_block(SNAP, day, pool)
    current = any(r.get("code") == in_r.get("code") and r.get("lifecycle") == "active"
                  and r.get("date") == day and r.get("grade") == "A" and r.get("close") == in_r.get("price")
                  for r in pool.get("items", []))
    if reason or plan.get("date") != day or not current or in_r.get("code") in store.codes():
        return {"ok": False, "action": "blocked", "reason": reason or "换仓提案已过期或条件已变化"}
    sold = bought = None
    if not dry_run:
        # 卖出用当前快照价复核（提案可能跨日），结转按复核价
        fresh = {r["code"]: r for r in _holdings_with_price()[0]}
        real_out = fresh.get(out_r.get("code"))
        if not real_out or (real_out.get("added_at") or "") >= day:
            return {"ok": False, "reason": "换出持仓不可用"}
        sold = _close_position(real_out, day, "换仓换出", peaks)
        in_code = str(in_r.get("code") or "")
        if in_code:
            store.add(in_code, name=in_r.get("name"), cost=in_r.get("price"),
                      quantity=float(in_r.get("quantity") or 0),
                      group=in_r.get("group"))
            peaks[in_code] = 0.0
            bought = {"code": in_code, "name": in_r.get("name"),
                      "price": in_r.get("price"), "quantity": in_r.get("quantity"),
                      "amount": in_r.get("amount")}
        save_peaks(peaks)
        plan["status"] = "accepted" if decision == "accept" else "auto"
        plan["decided_on"] = day
        save_swap(plan)
    return {"ok": True, "date": day, "action": decision,
            "sold": sold or out_r, "bought": bought or in_r, "plan": plan}


def expire_swap(day: str | None = None, dry_run: bool = False) -> dict:
    """过期提案只归档，禁止使用昨日价格自动换仓。"""
    day = day or market_date()
    plan = load_swap()
    if not plan or plan.get("status") != "pending":
        return {"ok": True, "date": day, "action": "none"}
    pd = str(plan.get("date") or "")
    if pd >= day:
        return {"ok": True, "date": day, "action": "wait", "reason": "当天提案等确认"}
    plan.update(status="expired", decided_on=day)
    if not dry_run:
        save_swap(plan)
    return {"ok": True, "date": day, "action": "expired"}


# ---------------------------------------------------------------- 建仓
def buy_a_grade(day: str | None = None, dry_run: bool = False) -> dict:
    """当天 A 档买点 → 资金卡口内按收盘价整手建仓；满仓时生成换仓提案。"""
    cfg = autotrade_config.load()
    day = day or market_date()
    group = group_for(day)
    fp = os.path.join(SNAP, "focus_pool.json")
    if not os.path.exists(fp):
        return {"ok": False, "reason": "缺少 focus_pool.json，先跑 EOD ⑦"}
    try:
        with open(fp, encoding="utf-8") as f:
            pool = json.load(f)
    except Exception as e:
        return {"ok": False, "reason": f"关注池读取失败：{type(e).__name__}"}

    block = integrity.trade_block(SNAP, day, pool)
    if block:
        return {"ok": False, "reason": block}
    picks = [x for x in (pool.get("items") or [])
             if isinstance(x, dict) and x.get("type") == "buy"
             and x.get("lifecycle") == "active"
             and str(x.get("date") or "")[:10] == day
             and str(x.get("grade") or "").upper() == "A"]
    held = set(store.codes())
    held_rows, missing = _holdings_with_price()
    if missing:
        return {"ok": False, "reason": "持仓估值不完整，暂停新建仓"}
    amount = autotrade_config.effective_amount_per_stock(cfg)
    max_pos = int(cfg["max_positions"])
    max_total = float(cfg["max_total_amount"])
    cooling = _cooldown_codes(day, int(cfg["cooldown_days"]))
    used = round(sum(r["amount"] for r in held_rows), 2)
    made, skipped, swap = [], [], None

    for it in picks:
        code = store.norm_code(str(it.get("code") or ""))
        price = focus_close(it)
        if not code or not price:
            skipped.append({"code": code, "reason": "代码或收盘价缺失"})
            continue
        if code in held:
            skipped.append({"code": code, "reason": "已持有，跳过"})
            continue
        if code in cooling:
            skipped.append({"code": code, "reason": f"冷却期内（{cfg['cooldown_days']}天）"})
            continue
        qty = int(amount / price // 100) * 100
        if qty < 100:
            skipped.append({"code": code, "reason": f"单价 {price} 买不到一手"})
            continue
        need = qty * price
        full_by_num = len(held_rows) + len(made) >= max_pos
        full_by_amt = used + sum(r["amount"] for r in made) + need > max_total
        if full_by_num or full_by_amt:
            skipped.append({"code": code, "reason":
                            f"资金卡口：持仓{len(held_rows)}/{max_pos}只、"
                            f"金额{used:,.0f}/{max_total:,.0f}元"})
            if swap is None:
                swap = _swap_candidate(day, picks, held_rows, cfg)
                if swap:
                    swap["trigger"] = "持仓数上限" if full_by_num else "金额上限"
            continue
        row = {"code": code, "name": it.get("name") or code,
               "close": price, "quantity": qty, "cost": price,
               "amount": round(need, 2), "group": group}
        if dry_run:
            made.append({**row, "dry_run": True})
            continue
        store.add(code, name=row["name"], cost=price, quantity=float(qty), group=group)
        made.append(row)
        held.add(code)

    if not dry_run and swap and bool(cfg.get("swap_reminder", True)):
        save_swap(swap)                    # 提醒模式：落提案等确认，不自动换
    if not dry_run and made:
        peaks = load_peaks()
        for r in made:
            peaks[r["code"]] = 0.0
        save_peaks(peaks)
        log(f"[自动建仓] {day} 分组={group} 新建 {len(made)} 只，跳过 {len(skipped)} 只；"
            f"金额 {sum(r['amount'] for r in made):,.0f} 元；"
            f"持仓 {len(held_rows)+len(made)}/{max_pos}，占用 {used+sum(r['amount'] for r in made):,.0f}/{max_total:,.0f}，"
            f"单票 {amount:,.0f}（{'自动' if bool(cfg.get('auto_amount', True)) else '手动'}）")
    return {"ok": True, "date": day, "group": group,
            "enabled": bool(cfg["enabled"]),
            "cap": {"max_positions": max_pos, "max_total_amount": max_total,
                    "unit_amount": amount, "auto_amount": bool(cfg.get("auto_amount", True)),
                    "used_amount": round(used + sum(r["amount"] for r in made), 2),
                    "held_count": len(held_rows) + len(made)},
            "made": made, "skipped": skipped, "swap_proposal": swap}


# ---------------------------------------------------------------- 止损 + 时间止损
def check_and_sell(day: str | None = None, dry_run: bool = False) -> dict:
    """全部持仓退出检查：成本止损 / 峰值回撤止盈 / 时间止损。"""
    cfg = autotrade_config.load()
    day = day or market_date()
    block = integrity.trade_block(SNAP, day)
    if block:
        return {"ok": False, "reason": block}
    thr = float(cfg["stop_loss_pct"])
    min_gain = float(cfg.get("peak_trail_min_gain", 8.0))
    t_days = int(cfg.get("time_stop_days", 10))
    t_min = float(cfg.get("time_stop_min_gain", 3.0))
    rows, no_price = _holdings_with_price()
    peaks = load_peaks()
    sold, kept = [], []

    for r in rows:
        code = r["code"]
        if r.get("added_at") and r["added_at"] >= day:
            continue
        rate = _num(r["rate"]) or 0.0
        prev_peak = peaks.get(code)
        hit_cost = r["price"] <= r["cost"] * (1 - thr / 100.0)
        trail_on = prev_peak is not None and prev_peak > min_gain
        hit_peak = trail_on and rate <= prev_peak - thr
        age = r["age_days"]
        hit_time = (t_days > 0 and age is not None and age >= t_days and rate < t_min)
        if hit_cost or hit_peak or hit_time:
            reason = "成本止损" if hit_cost else ("峰值回撤" if hit_peak else "时间止损")
            enriched = {**r, "peak": prev_peak}
            if not dry_run:
                sold.append(_close_position(enriched, day, reason, peaks))
            else:
                sold.append({"code": code, "name": r["name"], "price": r["price"],
                             "cost": r["cost"], "quantity": r["quantity"],
                             "rate": rate, "peak": prev_peak, "reason": reason,
                             "age_days": age})
        else:
            peaks[code] = max(prev_peak if prev_peak is not None else rate, rate)
            kept.append({"code": code, "rate": round(rate, 2),
                         "peak": round(peaks[code], 2), "age_days": age})

    if not dry_run:
        save_peaks(peaks)
        if sold:
            log(f"[自动退出] {day} 阈值={thr}% 门槛={min_gain}% 时间={t_days}日/{t_min}% "
                "清仓 " + str(len(sold)) + " 只：" +
                "，".join(f"{x['code']}({x['reason']} {x['rate']:+.1f}%)" for x in sold))
    return {"ok": True, "date": day, "threshold": thr, "min_gain": min_gain,
            "time_stop": {"days": t_days, "min_gain": t_min},
            "enabled": bool(cfg["enabled"]),
            "sold": sold, "kept": kept, "no_price": no_price}
