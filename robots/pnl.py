"""Robot 3 - Profit & Loss Manager: marks positions, tracks daily P&L and drawdown, enforces hard risk limits,
requests exits. It can only reduce risk: it never sizes up to win back losses."""
from core.db import ts
from .base import Robot


class PnLManager(Robot):
    key = "pnl"

    # ------------------------------------------------------------- marking
    def equity(self, prices=None):
        acct = self.db.account()
        pos = self.db.q("SELECT * FROM positions")
        invested = sum(p["qty"] * ((prices or {}).get(p["symbol"]) or p["last"] or p["avg_cost"]) for p in pos)
        return acct["cash"] + invested, acct["cash"], invested

    def mark(self, market_open=True):
        md, today = self.ctx.md, self.ctx.today()
        prices = {}
        for p in self.db.q("SELECT * FROM positions"):
            try:
                px = md.price(p["symbol"])
            except Exception:
                px = p["last"]
            prices[p["symbol"]] = px
            self.db.x("UPDATE positions SET last=?, high_water=MAX(COALESCE(high_water,0), ?) WHERE symbol=?", (px, px, p["symbol"]))
        eq, cash, inv = self.equity(prices)
        acct = self.db.account()
        if acct["bench_units"] is None:
            try:
                self.db.x("UPDATE account SET bench_units=? WHERE id=1", (acct["start_capital"] / md.price(self.cfg["benchmark"]),))
            except Exception:
                pass
        if acct["day"] != today:  # new trading day: reset the daily loss baseline and lift a daily halt
            self.db.x("UPDATE account SET day=?, day_start_equity=?, halted_reason=CASE WHEN halted_reason LIKE 'Daily%' THEN NULL ELSE halted_reason END WHERE id=1", (today, eq))
        self.db.x("UPDATE account SET peak_equity=MAX(peak_equity, ?) WHERE id=1", (eq,))
        acct = self.db.account()
        bench = None
        if acct["bench_units"]:
            try:
                bench = acct["bench_units"] * md.price(self.cfg["benchmark"])
            except Exception:
                pass
        minute = ts()[:16]
        self.db.x("INSERT OR REPLACE INTO equity(ts, equity, cash, invested, benchmark) VALUES (?,?,?,?,?)", (minute, eq, cash, inv, bench))
        lim = self.ctx.limits
        day_pct = (eq / acct["day_start_equity"] - 1) * 100 if acct["day_start_equity"] else 0
        dd = (eq / acct["peak_equity"] - 1) * 100 if acct["peak_equity"] else 0
        if day_pct <= -lim["max_daily_loss_pct"] and not acct["halted_reason"]:
            self.db.x("UPDATE account SET halted_reason=? WHERE id=1", (f"Daily loss limit hit ({day_pct:.2f}%): no new trades until tomorrow",))
            self.db.alert("HIGH", self.key, f"Daily loss limit reached ({day_pct:.2f}%)", "New entries paused until the next trading day.", label="paper")
        if dd <= -lim["max_drawdown_pct"] and not (acct["halted_reason"] or "").startswith("Max drawdown"):
            self.db.x("UPDATE account SET halted_reason=? WHERE id=1", (f"Max drawdown {dd:.2f}% hit: trading paused until you review it",))
            self.db.alert("HIGH", self.key, f"Maximum drawdown reached ({dd:.2f}%)", "All new entries paused until you clear it on the control panel.", label="paper")
        return {"equity": eq, "cash": cash, "invested": inv, "day_pct": day_pct, "drawdown_pct": dd, "prices": prices}

    def check_exits(self, market_open=True):
        if not market_open:
            return "Market closed: exits checked at the next session"
        now, today = self.ctx.clock(), self.ctx.today()
        hh, mm = map(int, self.cfg["schedule"]["day_trade_flatten_time"].split(":"))
        flatten = (now.hour, now.minute) >= (hh, mm)
        reqs = []
        for p in self.db.q("SELECT * FROM positions"):
            px, reason = p["last"], None
            gain = (px / p["avg_cost"] - 1) * 100 if p["avg_cost"] else 0
            if p["stop"] and px <= p["stop"]:
                reason = f"Stop-loss {p['stop']:.2f} hit (price {px:.2f}, {gain:+.2f}%)"
            elif p["target"] and px >= p["target"]:
                reason = f"Profit target {p['target']:.2f} reached ({gain:+.2f}%)"
            elif p["strategy"] == "daytrade" and flatten:
                reason = f"End-of-day exit for day trade ({gain:+.2f}%)"
            elif gain >= 2 and p["stop"] and p["stop"] < p["avg_cost"]:
                self.db.x("UPDATE positions SET stop=? WHERE symbol=?", (p["avg_cost"], p["symbol"]))  # protect: move stop to breakeven
                self.log(f"{p['symbol']} up {gain:.2f}%: stop raised to breakeven {p['avg_cost']:.2f}", symbol=p["symbol"])
            if reason:
                cur = self.db.x("INSERT OR IGNORE INTO exit_requests(ts, symbol, reason, status, day) VALUES (?,?,?,?,?)",
                                (ts(), p["symbol"], reason, "open", today))
                if cur.rowcount:
                    reqs.append(p["symbol"])
                    self.log(f"Exit requested {p['symbol']}: {reason}", symbol=p["symbol"])
        return f"{len(reqs)} exit request(s)" if reqs else "All positions within limits"

    # ------------------------------------------------------------- pre-trade risk
    def risk_check(self, signal, plan):
        lim, today = self.ctx.limits, self.ctx.today()
        eq, cash, inv = self.equity()
        acct = self.db.account()
        reasons, ok = [], True
        npos = self.db.one("SELECT COUNT(*) n FROM positions")["n"]
        trades_today = self.db.one("SELECT COUNT(*) n FROM orders WHERE side='BUY' AND substr(ts,1,10)=?", (today,))["n"]
        if acct["halted_reason"]: ok = False; reasons.append(acct["halted_reason"])
        if npos >= lim["max_open_positions"]: ok = False; reasons.append(f"already {npos} open positions (max {lim['max_open_positions']:.0f})")
        if trades_today >= lim["max_trades_per_day"]: ok = False; reasons.append(f"{trades_today} entries today (max {lim['max_trades_per_day']:.0f})")
        if self.db.one("SELECT 1 FROM positions WHERE symbol=?", (signal["symbol"],)): ok = False; reasons.append("already holding this symbol")
        if self.db.one("SELECT 1 FROM exit_requests WHERE symbol=? AND day=?", (signal["symbol"], today)): ok = False; reasons.append("exited this symbol today (no re-entry)")
        size = min(eq * lim["max_position_pct"] / 100, cash - eq * lim["cash_reserve_pct"] / 100)
        last = self.db.q("SELECT pnl FROM closed_trades ORDER BY id DESC LIMIT 2")
        if len(last) == 2 and all((t["pnl"] or 0) < 0 for t in last):
            size *= 0.5; reasons.append("two losses in a row: position size halved")
        stop_dist = (plan["price"] - plan["stop"]) / plan["price"] if plan.get("stop") and plan.get("price") else lim["stop_loss_pct"] / 100
        risk_dollars = size * stop_dist
        if size < 1: ok = False; reasons.append(f"not enough free paper cash (${cash:.2f}, reserve {lim['cash_reserve_pct']:.0f}%)")
        rp = float(lim.get("max_risk_per_trade_pct", 1.0))  # most the account can lose if one trade hits its stop
        if risk_dollars > eq * rp / 100 + 1e-9:
            size = eq * rp / 100 / stop_dist; risk_dollars = eq * rp / 100; reasons.append(f"size cut to keep risk at {rp:g}% of account")
        summary = ("Approved by risk: " if ok else "Blocked by risk: ") + (f"size ${size:.2f}, risk ${risk_dollars:.2f}" if ok else "; ".join(reasons))
        if ok and reasons:
            summary += " (" + "; ".join(reasons) + ")"
        self.analysis(signal["id"], "ok" if ok else "blocked", 100 if ok else 0, summary, size=round(size, 2), risk_dollars=round(risk_dollars, 2),
                      equity=round(eq, 2), cash=round(cash, 2), open_positions=npos, trades_today=trades_today)
        return ok, size

    def exposure(self):
        eq, cash, inv = self.equity()
        pos = self.db.q("SELECT * FROM positions")
        return {"equity": eq, "cash": cash, "invested_pct": inv / eq * 100 if eq else 0,
                "largest_pct": max([p["qty"] * p["last"] / eq * 100 for p in pos] or [0]), "positions": len(pos)}

    def work(self, market_open=True):
        m = self.mark(market_open)
        ex = self.check_exits(market_open)
        return f"Equity ${m['equity']:.2f} ({m['day_pct']:+.2f}% today, drawdown {m['drawdown_pct']:.2f}%); {ex}"
