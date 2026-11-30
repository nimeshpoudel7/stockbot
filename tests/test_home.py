"""Home: today's plan, portfolio + check, weekly report, one-tap alerts,
followed strategies, ntfy message fitting."""
import datetime as dt
import json
import unittest
from unittest.mock import MagicMock, patch

import dashboard
import leaders3m as L3
import moderate as M
import notify
import planner
import portfolio as PF
import weekly_report as WR
from storage import Store

ET = planner.ET


def _today(n=0):
    return (dt.datetime.now(ET).date() - dt.timedelta(days=n)).isoformat()


def _seed(store, mod, picks, log=(), risk_off=False):
    store.poller_set(mod.LIST_KEY, json.dumps({"date": _today(), "risk_off": risk_off,
                                               "picks": [] if risk_off else picks,
                                               "watch": picks if risk_off else []}))
    store.poller_set(mod.LOG_KEY, json.dumps(list(log)))


def _routes(store, extras=None):
    app = dashboard.create_app(store, MagicMock(), {}, {}, extras=extras or {})
    return {(r.path, tuple(sorted(r.methods))): r.endpoint for r in app.routes if hasattr(r, "methods")}


class TestPlan(unittest.TestCase):
    def test_new_pick_is_buy_old_is_hold(self):
        store = Store(":memory:")
        _seed(store, L3, [{"symbol": "NEW", "rank": 1, "price": 10.0},
                          {"symbol": "OLD", "rank": 2, "price": 20.0}],
              log=[{"date": _today(), "symbol": "NEW", "price": 10.0},
                   {"date": _today(20), "symbol": "OLD", "price": 18.0}])
        p = planner.build_plan(store)
        self.assertEqual([b["symbol"] for b in p["buy"]], ["NEW"])
        self.assertEqual([h["symbol"] for h in p["hold"]], ["OLD"])
        self.assertIn("1 to buy", p["headline"])

    def test_only_followed_strategies_and_cash_mode(self):
        store = Store(":memory:")
        _seed(store, L3, [{"symbol": "AAA", "rank": 1, "price": 10.0}],
              log=[{"date": _today(), "symbol": "AAA", "price": 10.0}])
        _seed(store, M, [{"symbol": "MMM", "rank": 1, "price": 10.0}],
              log=[{"date": _today(), "symbol": "MMM", "price": 10.0}], risk_off=True)
        self.assertEqual([b["symbol"] for b in planner.build_plan(store)["buy"]], ["AAA"])
        planner.set_followed(store, ["leaders3m", "moderate", "bogus"])
        self.assertEqual(planner.followed(store), ["leaders3m", "moderate"])
        p = planner.build_plan(store)
        self.assertEqual([b["symbol"] for b in p["buy"]], ["AAA"])     # moderate in cash mode
        self.assertTrue(any("cash mode" in n for n in p["notes"]))

    def test_same_stock_on_two_lists_is_one_buy(self):
        store = Store(":memory:")
        for mod in (L3, M):
            _seed(store, mod, [{"symbol": "DUP", "rank": 1, "price": 10.0}],
                  log=[{"date": _today(), "symbol": "DUP", "price": 10.0}])
        planner.set_followed(store, ["leaders3m", "moderate"])
        p = planner.build_plan(store)
        self.assertEqual(len(p["buy"]), 1)
        self.assertIn("Also on Moderate risk", p["buy"][0]["why"])


class TestPortfolio(unittest.TestCase):
    def test_add_validate_remove(self):
        store = Store(":memory:")
        r = PF.add(store, "nvda", 2, 100)
        self.assertEqual(r["symbol"], "NVDA")
        for bad in (("1A", 1, 1), ("AAA", 0, 1), ("AAA", 1, -1)):
            with self.assertRaises(ValueError):
                PF.add(store, *bad)
        with self.assertRaises(ValueError):
            PF.add(store, "AAA", 1, 1, "2026-13-40")
        self.assertTrue(PF.remove(store, r["id"]))
        self.assertEqual(PF.load(store), [])

    def test_check_flags(self):
        store = Store(":memory:")
        _seed(store, L3, [{"symbol": "KEEP", "rank": 1, "price": 10.0}],
              log=[{"date": _today(10), "symbol": "KEEP", "price": 10.0}])
        PF.add(store, "KEEP", 10, 10, _today(10), "leaders3m")
        PF.add(store, "DUE", 1, 10, _today(100), "leaders3m")
        PF.add(store, "LOSS", 1, 10, _today(5))
        c = PF.check(store, {"KEEP": 11, "DUE": 12, "LOSS": 7}, {"LOSS": 9.0},
                     {"KEEP": "Tech", "DUE": "Tech", "LOSS": "Tech"}, planner.strategy_lists(store))
        f = {h["symbol"]: {x["code"] for x in h["flags"]} for h in c["holdings"]}
        self.assertEqual(f["KEEP"], {"too_big"})
        self.assertIn("sell_due", f["DUE"])
        self.assertTrue({"below_200", "no_strategy", "big_loss"} <= f["LOSS"])
        self.assertTrue(c["warnings"])                  # 100% in one industry
        self.assertAlmostEqual(c["total"], 110 + 12 + 7)
        plan = planner.build_plan(store, c)
        self.assertEqual({s["symbol"] for s in plan["sell"]}, {"DUE", "LOSS"})
        self.assertTrue(plan["personal"])


