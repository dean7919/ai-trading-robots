# Path to optional live trading (currently DISABLED)

The robots trade a simulated $100 account only. Live trading is a separate, switched-off component
(`LiveBroker` in `core/broker.py`). It refuses every order, and `core/config.py` forces `live_trading.enabled`
to false, so nothing in the settings file or on the control panel can turn it on.

Before any live money is considered, all of these must be true:

1. **At least 30-90 trading days of paper results** reviewed by you on the Performance page: net return after
   fees and slippage, win rate, average win vs average loss, maximum drawdown, and the comparison with simply
   holding the S&P 500. If the robots do not beat the index after costs, live trading is not justified.
2. **A brokerage you choose, connected through its official method**, with your own sign-in. Options checked:
   - Robinhood Trading MCP (official, `https://agent.robinhood.com/mcp/trading`, needs a Robinhood "Agentic" account).
     It trades real money; it is not a paper account.
   - Interactive Brokers (official Claude connector; IBKR also offers a paper account).
   - Alpaca (official API with a free paper account; `AlpacaPaperBroker` here already supports it).
   - Fidelity: no official trading API for individual accounts was found.
3. **Your explicit written approval** in a conversation, naming the broker, the maximum amount of money, and the
   daily loss limit.
4. **A code change, reviewed with you**, that replaces the disabled `LiveBroker` with a real one, keeps every risk
   limit in force, and adds a hard cap on total capital. Robots can never raise limits or add money.

Risks to accept before doing this: you can lose money, including on most days; short-term trading has high costs
relative to a small account; free price data can be delayed; and past simulated results do not predict future results.
This system does not provide investment advice.
