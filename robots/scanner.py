"""Robot 1 - Market Scanner: scans stocks, ETFs (and crypto if enabled), ranks opportunities, raises signals."""
import json
from core.config import universe
from core.db import ts
from .base import Robot

NO_TRADE = {"BND", "SHV"}  # bond / T-bill funds: tracked, never day-traded


class Scanner(Robot):
    key = "scanner"

    def score(self, s):
        reasons, pts, setup = [], 50.0, None
        c1, c5, c20, rsi, vr, tr = s["chg_1d"] or 0, s["chg_5d"] or 0, s["chg_20d"] or 0, s["rsi"], s["vol_ratio"], s["trend"]
        if tr == "uptrend": pts += 12; reasons.append("uptrend (price > 50-day > 200-day average)")
        elif tr == "downtrend": pts -= 15; reasons.append("downtrend")
        pts += max(-10, min(10, c1 * 2)); pts += max(-8, min(8, c5)); pts += max(-6, min(6, c20 / 2))
        if c1: reasons.append(f"{c1:+.2f}% today")
        if vr and vr >= 1.5: pts += min(10, (vr - 1) * 6); reasons.append(f"unusual volume {vr:.1f}x normal")
        breakout = s["high20"] and s["price"] and s["price"] > s["high20"]
        if breakout: pts += 8; reasons.append("broke above its 20-day high")
        if rsi is not None:
            if rsi > 75: pts -= 10; reasons.append(f"RSI {rsi:.0f}: stretched / possibly overbought")
            elif rsi < 30: reasons.append(f"RSI {rsi:.0f}: oversold (possible value or falling knife)")
        vcfg = self.cfg.get("volatility") or {}
        atr = s.get("atr_pct")
        big_mover = bool(vcfg.get("favor_big_movers")) and atr is not None and atr >= vcfg.get("big_mover_atr_pct", 3.0)
        pace = s.get("vol_pace") or vr or 0  # time-adjusted volume, so a big mover isn't judged on half a day's volume
        if big_mover:
            reasons.append(f"big mover: usually swings {atr:.1f}% a day")
            if pace >= 1.2 and tr != "downtrend":
                pts += min(10, atr * 1.5); reasons.append(f"volume backs the move ({pace:.1f}x normal pace)")  # more movement = more room for profit
            elif pace < 0.8:
                pts -= 6; reasons.append("big swings but thin volume: riskier")
        elif s["volatility"] and s["volatility"] > 90: pts -= 8; reasons.append(f"very volatile ({s['volatility']:.0f}% annualised)")
        pos52 = None
        if s["high52"] and s["low52"] and s["high52"] > s["low52"]:
            pos52 = (s["price"] - s["low52"]) / (s["high52"] - s["low52"]) * 100
        sym = s["symbol"]
        steady = atr is not None and atr < vcfg.get("min_trade_atr_pct", 0)
        if steady:
            reasons.append(f"too steady to trade (swings {atr:.1f}% a day; minimum {vcfg['min_trade_atr_pct']:g}%)")
        if sym not in NO_TRADE and tr != "downtrend" and not steady:
            if breakout and (vr or 0) >= 1.2 and (rsi or 50) < 78:
                setup = "breakout"
            elif big_mover and c1 >= max(2.0, 0.6 * atr) and pace >= 1.5 and (rsi or 50) < 78:
                setup = "big_move"  # a volatile stock making an unusually large, volume-backed move up today
            elif c1 >= 1.0 and tr == "uptrend" and (rsi or 50) < 72:
                setup = "momentum"
            elif tr == "uptrend" and s["sma20"] and s["price"] <= s["sma20"] * 1.01 and 38 <= (rsi or 50) <= 55:
                setup = "pullback"
        return round(max(0, min(100, pts)), 1), setup, reasons, pos52

    def work(self, create_signals=True, top_n=5, min_score=58):
        md, rows, errors = self.ctx.md, [], []
        for sym in universe(self.cfg):
            try:
                s = md.snapshot(sym)
            except Exception as e:
                errors.append(f"{sym}: {e}"); continue
            score, setup, reasons, pos52 = self.score(s)
            rows.append({**s, "score": score, "setup": setup, "reasons": reasons, "pos52": pos52})
        rows.sort(key=lambda r: -r["score"])
        with self.db.lock:
            self.db.x("DELETE FROM watchlist")
            for i, r in enumerate(rows, 1):
                kind = "crypto" if r["symbol"].endswith("-USD") else "etf" if r["symbol"] in self.cfg["universe"]["etfs"] \
                    else "volatile" if r["symbol"] in self.cfg["universe"].get("high_volatility", ()) else "stock"
                self.db.x("INSERT INTO watchlist(symbol, ts, rank, score, kind, price, chg_1d, vol_ratio, trend, rsi, reasons, data) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                          (r["symbol"], ts(), i, r["score"], kind, r["price"], r["chg_1d"], r["vol_ratio"], r["trend"], r["rsi"],
                           "; ".join(r["reasons"]), json.dumps({k: r[k] for k in ("setup", "sma20", "sma50", "sma200", "high20", "chg_5d", "chg_20d", "volatility", "pos52", "name")} | {"atr_pct": r.get("atr_pct")})))
        created = 0
        ai = set(self.cfg["universe"]["ai_tech"])
        for r in rows:
            if (r["vol_ratio"] or 0) >= 2.5 or abs(r["chg_1d"] or 0) >= 5:
                pri = "MEDIUM" if r["symbol"] in ai else "LOW"
                self.db.alert(pri, self.key, f"{r['symbol']} {r['chg_1d']:+.1f}% on {r['vol_ratio'] or 0:.1f}x volume", "; ".join(r["reasons"][:3]),
                              r["symbol"], "verified", dedupe=f"scan:{r['symbol']}:{self.ctx.today()}")
        if create_signals:
            for r in [r for r in rows if r["setup"] and r["score"] >= min_score][:top_n]:
                cur = self.db.x("INSERT OR IGNORE INTO signals(ts, day, symbol, setup, side, score, price, reasons, status) VALUES (?,?,?,?,?,?,?,?,?)",
                                (ts(), self.ctx.today(), r["symbol"], r["setup"], "BUY", r["score"], r["price"], "; ".join(r["reasons"]), "new"))
                if cur.rowcount:
                    created += 1
                    self.log(f"New {r['setup']} signal {r['symbol']} score {r['score']}", symbol=r["symbol"], reasons=r["reasons"])
        if errors:
            self.log(f"{len(errors)} symbols failed to load", "warn", errors=errors[:10])
        top = ", ".join(f"{r['symbol']} {r['score']:.0f}" for r in rows[:5])
        return f"Scanned {len(rows)} symbols; top: {top}; {created} new signal(s)"
