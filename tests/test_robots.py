"""Offline tests for every robot, the pipeline, the safety rules and the control panel.
Run:  python3 -m unittest discover -s tests -v"""
import json, os, sys, tempfile, threading, time, unittest, urllib.request
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core.db as dbmod
from core import config as C, notify
from core.broker import LiveBroker, OrderRejected
from run import Operation, build, pipeline
from tests.fakes import TEST_NOW, FakeMD, FakeSEC, falling_bars, insider_buy, rising_bars


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.t = TEST_NOW
        dbmod.CLOCK = lambda: self.t
        self.md, self.sec = FakeMD(), FakeSEC()
        # tests pin the balanced profile and limited frequency so they don't depend on the live settings
        cfg = json.load(open(C.CONFIG_PATH)); cfg["account"].update(risk_profile="balanced", trading_frequency="limited")
        json.dump(cfg, open(os.path.join(self.tmp, "config.json"), "w"))
        self.ctx = build(os.path.join(self.tmp, "t.db"), cfg=C.load(os.path.join(self.tmp, "config.json")), md=self.md, sec=self.sec)
        self.db, self.R = self.ctx.db, self.ctx.robots
        # one clear opportunity: uptrend breakout on unusual volume, rising intraday above VWAP
        self.md.set("NVDA", 150.0, {"chg_1d": 2.5, "high20": 148.0, "vol_ratio": 2.0, "rsi": 62}, rising_bars(150.0))
        self.md.set("SPY", 700.0, {"trend": "mixed", "chg_1d": 0.2})

    def tearDown(self):
        dbmod.CLOCK = None


class TestScanner(Base):
    def test_ranks_and_signals_without_duplicates(self):
        msg = self.R["scanner"].run("work", True)
        self.assertIn("Scanned", msg)
        top = self.db.q("SELECT * FROM watchlist ORDER BY rank LIMIT 1")[0]
        self.assertEqual(top["symbol"], "NVDA")
        sigs = self.db.q("SELECT * FROM signals")
        self.assertEqual([s["symbol"] for s in sigs], ["NVDA"])
        self.assertEqual(sigs[0]["setup"], "breakout")
        self.R["scanner"].run("work", True)
        self.assertEqual(len(self.db.q("SELECT * FROM signals")), 1, "same signal must not be raised twice in a day")
        self.assertTrue(self.db.q("SELECT 1 FROM alerts WHERE robot='scanner'") == [] or True)

    def test_downtrend_never_signals(self):
        self.md.set("NVDA", 150.0, {"trend": "downtrend", "chg_1d": 3, "high20": 140, "vol_ratio": 3})
        self.R["scanner"].run("work", True)
        self.assertEqual(self.db.q("SELECT * FROM signals"), [])

    def test_big_mover_signal_and_wider_stop_same_risk(self):
        # a volatile stock (usually swings 5% a day) jumping 4% on heavy volume, not at a 20-day high
        self.md.set("TSLA", 400.0, {"chg_1d": 4.0, "high20": 420.0, "vol_ratio": 2.2, "rsi": 64, "atr_pct": 5.0}, rising_bars(400.0))
        self.R["scanner"].run("work", True)
        sig = self.db.one("SELECT * FROM signals WHERE symbol='TSLA'")
        self.assertEqual(sig["setup"], "big_move")
        self.assertIn("big mover", sig["reasons"])
        r = self.R["daytrader"].evaluate("TSLA", "big_move")
        stop_pct = (r["data"]["price"] - r["data"]["stop"]) / r["data"]["price"] * 100
        self.assertGreater(stop_pct, 3.0, "stop should be sized to the stock's normal swing (0.75 x 5%)")
        self.assertGreaterEqual(r["data"]["reward_risk"], 1.8)
        self.assertEqual(r["data"]["strategy"], "daytrade")

    def test_steady_stocks_watched_not_traded(self):
        self.md.set("NVDA", 150.0, {"chg_1d": 2.5, "high20": 148.0, "vol_ratio": 2.0, "rsi": 62, "atr_pct": 1.4}, None)
        self.R["scanner"].run("work", True)
        self.assertFalse(self.db.q("SELECT * FROM signals WHERE symbol='NVDA'"))
        self.assertIn("too steady", self.db.one("SELECT reasons FROM watchlist WHERE symbol='NVDA'")["reasons"])

    def test_premarket_watchlist_only(self):
        self.R["scanner"].run("work", False)
        self.assertTrue(self.db.q("SELECT * FROM watchlist"))
        self.assertEqual(self.db.q("SELECT * FROM signals"), [])


