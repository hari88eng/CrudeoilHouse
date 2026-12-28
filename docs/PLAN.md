# Plan

An MCX crude oil hub that paper trades and improves itself. It never places a real order.

1. **Data.** Download the free Upstox history and record live prices every day.
2. **Trading agent.** Paper trades crude futures by fixed Python rules and records the reason for
   every trade.
3. **Research agent.** Each night after the close it tests new rule variations. A new version goes
   live on paper only if it beats the current one on data it has not seen.
4. **Dashboard.** One page with the live chart and trades, profit and loss, what each agent is
   doing, and how each version performed.

"Beats" means it made a profit on at least 10 unseen days and was steadily ahead of the current
rule, not just ahead in total. On random prices, being ahead in total promoted a useless rule in 18
of 24 trials; the stricter test did so in 2.

The dashboard was built before the research agent, so the trading agent can be watched while it
collects data.

**Timon's agents** (`timon/`) are a second, separate experiment that does use AI. Strategy Scout turns
videos into rule files, and Paper Trader tests them on paper and asks for better ones. The rule files
hold formulas (`crudehouse/rules.py`), not program code, because their ideas come from the internet.
The paper desk (`crudehouse/desk.py`) works out every trade from the recorded prices, counts only the
time after a rule was started, and judges a rule once, with the same limits as the research agent.

## Settings

- Fixed size of 1 lot of CRUDEOIL (100 barrels, so Rs 100 for every Rs 1 move).
- No risk management: no stop-loss, no daily loss limit, no position sizing. A trade ends on an
  opposite signal or at the close. The worst drawdown is still measured and shown.
- The research agent on the dashboard is Python only, with no AI cost.
- Runs on one Ubuntu machine (32 GB memory, 8 CPUs) with SQLite, so there is no database server.

## Data limits

- Upstox's expired-contract API is not available for MCX, so history covers only the contracts
  listed today. Every contract recorded from now on is kept after it expires.
- Upstox has no history of bid and ask, so the recorder saves one quote a minute for realistic
  paper fills later.
