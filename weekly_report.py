"""Weekly report: how the strategy picks did vs the S&P 500, sent to the
phone (ntfy) every Friday after the close.

    python -m weekly_report            # build + send
    python -m weekly_report --dry-run  # print only

Deterministic numbers first; when ANTHROPIC_API_KEY is set, Claude adds a
3-sentence plain-English summary on top (it only explains the numbers).
Runs as a systemd timer: deploy/systemd/stockbot-weekly.timer.
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
from zoneinfo import ZoneInfo

import planner

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")


def _week_change(bars):
    """% change over the last 5 sessions (close to close)."""
    if not bars or len(bars) < 6:
        return None
    return (bars[-1]["c"] / bars[-6]["c"] - 1) * 100


def build(store, bars_fn) -> dict:
    """bars_fn(symbols) -> {sym: daily bars, oldest first}."""
    lists = planner.strategy_lists(store)
    follow = planner.followed(store)
    syms = sorted({p["symbol"] for L in lists.values() for p in L["picks"]} | {"SPY"})
    try:
        bars = bars_fn(syms) or {}
    except Exception as e:  # noqa: BLE001
        log.warning("weekly: bars failed: %s", e)
        bars = {}
    spy = _week_change(bars.get("SPY"))
    rows = []
    for key, L in lists.items():
        ch = [c for c in (_week_change(bars.get(p["symbol"])) for p in L["picks"]) if c is not None]
        avg = sum(ch) / len(ch) if ch else None
        card = L.get("scorecard") or {}
        best = max(((p["symbol"], _week_change(bars.get(p["symbol"]))) for p in L["picks"]),
                   key=lambda x: x[1] if x[1] is not None else -1e9, default=(None, None))
        worst = min(((p["symbol"], _week_change(bars.get(p["symbol"]))) for p in L["picks"]),
                    key=lambda x: x[1] if x[1] is not None else 1e9, default=(None, None))
        rows.append({"key": key, "name": L["name"], "followed": key in follow,
                     "n": len(L["picks"]), "week_avg": avg, "cash_mode": L["cash_mode"],
                     "best": best if best[1] is not None else None,
                     "worst": worst if worst[1] is not None else None,
                     "live_hit21": card.get("hit21"), "live_n21": card.get("n21"),
                     "live_hit63": card.get("hit63"), "live_n63": card.get("n63")})
    plan = planner.build_plan(store)
    return {"date": dt.datetime.now(ET).date().isoformat(), "spy_week": spy,
            "strategies": rows, "next_week": {"buy": [b["symbol"] for b in plan["buy"]],
                                              "sell": [s["symbol"] for s in plan["sell"]]}}


def fmt_pct(v, d=1):
    return "—" if v is None else f"{v:+.{d}f}%"


def to_text(rep: dict, summary: str | None = None) -> str:
    lines = []
    if summary:
        lines += [summary.strip(), ""]
    lines.append(f"S&P 500 (SPY) this week: {fmt_pct(rep['spy_week'])}")
    for r in sorted(rep["strategies"], key=lambda r: not r["followed"]):
        if not r["n"] and not r["cash_mode"]:
            continue
        tag = " (you follow)" if r["followed"] else ""
        vs = ""
        if r["week_avg"] is not None and rep["spy_week"] is not None:
            vs = " — beat SPY" if r["week_avg"] > rep["spy_week"] else " — behind SPY"
        line = f"• {r['name']}{tag}: picks {fmt_pct(r['week_avg'])} this week{vs}"
        if r["cash_mode"]:
            line = f"• {r['name']}{tag}: in cash mode"
        lines.append(line)
        if r["best"] and r["worst"]:
            lines.append(f"   best {r['best'][0]} {fmt_pct(r['best'][1])}, worst {r['worst'][0]} {fmt_pct(r['worst'][1])}")
        if r["live_n21"]:
            lines.append(f"   live scorecard: up after 1 month {r['live_hit21']:.0f}% of {r['live_n21']}")
    nb, ns = rep["next_week"]["buy"], rep["next_week"]["sell"]
    lines.append("")
    lines.append("To do: " + ("; ".join(x for x in (
        f"buy {', '.join(nb)}" if nb else "", f"sell {', '.join(ns)}" if ns else "") if x) or "nothing — hold."))
    lines.append("One week is noise; judge the strategies over months. Not financial advice.")
    return "\n".join(lines)


def run(store, bars_fn, send_fn, use_claude: bool = True, dry_run: bool = False) -> str:
    rep = build(store, bars_fn)
    summary = None
    if use_claude:
        try:
            import claude_ai
            if claude_ai.is_configured():
                summary = claude_ai.weekly_summary(rep).get("answer")
        except Exception:  # noqa: BLE001
            summary = None
    text = to_text(rep, summary)
    if not dry_run:
        send_fn("Stockbot weekly report", text)
    return text


def main() -> None:
    from config import Settings
    import notify
    import scanner
    from storage import Store
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    s = Settings.from_env()
    store = Store(s.db_path)
    rest = scanner.AlpacaREST(s.alpaca_key, s.alpaca_secret)
    text = run(store, lambda syms: rest.daily_bars_multi(syms, days=15),
               lambda title, msg: notify.send_ntfy(s.ntfy_server, s.ntfy_topic, title, msg,
                                                   priority=3, tags=["bar_chart"]),
               dry_run=a.dry_run)
    print(text)


if __name__ == "__main__":
    main()