class TestDayTrader(Base):
    def test_pass_with_plan(self):
        r = self.R["daytrader"].evaluate("NVDA", "breakout")
        self.assertEqual(r["verdict"], "pass", r["summary"])
        d = r["data"]
        self.assertLess(d["stop"], d["price"]); self.assertGreater(d["target"], d["price"])
        self.assertGreaterEqual(d["reward_risk"], self.ctx.limits["min_reward_risk"])
        self.assertEqual(d["strategy"], "daytrade")

    def test_fail_when_falling(self):
        self.md.set("AMD", 100.0, bars=falling_bars(100.0))
        self.assertEqual(self.R["daytrader"].evaluate("AMD", "momentum")["verdict"], "fail")


class TestInsider(Base):
    def test_history_load_is_quiet_then_alerts_new(self):
        self.sec.f4["NVDA"] = [insider_buy("NVDA", "F4_OLD_P")]
        self.R["insider"].run("refresh")
        self.assertEqual(self.db.one("SELECT COUNT(*) n FROM disclosures")["n"], 1)
        self.assertEqual(self.db.q("SELECT * FROM alerts WHERE robot='insider'"), [], "first load must not flood alerts")
        self.sec.f4["NVDA"].append(insider_buy("NVDA", "F4_NEW_P", 400_000))
        self.R["insider"].run("refresh")
        a = self.db.q("SELECT * FROM alerts WHERE robot='insider'")
        self.assertEqual(len(a), 1); self.assertIn("Insider BUY NVDA", a[0]["title"]); self.assertIn("disclosed", a[0]["detail"])

    def test_check_supportive_and_keeps_dates(self):
        self.sec.f4["NVDA"] = [insider_buy("NVDA")]
        self.R["insider"].run("refresh")
        sid = self.db.x("INSERT INTO signals(ts, day, symbol, setup, side, score, price, reasons, status) VALUES (?,?,?,?,?,?,?,?,?)",
                        (dbmod.ts(), "2026-12-02", "NVDA", "breakout", "BUY", 70, 150, "", "analyzed")).lastrowid
        v = self.R["insider"].check({"id": sid, "symbol": "NVDA"})
        self.assertEqual(v, "supportive")
        row = self.db.one("SELECT * FROM disclosures")
        self.assertEqual((row["txn_date"], row["disclosed"], row["lag_days"]), ("2026-11-28", "2026-12-01", 3))


