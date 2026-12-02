"""Robot 4 - Institutional & Insider Tracker: SEC Form 4 insider trades, 13F fund changes, congressional trades
(through Quiver Quant only when you connect an API key). Every record keeps the trade date and the later disclosure date."""
import json
from core.db import ts
from .base import Robot


class InsiderTracker(Robot):
    key = "insider"

    def _store(self, d):
        cur = self.db.x("INSERT OR IGNORE INTO disclosures(key, ts, kind, symbol, who, role, action, value, shares, txn_date, disclosed, lag_days, planned, url, label) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (d["key"], ts(), d["kind"], d["symbol"], d["who"], d["role"], d["action"], d["value"], d["shares"], d["txn_date"],
                         d["disclosed"], d["lag_days"], int(bool(d["planned"])), d["url"], d["label"]))
        return cur.rowcount == 1

    def refresh(self, symbols=None, funds=True):
        """Pull new filings. First run loads history quietly (no alert flood)."""
        sec, first = self.ctx.sec, not self.db.get("insider_loaded")
        seen = set(self.db.get("insider_seen", []))
        held = {p["symbol"] for p in self.db.q("SELECT symbol FROM positions")}
        symbols = symbols or list(self.cfg["universe"]["ai_tech"]) + list(self.cfg["universe"]["major"])
        new, errors = 0, []
        for sym in symbols:
            try:
                for d in sec.form4(sym, days=30, seen=seen):
                    if not self._store(d):
                        continue
                    new += 1
                    if first:
                        continue
                    if d["action"] == "BUY" and d["value"] >= 50_000:
                        self.db.alert("HIGH" if sym in held else "MEDIUM", self.key, f"Insider BUY {sym}: {d['who']} ${d['value']:,.0f}",
                                      f"{d['role'] or 'insider'}; traded {d['txn_date']}, disclosed {d['disclosed']} ({d['lag_days']} days later)",
                                      sym, "verified", dedupe=d["key"])
                    elif d["action"] == "SELL" and d["value"] >= 10_000_000 and not d["planned"]:
                        self.db.alert("LOW", self.key, f"Large insider sale {sym}: {d['who']} ${d['value']:,.0f}",
                                      f"Not under a pre-set 10b5-1 plan; traded {d['txn_date']}, disclosed {d['disclosed']}", sym, "verified", dedupe=d["key"])
            except Exception as e:
                errors.append(f"{sym}: {e}")
        self.db.put("insider_seen", sorted(seen)[-3000:])
        self.db.put("insider_loaded", True)
        if funds:
            names = {}
            for s in symbols:
                names[s.lower()] = s
            names.update({"nvidia": "NVDA", "microsoft": "MSFT", "alphabet": "GOOGL", "amazon": "AMZN", "meta": "META", "apple": "AAPL",
                          "advanced": "AMD", "broadcom": "AVGO", "taiwan": "TSM", "palantir": "PLTR", "oracle": "ORCL", "salesforce": "CRM",
                          "micron": "MU", "arm": "ARM", "super": "SMCI", "snowflake": "SNOW", "servicenow": "NOW", "adobe": "ADBE"})
            known = self.db.get("fund_acc", {})
            for cik, fund in self.cfg["tracked_funds"].items():
                try:
                    acc, changes = sec.thirteenf_changes(cik, fund, names, known.get(cik))
                    fresh = acc != known.get(cik)
                    known[cik] = acc
                    for d in changes:
                        if self._store(d):
                            new += 1
                            if fresh and not first and d["symbol"]:
                                self.db.alert("MEDIUM", self.key, f"{fund}: {d['action']} {d['role']}",
                                              f"{d['txn_date']}, filed {d['disclosed']}. Quarter-end snapshot, not a current position or endorsement.",
                                              d["symbol"], "verified", dedupe=d["key"])
                except Exception as e:
                    errors.append(f"13F {fund}: {e}")
            self.db.put("fund_acc", known)
        self.db.put("congress_status", "Not connected: congressional trades need a Quiver Quant API key (you chose free sources).")
        if errors:
            self.log(f"{len(errors)} filing sources failed", "warn", errors=errors[:10])
        return f"Filings refreshed: {new} new record(s){' (history load, no alerts)' if first else ''}; {len(errors)} error(s)"

    def check(self, signal):
        """Context for one signal. Supportive/neutral/caution - never a trade signal on its own."""
        sym = signal["symbol"]
        rows = self.db.q("SELECT * FROM disclosures WHERE symbol=? AND disclosed >= date(?, '-45 day')", (sym, self.ctx.today()))
        buys = [r for r in rows if r["kind"] == "insider" and r["action"] == "BUY" and not r["planned"]]
        unplanned_sells = sum(r["value"] or 0 for r in rows if r["kind"] == "insider" and r["action"] == "SELL" and not r["planned"])
        adds = [r for r in rows if r["kind"] == "13F" and r["action"] in ("ADD", "NEW")]
        trims = [r for r in rows if r["kind"] == "13F" and r["action"] in ("TRIM", "EXIT")]
        notes, score = [], 50
        if buys: score += 20; notes.append(f"{len(buys)} open-market insider buy(s)")
        if unplanned_sells >= 5_000_000: score -= 20; notes.append(f"${unplanned_sells:,.0f} unplanned insider selling")
        if adds: score += 10; notes.append(f"{len(adds)} tracked-fund add(s) last quarter")
        if trims: score -= 10; notes.append(f"{len(trims)} tracked-fund trim(s) last quarter")
        verdict = "supportive" if score >= 60 else "caution" if score <= 40 else "neutral"
        summary = ("; ".join(notes) or "No notable insider or fund activity in the last 45 days") + \
                  ". Filings are delayed (insiders up to 2 business days, funds up to 45 days)."
        self.analysis(signal["id"], verdict, score, summary, records=len(rows))
        return verdict

    def work(self):
        sigs = self.db.q("SELECT s.* FROM signals s WHERE s.status='analyzed' AND NOT EXISTS "
                         "(SELECT 1 FROM analyses a WHERE a.signal_id=s.id AND a.robot='insider')")
        for s in sigs:
            v = self.check(s)
            self.log(f"{s['symbol']}: insider/fund context {v}", symbol=s["symbol"], signal=s["id"])
        return f"Checked {len(sigs)} signal(s)"
