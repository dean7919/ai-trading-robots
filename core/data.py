"""Market and filing data. Free, official-or-public sources only:
- Prices: Yahoo Finance public chart endpoint (unofficial, may lag ~15 s to 15 min). Polled, cached.
- Filings: SEC EDGAR (Form 4 insider trades, Form 13F fund holdings) - official.
A streaming feed (Alpaca, IBKR) can replace `fetch` later without touching the robots."""
import json, math, re, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
UA = {"User-Agent": "PaperResearchAgent/1.0 (personal research; contact: research-agent@proton.me)", "Accept-Encoding": "identity"}


import threading
_rate = {"lock": threading.Lock(), "last": {}}
MIN_GAP = {"query1.finance.yahoo.com": 0.6, "www.sec.gov": 0.15, "data.sec.gov": 0.15}


def _throttle(url):
    host = urllib.parse.urlparse(url).netloc
    gap = MIN_GAP.get(host, 0.1)
    with _rate["lock"]:
        wait = _rate["last"].get(host, 0) + gap - time.time()
        if wait > 0:
            time.sleep(wait)
        _rate["last"][host] = time.time()


def http_get(url, tries=4, timeout=20):
    last = None
    for i in range(tries):
        _throttle(url)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 404):
                raise
            if e.code == 429:  # rate limited: back off properly instead of hammering
                time.sleep(6 * (i + 1)); continue
        except Exception as e:  # network hiccup
            last = e
        time.sleep(1.2 * (i + 1))
    raise RuntimeError(f"fetch failed {url}: {last}")


# ---------------------------------------------------------------- indicators
def sma(xs, n):
    return sum(xs[-n:]) / n if len(xs) >= n else None


def ema(xs, n):
    if len(xs) < n:
        return None
    k, e = 2 / (n + 1), sum(xs[:n]) / n
    for x in xs[n:]:
        e = x * k + e * (1 - k)
    return e


def rsi(xs, n=14):
    if len(xs) <= n:
        return None
    g = l = 0.0
    for a, b in zip(xs[-n - 1:-1], xs[-n:]):
        d = b - a
        g += max(d, 0); l += max(-d, 0)
    return 100.0 if l == 0 else 100 - 100 / (1 + g / l)


def stdev_ret(xs):
    r = [b / a - 1 for a, b in zip(xs[:-1], xs[1:]) if a]
    if len(r) < 2:
        return 0.0
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1))


def vwap(bars):
    pv = sum(((b["h"] + b["l"] + b["c"]) / 3) * b["v"] for b in bars if b["v"])
    v = sum(b["v"] for b in bars if b["v"])
    return pv / v if v else None


def pct(a, b):
    return None if not a or not b else (a / b - 1) * 100


def r2(x, n=2):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(x, n)


