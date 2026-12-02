"""Brokers. Only paper brokers can place orders in this version.

InternalPaperBroker  - default; simulates fills at the latest price with slippage and fees. Works with no account.
AlpacaPaperBroker    - optional; sends orders to Alpaca's *paper* API (paper-api.alpaca.markets). Keys come from the
                       macOS Keychain or environment, never from files in this project.
LiveBroker           - disabled component. Every call refuses. See LIVE_TRADING.md for the approval path.
"""
import json, os, subprocess, time, urllib.request
from .db import ts


class OrderRejected(Exception):
    pass


class InternalPaperBroker:
    name = "internal_paper"

    def __init__(self, db, cfg):
        self.db, self.cfg = db, cfg
        self.slip = cfg["costs"]["slippage_pct"] / 100
        self.commission = cfg["costs"]["commission_per_trade"]
        db.account(cfg["account"]["starting_capital"])

    def _fill_price(self, side, price):
        return price * (1 + self.slip) if side == "BUY" else price * (1 - self.slip)

    def buy(self, symbol, dollars, price, reason, strategy, signal_id=None, client_key=None, stop=None, target=None):
        if self.db.one("SELECT 1 FROM orders WHERE client_key=?", (client_key,)):
            raise OrderRejected(f"duplicate order {client_key}")
        acct = self.db.account()
        if dollars <= 0 or price <= 0:
            raise OrderRejected("bad size or price")
        if dollars + self.commission > acct["cash"] + 1e-9:
            raise OrderRejected(f"insufficient paper cash ${acct['cash']:.2f}")
        fill = self._fill_price("BUY", price)
        qty = dollars / fill
        fees = self.commission + (fill - price) * qty
        with self.db.lock:
            self.db.x("INSERT INTO orders(ts, signal_id, symbol, side, qty, mkt_price, fill_price, value, fees, status, reason, broker, strategy, client_key) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (ts(), signal_id, symbol, "BUY", qty, price, fill, dollars, fees, "filled", reason, self.name, strategy, client_key))
            self.db.x("UPDATE account SET cash = cash - ? WHERE id=1", (dollars + self.commission,))
            pos = self.db.one("SELECT * FROM positions WHERE symbol=?", (symbol,))
            if pos:
                nq = pos["qty"] + qty; nc = pos["cost"] + dollars + self.commission
                self.db.x("UPDATE positions SET qty=?, cost=?, avg_cost=?, last=? WHERE symbol=?", (nq, nc, nc / nq, price, symbol))
            else:
                self.db.x("INSERT INTO positions(symbol, qty, avg_cost, cost, opened_ts, stop, target, strategy, signal_id, high_water, last) "
                          "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                          (symbol, qty, (dollars + self.commission) / qty, dollars + self.commission, ts(), stop, target, strategy, signal_id, price, price))
        return {"symbol": symbol, "side": "BUY", "qty": qty, "fill": fill, "fees": fees}

    def sell(self, symbol, price, reason, client_key=None):
        if client_key and self.db.one("SELECT 1 FROM orders WHERE client_key=?", (client_key,)):
            raise OrderRejected(f"duplicate order {client_key}")
        pos = self.db.one("SELECT * FROM positions WHERE symbol=?", (symbol,))
        if not pos:
            raise OrderRejected(f"no paper position in {symbol}")
        fill = self._fill_price("SELL", price)
        proceeds = pos["qty"] * fill - self.commission
        fees = self.commission + (price - fill) * pos["qty"]
        pnl = proceeds - pos["cost"]
        with self.db.lock:
            self.db.x("INSERT INTO orders(ts, signal_id, symbol, side, qty, mkt_price, fill_price, value, fees, status, reason, broker, strategy, client_key) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (ts(), pos["signal_id"], symbol, "SELL", pos["qty"], price, fill, proceeds, fees, "filled", reason, self.name, pos["strategy"], client_key))
            self.db.x("UPDATE account SET cash = cash + ? WHERE id=1", (proceeds,))
            self.db.x("DELETE FROM positions WHERE symbol=?", (symbol,))
            self.db.x("INSERT INTO closed_trades(symbol, strategy, signal_id, entry_ts, exit_ts, entry, exit, qty, pnl, pnl_pct, fees, reason) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (symbol, pos["strategy"], pos["signal_id"], pos["opened_ts"], ts(), pos["avg_cost"], fill, pos["qty"], pnl,
                       pnl / pos["cost"] * 100 if pos["cost"] else 0, fees, reason))
        return {"symbol": symbol, "side": "SELL", "qty": pos["qty"], "fill": fill, "pnl": pnl}


def _keychain(service):
    """Read a secret from the macOS Keychain (set it with: security add-generic-password -s <service> -a $USER -w)."""
    try:
        return subprocess.run(["security", "find-generic-password", "-s", service, "-w"], capture_output=True, text=True, timeout=5).stdout.strip() or None
    except Exception:
        return None


class AlpacaPaperBroker(InternalPaperBroker):
    """Routes orders to Alpaca's paper-trading API and mirrors fills into the shared database.
    Requires keys stored by you: Keychain services 'alpaca_paper_key_id' and 'alpaca_paper_secret'."""
    name = "alpaca_paper"
    BASE = "https://paper-api.alpaca.markets"

    def __init__(self, db, cfg):
        super().__init__(db, cfg)
        self.key = os.environ.get("ALPACA_PAPER_KEY_ID") or _keychain("alpaca_paper_key_id")
        self.secret = os.environ.get("ALPACA_PAPER_SECRET") or _keychain("alpaca_paper_secret")
        if not (self.key and self.secret):
            raise OrderRejected("Alpaca paper keys not found in Keychain; using the internal paper broker instead")

    def _req(self, method, path, body=None):
        req = urllib.request.Request(self.BASE + path, method=method, data=json.dumps(body).encode() if body else None,
                                     headers={"APCA-API-KEY-ID": self.key, "APCA-API-SECRET-KEY": self.secret, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read() or b"{}")

    def _submit(self, symbol, side, notional=None, qty=None, client_key=None):
        assert "paper-api" in self.BASE  # never a live endpoint
        body = {"symbol": symbol.replace("-USD", "USD"), "side": side.lower(), "type": "market", "time_in_force": "day", "client_order_id": client_key}
        body.update({"notional": round(notional, 2)} if notional else {"qty": str(round(qty, 6))})
        o = self._req("POST", "/v2/orders", body)
        for _ in range(20):
            o = self._req("GET", f"/v2/orders/{o['id']}")
            if o["status"] == "filled":
                return float(o["filled_avg_price"])
            time.sleep(1)
        raise OrderRejected(f"Alpaca paper order not filled: {o['status']}")

    def buy(self, symbol, dollars, price, reason, strategy, signal_id=None, client_key=None, stop=None, target=None):
        fill = self._submit(symbol, "BUY", notional=dollars, client_key=client_key)
        return super().buy(symbol, dollars, fill / (1 + self.slip), reason, strategy, signal_id, client_key, stop, target)

    def sell(self, symbol, price, reason, client_key=None):
        pos = self.db.one("SELECT * FROM positions WHERE symbol=?", (symbol,))
        fill = self._submit(symbol, "SELL", qty=pos["qty"] if pos else 0, client_key=client_key)
        return super().sell(symbol, fill / (1 - self.slip), reason, client_key)


class LiveBroker:
    """Disabled live-trading component. Present so the path is documented; it cannot place orders."""
    name = "live_disabled"

    def __init__(self, *a, **k):
        pass

    def buy(self, *a, **k):
        raise OrderRejected("Live trading is disabled. It needs your explicit approval and a separate setup (LIVE_TRADING.md).")

    sell = buy


def make_broker(db, cfg):
    if cfg["broker"] == "alpaca_paper":
        try:
            return AlpacaPaperBroker(db, cfg)
        except OrderRejected as e:
            db.log("trader", str(e), "warn")
    return InternalPaperBroker(db, cfg)