class TestWeekly(unittest.TestCase):
    def test_build_text_and_send(self):
        store = Store(":memory:")
        _seed(store, L3, [{"symbol": "AAA", "rank": 1, "price": 10.0}],
              log=[{"date": _today(), "symbol": "AAA", "price": 10.0}])

        def bars(syms):
            mk = lambda a, b: [{"c": a}] * 5 + [{"c": b}]  # noqa: E731
            return {"SPY": mk(100, 101), "AAA": mk(10, 11)}
        sent = []
        text = WR.run(store, bars, lambda t, m: sent.append((t, m)), use_claude=False)
        self.assertIn("SPY) this week: +1.0%", text)
        self.assertIn("Leaders 3 months (you follow): picks +10.0% this week — beat SPY", text)
        self.assertIn("buy AAA", text)
        self.assertEqual(sent[0][0], "Stockbot weekly report")

    def test_endpoints(self):
        store = Store(":memory:")
        send = MagicMock(return_value=True)
        r = _routes(store, {"send_push": send})
        self.assertIn("text", r[("/api/report/weekly", ("GET",))]())
        r[("/api/report/weekly/send", ("POST",))]()
        send.assert_called_once()


class TestEndpoints(unittest.TestCase):
    def test_plan_portfolio_follow(self):
        store = Store(":memory:")
        r = _routes(store)
        self.assertIn("headline", r[("/api/plan", ("GET",))]())
        h = r[("/api/portfolio", ("POST",))]({"symbol": "AAA", "shares": 1, "price": 5, "strategy": "nope"})
        self.assertIsNone(h["strategy"])
        self.assertEqual(len(r[("/api/portfolio", ("GET",))]()["holdings"]), 1)
        r[("/api/portfolio/{hid}", ("DELETE",))](h["id"])
        self.assertEqual(r[("/api/strategies/followed", ("PUT",))]({"keys": ["cheap50"]})["followed"], ["cheap50"])
        self.assertEqual(len(r[("/api/strategies", ("GET",))]()["strategies"]), 4)

    def test_alert_from_text_fills_defaults(self):
        store = Store(":memory:")
        ep = _routes(store)[("/api/alerts/from-text", ("POST",))]
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": ""}):
            out = ep({"text": "Alert me if NVDA RSI goes above 75"})
            self.assertEqual(out["spec"]["params"], {"above": 75.0, "below": 30.0})
            self.assertEqual(out["spec"]["timeframe"], "5m")
            self.assertFalse(out["on_watchlist"])
            out = ep({"text": "Alert me if NVDA drops below $180"})
            self.assertEqual((out["spec"]["type"], out["spec"]["timeframe"]), ("price_below", "1m"))
            self.assertTrue(out["describe"])


class TestNtfyFit(unittest.TestCase):
    def test_long_message_is_trimmed_in_the_sent_body(self):
        resp = MagicMock(status_code=200)
        with patch.object(notify.requests, "post", return_value=resp) as post:
            notify.send_ntfy("https://ntfy.sh", "t", "title", "x" * 20000)
        sent = post.call_args.kwargs["json"]["message"]
        self.assertLess(len(sent.encode()), 4096)


if __name__ == "__main__":
    unittest.main()


class TestHomePage(unittest.TestCase):
    def test_four_places_and_home_cards(self):
        html = open("web/index.html").read()
        for g in ('data-group="home"', 'data-group="strategies"', 'data-group="market"', 'claude-link'):
            self.assertIn(g, html)
        for el in ("view-home", "planGroups", "pfForm", "askForm", "sbList", "wkSend", "subnav"):
            self.assertIn(f'id="{el}"', html)
        self.assertNotIn('data-view="', html)          # old 7-tab bar is gone
        self.assertIn("Short-term ideas", html)        # scanner relabelled under Market
        claude = open("web/claude.html").read()
        self.assertIn('data-to="home"', claude)
        self.assertIn('data-q="today"', claude)
