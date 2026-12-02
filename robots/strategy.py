"""Robot 6 - Portfolio & Strategy Manager: combines every robot's view, resolves conflicts, approves or rejects
signals with written reasons, and produces the daily report and strategy comparisons."""
import json, os
from core.db import ROOT, ts
from .base import Robot


class StrategyManager(Robot):
    key = "strategy"

    def decide(self, signal):
        a = {r["robot"]: r for r in self.db.q("SELECT * FROM analyses WHERE signal_id=?", (signal["id"],))}
        dt, ins = a.get("daytrader"), a.get("insider")
        reasons, conflicts = [], []
        if not dt:
            return self._finish(signal, False, "Waiting for the Day Trading Agent", [], 0)
        combined = 0.4 * signal["score"] + 0.45 * dt["score"] + 0.15 * (ins["score"] if ins else 50)
        reasons.append(f"Scanner {signal['score']:.0f}/100 ({signal['setup']}); Day Trader {dt['verdict']} {dt['score']:.0f}/100; "
                       f"Insider/fund context {ins['verdict'] if ins else 'n/a'}")
        if dt["verdict"] != "pass":
            conflicts.append("Scanner flagged it but the intraday picture does not confirm")
        if ins and ins["verdict"] == "caution":  # one input among several: lowers the score, never decides alone
            reasons.append("insider/fund activity leans negative (score -10)")
            combined -= 10
        held = self.db.one("SELECT * FROM positions WHERE symbol=?", (signal["symbol"],))
        if held:
            conflicts.append("already held")
        # diversification: avoid stacking the same theme
        tech = set(self.cfg["universe"]["ai_tech"]) | {"QQQ", "SMH", "XLK"}
        pos = self.db.q("SELECT symbol FROM positions")
        if signal["symbol"] in tech and sum(1 for p in pos if p["symbol"] in tech) >= 3:
            conflicts.append("already 3 AI/tech positions (diversification)")
        approve = not conflicts and combined >= 60
        return self._finish(signal, approve, "; ".join(reasons + conflicts) + f". Combined score {combined:.0f} (needs 60).", conflicts, combined)

    def _finish(self, signal, approve, why, conflicts, combined):
        self.analysis(signal["id"], "approve" if approve else "reject", round(combined), why, conflicts=conflicts)
        return approve

    def review(self):
        """Signals that have the Day Trader and Insider views -> strategy decision -> P&L risk check -> approved/rejected."""
        pnl = self.ctx.robots["pnl"]
        sigs = self.db.q("SELECT s.* FROM signals s WHERE s.status='analyzed' AND EXISTS "
                         "(SELECT 1 FROM analyses a WHERE a.signal_id=s.id AND a.robot='insider')")
        out = []
        for s in sigs:
            ok = self.decide(s)
            reason = self.db.one("SELECT summary FROM analyses WHERE signal_id=? AND robot='strategy'", (s["id"],))["summary"]
            if ok:
                plan = json.loads(self.db.one("SELECT data FROM analyses WHERE signal_id=? AND robot='daytrader'", (s["id"],))["data"])
                risk_ok, size = pnl.risk_check(s, plan)
                if not risk_ok:
                    ok = False
                    reason += " | " + self.db.one("SELECT summary FROM analyses WHERE signal_id=? AND robot='pnl'", (s["id"],))["summary"]
            self.db.x("UPDATE signals SET status=?, decided_ts=?, decision_reason=? WHERE id=?", ("approved" if ok else "rejected", ts(), reason, s["id"]))
            self.log(f"{s['symbol']}: {'APPROVED' if ok else 'rejected'} - {reason}", symbol=s["symbol"], signal=s["id"])
            out.append(f"{s['symbol']} {'approved' if ok else 'rejected'}")
        return f"Reviewed {len(sigs)} signal(s)" + (": " + ", ".join(out) if out else "")

    # ------------------------------------------------------------- reporting
    def metrics(self, day=None):
        day = day or self.ctx.today()
        acct = self.db.account()
        eq_rows = self.db.q("SELECT * FROM equity WHERE substr(ts,1,10)=? ORDER BY ts", (day,))
        end_eq = eq_rows[-1]["equity"] if eq_rows else self.ctx.robots["pnl"].equity()[0]
        start_eq = acct["day_start_equity"] if acct["day"] == day else (eq_rows[0]["equity"] if eq_rows else end_eq)
        closed = self.db.q("SELECT * FROM closed_trades WHERE substr(exit_ts,1,10)=?", (day,))
        orders = self.db.q("SELECT * FROM orders WHERE substr(ts,1,10)=?", (day,))
        realized = sum(t["pnl"] for t in closed)
        unreal = sum(p["qty"] * p["last"] - p["cost"] for p in self.db.q("SELECT * FROM positions"))
        wins = [t for t in closed if t["pnl"] > 0]; losses = [t for t in closed if t["pnl"] <= 0]
        bench_pct = None
        if len(eq_rows) > 1 and eq_rows[0]["benchmark"] and eq_rows[-1]["benchmark"]:
            bench_pct = (eq_rows[-1]["benchmark"] / eq_rows[0]["benchmark"] - 1) * 100
        return {"day": day, "start_equity": start_eq, "end_equity": end_eq, "day_pct": (end_eq / start_eq - 1) * 100 if start_eq else 0,
                "realized": realized, "unrealized": unreal, "trades": len(orders), "closed": len(closed), "wins": len(wins), "losses": len(losses),
                "fees": sum(o["fees"] or 0 for o in orders), "benchmark_pct": bench_pct}

    def lifetime(self):
        acct = self.db.account()
        eq = self.ctx.robots["pnl"].equity()[0]
        closed = self.db.q("SELECT * FROM closed_trades")
        wins = [t["pnl"] for t in closed if t["pnl"] > 0]; losses = [t["pnl"] for t in closed if t["pnl"] <= 0]
        curve = [r["equity"] for r in self.db.q("SELECT equity FROM equity ORDER BY ts")]
        peak, mdd = 0, 0
        for v in curve:
            peak = max(peak, v); mdd = min(mdd, (v / peak - 1) * 100 if peak else 0)
        b = self.db.q("SELECT benchmark FROM equity WHERE benchmark IS NOT NULL ORDER BY ts")
        bench = (b[-1]["benchmark"] / acct["start_capital"] - 1) * 100 if b else None
        by = {}
        for t in closed:
            s = by.setdefault(t["strategy"] or "?", {"strategy": t["strategy"], "trades": 0, "wins": 0, "pnl": 0.0})
            s["trades"] += 1; s["wins"] += t["pnl"] > 0; s["pnl"] += t["pnl"]
        setups = {}
        for t in self.db.q("SELECT c.pnl, s.setup FROM closed_trades c LEFT JOIN signals s ON s.id=c.signal_id"):
            s = setups.setdefault(t["setup"] or "?", {"setup": t["setup"], "trades": 0, "wins": 0, "pnl": 0.0})
            s["trades"] += 1; s["wins"] += t["pnl"] > 0; s["pnl"] += t["pnl"]
        orders = self.db.q("SELECT fees FROM orders")
        return {"equity": eq, "cash": acct["cash"], "start_capital": acct["start_capital"], "started": acct["started"],
                "return_pct": (eq / acct["start_capital"] - 1) * 100, "benchmark_pct": bench, "max_drawdown_pct": mdd,
                "closed_trades": len(closed), "win_rate_pct": len(wins) / len(closed) * 100 if closed else None,
                "avg_win": sum(wins) / len(wins) if wins else None, "avg_loss": sum(losses) / len(losses) if losses else None,
                "fees_and_slippage": sum(o["fees"] or 0 for o in orders), "by_strategy": list(by.values()), "by_setup": list(setups.values()),
                "halted_reason": acct["halted_reason"]}

    def robot_scorecard(self):
        rows = []
        for r in self.db.q("SELECT * FROM robot_status"):
            k = r["robot"]
            extra = {}
            if k == "scanner":
                extra["signals_today"] = self.db.one("SELECT COUNT(*) n FROM signals WHERE day=?", (self.ctx.today(),))["n"]
            if k == "daytrader":
                a = self.db.q("SELECT a.verdict, c.pnl FROM analyses a JOIN closed_trades c ON c.signal_id=a.signal_id WHERE a.robot='daytrader'")
                extra["passed_trades_win_rate"] = (sum(1 for x in a if x["pnl"] > 0) / len(a) * 100) if a else None
            if k == "strategy":
                extra["approved"] = self.db.one("SELECT COUNT(*) n FROM signals WHERE status IN ('approved','executed')")["n"]
                extra["rejected"] = self.db.one("SELECT COUNT(*) n FROM signals WHERE status='rejected'")["n"]
            rows.append({**r, **extra})
        return rows

    def recommendations(self, life):
        recs = []
        if life["closed_trades"] < 20:
            recs.append(f"Only {life['closed_trades']} closed trades so far; keep testing before judging any strategy (aim for 30-90 days).")
        for s in life["by_setup"]:
            if s["trades"] >= 5 and s["wins"] / s["trades"] < 0.35:
                recs.append(f"'{s['setup']}' setups win only {s['wins']}/{s['trades']}: consider raising its minimum score (you decide; robots will not change limits).")
        if life["benchmark_pct"] is not None and life["return_pct"] < life["benchmark_pct"] - 2:
            recs.append("Trailing the S&P 500 by more than 2 points: holding the index would have done better so far.")
        if life["halted_reason"]:
            recs.append(f"Trading paused: {life['halted_reason']}.")
        return recs or ["No changes suggested today."]

    def daily_report(self, day=None, force=False):
        day = day or self.ctx.today()
        if not force and self.db.one("SELECT 1 FROM daily WHERE day=? AND report IS NOT NULL", (day,)):
            return f"Report for {day} already written"
        m, life = self.metrics(day), self.lifetime()
        recs = self.recommendations(life)
        trades = self.db.q("SELECT * FROM closed_trades WHERE substr(exit_ts,1,10)=?", (day,))
        lines = [f"# Daily report {day} (paper trading)", "",
                 f"Account ${m['end_equity']:.2f} ({m['day_pct']:+.2f}% today; {life['return_pct']:+.2f}% since {life['started']}).",
                 f"S&P 500 today: {m['benchmark_pct']:+.2f}%." if m["benchmark_pct"] is not None else "S&P 500 comparison: not enough data today.",
                 f"Realized P&L ${m['realized']:+.2f}; unrealized ${m['unrealized']:+.2f}; orders {m['trades']}; closed {m['closed']} "
                 f"({m['wins']} won, {m['losses']} lost); fees and slippage ${m['fees']:.3f}.",
                 f"Max drawdown so far {life['max_drawdown_pct']:.2f}%; win rate {life['win_rate_pct']:.0f}%." if life["win_rate_pct"] is not None
                 else f"Max drawdown so far {life['max_drawdown_pct']:.2f}%; no closed trades yet.", "", "## Closed trades"]
        lines += [f"- {t['symbol']} ({t['strategy']}): {t['pnl']:+.2f} ({t['pnl_pct']:+.2f}%) - {t['reason']}" for t in trades] or ["- none"]
        lines += ["", "## Recommendations", *[f"- {r}" for r in recs], "", "Simulated results only. Not investment advice."]
        text = "\n".join(lines)
        rdir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(self.db.path))), "reports") \
            if os.path.abspath(self.db.path).startswith(ROOT) else os.path.join(os.path.dirname(self.db.path), "reports")
        os.makedirs(rdir, exist_ok=True)
        open(os.path.join(rdir, f"{day}.md"), "w").write(text)
        self.db.x("INSERT OR REPLACE INTO daily(day, start_equity, end_equity, realized, unrealized, trades, wins, losses, fees, slippage, benchmark_pct, report) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (day, m["start_equity"], m["end_equity"], m["realized"], m["unrealized"], m["trades"], m["wins"], m["losses"], m["fees"], m["fees"],
                   m["benchmark_pct"], text))
        self.db.alert("MEDIUM", self.key, f"Daily report: ${m['end_equity']:.2f} ({m['day_pct']:+.2f}%)",
                      f"{m['closed']} closed trades, realized ${m['realized']:+.2f}", label="paper", dedupe=f"report:{day}")
        return f"Daily report written for {day}"

    def work(self):
        return self.review()
