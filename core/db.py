"""Central SQLite database shared by all six robots (one file, WAL mode, safe for the
dashboard and the robot loop to use at the same time)."""
import json, os, sqlite3, threading, time
from datetime import datetime
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(ROOT, "data", "trading.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS robot_status (robot TEXT PRIMARY KEY, title TEXT, state TEXT, last_run TEXT, last_ok TEXT,
  last_error TEXT, runs INTEGER DEFAULT 0, errors INTEGER DEFAULT 0, message TEXT, tested TEXT);
CREATE TABLE IF NOT EXISTS robot_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, robot TEXT, level TEXT, message TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS watchlist (symbol TEXT PRIMARY KEY, ts TEXT, rank INTEGER, score REAL, kind TEXT, price REAL,
  chg_1d REAL, vol_ratio REAL, trend TEXT, rsi REAL, reasons TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS signals (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, day TEXT, symbol TEXT, setup TEXT, side TEXT,
  score REAL, price REAL, reasons TEXT, status TEXT, decided_ts TEXT, decision_reason TEXT, UNIQUE(day, symbol, setup, side));
CREATE TABLE IF NOT EXISTS analyses (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, signal_id INTEGER, robot TEXT, verdict TEXT,
  score REAL, summary TEXT, data TEXT, UNIQUE(signal_id, robot));
CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, signal_id INTEGER, symbol TEXT, side TEXT, qty REAL,
  mkt_price REAL, fill_price REAL, value REAL, fees REAL, status TEXT, reason TEXT, broker TEXT, strategy TEXT, client_key TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS positions (symbol TEXT PRIMARY KEY, qty REAL, avg_cost REAL, cost REAL, opened_ts TEXT, stop REAL, target REAL,
  strategy TEXT, signal_id INTEGER, high_water REAL, last REAL);
CREATE TABLE IF NOT EXISTS closed_trades (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, strategy TEXT, signal_id INTEGER, entry_ts TEXT,
  exit_ts TEXT, entry REAL, exit REAL, qty REAL, pnl REAL, pnl_pct REAL, fees REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS exit_requests (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, symbol TEXT, reason TEXT, status TEXT, day TEXT,
  UNIQUE(symbol, day, status));
CREATE TABLE IF NOT EXISTS account (id INTEGER PRIMARY KEY CHECK (id = 1), cash REAL, start_capital REAL, started TEXT, day TEXT,
  day_start_equity REAL, peak_equity REAL, bench_units REAL, halted_reason TEXT);
CREATE TABLE IF NOT EXISTS equity (ts TEXT PRIMARY KEY, equity REAL, cash REAL, invested REAL, benchmark REAL);
CREATE TABLE IF NOT EXISTS daily (day TEXT PRIMARY KEY, start_equity REAL, end_equity REAL, realized REAL, unrealized REAL, trades INTEGER,
  wins INTEGER, losses INTEGER, fees REAL, slippage REAL, benchmark_pct REAL, report TEXT);
CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, priority TEXT, robot TEXT, symbol TEXT, title TEXT,
  detail TEXT, label TEXT, notified INTEGER DEFAULT 0, dedupe TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS disclosures (key TEXT PRIMARY KEY, ts TEXT, kind TEXT, symbol TEXT, who TEXT, role TEXT, action TEXT, value REAL,
  shares REAL, txn_date TEXT, disclosed TEXT, lag_days INTEGER, planned INTEGER, url TEXT, label TEXT);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS ix_log_robot ON robot_log(robot, id);
CREATE INDEX IF NOT EXISTS ix_sig_status ON signals(status);
"""

ROBOTS = {
    "scanner": "Robot 1 · Market Scanner",
    "daytrader": "Robot 2 · Day Trading Agent",
    "pnl": "Robot 3 · Profit & Loss Manager",
    "insider": "Robot 4 · Institutional & Insider Tracker",
    "trader": "Robot 5 · Autonomous Paper Trader",
    "strategy": "Robot 6 · Portfolio & Strategy Manager",
}

_local = threading.local()


CLOCK = None  # tests can pin time here


def now():
    return CLOCK() if CLOCK else datetime.now(NY)


def ts():
    return now().isoformat(timespec="seconds")


class DB:
    def __init__(self, path=DEFAULT_DB):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.con = sqlite3.connect(path, timeout=30, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(SCHEMA)
        for k, t in ROBOTS.items():
            self.con.execute("INSERT OR IGNORE INTO robot_status(robot, title, state, runs, errors) VALUES (?,?,?,0,0)", (k, t, "idle"))
        self.con.commit()
        self.lock = threading.RLock()

    # generic helpers -------------------------------------------------------
    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        r = self.q(sql, args)
        return r[0] if r else None

    def x(self, sql, args=()):
        with self.lock:
            cur = self.con.execute(sql, args)
            self.con.commit()
            return cur

    def get(self, key, default=None):
        r = self.one("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(r["value"]) if r else default

    def put(self, key, value):
        self.x("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    # robot bookkeeping -----------------------------------------------------
    def log(self, robot, message, level="info", **data):
        self.x("INSERT INTO robot_log(ts, robot, level, message, data) VALUES (?,?,?,?,?)",
               (ts(), robot, level, message, json.dumps(data, default=str) if data else None))

    def status(self, robot, state, message=None, error=None):
        t = ts()
        if error:
            self.x("UPDATE robot_status SET state=?, last_run=?, last_error=?, errors=errors+1, runs=runs+1, message=? WHERE robot=?",
                   ("error", t, f"{t} {error}", message or str(error)[:200], robot))
        elif state == "running":
            self.x("UPDATE robot_status SET state=?, message=COALESCE(?, message) WHERE robot=?", (state, message, robot))
        else:
            self.x("UPDATE robot_status SET state=?, last_run=?, last_ok=?, runs=runs+1, message=COALESCE(?, message) WHERE robot=?",
                   (state, t, t, message, robot))

    def alert(self, priority, robot, title, detail="", symbol=None, label="analysis", dedupe=None):
        """Insert an alert once (dedupe key). Returns the row id or None if it already existed."""
        try:
            cur = self.x("INSERT INTO alerts(ts, priority, robot, symbol, title, detail, label, dedupe) VALUES (?,?,?,?,?,?,?,?)",
                         (ts(), priority, robot, symbol, title, detail, label, dedupe or f"{robot}:{title}:{now().date()}"))
            return cur.lastrowid
        except sqlite3.IntegrityError:
            return None

    # account ---------------------------------------------------------------
    def account(self, start_capital=100.0):
        a = self.one("SELECT * FROM account WHERE id=1")
        if not a:
            self.x("INSERT INTO account(id, cash, start_capital, started, day, day_start_equity, peak_equity) VALUES (1,?,?,?,?,?,?)",
                   (start_capital, start_capital, now().date().isoformat(), now().date().isoformat(), start_capital, start_capital))
            a = self.one("SELECT * FROM account WHERE id=1")
        return a
