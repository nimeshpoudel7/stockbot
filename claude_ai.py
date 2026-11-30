"""Claude (Anthropic API) explanations for the stockbot dashboard.

Claude is an *explainer* on top of the scanner, never a replacement for
it. Every call is grounded in data this bot already computed (scanner
scores, levels, sentiment, scorecard) and the prompt tells Claude to say
"not in the data I was given" rather than invent a price, a news item or
a reason. Nothing here is financial advice, and Claude never predicts a
price — it explains what the scanner already found.

Setup (done last, by the user — the whole dashboard works without it):
  1. Get an API key at https://console.anthropic.com/ (a Claude Pro
     subscription does NOT include API access; API billing is separate,
     pay-per-use).
  2. Put it in .env:  ANTHROPIC_API_KEY=sk-ant-...
     Optional: ANTHROPIC_MODEL=claude-haiku-4-5  (default, cheapest/fastest)
     or ANTHROPIC_MODEL=claude-sonnet-4-5 for deeper analysis.
  3. Restart the bot. /api/claude/status then reports configured: true.

Cost control: answers are capped (~700 tokens), contexts are truncated,
and identical requests are cached in memory (10 min for chat/ticker,
60 min for the morning briefing). No new dependency — plain ``requests``,
already in requirements.txt.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

API_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-haiku-4-5"
CHAT_TTL = 10 * 60
BRIEFING_TTL = 60 * 60

SYSTEM = (
    "You explain stock picks for one person, in plain English, in 2-6 short "
    "sentences unless asked for more. Use ONLY the data given in the user "
    "message. If something is not in that data, say so — never invent a "
    "price, a news story, a reason or a forecast. Never give a buy/sell "
    "recommendation and never predict a future price; explain what the "
    "scanner/scorecard already found, including the risks. End with "
    "'Not financial advice.' only when you discuss a specific pick."
)

_cache: dict[str, tuple[float, dict]] = {}


def model_name() -> str:
    return os.environ.get("ANTHROPIC_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def is_configured() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def status() -> dict:
    return {"configured": is_configured(), "model": model_name(),
            "note": ("Add ANTHROPIC_API_KEY to .env and restart to enable "
                     "Claude explanations." if not is_configured() else
                     "Claude is ready.")}


def _cache_get(key: str, ttl: int):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    return None


def _cache_set(key: str, value: dict) -> None:
    _cache[key] = (time.time(), value)
    if len(_cache) > 200:  # tiny in-memory cache; drop the oldest entries
        for k in sorted(_cache, key=lambda x: _cache[x][0])[:50]:
            del _cache[k]


def _call(prompt: str, max_tokens: int = 700) -> str | None:
    """One Anthropic messages call. Returns the text, or None on any error
    (no key, network failure, API error) — callers fall back gracefully."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        return None
    try:
        r = requests.post(
            API_URL,
            headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            json={"model": model_name(), "max_tokens": max_tokens,
                  "system": SYSTEM,
                  "messages": [{"role": "user", "content": prompt}]},
            timeout=30)
        r.raise_for_status()
        blocks = (r.json() or {}).get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        return text.strip() or None
    except Exception:
        return None


def _ctx(data: dict, limit: int = 12000) -> str:
    s = json.dumps(data, default=str)
    return s if len(s) <= limit else s[:limit] + " …[truncated]"


def _ask_cached(kind: str, data: dict, prompt: str, ttl: int = CHAT_TTL,
                max_tokens: int = 700) -> dict:
    if not is_configured():
        return {"configured": False, "answer": None,
                "error": "Claude is not set up yet — add ANTHROPIC_API_KEY "
                         "to .env and restart the bot."}
    key = hashlib.sha256(f"{kind}:{json.dumps(data, sort_keys=True, default=str)}".encode()).hexdigest()
    hit = _cache_get(key, ttl)
    if hit:
        return {**hit, "cached": True}
    answer = _call(prompt, max_tokens=max_tokens)
    if not answer:
        return {"configured": True, "answer": None,
                "error": "Claude did not answer (check the API key / network and try again)."}
    out = {"configured": True, "answer": answer, "model": model_name(), "cached": False}
    _cache_set(key, out)
    return out


# ---- the seven features ---------------------------------------------------

MAX_QUESTION = 1000


def chat(question: str, context: dict) -> dict:
    """Free-form Q&A grounded in today's scanner/scorecard/watchlist."""
    question = question[:MAX_QUESTION]
    return _ask_cached("chat", {"q": question, "c": context},
                       f"Question: {question}\n\nData from the user's own stock scanner:\n{_ctx(context)}")


def explain_ticker(symbol: str, data: dict) -> dict:
    """Plain-English chart/scanner reading for one symbol."""
    return _ask_cached("ticker", {"s": symbol, "d": data},
                       f"Explain {symbol} in plain English for a non-expert: trend, "
                       f"levels (support/resistance, breakout), RSI/volume, scanner "
                       f"verdict and rating, sentiment/news, and the main risk. "
                       f"Data:\n{_ctx(data)}")


