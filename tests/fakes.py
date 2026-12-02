"""Deterministic offline market and filing data for tests."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
TEST_NOW = datetime(2026, 12, 2, 11, 0, tzinfo=NY)  # a Wednesday, market hours


class FakeMD:
    def __init__(self):
        self.prices, self.snap, self.bars = {}, {}, {}
        self.open = True

    def set(self, sym, price, snap=None, bars=None):
        self.prices[sym] = price
        base = {"symbol": sym, "name": sym, "price": price, "prev_close": price / 1.01, "chg_1d": 1.0, "chg_5d": 2.0, "chg_20d": 4.0,
                "sma20": price * 0.97, "sma50": price * 0.93, "sma200": price * 0.85, "rsi": 55.0, "trend": "uptrend",
                "high20": price * 1.05, "high52": price * 1.1, "low52": price * 0.7, "vol_ratio": 1.0, "volatility": 30.0, "live_day": "2026-12-02"}
        self.snap[sym] = {**base, **(snap or {})}
        if bars is not None:
            self.bars[sym] = bars

    def snapshot(self, sym):
        if sym not in self.snap:
            self.set(sym, 100.0, {"trend": "mixed", "chg_1d": 0.0, "chg_5d": 0.0, "chg_20d": 0.0})
        return self.snap[sym]

    def intraday(self, sym, ttl=20):
        return {"symbol": sym, "bars": self.bars.get(sym, rising_bars(self.prices.get(sym, 100))), "price": self.prices.get(sym, 100), "prev_close": None}

    def price(self, sym):
        return self.prices.get(sym, 100.0)

    def daily(self, sym):
        return {"price": self.price(sym), "live_day": "2026-12-02"}

    def market_open(self, now=None):
        return self.open


def rising_bars(end, n=90, step=0.0006):
    """Steady climb with small pullbacks (realistic RSI, not 100), ending exactly at `end`."""
    moves = [step * 2.5 if i % 14 < 9 else -step * 2.5 for i in range(n)]
    p = end
    for m in reversed(moves):
        p = p / (1 + m)
    out = []
    for i, m in enumerate(moves):
        o = p; p = p * (1 + m)
        out.append({"t": i, "o": o, "h": max(o, p) * 1.0005, "l": min(o, p) * 0.9995, "c": p, "v": 1000 + i * 15})
    out[-1]["c"] = end
    return out


def falling_bars(end, n=90, step=0.0008):
    start = end * (1 + step) ** n
    out, p = [], start
    for i in range(n):
        o = p; p = p / (1 + step)
        out.append({"t": i, "o": o, "h": o * 1.0005, "l": p * 0.9995, "c": p, "v": 1000})
    return out


class FakeSEC:
    def __init__(self):
        self.f4 = {}
        self.calls = 0

    def form4(self, ticker, days=30, seen=None):
        self.calls += 1
        out = []
        for d in self.f4.get(ticker, []):
            if seen is not None and d["key"] in seen:
                continue
            if seen is not None:
                seen.add(d["key"])
            out.append(d)
        return out

    def thirteenf_changes(self, cik, fund, names, known=None):
        return "ACC-1", []


def insider_buy(sym, key="F4_TEST_P", value=250_000):
    return {"key": key, "kind": "insider", "symbol": sym, "who": "Jane Doe", "role": "CEO", "action": "BUY", "value": value, "shares": 1000,
            "txn_date": "2026-11-28", "disclosed": "2026-12-01", "lag_days": 3, "planned": False, "url": "https://www.sec.gov/x", "label": "verified"}
