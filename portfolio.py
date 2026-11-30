"""Your holdings + a plain check of them against the strategies.

Holdings are typed in by the user (symbol, shares, buy price, date, which
strategy it came from). Nothing here talks to a broker. The check is
deterministic; Claude only explains it.

Flags per holding:
  sell_due        its strategy's 3-month date has passed and it is no longer
                  on that strategy's list (the tested sell rule)
  below_200       closed below its 200-day average (optional safety exit)
  no_strategy     no strategy list currently holds it
  big_loss        down 20% or more from the buy price
  too_big         more than 25% of the portfolio in one stock
Portfolio-level: one industry above 40% of the money.
"""
from __future__ import annotations

import datetime as dt
import json
import uuid
from zoneinfo import ZoneInfo

KEY = "portfolio_holdings"
ET = ZoneInfo("America/New_York")
HOLD_DAYS = 91
MAX_HOLDINGS = 100


def load(store) -> list[dict]:
    try:
        v = json.loads(store.poller_get(KEY) or "[]")
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


def _save(store, rows: list[dict]) -> None:
    store.poller_set(KEY, json.dumps(rows))


def add(store, symbol: str, shares: float, price: float, bought_on: str | None = None,
        strategy: str | None = None) -> dict:
    symbol = str(symbol).strip().upper()
    if not symbol.replace(".", "").isalpha() or len(symbol) > 7:
        raise ValueError("invalid symbol")
    shares, price = float(shares), float(price)
    if shares <= 0 or price <= 0:
        raise ValueError("shares and price must be above 0")
    if bought_on:
        dt.date.fromisoformat(bought_on)           # validates YYYY-MM-DD
    else:
        bought_on = dt.datetime.now(ET).date().isoformat()
    rows = load(store)
    if len(rows) >= MAX_HOLDINGS:
        raise ValueError("too many holdings")
    row = {"id": uuid.uuid4().hex[:10], "symbol": symbol, "shares": shares, "price": price,
           "bought_on": bought_on, "strategy": strategy or None}
    rows.append(row)
    _save(store, rows)
    return row


def remove(store, hid: str) -> bool:
    rows = load(store)
    keep = [r for r in rows if r["id"] != hid]
    _save(store, keep)
    return len(keep) != len(rows)


def check(store, quotes: dict, sma200: dict, industries: dict, lists: dict) -> dict:
    """quotes {SYM: price}, sma200 {SYM: value}, industries {SYM: name},
    lists = planner.strategy_lists(store)."""
    rows = load(store)
    on_list = {}
    for key, L in lists.items():
        for p in L.get("picks") or []:
            on_list.setdefault(p["symbol"], []).append(key)
    today = dt.datetime.now(ET).date()
    out, total, cost = [], 0.0, 0.0
    for r in rows:
        px = quotes.get(r["symbol"]) or r["price"]
        value, paid = px * r["shares"], r["price"] * r["shares"]
        total += value
        cost += paid
        pl = (px / r["price"] - 1) * 100
        flags = []
        strat = r.get("strategy")
        sell_by = None
        if strat:
            sell_by = None
            try:
                plan = __import__(strat).plan(store, r["symbol"]) or {}
            except Exception:  # noqa: BLE001
                plan = {}
            still = strat in on_list.get(r["symbol"], [])
            # each month it stays on the list renews it; else 3 months from the buy
            base = dt.date.fromisoformat(plan.get("sell_by")) if plan.get("sell_by") and still \
                else dt.date.fromisoformat(r["bought_on"]) + dt.timedelta(days=HOLD_DAYS)
            sell_by = base.isoformat()
            if today >= base and not still:
                flags.append({"code": "sell_due", "level": "act",
                              "text": f"Sell: its 3 months ended {sell_by} and it is no longer on the list."})
        s200 = sma200.get(r["symbol"])
        if s200 and px < s200:
            flags.append({"code": "below_200", "level": "warn",
                          "text": f"Closed below its 200-day average ({s200:.2f}) — the optional safety exit."})
        if not on_list.get(r["symbol"]):
            flags.append({"code": "no_strategy", "level": "info",
                          "text": "No strategy holds it right now."})
        if pl <= -20:
            flags.append({"code": "big_loss", "level": "warn", "text": f"Down {abs(pl):.0f}% from your buy price."})
        out.append({**r, "price_now": px, "value": value, "pl_pct": pl, "pl": value - paid,
                    "on_lists": on_list.get(r["symbol"], []), "industry": industries.get(r["symbol"]),
                    "sell_by": sell_by, "flags": flags})
    warnings = []
    if total:
        for h in out:
            h["weight"] = h["value"] / total * 100
            if h["weight"] > 25 and len(out) > 1:
                h["flags"].append({"code": "too_big", "level": "warn",
                                   "text": f"{h['weight']:.0f}% of your money is in this one stock."})
        by_ind: dict = {}
        for h in out:
            if h.get("industry"):
                by_ind[h["industry"]] = by_ind.get(h["industry"], 0) + h["value"]
        for ind_, v in sorted(by_ind.items(), key=lambda kv: -kv[1]):
            if v / total > 0.40 and len(out) > 2:
                warnings.append(f"{v / total * 100:.0f}% of your money is in one industry ({ind_}).")
    return {"holdings": out, "total": total, "cost": cost,
            "pl": total - cost, "pl_pct": (total / cost - 1) * 100 if cost else 0.0,
            "warnings": warnings,
            "counts": {c: sum(1 for h in out for f in h["flags"] if f["code"] == c)
                       for c in ("sell_due", "below_200", "no_strategy", "big_loss", "too_big")}}