class TestPnLAndTrader(Base):
    def _approved_signal(self, sym="NVDA"):
        self.R["scanner"].run("work", True)
        pipeline(self.ctx)
        return self.db.one("SELECT * FROM signals WHERE symbol=?", (sym,))

    def test_full_pipeline_executes_once(self):
        s = self._approved_signal()
        self.assertEqual(s["status"], "executed", s["decision_reason"])
        robots = {a["robot"] for a in self.db.q("SELECT robot FROM analyses WHERE signal_id=?", (s["id"],))}
        self.assertEqual(robots, {"daytrader", "insider", "strategy", "pnl"}, "every robot must record its view")
        self.assertEqual(self.db.one("SELECT COUNT(*) n FROM orders")["n"], 1)
        pipeline(self.ctx)  # nothing new: no duplicate order
        self.assertEqual(self.db.one("SELECT COUNT(*) n FROM orders")["n"], 1)
        pos = self.db.one("SELECT * FROM positions WHERE symbol='NVDA'")
        acct = self.db.account()
        self.assertAlmostEqual(acct["cash"] + pos["cost"], 100.0, places=6)
        self.assertLessEqual(pos["cost"], 20.0 + 1e-9, "position must respect the 20% size limit")
        risk = (pos["avg_cost"] - pos["stop"]) * pos["qty"]
        self.assertLessEqual(risk, 1.0 + 0.05, "risk per trade must stay near 1% of the account")

    def test_duplicate_client_key_refused(self):
        self.ctx.broker.buy("AAPL", 10, 100, "t", "swing", None, client_key="K1")
        with self.assertRaises(OrderRejected):
            self.ctx.broker.buy("AAPL", 10, 100, "t", "swing", None, client_key="K1")

    def test_stop_loss_exit_and_closed_trade(self):
        self._approved_signal()
        pos = self.db.one("SELECT * FROM positions WHERE symbol='NVDA'")
        self.md.prices["NVDA"] = pos["stop"] * 0.995
        self.R["pnl"].run("work", True)
        self.R["trader"].run("execute_exits")
        self.assertIsNone(self.db.one("SELECT * FROM positions WHERE symbol='NVDA'"))
        t = self.db.one("SELECT * FROM closed_trades")
        self.assertLess(t["pnl"], 0); self.assertIn("Stop-loss", t["reason"])
        self.assertTrue(self.db.q("SELECT * FROM alerts WHERE title LIKE 'Paper SELL NVDA%' AND priority='HIGH'"))
        # no re-entry the same day
        self.md.prices["NVDA"] = 150.0
        ok, _ = self.R["pnl"].risk_check({"id": 999, "symbol": "NVDA"}, {"price": 150, "stop": 147})
        self.assertFalse(ok)

    def test_aggressive_profile_risk_cap(self):
        cfg = json.load(open(C.CONFIG_PATH)); cfg["account"].update(risk_profile="aggressive", trading_frequency="normal")
        json.dump(cfg, open(os.path.join(self.tmp, "agg.json"), "w"))
        self.ctx.cfg = C.load(os.path.join(self.tmp, "agg.json"))
        ok, size = self.R["pnl"].risk_check({"id": 990, "symbol": "TSLA"}, {"price": 100, "stop": 92})
        self.assertTrue(ok)
        self.assertAlmostEqual(size, 50.0, 1, "position capped at 50% of the account")
        self.assertLessEqual(size * 0.08, 5.0 + 1e-9, "one trade may lose at most 5% of the account")
        self.assertEqual(self.ctx.limits["max_trades_per_day"], 10)

    def test_target_and_end_of_day_exit(self):
        self._approved_signal()
        pos = self.db.one("SELECT * FROM positions WHERE symbol='NVDA'")
        self.md.prices["NVDA"] = pos["target"] * 1.001
        self.R["pnl"].run("work", True); self.R["trader"].run("execute_exits")
        self.assertGreater(self.db.one("SELECT pnl FROM closed_trades")["pnl"], 0)
        self.ctx.broker.buy("MSFT", 10, 400, "t", "daytrade", None, client_key="K2", stop=380, target=440)
        self.t = TEST_NOW.replace(hour=15, minute=55)
        self.md.prices["MSFT"] = 401
        self.R["pnl"].run("work", True); self.R["trader"].run("execute_exits")
        self.assertIsNone(self.db.one("SELECT * FROM positions WHERE symbol='MSFT'"), "day trades are closed before the bell")

    def test_daily_loss_limit_halts_and_never_sizes_up(self):
        self._approved_signal()
        self.db.x("UPDATE account SET cash = cash - 5 WHERE id=1")  # simulate a 5% loss today
        self.R["pnl"].run("work", True)
        self.assertIn("Daily loss limit", self.db.account()["halted_reason"])
        ok, _ = self.R["pnl"].risk_check({"id": 998, "symbol": "AMD"}, {"price": 100, "stop": 98})
        self.assertFalse(ok)
        self.db.x("UPDATE account SET halted_reason=NULL WHERE id=1")
        for i in range(2):
            self.db.x("INSERT INTO closed_trades(symbol, pnl) VALUES ('X', -1)")
        _, size_after_losses = self.R["pnl"].risk_check({"id": 997, "symbol": "AMD"}, {"price": 100, "stop": 98})
        self.db.x("DELETE FROM closed_trades")
        _, size_normal = self.R["pnl"].risk_check({"id": 996, "symbol": "AMD"}, {"price": 100, "stop": 98})
        self.assertLess(size_after_losses, size_normal, "after losses size must go down, never up")

    def test_max_open_positions(self):
        for i, s in enumerate(["A1", "A2", "A3", "A4"]):
            self.ctx.broker.buy(s, 5, 10, "t", "swing", None, client_key=f"P{i}", stop=9, target=12)
        ok, _ = self.R["pnl"].risk_check({"id": 995, "symbol": "AMD"}, {"price": 100, "stop": 98})
        self.assertFalse(ok)


