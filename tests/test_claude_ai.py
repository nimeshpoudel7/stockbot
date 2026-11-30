"""Claude explainer: no-key fallback, mocked API call + cache, the
rule-based English alert parser, and the dashboard endpoints."""
import os
import unittest
from unittest.mock import MagicMock, patch

import claude_ai as C
import dashboard
from storage import Store


class TestParser(unittest.TestCase):
    CASES = {
        "Alert me if NVDA drops below $180": ("price_below", "NVDA", {"target": 180.0}),
        "alert me when spy rises above 600": ("price_above", "SPY", {"target": 600.0}),
        "notify me if AMZN crosses $250": ("price_above", "AMZN", {"target": 250.0}),
        "Alert me if CRM falls 3%": ("day_pct_change", "CRM", {"pct": -3.0}),
        "Alert me if NVDA is up 4%": ("day_pct_change", "NVDA", {"pct": 4.0}),
        "Alert me if PLTR drops 10 percent": ("day_pct_change", "PLTR", {"pct": -10.0}),
        "Alert me if AAPL falls below its 52-week low": ("low_52w", "AAPL", {}),
        "Alert me if TSLA hits a 52 week high": ("high_52w", "TSLA", {}),
        "Alert me if NVDA RSI goes above 70": ("rsi_14", "NVDA", {"above": 70.0}),
        "alert me if amd rsi drops below 25": ("rsi_14", "AMD", {"below": 25.0}),
        "Alert me if AMD volume spikes 3x": ("volume_spike", "AMD", {"mult": 3.0, "lookback": 20}),
        "ALERT ME IF NVDA DROPS BELOW 180": ("price_below", "NVDA", {"target": 180.0}),
        "Alert me if BRK.B drops below $500": ("price_below", "BRK.B", {"target": 500.0}),
    }

    def test_cases(self):
        for text, (typ, sym, params) in self.CASES.items():
            r = C.parse_alert_rule_based(text)
            self.assertEqual((r["type"], r["symbol"], r["params"]), (typ, sym, params), text)

    def test_ambiguous_move_is_flagged(self):
        r = C.parse_alert_rule_based("Alert me if MSFT moves 5% today")
        self.assertEqual(r["params"], {"pct": 5.0})
        self.assertIn("UP move", r["note"])

    def test_unknown(self):
        self.assertIsNone(C.parse_alert_rule_based("hello there"))


class TestClaudeCalls(unittest.TestCase):
    def setUp(self):
        C._cache.clear()

    def test_no_key(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.assertFalse(C.status()["configured"])
            out = C.chat("hi", {})
            self.assertIsNone(out["answer"])
            p = C.parse_alert("Alert me if NVDA drops below $180")
            self.assertEqual((p["method"], p["spec"]["type"]), ("rule-based", "price_below"))

    def test_mocked_answer_and_cache(self):
        resp = MagicMock()
        resp.json.return_value = {"content": [{"type": "text", "text": "Explained."}]}
        resp.raise_for_status.return_value = None
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test"}), \
                patch.object(C.requests, "post", return_value=resp) as post:
            a = C.explain_ticker("NVDA", {"x": 1})
            b = C.explain_ticker("NVDA", {"x": 1})
        self.assertEqual(a["answer"], "Explained.")
        self.assertTrue(b["cached"])
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs["headers"]["x-api-key"], "sk-test")

    def test_api_error_degrades(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test"}), \
                patch.object(C.requests, "post", side_effect=RuntimeError("down")):
            out = C.chat("hi", {})
        self.assertIsNone(out["answer"])
        self.assertIn("did not answer", out["error"])

    def test_question_is_capped(self):
        seen = {}

        def fake(prompt, max_tokens=700):
            seen["p"] = prompt
            return "ok"
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test"}), patch.object(C, "_call", fake):
            C.chat("x" * 5000, {})
        self.assertLess(seen["p"].count("x"), 1100)


class TestEndpoints(unittest.TestCase):
    def _routes(self):
        app = dashboard.create_app(Store(":memory:"), MagicMock(), {}, {})
        return {(r.path, tuple(sorted(r.methods))): r.endpoint for r in app.routes if hasattr(r, "methods")}

    def test_chat_rejects_bad_symbol(self):
        from fastapi import HTTPException
        ep = self._routes()[("/api/claude/chat", ("POST",))]
        with self.assertRaises(HTTPException):
            ep({"question": "why?", "symbol": "../etc"})

    def test_parse_alert_endpoint_without_key(self):
        ep = self._routes()[("/api/claude/parse-alert", ("POST",))]
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            out = ep({"text": "Alert me if AAPL falls below its 52-week low"})
        self.assertEqual(out["spec"]["type"], "low_52w")


if __name__ == "__main__":
    unittest.main()
