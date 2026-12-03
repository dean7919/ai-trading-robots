"""Robot 2 - Day Trading Agent: intraday analysis (VWAP, momentum, RSI, volume), entry/stop/target and reward:risk."""
from core.data import r2, rsi, vwap
from .base import Robot

DAYTRADE_SETUPS = {"breakout", "momentum", "big_move"}  # closed before the bell; "pullback" is held as a short swing trade


class DayTrader(Robot):
    key = "daytrader"

    def evaluate(self, symbol, setup):
        lim = self.ctx.limits
        d = self.ctx.md.intraday(symbol)
        bars = d["bars"]
        if len(bars) < 20:
            return {"verdict": "fail", "score": 0, "summary": "Not enough intraday bars yet", "data": {}}
        price = d["price"] or bars[-1]["c"]
        closes = [b["c"] for b in bars]
        five = closes[4::5]  # 5-minute closes
        vw = vwap(bars)
        mom15 = (price / closes[-16] - 1) * 100 if len(closes) > 16 else 0
        rsi5 = rsi(five) if len(five) > 15 else rsi(closes)
        recent_v = sum(b["v"] for b in bars[-15:]) / 15
        base_v = sum(b["v"] for b in bars[:-15]) / max(1, len(bars) - 15)
        vol_surge = recent_v / base_v if base_v else None
        swing_low = min(b["l"] for b in bars[-30:] if b["l"])
        sl = lim["stop_loss_pct"] / 100
        tp = lim["take_profit_pct"] / 100
        vcfg = self.cfg.get("volatility") or {}
        atr = None
        try:
            atr = self.ctx.md.snapshot(symbol).get("atr_pct")
        except Exception:
            pass
        if atr and vcfg.get("favor_big_movers"):
            # size the stop to the stock's normal daily swing so ordinary noise doesn't stop it out;
            # the P&L Manager then shrinks the position so the dollar risk stays at 1% of the account
            sl = min(max(sl, atr / 100 * vcfg.get("stop_atr_fraction", 0.75)), vcfg.get("max_stop_pct", 8.0) / 100)
            tp = max(tp, sl * max(2.0, lim["min_reward_risk"]))
        stop = max(swing_low * 0.999, price * (1 - 2 * sl))
        if stop > price * (1 - sl * 0.5):
            stop = price * (1 - sl)
        target = price * (1 + tp)
        rr = (target - price) / (price - stop) if price > stop else 0
        checks = [("Price above VWAP", vw is not None and price > vw, f"price {price:.2f} vs VWAP {vw:.2f}" if vw else "no VWAP"),
                  ("15-minute momentum positive", mom15 > 0, f"{mom15:+.2f}% last 15 min"),
                  ("5-minute RSI not overbought", rsi5 is not None and rsi5 < 75, f"RSI {rsi5:.0f}" if rsi5 is not None else "n/a"),
                  ("Reward:risk acceptable", rr >= lim["min_reward_risk"], f"{rr:.2f} vs minimum {lim['min_reward_risk']}"),
                  ("Volume confirms", (vol_surge or 0) >= 0.8, f"recent volume {vol_surge:.2f}x session average" if vol_surge else "n/a")]
        passed = sum(1 for _, ok, _ in checks if ok)
        must = checks[0][1] and checks[3][1] and checks[2][1]
        verdict = "pass" if must and passed >= 4 else "fail"
        score = round(passed / len(checks) * 100)
        summary = f"{passed}/5 intraday checks; entry ~{price:.2f}, stop {stop:.2f}, target {target:.2f}, reward:risk {rr:.2f}"
        return {"verdict": verdict, "score": score, "summary": summary,
                "data": {"price": r2(price), "vwap": r2(vw), "mom15": r2(mom15), "rsi5": r2(rsi5, 1), "vol_surge": r2(vol_surge),
                         "stop": r2(stop, 4), "target": r2(target, 4), "reward_risk": r2(rr), "atr_pct": r2(atr), "strategy": "daytrade" if setup in DAYTRADE_SETUPS else "swing",
                         "checks": [{"check": n, "pass": ok, "note": note} for n, ok, note in checks], "bars": len(bars)}}

    def work(self):
        sigs = self.db.q("SELECT * FROM signals WHERE status='new' ORDER BY score DESC")
        out = []
        for s in sigs:
            try:
                r = self.evaluate(s["symbol"], s["setup"])
            except Exception as e:
                r = {"verdict": "fail", "score": 0, "summary": f"Intraday data unavailable: {e}", "data": {}}
            if r["summary"] == "Not enough intraday bars yet":
                out.append(f"{s['symbol']} waiting for more bars")
                continue  # too early after the open: keep the signal and look again next cycle instead of rejecting it
            self.analysis(s["id"], r["verdict"], r["score"], r["summary"], **r["data"])
            self.db.x("UPDATE signals SET status='analyzed' WHERE id=?", (s["id"],))
            self.log(f"{s['symbol']} {s['setup']}: {r['verdict'].upper()} - {r['summary']}", symbol=s["symbol"], signal=s["id"])
            out.append(f"{s['symbol']} {r['verdict']}")
        return f"Analyzed {len(sigs)} signal(s)" + (": " + ", ".join(out) if out else "")
