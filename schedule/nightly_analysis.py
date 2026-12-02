#!/usr/bin/env python3
"""Nightly analysis (runs at 11:05 PM, after the robots stop).

Reads the robots' database READ-ONLY and writes reports/analysis/YYYY-MM-DD.md with:
  what the robots did today, what data they gathered, and how the market looks.
Then copies it to iCloud Drive (AI Trading Reports), sends a Mac notification, and texts a short
summary by iMessage to the number in schedule/phone.txt (if that file has one).
Keeps 30 days of analysis reports; older ones are deleted. Paper trading only, not investment advice.

  python3 schedule/nightly_analysis.py            today's report
  python3 schedule/nightly_analysis.py 2026-12-01 a specific day
  python3 schedule/nightly_analysis.py --no-send  write the report without texting
"""
import json, os, shutil, sqlite3, subprocess, sys, time
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from core import config as C  # noqa: E402
from core.data import MarketData, NY  # noqa: E402

DB_PATH = os.path.join(ROOT, "data", "trading.db")
OUT_DIR = os.path.join(ROOT, "reports", "analysis")
ICLOUD = os.path.expanduser("~/Library/Mobile Documents/com~apple~CloudDocs/AI Trading Reports")
PHONE_FILE = os.path.join(HERE, "phone.txt")
KEEP_DAYS = 30

INDEXES = [("SPY", "S&P 500"), ("QQQ", "Nasdaq 100"), ("IWM", "Small caps"), ("SMH", "Chip stocks"), ("XLK", "Tech sector"),
           ("BND", "Bonds"), ("BTC-USD", "Bitcoin")]


def q(con, sql, args=()):
    try:
        return [dict(r) for r in con.execute(sql, args)]
    except sqlite3.Error:
        return []


def money(x):
    return "n/a" if x is None else f"${x:,.2f}"


def sp(x, d=2):
    return "n/a" if x is None else f"{x:+.{d}f}%"


