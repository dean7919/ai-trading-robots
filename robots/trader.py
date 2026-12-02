"""Robot 5 - Autonomous Paper Trader: executes approved signals and exit requests through the paper broker,
records every transaction, refuses duplicates."""
import json
from core.broker import OrderRejected
from .base import Robot


class PaperTrader(Robot):
    key = "trader"

    def execute_entries(self):
        done = []
        for s in self.db.q("SELECT * FROM signals WHERE status='approved' ORDER BY score DESC"):
            dt = self.db.one("SELECT data FROM analyses WHERE signal_id=? AND robot='daytrader'", (s["id"],))
            rk = self.db.one("SELECT data FROM analyses WHERE signal_id=? AND robot='pnl'", (s["id"],))
            plan, risk = json.loads(dt["data"]), json.loads(rk["data"])
            try:
                price = self.ctx.md.price(s["symbol"])
                # keep the stop distance and target ratio from the analysis, anchored at the current price
                stop = price * plan["stop"] / plan["price"]; target = price * plan["target"] / plan["price"]
                f = self.ctx.broker.buy(s["symbol"], risk["size"], price, f"{s['setup']} signal #{s['id']} score {s['score']:.0f}",
                                        plan["strategy"], s["id"], client_key=f"BUY-{s['id']}", stop=round(stop, 4), target=round(target, 4))
                self.db.x("UPDATE signals SET status='executed' WHERE id=?", (s["id"],))
                self.db.alert("MEDIUM", self.key, f"Paper BUY {s['symbol']} ${risk['size']:.2f} @ {f['fill']:.2f}",
                              f"{plan['strategy']} · stop {stop:.2f} · target {target:.2f}", s["symbol"], "paper", dedupe=f"buy:{s['id']}")
                self.log(f"BUY {s['symbol']} {f['qty']:.6f} @ {f['fill']:.2f} (${risk['size']:.2f})", symbol=s["symbol"], signal=s["id"])
                done.append(s["symbol"])
            except (OrderRejected, Exception) as e:
                self.db.x("UPDATE signals SET status='rejected', decision_reason=COALESCE(decision_reason,'') || ? WHERE id=?", (f" | order refused: {e}", s["id"]))
                self.log(f"Order refused {s['symbol']}: {e}", "warn", symbol=s["symbol"])
        return done

    def execute_exits(self):
        done = []
        for r in self.db.q("SELECT * FROM exit_requests WHERE status='open'"):
            try:
                price = self.ctx.md.price(r["symbol"])
                f = self.ctx.broker.sell(r["symbol"], price, r["reason"], client_key=f"SELL-{r['id']}")
                self.db.x("UPDATE exit_requests SET status='done' WHERE id=?", (r["id"],))
                pri = "HIGH" if f["pnl"] < 0 else "MEDIUM"
                self.db.alert(pri, self.key, f"Paper SELL {r['symbol']} @ {f['fill']:.2f}: {'+' if f['pnl'] >= 0 else '-'}${abs(f['pnl']):.2f}",
                              r["reason"], r["symbol"], "paper", dedupe=f"sell:{r['id']}")
                self.log(f"SELL {r['symbol']} @ {f['fill']:.2f} P&L {f['pnl']:+.2f} - {r['reason']}", symbol=r["symbol"])
                done.append(r["symbol"])
            except OrderRejected as e:
                self.db.x("UPDATE exit_requests SET status='failed' WHERE id=?", (r["id"],))
                self.log(f"Exit refused {r['symbol']}: {e}", "warn")
        return done

    def expire_stale(self, minutes=30):
        from datetime import timedelta
        cutoff = (self.ctx.clock() - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        return self.db.x("UPDATE signals SET status='expired', decision_reason='Not acted on within 30 minutes' "
                         "WHERE status IN ('new','analyzed') AND ts < ?", (cutoff,)).rowcount

    def work(self):
        ex = self.execute_exits()
        en = self.execute_entries()
        stale = self.expire_stale()
        return f"Entries {en or 'none'}; exits {ex or 'none'}" + (f"; {stale} stale signal(s) expired" if stale else "")
