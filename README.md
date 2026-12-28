# CrudeoilHouse

MCX crude oil paper trading hub on free Upstox data. **Paper only: there is no order code.**
The plan is in [docs/PLAN.md](docs/PLAN.md). The data, the trading agent, the research agent and the dashboard are built.

## Set up (Ubuntu, Python 3.11 or newer)

1. In the [Upstox developer apps page](https://account.upstox.com/developer/apps), open the
   **Analytics** tab and generate a token. It is free, read-only and valid for a year.
2. Install:

   ```bash
   sudo apt install -y python3-venv
   git clone https://github.com/hari88eng/CrudeoilHouse.git && cd CrudeoilHouse
   python3 -m venv .venv && .venv/bin/pip install -e .
   cp .env.example .env && chmod 600 .env
   nano .env        # paste the token after UPSTOX_ANALYTICS_TOKEN=
   ```

3. Test every kind of data, ideally while MCX is open:

   ```bash
   .venv/bin/crudehouse check
   ```

4. If all is good, start recording, paper trading and the dashboard, now and on every boot:

   ```bash
   ./deploy/install.sh
   ```

5. Open <http://127.0.0.1:8050> on the same machine.

To open the dashboard from other devices at home, set `DASHBOARD_HOST=0.0.0.0` in `.env`, run
`./deploy/install.sh` again and use the machine's own address, for example `http://192.168.1.20:8050`.
The page is read-only and has no login.

### Open it from anywhere with ngrok

```bash
./deploy/install-ngrok.sh your-name.ngrok-free.dev
```

This needs `ngrok` installed with your authtoken saved. It installs a service that starts on boot.
To take the page offline: `sudo systemctl disable --now crudehouse-ngrok`.

### Share the address with Timon

[Timon](https://github.com/ai-timon/timon) is a separate program that runs AI coding agents on this machine. A free ngrok
account has one address, so the two can share it. Install Timon, create its account, set `"behindTlsProxy": true` in
its config (see its remote access docs), and then run:

```bash
./deploy/install-ngrok.sh your-name.ngrok-free.dev --with-timon
```

The address then opens Timon's sign-in page, and the dashboard moves to `/crude/` with a Timon tab. A small web server,
Caddy, splits the two. Run the script without `--with-timon` to go back.

**Timon's sign-in page is then public, and whoever signs in can run commands on this machine.** Use a long password that
you use nowhere else. To avoid this, keep Timon on a private address, such as Tailscale, and set only `TIMON_URL` in `.env`.

### Agents for Timon

```bash
./deploy/install.sh    # also copies the prices to /var/lib/crudehouse, every 5 minutes
./timon/install.sh     # asks for the timon user's password once for each agent
```

This creates two agents in Timon, or updates them:

- **Strategy Scout** reads the captions of the YouTube videos you share, keeps a card for each strategy, writes the
  crude oil ones as rule files, and suggests strategies for an instrument you name.
- **Paper Trader** trades those rules on its own paper accounts, 1 lot each, finds out why they win or lose, and asks the
  Scout for better ones. It reviews its trades on weekdays at 9:20, which uses your AI plan. Change or pause that on Timon's
  Triggers page.

A program without AI, the paper desk, calculates every trade from the recorded prices. A started rule cannot be changed.
After 10 full days it passes only if it made money and clearly beat a simple breakout. Up to 5 rules are tested at a time.
To see the results yourself, run `~/crude-desk/desk results` as the `timon` user.

The agents run as the `timon` user. They see a copy of the contracts and candles, not this project, your tokens or the
live database. Their paper accounts are separate from the trading agent on the dashboard, and only crude oil has prices.

### Limits and privacy

**Anyone with the link can see the dashboard.** They cannot change anything, and your Upstox token is
never sent to it. Upstox's terms restrict sharing its market data, so do not publish the link.

- The free plan has one address. The script stops if TradingSystem's tunnel is already using it.
  If CrudeResearchDesk is running, stop its tunnel too: `docker stop crude-ngrok`.
- The free plan allows 20,000 requests and 1 GB a month. The page is live but frugal: it opens one
  connection and receives only what changes, compressed, and disconnects while its tab is hidden.
  Timon, when shared, uses the same allowance.

## Commands

| Command | What it does |
| --- | --- |
| `crudehouse check` | Tries the contract list, history, today's candles and the live feed |
| `crudehouse backfill` | Downloads all available 1-minute history; a rerun continues where it stopped |
| `crudehouse record` | Records and paper trades until stopped (what the service runs) |
| `crudehouse status` | Shows what is stored and whether anything has a problem, and what the agent is doing |
| `crudehouse trades` | Lists every paper trade with its reasons, and the total result |
| `crudehouse replay --days 30` | Shows what the current rule would have done on stored prices |
| `crudehouse compare` | Compares two green / two red candles, breakouts and the current rule on all stored days; changes nothing |
| `crudehouse research` | Runs one night of research now (a timer runs it at 00:20 IST) |
| `crudehouse dashboard` | Serves the dashboard (its own service runs this) |

Logs: `journalctl -u crudehouse-recorder -u crudehouse-dashboard -f`. Data is in `var/market.db`; back up that file, because
expired contracts and past quotes cannot be downloaded again.

To update: `git pull && ./deploy/install.sh`.

## The trading agent

- **Starting rule (version 1, not tuned):** on 15-minute bars, buy 1 lot when a bar closes above the high of
  the 20 bars before it, and sell 1 lot when it closes below their low. The opposite signal reverses
  the position.
- **No stop-loss and no loss limit.** Every position is closed 10 minutes before MCX closes.
- **Fills:** buys at the live ask and sells at the live bid. Without a quote from the last minute it
  does not trade.
- **Charges:** brokerage, exchange, CTT, SEBI, stamp duty and GST are deducted, using the rates in
  `crudehouse/paper.py`.
- **Contract:** the nearest one, changing to the next when 2 days or fewer are left to expiry.
- Every finished bar is stored in the `decisions` table with the reason, even when nothing is done.

## The research agent

It runs at 00:20 IST after each trading day, and once when you install or update.

1. **Search:** it replays 96 rules on up to 60 past days: breakouts, reversals and average crosses,
   on bars of 5 to 60 minutes, trading all day or only from 17:00. It picks the best of each kind.
2. **Exam:** those rules are then compared with the current one on 10 days that were not used to
   pick them. The first exam uses the last 10 stored days; later ones wait for 10 new days.
3. **Verdict:** a new rule goes live on paper only if it made a profit and was steadily ahead of the
   current one. Otherwise the current rule stays and the search starts again.

Passing makes a rule more likely to be good, not certain: 10 days is a short test, and luck still
passes sometimes. Days when the contract traded in fewer than 70% of the minutes are left out.

Replay fills at the next minute's open, one tick worse. Treat replays of older days with care: a
contract trades thinly until it is the nearest one, and real fills would have been worse.

## Develop

```bash
pip install -e '.[dev]' && ruff check . && pytest
```