def explain_alert(alert: dict, ticker_data: dict | None = None) -> dict:
    """Why this alert exists and what would make it fire."""
    return _ask_cached("alert", {"a": alert, "t": ticker_data or {}},
                       f"Explain this alert in plain English: what it watches, "
                       f"what would make it fire, and whether the stock is close "
                       f"to firing right now. Alert: {_ctx(alert)} "
                       f"Ticker data: {_ctx(ticker_data or {})}")


def summarize_news(symbol: str, news: dict) -> dict:
    """One short summary of the news/analyst sentiment for a symbol."""
    return _ask_cached("news", {"s": symbol, "n": news},
                       f"Summarise the news and analyst sentiment for {symbol} in "
                       f"3-4 sentences: what is actually moving it, and is the tone "
                       f"good, bad or mixed? Data:\n{_ctx(news)}")


def compare(symbols: list[str], data: dict) -> dict:
    """Side-by-side comparison of 2-3 symbols, as a short table + verdict."""
    return _ask_cached("compare", {"s": symbols, "d": data},
                       f"Compare these stocks side by side in a short table "
                       f"(price, scanner side/rating, trend, RSI, sentiment, main "
                       f"risk) and finish with one sentence on how they differ. "
                       f"Symbols: {', '.join(symbols)}. Data:\n{_ctx(data)}",
                       max_tokens=900)


def grade_picks(scorecard_data: dict) -> dict:
    """Explain why the Top-10 picks worked or failed so far."""
    return _ask_cached("grade", {"s": scorecard_data},
                       f"Explain this live scorecard in plain English: are the "
                       f"Top-10 BUY/SELL picks working after 5 and 10 days, which "
                       f"side is doing better, and what (if anything) looks like a "
                       f"pattern in the winners/losers vs the backtested hit rate? "
                       f"Do not invent individual pick returns that are not listed. "
                       f"Scorecard:\n{_ctx(scorecard_data)}",
                       ttl=BRIEFING_TTL, max_tokens=900)


def morning_briefing(scanner_data: dict) -> dict:
    """One morning briefing: top buys/sells, what changed, anything risky."""
    return _ask_cached("briefing", {"s": scanner_data},
                       f"Write a short morning briefing (under 200 words): the top "
                       f"BUY and SELL picks with ratings, anything that changed "
                       f"overnight, and anything risky in the watchlist. Use only "
                       f"the data given. Scanner data:\n{_ctx(scanner_data)}",
                       ttl=BRIEFING_TTL, max_tokens=900)


def explain_plan(plan: dict) -> dict:
    """Turn the day's action list into 3-5 plain sentences."""
    return _ask_cached("plan", {"p": plan},
                       f"Here is today's action list from the user's strategies. In 3-5 short "
                       f"sentences say what to do today (buy / sell / nothing), why in one line "
                       f"each, and one reminder about risk. Do not add stocks that are not in "
                       f"the list. Data:\n{_ctx(plan)}", ttl=BRIEFING_TTL)


def review_portfolio(check: dict) -> dict:
    """Plain review of the user's holdings check."""
    return _ask_cached("portfolio", {"c": check},
                       f"Review this portfolio check in plain English, 4-7 short sentences: "
                       f"what needs action now (sells due, safety exits), what is fine, and any "
                       f"concentration risk. Only use the flags and numbers given. "
                       f"Data:\n{_ctx(check)}", max_tokens=800)


def weekly_summary(report: dict) -> dict:
    """3 sentences on top of the weekly numbers."""
    return _ask_cached("weekly", {"r": report},
                       f"Write 3 short sentences summarising this week's strategy results vs "
                       f"the S&P 500 for a phone notification. Plain words, no tables, no "
                       f"predictions. Data:\n{_ctx(report)}", ttl=BRIEFING_TTL, max_tokens=300)


# ---- natural-language alerts ----------------------------------------------
# Claude path when configured; a rule-based parser otherwise, so the
# "type it in English" box works even before the API key is added.

_ALERT_TYPES = {"price_above", "price_below", "day_pct_change", "rsi_14",
                "volume_spike", "high_52w", "low_52w"}


_NOT_TICKERS = {"ALERT", "ME", "IF", "WHEN", "NOTIFY", "TELL", "THE", "A", "AN", "IT",
                "ITS", "IS", "DROPS", "DROP", "FALLS", "FALL", "RISES", "RISE", "MOVES",
                "MOVE", "BELOW", "ABOVE", "UNDER", "OVER", "CROSSES", "HITS", "HIT", "GOES",
                "UP", "DOWN", "TODAY", "RSI", "VOLUME", "WEEK", "HIGH", "LOW", "NEW",
                "PERCENT", "SPIKES", "SPIKE", "TIMES", "AND", "OR", "TO", "ON", "AT", "BY"}


