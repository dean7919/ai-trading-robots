"""Local control panel. Listens on 127.0.0.1 only (not reachable from other computers)."""
import json, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from core import config as C
from core.db import ROBOTS

HERE = os.path.dirname(os.path.abspath(__file__))


def overview(ctx):
    db, S = ctx.db, ctx.robots["strategy"]
    life = S.lifetime()
    today = S.metrics()
    eq = db.q("SELECT ts, equity, benchmark FROM equity ORDER BY ts DESC LIMIT 3000")[::-1]
    return {
        "heartbeat": db.get("heartbeat"), "account": life, "today": today, "settings": settings(ctx),
        "robots": S.robot_scorecard(),
        "positions": db.q("SELECT * FROM positions"),
        "watchlist": db.q("SELECT * FROM watchlist ORDER BY rank LIMIT 30"),
        "signals": db.q("SELECT * FROM signals ORDER BY id DESC LIMIT 60"),
        "alerts": db.q("SELECT * FROM alerts ORDER BY id DESC LIMIT 60"),
        "orders": db.q("SELECT * FROM orders ORDER BY id DESC LIMIT 200"),
        "closed": db.q("SELECT * FROM closed_trades ORDER BY id DESC LIMIT 200"),
        "daily": db.q("SELECT day, start_equity, end_equity, realized, unrealized, trades, wins, losses, fees, benchmark_pct FROM daily ORDER BY day DESC LIMIT 90"),
        "equity": eq, "congress_status": db.get("congress_status"), "broker": ctx.broker.name, "live_trading": "disabled",
        "recommendations": S.recommendations(life),
    }


def robot_page(ctx, key):
    db = ctx.db
    d = {"status": db.one("SELECT * FROM robot_status WHERE robot=?", (key,)),
         "log": db.q("SELECT * FROM robot_log WHERE robot=? ORDER BY id DESC LIMIT 200", (key,))}
    if key == "scanner":
        d["watchlist"] = db.q("SELECT * FROM watchlist ORDER BY rank")
    elif key in ("daytrader", "insider", "pnl", "strategy"):
        d["analyses"] = db.q("SELECT a.*, s.symbol, s.setup FROM analyses a JOIN signals s ON s.id=a.signal_id WHERE a.robot=? ORDER BY a.id DESC LIMIT 100", (key,))
    if key == "insider":
        d["disclosures"] = db.q("SELECT * FROM disclosures ORDER BY disclosed DESC, ts DESC LIMIT 150")
        d["congress_status"] = db.get("congress_status")
    if key == "pnl":
        d["exposure"] = ctx.robots["pnl"].exposure()
        d["exits"] = db.q("SELECT * FROM exit_requests ORDER BY id DESC LIMIT 50")
        d["limits"] = dict(ctx.cfg["limits"])
    if key == "trader":
        d["orders"] = db.q("SELECT * FROM orders ORDER BY id DESC LIMIT 200")
    if key == "strategy":
        d["reports"] = db.q("SELECT day, report FROM daily ORDER BY day DESC LIMIT 10")
        d["signals"] = db.q("SELECT * FROM signals ORDER BY id DESC LIMIT 100")
    return d


def settings(ctx):
    cfg = ctx.cfg
    return {"risk_profile": cfg["account"]["risk_profile"], "trading_frequency": cfg["account"]["trading_frequency"],
            "objective": cfg["account"]["objective"], "main_focus": cfg["account"]["main_focus"],
            "secondary_focus": cfg["account"]["secondary_focus"], "trade_crypto": cfg["trade_crypto"],
            "limits": dict(cfg["limits"]), "profiles": list(cfg["risk_profiles"].keys()), "starting_capital": cfg["account"]["starting_capital"]}


def make_handler(ctx):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            b = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

        def do_GET(self):
            p = self.path.split("?")[0]
            try:
                if p in ("/", "/index.html"):
                    return self._send(200, open(os.path.join(HERE, "index.html"), "rb").read(), "text/html; charset=utf-8")
                if p == "/api/overview":
                    return self._send(200, overview(ctx))
                if p.startswith("/api/robot/") and p.split("/")[-1] in ROBOTS:
                    return self._send(200, robot_page(ctx, p.split("/")[-1]))
                return self._send(404, {"error": "not found"})
            except Exception as e:
                return self._send(500, {"error": str(e)})

        def do_POST(self):
            # Only accept requests from the control panel page itself (blocks other websites from changing settings).
            origin = self.headers.get("Origin") or ""
            host = f"http://{ctx.cfg['dashboard']['host']}:{ctx.cfg['dashboard']['port']}"
            if origin and origin not in (host, host.replace("127.0.0.1", "localhost")):
                return self._send(403, {"error": "forbidden"})
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path == "/api/settings":
                allowed = {}
                if body.get("risk_profile") in ctx.cfg["risk_profiles"]:
                    allowed["risk_profile"] = body["risk_profile"]; allowed["limits"] = {}
                if body.get("trading_frequency") in ("limited", "normal"):
                    allowed["trading_frequency"] = body["trading_frequency"]
                for k in ("main_focus", "secondary_focus"):
                    if isinstance(body.get(k), str):
                        allowed[k] = body[k][:120]
                if "trade_crypto" in body:
                    allowed["trade_crypto"] = bool(body["trade_crypto"])
                if isinstance(body.get("limits"), dict):
                    lim = {k: float(v) for k, v in body["limits"].items() if k in ctx.cfg["limits"] and isinstance(v, (int, float)) and v > 0}
                    allowed["limits"] = lim
                C.save_user_settings(allowed)
                ctx.cfg = C.load()
                ctx.db.log("strategy", "Settings changed by you on the control panel", changes=allowed)
                return self._send(200, {"ok": True, "settings": settings(ctx)})
            if self.path == "/api/clear-halt":
                ctx.db.x("UPDATE account SET halted_reason=NULL WHERE id=1")
                ctx.db.log("pnl", "Trading pause cleared by you on the control panel")
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "not found"})
    return H


def serve(ctx):
    host, port = ctx.cfg["dashboard"]["host"], ctx.cfg["dashboard"]["port"]
    ThreadingHTTPServer((host, port), make_handler(ctx)).serve_forever()