def robots_section(con, day):
    L = []
    acct = (q(con, "SELECT * FROM account WHERE id=1") or [{}])[0]
    eq = q(con, "SELECT * FROM equity WHERE substr(ts,1,10)=? ORDER BY ts", (day,))
    daily = (q(con, "SELECT * FROM daily WHERE day=?", (day,)) or [{}])[0]
    start = daily.get("start_equity") or (eq[0]["equity"] if eq else acct.get("day_start_equity"))
    end = daily.get("end_equity") or (eq[-1]["equity"] if eq else None)
    day_pct = (end / start - 1) * 100 if start and end else None
    life = (end / acct["start_capital"] - 1) * 100 if end and acct.get("start_capital") else None
    summary = {"equity": end, "day_pct": day_pct, "bench": daily.get("benchmark_pct"), "life": life}

    L += ["## Account", "",
          f"- Value at end of day: **{money(end)}** ({sp(day_pct)} today, {sp(life)} since {acct.get('started', 'start')})",
          f"- S&P 500 today: {sp(daily.get('benchmark_pct'))}",
          f"- Cash {money(acct.get('cash'))}; peak value {money(acct.get('peak_equity'))}"
          + (f"; trading halted: {acct['halted_reason']}" if acct.get("halted_reason") else ""), ""]

    orders = q(con, "SELECT * FROM orders WHERE substr(ts,1,10)=? ORDER BY ts", (day,))
    closed = q(con, "SELECT * FROM closed_trades WHERE substr(exit_ts,1,10)=? ORDER BY exit_ts", (day,))
    pos = q(con, "SELECT * FROM positions")
    realized = sum(t["pnl"] or 0 for t in closed)
    summary.update(orders=len(orders), closed=len(closed), realized=realized, open=len(pos))
    L += ["## What the robots did today", "", f"### Orders ({len(orders)})"]
    L += [f"- {o['ts'][11:16]} {o['side'].upper()} {o['qty']:g} {o['symbol']} @ {money(o['fill_price'])} ({o['status']}; {o['strategy'] or ''}) {o['reason'] or ''}"
          for o in orders] or ["- No orders today."]
    L += ["", f"### Closed trades ({len(closed)}, realized {money(realized)})"]
    L += [f"- {t['symbol']} ({t['strategy']}): {money(t['pnl'])} ({sp(t['pnl_pct'])}), bought {money(t['entry'])} sold {money(t['exit'])}. {t['reason'] or ''}"
          for t in closed] or ["- None."]
    L += ["", f"### Open positions ({len(pos)})"]
    L += [f"- {p['symbol']}: {p['qty']:g} @ {money(p['avg_cost'])}, last {money(p['last'])}, stop {money(p['stop'])}, target {money(p['target'])}"
          for p in pos] or ["- None (all cash)."]

    sigs = q(con, "SELECT * FROM signals WHERE day=? ORDER BY score DESC", (day,))
    L += ["", f"### Trade ideas found ({len(sigs)})"]
    for s in sigs[:15]:
        L.append(f"- {s['symbol']} {s['side']} ({s['setup']}, score {s['score']:.0f}): **{s['status']}**"
                 + (f". {s['decision_reason']}" if s.get("decision_reason") else ""))
        for a in q(con, "SELECT robot, verdict, summary FROM analyses WHERE signal_id=?", (s["id"],)):
            L.append(f"  - {a['robot']}: {a['verdict']}. {a['summary'] or ''}")
    if not sigs:
        L.append("- None today.")
    summary["signals"] = len(sigs)

    wl = q(con, "SELECT * FROM watchlist ORDER BY rank LIMIT 10")
    L += ["", "## What they gathered", "", "### Scanner watchlist (top 10)"]
    L += [f"- {w['rank']}. {w['symbol']} {money(w['price'])} ({sp(w['chg_1d'])}), {w['trend']}, RSI {w['rsi'] or 0:.0f}, volume x{w['vol_ratio'] or 0:.1f}. {w['reasons'] or ''}"
          for w in wl] or ["- Empty (no scan yet)."]
    disc = q(con, "SELECT * FROM disclosures WHERE substr(ts,1,10)=? OR disclosed=? ORDER BY value DESC LIMIT 15", (day, day))
    L += ["", f"### Insider and big-fund filings ({len(disc)})"]
    L += [f"- {d['symbol'] or ''}: {d['who']} ({d['role'] or d['kind']}) {d['action']} {money(d['value'])}, filed {d['disclosed']} ({d['lag_days']} days after the trade)"
          for d in disc] or ["- None new today."]
    alerts = q(con, "SELECT * FROM alerts WHERE substr(ts,1,10)=? ORDER BY id", (day,))
    errs = q(con, "SELECT robot, message FROM robot_log WHERE substr(ts,1,10)=? AND level='error' ORDER BY id DESC LIMIT 10", (day,))
    L += ["", f"### Alerts ({len(alerts)}) and errors ({len(errs)})"]
    L += [f"- [{a['priority']}] {a['title']}: {a['detail'] or ''}" for a in alerts]
    L += [f"- ERROR {e['robot']}: {e['message']}" for e in errs]
    if not alerts and not errs:
        L.append("- None.")
    L.append("")
    return L, summary


def market_section(cfg):
    md = MarketData()
    L = ["## How the market looks", "", "| Market | Price | Today | 5 days | 20 days | Trend | RSI |", "|---|---|---|---|---|---|---|"]
    snaps = {}
    for sym, name in INDEXES:
        try:
            s = md.snapshot(sym); snaps[sym] = s
            L.append(f"| {name} ({sym}) | {money(s['price'])} | {sp(s['chg_1d'])} | {sp(s['chg_5d'])} | {sp(s['chg_20d'])} | {s['trend']} | {s['rsi']} |")
        except Exception as e:
            L.append(f"| {name} ({sym}) | data unavailable ({type(e).__name__}) | | | | | |")
    stocks = []
    for sym in C.universe(cfg):
        if sym in snaps:
            continue
        try:
            stocks.append(md.snapshot(sym))
        except Exception:
            pass
    stocks = [s for s in stocks if s.get("chg_1d") is not None]
    stocks.sort(key=lambda s: s["chg_1d"], reverse=True)
    up = sum(1 for s in stocks if s["chg_1d"] > 0)
    L += ["", f"Your watch list: {up} of {len(stocks)} stocks rose today."]
    L += ["", "**Biggest gainers:** " + ", ".join(f"{s['symbol']} {sp(s['chg_1d'])}" for s in stocks[:5])]
    L += ["**Biggest losers:** " + ", ".join(f"{s['symbol']} {sp(s['chg_1d'])}" for s in stocks[::-1][:5])]
    ob = [s["symbol"] for s in stocks if (s.get("rsi") or 50) >= 70]
    os_ = [s["symbol"] for s in stocks if (s.get("rsi") or 50) <= 30]
    hi = [s["symbol"] for s in stocks if s.get("high20") and s["price"] and s["price"] >= s["high20"]]
    L += ["", "### Things to watch tomorrow"]
    spy = snaps.get("SPY")
    if spy:
        mood = {"uptrend": "in an uptrend (above its 50- and 200-day averages)", "downtrend": "in a downtrend (below its 50- and 200-day averages)"}.get(spy["trend"], "mixed (no clear trend)")
        L.append(f"- The S&P 500 is {mood}.")
    L.append(f"- Stretched after big gains (RSI 70+): {', '.join(ob) or 'none'}")
    L.append(f"- Beaten down (RSI 30 or below): {', '.join(os_) or 'none'}")
    L.append(f"- Breaking above their 20-day high: {', '.join(hi) or 'none'}")
    L.append("")
    tops = {"gainer": stocks[0] if stocks else None, "loser": stocks[-1] if stocks else None, "spy": spy, "qqq": snaps.get("QQQ")}
    return L, tops