def _symbol(text: str) -> str:
    """Ticker from the request: 'NVDA', 'nvda', 'BRK.B' (keeps class shares)."""
    words = re.findall(r"\b[A-Za-z]{1,5}(?:\.[A-Za-z])?\b", text)
    caps = [w for w in words if w.isupper() and w.upper() not in _NOT_TICKERS]
    if caps and not text.isupper():
        return caps[0].upper()
    m = re.search(r"\b(?:if|when)\s+([A-Za-z]{1,5}(?:\.[A-Za-z])?)\b", text, re.I)
    if m and m.group(1).upper() not in _NOT_TICKERS:
        return m.group(1).upper()
    for w in words:
        if w.upper() not in _NOT_TICKERS:
            return w.upper()
    return ""


def parse_alert_rule_based(text: str) -> dict | None:
    """'alert me if NVDA drops below $180' -> an alert spec for /api/alerts.
    Returns None when the text does not match a known pattern.

    Order matters: 52-week, RSI, volume and % phrases are checked BEFORE
    plain price targets, because the bare-number price regex would
    otherwise read '52-week low' as $52, 'RSI above 70' as $70 or
    'drops 10 percent' as $10."""
    t = text.lower()
    symbol = _symbol(text)
    if not symbol:
        return None
    up_words = ("above", "over", "rises", "rise", "up", "crosses", "hits")
    down_words = ("below", "under", "drops", "drop", "falls", "fall", "down")
    has = lambda words: any(re.search(rf"\b{w}\b", t) for w in words)  # noqa: E731
    if re.search(r"52[\s-]*w(?:ee)?k", t) or "52 week" in t:
        if "high" in t:
            return {"type": "high_52w", "symbol": symbol, "params": {}}
        if "low" in t:
            return {"type": "low_52w", "symbol": symbol, "params": {}}
    if re.search(r"\brsi\b", t):
        n = re.search(r"\brsi\b\D*?(\d+(?:\.\d+)?)", t)
        level = float(n.group(1)) if n else None
        if has(down_words) or "oversold" in t:
            return {"type": "rsi_14", "symbol": symbol, "params": {"below": level or 30}}
        return {"type": "rsi_14", "symbol": symbol, "params": {"above": level or 70}}
    if "volume" in t:
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:x|times|×)", t)
        return {"type": "volume_spike", "symbol": symbol,
                "params": {"mult": float(m.group(1)) if m else 3.0, "lookback": 20}}
    pct = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent\b|pct\b)", t)
    if pct:
        val = abs(float(pct.group(1)))
        out = {"type": "day_pct_change", "symbol": symbol,
               "params": {"pct": -val if has(down_words) else val}}
        if not has(down_words) and not has(up_words):
            out["note"] = "Read as an UP move; say 'drops' or 'falls' for a down move."
        return out
    price = re.search(r"\$\s*(\d+(?:\.\d+)?)|(?<![\w.])(\d+(?:\.\d+)?)(?![\w%])", t)
    if price:
        target = float(price.group(1) or price.group(2))
        if has(down_words):
            return {"type": "price_below", "symbol": symbol, "params": {"target": target}}
        if has(up_words):
            return {"type": "price_above", "symbol": symbol, "params": {"target": target}}
    return None


def parse_alert(text: str) -> dict:
    """English -> alert spec. Claude when available, rules otherwise."""
    rule = parse_alert_rule_based(text)
    if not is_configured():
        if rule:
            return {"configured": False, "spec": rule, "method": "rule-based",
                    "note": " ".join(x for x in (rule.pop("note", ""),
                                                 "Parsed without Claude (no API key yet). Check the type/price before creating it.") if x)}
        return {"configured": False, "spec": None, "method": "rule-based",
                "error": "I could not understand that. Try e.g. 'Alert me if NVDA drops below $180' or 'Alert me if AAPL moves 5% today'."}
    prompt = ("Convert this alert request into JSON only, no other text: "
              '{"type": one of price_above, price_below, day_pct_change, '
              'rsi_14, volume_spike, high_52w, low_52w, "symbol": "TICKER", '
              '"params": {...}}. Params: price_above/price_below use '
              '{"target": dollars}; day_pct_change uses {"pct": signed number, '
              'negative for a drop}; rsi_14 uses {"above": n} or {"below": n}; '
              'volume_spike uses {"mult": n, "lookback": 20}. '
              f"Request: {text}")
    raw = _call(prompt, max_tokens=300)
    if raw:
        try:
            spec = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
            if spec.get("type") in _ALERT_TYPES and spec.get("symbol"):
                spec["symbol"] = str(spec["symbol"]).upper()
                return {"configured": True, "spec": spec, "method": "claude"}
        except Exception:
            pass
    if rule:
        return {"configured": True, "spec": rule, "method": "rule-based-fallback",
                "note": "Claude could not parse that, so a simple rule was used — check it before creating."}
    return {"configured": True, "spec": None, "method": "claude",
            "error": "I could not understand that. Try e.g. 'Alert me if NVDA drops below $180'."}