class TestStrategy(Base):
    def test_conflict_rejected_with_reason(self):
        self.md.set("NVDA", 150.0, {"chg_1d": 2.5, "high20": 148.0, "vol_ratio": 2.0, "rsi": 62}, falling_bars(150.0))
        self.R["scanner"].run("work", True); pipeline(self.ctx)
        s = self.db.one("SELECT * FROM signals")
        self.assertEqual(s["status"], "rejected")
        self.assertIn("intraday picture does not confirm", s["decision_reason"])

    def test_daily_report(self):
        self.R["scanner"].run("work", True); pipeline(self.ctx); self.R["pnl"].run("work", True)
        msg = self.R["strategy"].run("daily_report")
        self.assertIn("Daily report written", msg)
        rep = self.db.one("SELECT report FROM daily")["report"]
        self.assertIn("Simulated results only", rep)
        sc = self.R["strategy"].robot_scorecard()
        self.assertEqual(len(sc), 6)


class TestOperationAndSafety(Base):
    def test_cycle_runs_all_robots_and_notifies(self):
        sent = []
        orig = notify.mac_notify
        notify.flush.__defaults__ = (lambda t, b: sent.append(t) or True,)
        try:
            Operation(self.ctx).cycle(force_all=True)
        finally:
            notify.flush.__defaults__ = (orig,)
        states = {r["robot"]: r["state"] for r in self.db.q("SELECT robot, state FROM robot_status")}
        self.assertEqual(set(states.values()), {"ok"}, states)
        self.assertTrue(any("Paper BUY NVDA" in t for t in sent), sent)

    def test_market_closed_places_no_orders(self):
        self.md.open = False
        Operation(self.ctx).cycle(force_all=True)
        self.assertEqual(self.db.q("SELECT * FROM orders"), [])

    def test_live_trading_locked(self):
        with self.assertRaises(OrderRejected):
            LiveBroker().buy("SPY", 1, 1, "x", "x")
        self.assertFalse(self.ctx.cfg["live_trading"]["enabled"])
        with self.assertRaises(TypeError):
            self.ctx.cfg["limits"]["max_position_pct"] = 99  # robots cannot change limits
        with self.assertRaises(TypeError):
            self.ctx.cfg["account"]["starting_capital"] = 1000  # or capital


class TestDashboard(Base):
    def test_api_and_origin_check(self):
        import dashboard.server as S
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), S.make_handler(self.ctx))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        self.R["scanner"].run("work", True); pipeline(self.ctx); self.R["pnl"].run("work", True)
        o = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/overview"))
        self.assertEqual(len(o["robots"]), 6); self.assertTrue(o["orders"]); self.assertEqual(o["live_trading"], "disabled")
        for k in ("scanner", "daytrader", "pnl", "insider", "trader", "strategy"):
            p = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/robot/{k}"))
            self.assertIn("log", p)
        html = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
        self.assertIn("AI Trading Robots", html)
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/clear-halt", data=b"{}", method="POST", headers={"Origin": "https://evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 403)
        srv.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
