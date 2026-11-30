"""'What do I do today?' — one plain action list from the strategy tabs.

Deterministic (no Claude needed): it reads the lists the morning scan
saved for each strategy and each pick's buy/sell plan, plus the user's own
portfolio when one is entered. Claude only narrates the result.

Actions:
  BUY   a stock that joined a followed strategy's list today (buy at market)
  SELL  a holding whose 3-month date has passed and is no longer on the list,
        or one that closed below its 200-day average (optional safety exit)
  HOLD  everything else on the lists you follow
"""
from __future__ import annotations

import datetime as dt
import json
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
FOLLOW_KEY = "followed_strategies"

# Ordered by the strength of the 10-year evidence (best first).
STRATEGIES = [
    {"key": "leaders3m", "tab": "leaders", "name": "Leaders 3 months", "n": 10,
     "evidence": "best", "blurb": "Beat the S&P 500 over 10 years (~+22% vs +15.5% a year)."},
    {"key": "cheap50", "tab": "cheap", "name": "Under $50", "n": 5,
     "evidence": "weaker", "blurb": "Cheaper stocks; only slightly ahead of the S&P 500 on unseen years."},
    {"key": "moderate", "tab": "moderate", "name": "Moderate risk", "n": 10,
     "evidence": "index-like", "blurb": "Roughly matched the S&P 500 over 10 years."},
    {"key": "conviction", "tab": "conviction", "name": "High conviction", "n": 5,
     "evidence": "index-like", "blurb": "Roughly matched the S&P 500 with bigger drops."},
]
BY_KEY = {s["key"]: s for s in STRATEGIES}
DEFAULT_FOLLOW = ["leaders3m"]


def _mod(key):
    return __import__(key)


def followed(store) -> list[str]:
    try:
        v = json.loads(store.poller_get(FOLLOW_KEY) or "null")
    except (ValueError, TypeError):
        v = None
    v = [k for k in (v or DEFAULT_FOLLOW) if k in BY_KEY]
    return v or list(DEFAULT_FOLLOW)


def set_followed(store, keys: list[str]) -> list[str]:
    keys = [k for k in keys if k in BY_KEY] or list(DEFAULT_FOLLOW)
    store.poller_set(FOLLOW_KEY, json.dumps(keys))
    return keys


def _list(store, key):
    try:
        mod = _mod(key)
        return json.loads(store.poller_get(mod.LIST_KEY) or "null")
    except Exception:  # noqa: BLE001
        return None


def strategy_lists(store) -> dict:
    """{key: {name, date, cash_mode, picks:[{symbol, rank, price, action, sell_by,...}]}}"""
    out = {}
    for s in STRATEGIES:
        d = _list(store, s["key"])
        mod = _mod(s["key"])
        picks = []
        for r in ((d or {}).get("watch") if (d or {}).get("risk_off") else (d or {}).get("picks")) or []:
            try:
                pl = mod.plan(store, r["symbol"]) or {}
            except Exception:  # noqa: BLE001
                pl = {}
            picks.append({"symbol": r["symbol"], "rank": r.get("rank"), "price": r.get("price"),
                          "sma200": r.get("sma200"), "action": pl.get("action"),
                          "listed_on": pl.get("listed_on"), "entry_price": pl.get("entry_price"),
                          "sell_by": pl.get("sell_by"), "days_left": pl.get("days_left")})
        try:
            card = mod.summary(store)
        except Exception:  # noqa: BLE001
            card = None
        out[s["key"]] = {**s, "date": (d or {}).get("date"), "cash_mode": bool((d or {}).get("risk_off")),
                         "ready": d is not None, "picks": picks,
                         "scorecard": card, "backtest": getattr(mod, "BACKTEST", {}).get("long")}
    return out


def build_plan(store, holdings_check: dict | None = None) -> dict:
    """The day's action list for the followed strategies.

    holdings_check: portfolio.check() output, when the user entered holdings
    — then SELL/HOLD come from what they actually own."""
    follow = followed(store)
    lists = strategy_lists(store)
    today = dt.datetime.now(ET).date().isoformat()
    buys, sells, holds, notes = [], [], [], []
    owned = {h["symbol"] for h in (holdings_check or {}).get("holdings", [])}
    for key in follow:
        L = lists[key]
        if not L["ready"]:
            notes.append(f"{L['name']}: no list yet — it is built by the 8:00 AM scan.")
            continue
        if L["cash_mode"]:
            notes.append(f"{L['name']}: cash mode (SPY below its 200-day) — no new buys.")
        for p in L["picks"]:
            item = {**p, "strategy": key, "strategy_name": L["name"]}
            if p["action"] == "buy" and not L["cash_mode"]:
                if p["symbol"] in owned:
                    holds.append({**item, "why": "On the list and you already own it."})
                else:
                    buys.append({**item, "why": f"Joined {L['name']} (#{p['rank']}). Buy at market, equal money."})
            elif not holdings_check:
                if p["action"] in ("sell_due",):
                    sells.append({**item, "why": "3 months are up and it left the list."})
                else:
                    holds.append({**item, "why": f"Hold — sell around {p.get('sell_by') or 'its date'}."})
    if holdings_check:
        for h in holdings_check.get("holdings", []):
            flags = {f["code"] for f in h.get("flags", [])}
            if flags & {"sell_due", "below_200"}:
                sells.append({"symbol": h["symbol"], "strategy": h.get("strategy"),
                              "strategy_name": BY_KEY.get(h.get("strategy") or "", {}).get("name"),
                              "price": h.get("price_now", h.get("price")), "why": "; ".join(
                                  f["text"] for f in h["flags"] if f["code"] in ("sell_due", "below_200"))})
            elif h["symbol"] not in {b["symbol"] for b in buys}:
                holds.append({"symbol": h["symbol"], "strategy": h.get("strategy"),
                              "strategy_name": BY_KEY.get(h.get("strategy") or "", {}).get("name"),
                              "price": h.get("price_now", h.get("price")), "sell_by": h.get("sell_by"),
                              "why": "; ".join(f["text"] for f in h.get("flags", [])) or "Nothing to do."})
    # one row per symbol for BUY (several strategies can pick the same name)
    seen, uniq = set(), []
    for b in buys:
        if b["symbol"] in seen:
            for u in uniq:
                if u["symbol"] == b["symbol"]:
                    u["why"] += f" Also on {b['strategy_name']}."
            continue
        seen.add(b["symbol"])
        uniq.append(b)
    headline = (f"{len(uniq)} to buy, {len(sells)} to sell" if (uniq or sells)
                else "Nothing to do today — hold what you have.")
    return {"date": today, "followed": follow, "headline": headline,
            "buy": uniq, "sell": sells, "hold": holds, "notes": notes,
            "personal": bool(holdings_check and holdings_check.get("holdings"))}
