# AI Trading Robots (paper trading only)

Six robots that share one database and run together on your Mac. They use a **simulated $100 account**.
No real money, no brokerage login, no orders to any real market.

## Start it
1. Double-click **Start AI Trading Robots.command**. The control panel opens at http://127.0.0.1:8765.
   The first time, macOS may ask to install Python's Command Line Tools: click Install, then double-click again.
   If macOS blocks the file, right-click it and choose Open.
2. Optional: run `bash install_autostart.sh` in Terminal once, so the robots start at login, restart after a crash
   and keep the Mac awake while running. `bash install_autostart.sh --remove` undoes it.
3. **Stop AI Trading Robots.command** stops them.

The robots need the Mac awake and online. If it sleeps or shuts down, they pause and resume where they left off.
Your separate hourly cloud agent (the "Trading agent – hourly" scheduled task) keeps running regardless.

## The robots
| Robot | What it does | How often (market hours) |
|---|---|---|
| 1 Market Scanner | Ranks ~35 AI/tech stocks, ETFs and large companies (crypto optional): trend, momentum, unusual volume, 20-day breakouts, RSI, volatility. Raises BUY signals for breakout, momentum and pullback setups. | every 5 min; watchlist only before the open |
| 2 Day Trading Agent | Checks each signal on 1-minute bars: VWAP, 15-min momentum, 5-min RSI, volume, swing low. Sets entry, stop, target and reward:risk. | each new signal |
| 3 Profit & Loss Manager | Marks positions, tracks daily P&L and drawdown, requests exits (stop, target, end-of-day for day trades, stop moved to breakeven after +2%), approves size. Can only reduce risk. | every 30 s |
| 4 Insider & Institutional Tracker | SEC Form 4 insider buys/sells and 13F changes for Buffett, ARK, Bridgewater, Burry, Ackman. Shows trade vs disclosure date. Congressional trades need a Quiver key (not connected). | hourly, in the background |
| 5 Paper Trading Robot | Executes approved buys and requested sells in the paper account with slippage, records every transaction, blocks duplicates. | every cycle |
| 6 Strategy Manager | Combines the robots' views, resolves conflicts, approves/rejects with written reasons, compares strategies, writes the daily report (reports/ folder). | each signal; report after 4:10 pm |

Workflow: Scanner → Day Trader → Insider check → Strategy decision → P&L risk check → Paper Trader → records → Strategy review.

## Big movers
The scanner also tracks 19 high-swing stocks (TSLA, COIN, HOOD, MSTR, SOFI, AFRM, RIVN, SHOP, CRWD, NET, IONQ, RKLB, MARA, UPST, CVNA, APP, SOUN, OKLO, RDDT).
Stocks that usually swing 3%+ a day score higher when volume backs the move, and a new "big_move" day-trade setup fires when one
jumps unusually far on heavy volume. Their stops are widened to 0.75x the stock's normal daily swing (max 8%) with targets at least
2x the stop, and the position is made smaller so a stop-out still costs at most the per-trade cap (5% on the aggressive profile). Settings: "volatility" in config.json.

## Hard limits (aggressive profile, normal frequency, since 2026-12-07; change only on the Settings page or config.json)
Max 50% of the account per position, 3 open positions, 10 new trades a day, 3% default stop (wider for big movers, max 8%),
6% default target, 10% daily loss limit (pauses new trades until tomorrow), 25% max drawdown (pauses until you resume), 5% cash reserve,
**max 5% of the account lost if any one trade hits its stop**, size halved after two losses in a row. Robots read these limits; they cannot change them.
The big-mover list has 19 high-swing stocks (adds UPST, CVNA, APP, SOUN, OKLO, RDDT). Only stocks that swing at least 4% a day on average (14-day ATR) are traded; steadier ones stay on the watchlist only.

## Data
Prices: Yahoo Finance public chart data (free, polled, can lag up to ~15 minutes, rate-limited). Filings: SEC EDGAR (official).
For truly live tick data, connect a broker feed (Alpaca paper is already supported: store your paper keys in the Keychain as
`alpaca_paper_key_id` and `alpaca_paper_secret`, then set `"broker": "alpaca_paper"` in config.json).

## Tests
`python3 -m unittest discover -s tests -t .` runs 19 tests covering every robot, the full pipeline, duplicate protection,
stop/target/end-of-day exits, loss limits, the locked live-trading switch and the control panel.

## Live trading
Disabled. See LIVE_TRADING.md. Simulated results do not predict real results. This is not investment advice.

## Running in the cloud (GitHub)
The robots also run for free on GitHub Actions (`.github/workflows/robots.yml`), so the Mac can be off:
two back-to-back shifts each weekday from 8:15 AM to 4:40 PM Eastern (checks every 15 seconds, restarts after a crash),
plus the 11:05 PM nightly analysis, posted as a GitHub issue (GitHub emails you). Data is kept on the `state` branch,
the online dashboard on `gh-pages`; each is one commit that is replaced every time, and reports older than 30 days are deleted.