def send_imessage(to, text):
    script = ('on run argv\n tell application "Messages"\n'
              '  set svc to 1st account whose service type = iMessage\n'
              '  send (item 1 of argv) to participant (item 2 of argv) of svc\n end tell\nend run')
    r = subprocess.run(["osascript", "-e", script, text, to], capture_output=True, text=True, timeout=60)
    return r.returncode == 0, (r.stderr or "").strip()


def cleanup(folder):
    cutoff = time.time() - KEEP_DAYS * 86400
    if os.path.isdir(folder):
        for f in os.listdir(folder):
            p = os.path.join(folder, f)
            if f.endswith(".md") and os.path.getmtime(p) < cutoff:
                os.remove(p)


def main(argv):
    day = next((a for a in argv[1:] if not a.startswith("--")), datetime.now(NY).date().isoformat())
    cfg = C.load()
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rob, s = robots_section(con, day)
    con.close()
    mkt, tops = market_section(cfg)
    text = "\n".join([f"# Nightly analysis, {day}", "",
                      f"Written {datetime.now(NY).strftime('%-I:%M %p ET')}. Paper trading only (simulated money). Not investment advice.", ""]
                     + rob + mkt)
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{day}.md")
    with open(path, "w") as f:
        f.write(text)
    cleanup(OUT_DIR)
    icloud_ok = False
    try:
        if os.path.isdir(os.path.dirname(ICLOUD)):
            os.makedirs(ICLOUD, exist_ok=True)
            shutil.copy(path, os.path.join(ICLOUD, f"{day}.md"))
            cleanup(ICLOUD)
            icloud_ok = True
    except OSError as e:
        print(f"iCloud copy skipped: {e}")
    print(f"Wrote {path}")

    def mv(x):
        return f"{x['symbol']} {sp(x['chg_1d'], 1)}" if x else "n/a"
    sms = (f"AI Trading Robots, {day} (paper)\n"
           f"Account {money(s['equity'])} ({sp(s['day_pct'])} today, {sp(s['life'])} total)\n"
           f"S&P 500 {sp(tops['spy']['chg_1d']) if tops['spy'] else 'n/a'}, Nasdaq {sp(tops['qqq']['chg_1d']) if tops['qqq'] else 'n/a'}\n"
           f"Orders {s['orders']}, closed {s['closed']} ({money(s['realized'])}), open {s['open']}, ideas {s['signals']}\n"
           f"Top: {mv(tops['gainer'])}. Worst: {mv(tops['loser'])}\n"
           + ("Full report: Files app > iCloud Drive > AI Trading Reports" if icloud_ok
              else "Full report on the Mac: AI-Trading-Robots/reports/analysis"))
    try:
        subprocess.run(["osascript", "-e", f'display notification "Account {money(s["equity"])} ({sp(s["day_pct"])})" with title "Nightly analysis ready"'],
                       capture_output=True, timeout=10)
    except Exception:
        pass
    to = open(PHONE_FILE).read().strip() if os.path.exists(PHONE_FILE) else ""
    if to and "--no-send" not in argv:
        try:
            ok, err = send_imessage(to, sms)
        except subprocess.TimeoutExpired:
            ok, err = False, "timed out (is the Messages permission prompt waiting on screen?)"
        print("iMessage sent" if ok else f"iMessage failed: {err}")
    print(sms)


if __name__ == "__main__":
    main(sys.argv)