# ---------------------------------------------------------------- prices
class MarketData:
    def __init__(self, fetch=None, clock=None):
        self.fetch = fetch or http_get
        self.clock = clock or (lambda: datetime.now(NY))
        self._cache = {}

    def _cached(self, key, ttl, fn):
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        val = fn()
        self._cache[key] = (time.time(), val)
        return val

    def _chart(self, sym, rng, interval):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range={rng}&interval={interval}&includePrePost=false"
        d = json.loads(self.fetch(url))
        res = d["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        bars = [{"t": t, "o": o, "h": h, "l": l, "c": c, "v": v or 0}
                for t, o, h, l, c, v in zip(res.get("timestamp") or [], q["open"], q["high"], q["low"], q["close"], q["volume"]) if c is not None]
        return bars, res["meta"]

    def daily(self, sym):
        def load():
            bars, meta = self._chart(sym, "1y", "1d")
            tz = ZoneInfo(meta.get("exchangeTimezoneName") or "America/New_York")
            last_bar_day = datetime.fromtimestamp(bars[-1]["t"], tz).date() if bars else None
            live_ts = meta.get("regularMarketTime") or (bars[-1]["t"] if bars else 0)
            live_day = datetime.fromtimestamp(live_ts, tz).date()
            closes = [b["c"] for b in bars]
            price = meta.get("regularMarketPrice") or (closes[-1] if closes else None)
            if live_day and last_bar_day and live_day > last_bar_day:
                prev = closes[-1]
                closes = closes + [price]
                bars = bars + [{"t": live_ts, "o": price, "h": meta.get("regularMarketDayHigh") or price,
                                "l": meta.get("regularMarketDayLow") or price, "c": price, "v": meta.get("regularMarketVolume") or 0}]
            else:
                prev = closes[-2] if len(closes) > 1 else None
            return {"symbol": sym, "bars": bars, "closes": closes, "price": price, "prev_close": prev, "live_day": live_day.isoformat(),
                    "live_ts": live_ts, "name": meta.get("shortName") or meta.get("longName") or sym}
        return self._cached(("daily", sym), 600, load)

    def intraday(self, sym, ttl=20):
        def load():
            bars, meta = self._chart(sym, "1d", "1m")
            return {"symbol": sym, "bars": bars, "price": meta.get("regularMarketPrice") or (bars[-1]["c"] if bars else None),
                    "prev_close": meta.get("chartPreviousClose") or meta.get("previousClose"), "live_ts": meta.get("regularMarketTime")}
        return self._cached(("intra", sym), ttl, load)

    def price(self, sym):
        try:
            return self.intraday(sym, ttl=10)["price"]
        except Exception:
            return self.daily(sym)["price"]

    def snapshot(self, sym):
        """Daily indicators used by the scanner."""
        d = self.daily(sym)
        c, bars = d["closes"], d["bars"]
        p = d["price"]
        vols = [b["v"] for b in bars]
        hi20 = max(b["h"] for b in bars[-21:-1]) if len(bars) > 21 else None
        s50, s200 = sma(c, 50), sma(c, 200)
        trend = "n/a"
        if p and s50 and s200:
            trend = "uptrend" if p > s50 > s200 else "downtrend" if p < s50 < s200 else "mixed"
        avgv = sum(vols[-21:-1]) / 20 if len(vols) > 21 else None
        trs = [max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"])) for a, b in zip(bars[-15:-1], bars[-14:]) if b["h"] and b["l"] and a["c"]]
        # volume pace: today's volume so far vs. a normal full day, scaled to how much of the session has passed
        lt = datetime.fromtimestamp(d.get("live_ts") or 0, NY)
        frac = min(1.0, max(0.15, ((lt.hour * 60 + lt.minute) - 570) / 390))
        vol_pace = r2(vols[-1] / (avgv * frac), 2) if avgv else None
        atr_pct = r2(sum(trs) / len(trs) / p * 100, 2) if trs and p else None  # average daily swing, % of price (14-day ATR)
        return {"symbol": sym, "atr_pct": atr_pct, "vol_pace": vol_pace, "name": d["name"], "price": r2(p), "prev_close": r2(d["prev_close"]), "chg_1d": r2(pct(p, d["prev_close"])),
                "chg_5d": r2(pct(p, c[-6])) if len(c) > 6 else None, "chg_20d": r2(pct(p, c[-21])) if len(c) > 21 else None,
                "sma20": r2(sma(c, 20)), "sma50": r2(s50), "sma200": r2(s200), "rsi": r2(rsi(c), 1), "trend": trend,
                "high20": r2(hi20), "high52": r2(max(c)) if c else None, "low52": r2(min(c)) if c else None,
                "vol_ratio": r2(vols[-1] / avgv, 2) if avgv else None, "volatility": r2(stdev_ret(c[-21:]) * math.sqrt(252) * 100, 1),
                "live_day": d["live_day"]}

    def market_open(self, now=None):
        """True only during the regular session on a day SPY actually traded (handles holidays)."""
        now = now or self.clock()
        if now.weekday() >= 5:
            return False
        if not (now.hour, now.minute) >= (9, 30) or (now.hour, now.minute) >= (16, 0):
            return False
        try:
            return self.daily("SPY")["live_day"] == now.date().isoformat()
        except Exception:
            return True


# ---------------------------------------------------------------- SEC filings
class SEC:
    def __init__(self, fetch=None, clock=None):
        self.fetch = fetch or http_get
        self.clock = clock or (lambda: datetime.now(NY))
        self._tick = None

    def _get(self, url):
        time.sleep(0.15)  # SEC fair-access policy
        return self.fetch(url)

    def cik(self, ticker):
        if self._tick is None:
            data = json.loads(self._get("https://www.sec.gov/files/company_tickers.json"))
            self._tick = {v["ticker"].upper(): str(v["cik_str"]).zfill(10) for v in data.values()}
        return self._tick.get(ticker.upper().replace("-USD", ""))

    def form4(self, ticker, days=30, seen=None):
        """Open-market insider buys (P) and sells (S), combined per filing."""
        seen = seen if seen is not None else set()
        cik = self.cik(ticker)
        if not cik:
            return []
        sub = json.loads(self._get(f"https://data.sec.gov/submissions/CIK{cik}.json"))["filings"]["recent"]
        cutoff = (self.clock() - timedelta(days=days)).strftime("%Y-%m-%d")
        out = []
        for i, f in enumerate(sub["form"]):
            if f != "4" or sub["filingDate"][i] < cutoff:
                continue
            acc = sub["accessionNumber"][i]
            if acc in seen:
                continue
            seen.add(acc)
            doc = re.sub(r"^xsl[^/]+/", "", sub["primaryDocument"][i])
            url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{doc}"
            try:
                root = ET.fromstring(self._get(url))
            except Exception:
                continue
            owner = (root.findtext(".//reportingOwner/reportingOwnerId/rptOwnerName") or "").strip().title()
            rel = root.find(".//reportingOwner/reportingOwnerRelationship")
            role = ""
            if rel is not None:
                role = rel.findtext("officerTitle") or ("Director" if rel.findtext("isDirector") in ("1", "true") else "") or \
                       ("10% owner" if rel.findtext("isTenPercentOwner") in ("1", "true") else "")
            planned = "10b5-1" in ET.tostring(root, encoding="unicode")
            agg = {}
            for t in root.findall(".//nonDerivativeTable/nonDerivativeTransaction"):
                code = t.findtext("transactionCoding/transactionCode")
                if code not in ("P", "S"):
                    continue
                sh = float(t.findtext("transactionAmounts/transactionShares/value") or 0)
                px = float(t.findtext("transactionAmounts/transactionPricePerShare/value") or 0)
                dt = (t.findtext("transactionDate/value") or "")[:10]
                a = agg.setdefault(code, {"shares": 0.0, "value": 0.0, "d": dt})
                a["shares"] += sh; a["value"] += sh * px; a["d"] = max(a["d"], dt)
            for code, a in agg.items():
                out.append({"key": f"F4_{acc}_{code}", "kind": "insider", "symbol": ticker, "who": owner, "role": role.strip(),
                            "action": "BUY" if code == "P" else "SELL", "value": round(a["value"]), "shares": round(a["shares"]),
                            "txn_date": a["d"], "disclosed": sub["filingDate"][i], "lag_days": _lag(a["d"], sub["filingDate"][i]),
                            "planned": planned, "url": url, "label": "verified"})
        return out

    def thirteenf_changes(self, cik, fund, name_to_symbol, known_acc=None):
        """Material changes between a fund's two latest quarterly 13F filings."""
        sub = json.loads(self._get(f"https://data.sec.gov/submissions/CIK{cik}.json"))["filings"]["recent"]
        idx = [i for i, f in enumerate(sub["form"]) if f in ("13F-HR", "13F-HR/A")]
        if not idx:
            return None, []
        i = idx[0]
        acc = sub["accessionNumber"][i]
        if acc == known_acc:
            return acc, []
        j = next((k for k in idx[1:] if sub["reportDate"][k] != sub["reportDate"][i]), None)
        cur = self._holdings(cik, acc)
        if j is None:
            return acc, []
        prev = self._holdings(cik, sub["accessionNumber"][j])
        total = sum(v["value"] for v in cur.values()) or 1
        out = []
        for k in set(prev) | set(cur):
            a, b = prev.get(k), cur.get(k)
            if a and not b:
                act, ch = "EXIT", -100.0
            elif b and not a:
                act, ch = "NEW", 100.0
            else:
                if not a["shares"]:
                    continue
                ch = (b["shares"] / a["shares"] - 1) * 100
                if abs(ch) < 20:
                    continue
                act = "ADD" if ch > 0 else "TRIM"
            ref = b or a
            w = b["value"] / total * 100 if b else 0
            if act != "EXIT" and w < 0.5 and ref["value"] < 250e6:
                continue
            if act == "EXIT" and a["value"] < 250e6:
                continue
            first = ref["name"].lower().split()[0] if ref["name"] else ""
            out.append({"key": f"13F_{acc}_{k}", "kind": "13F", "symbol": name_to_symbol.get(first, ""), "who": fund, "role": ref["name"],
                        "action": act, "value": round(b["value"]) if b else 0, "shares": round(b["shares"]) if b else 0,
                        "txn_date": f"quarter ending {sub['reportDate'][i]}", "disclosed": sub["filingDate"][i],
                        "lag_days": _lag(sub["reportDate"][i], sub["filingDate"][i]), "planned": False, "label": "verified",
                        "url": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=13F-HR", "change_pct": r2(ch, 1)})
        return acc, out

    def _holdings(self, cik, acc):
        base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/"
        items = json.loads(self._get(base + "index.json"))["directory"]["item"]
        name = next((it["name"] for it in items if it["name"].lower().endswith(".xml") and "primary_doc" not in it["name"].lower()), None)
        if not name:
            return {}
        txt = self._get(base + name)
        txt = re.sub(r'\sxmlns(:\w+)?="[^"]+"', "", txt)
        txt = re.sub(r"<(/?)\w+:", r"<\1", txt)
        txt = re.sub(r'\s\w+:\w+="[^"]*"', "", txt)
        out = {}
        for it in ET.fromstring(txt).iter("infoTable"):
            if it.findtext("putCall"):
                continue
            o = out.setdefault(it.findtext("cusip"), {"name": (it.findtext("nameOfIssuer") or "").strip().title(), "value": 0.0, "shares": 0.0})
            o["value"] += float(it.findtext("value") or 0)
            o["shares"] += float(it.findtext("shrsOrPrnAmt/sshPrnamt") or 0)
        return out


def _lag(a, b):
    try:
        return (datetime.strptime(b, "%Y-%m-%d") - datetime.strptime(a[:10], "%Y-%m-%d")).days
    except Exception:
        return None
