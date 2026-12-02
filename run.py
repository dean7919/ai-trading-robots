#!/usr/bin/env python3
"""AI Trading Robots - paper trading only.

  python3 run.py start        run all six robots continuously + the control panel (http://127.0.0.1:8765)
  python3 run.py once         one full cycle (used by the cloud backup and for testing)
  python3 run.py once --force-open   one cycle treating the market as open (testing outside market hours)
  python3 run.py report       write today's daily report
  python3 run.py dashboard    control panel only
"""
import fcntl, os, sys, threading, time, traceback
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from core import config as C, notify
from core.broker import make_broker
from core.data import SEC, MarketData
from core.db import DB, now
from robots.base import Ctx
from robots.daytrader import DayTrader
from robots.insider import InsiderTracker
from robots.pnl import PnLManager
from robots.scanner import Scanner
from robots.strategy import StrategyManager
from robots.trader import PaperTrader


def build(db_path=None, cfg=None, md=None, sec=None, clock=None):
    cfg = cfg or C.load()
    db = DB(db_path) if db_path else DB()
    ctx = Ctx(db, cfg, md or MarketData(), sec or SEC(), None, clock)
    ctx.broker = make_broker(db, cfg)
    ctx.robots = {r.key: r for r in (Scanner(ctx), DayTrader(ctx), PnLManager(ctx), InsiderTracker(ctx), PaperTrader(ctx), StrategyManager(ctx))}
    return ctx


def pipeline(ctx):
    """Workflow: Scanner -> Day Trader -> Insider -> Strategy (+ P&L risk) -> Paper Trader. Each step records its findings."""
    R = ctx.robots
    R["daytrader"].run()
    R["insider"].run()
    R["strategy"].run()
    R["trader"].run()


class Operation:
    def __init__(self, ctx):
        self.ctx, self.last = ctx, {}

    def due(self, name, seconds):
        t = time.time()
        if t - self.last.get(name, 0) >= seconds:
            self.last[name] = t
            return True
        return False

    def cycle(self, force_open=False, force_all=False):
        ctx, db, sch, R = self.ctx, self.ctx.db, self.ctx.cfg["schedule"], self.ctx.robots
        n = ctx.clock()
        is_open = force_open or ctx.md.market_open(n)
        hhmm = n.strftime("%H:%M")
        weekday = n.weekday() < 5
        try:
            mt = os.path.getmtime(C.USER_SETTINGS)
        except OSError:
            mt = 0
        if mt != self.last.get("settings_mtime", mt):
            ctx.cfg = C.load(); db.log("strategy", "Settings changed on the control panel: reloaded")
        self.last["settings_mtime"] = mt
        db.put("heartbeat", {"ts": n.isoformat(timespec="seconds"), "market_open": is_open, "pid": os.getpid()})
        if force_all or self.due("pnl", sch["position_check_seconds"]):
            R["pnl"].run("work", is_open)
            if is_open:
                R["trader"].run("execute_exits")
        if force_all:
            R["insider"].run("refresh")
        elif (getattr(self, "_ins", None) is None or not self._ins.is_alive()) and self.due("insider", sch["insider_seconds"]):
            # filings are slow to download: refresh in the background so price checks never wait
            self._ins = threading.Thread(target=R["insider"].run, args=("refresh",), daemon=True); self._ins.start()
        if is_open and (force_all or self.due("scan", sch["scan_seconds"])):
            R["scanner"].run("work", True)
            pipeline(ctx)
        elif weekday and sch["premarket_start"] <= hhmm < "09:30" and self.due("premarket", 1800):
            R["scanner"].run("work", False)  # pre-market watchlist only, no orders
        if weekday and hhmm >= sch["after_close_report"] and not is_open and self.due("report", 900) and db.one("SELECT 1 FROM equity WHERE substr(ts,1,10)=?", (n.date().isoformat(),)):
            R["strategy"].run("daily_report")
        notify.flush(db, ctx.cfg)

    def loop(self):
        db = self.ctx.db
        db.log("strategy", "Operation started (paper trading only)")
        while True:
            try:
                self.cycle()
            except Exception as e:
                db.log("strategy", f"Cycle error: {e}", "error", trace=traceback.format_exc()[-1500:])
            time.sleep(self.ctx.cfg["schedule"]["loop_seconds"])


def single_instance():
    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    f = open(os.path.join(ROOT, "data", "run.lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("The robots are already running."); sys.exit(0)
    return f


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "start"
    if cmd == "start":
        lock = single_instance()
        ctx = build()
        from dashboard.server import serve
        threading.Thread(target=serve, args=(ctx,), daemon=True).start()
        print(f"Robots running. Control panel: http://{ctx.cfg['dashboard']['host']}:{ctx.cfg['dashboard']['port']}")
        Operation(ctx).loop()
    elif cmd == "once":
        ctx = build()
        Operation(ctx).cycle(force_open="--force-open" in argv, force_all=True)
        for r in ctx.db.q("SELECT robot, state, message FROM robot_status"):
            print(f"{r['robot']:10} {r['state']:6} {r['message']}")
    elif cmd == "report":
        ctx = build(); ctx.robots["pnl"].mark(False)
        print(ctx.robots["strategy"].daily_report(force=True))
    elif cmd == "dashboard":
        from dashboard.server import serve
        serve(build())
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
