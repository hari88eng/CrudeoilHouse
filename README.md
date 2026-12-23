# CrudeoilHouse

MCX crude oil paper trading hub on free Upstox data. **Paper only: there is no order code.**
The plan is in [docs/PLAN.md](docs/PLAN.md). The data, the trading agent and the dashboard are built. The research agent is next.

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
The page is read-only but has no login, so do not expose it to the internet.

### Open it from anywhere with ngrok

```bash
./deploy/install-ngrok.sh your-name.ngrok-free.dev
```

This needs `ngrok` installed with your authtoken saved. It installs a service that starts on boot,
and prints the user name and password for the page. To change the password, delete
`var/ngrok-policy.yml` and run it again. To take the page offline:
`sudo systemctl disable --now crudehouse-ngrok`.

- The free plan has one address. The script stops if TradingSystem's tunnel is already using it.
  If CrudeResearchDesk is running, stop its tunnel too: `docker stop crude-ngrok`.
- The free plan allows 20,000 requests a month. Through ngrok the page updates every 30 seconds and
  pauses in a hidden tab, so that is about 160 hours of watching.
- Keep the password private: Upstox's terms restrict sharing its market data.

## Commands

| Command | What it does |
| --- | --- |
| `crudehouse check` | Tries the contract list, history, today's candles and the live feed |
| `crudehouse backfill` | Downloads all available 1-minute history; a rerun continues where it stopped |
| `crudehouse record` | Records and paper trades until stopped (what the service runs) |
| `crudehouse status` | Shows what is stored and whether anything has a problem, and what the agent is doing |
| `crudehouse trades` | Lists every paper trade with its reasons, and the total result |
| `crudehouse replay --days 30` | Shows what the current rule would have done on stored prices |
| `crudehouse dashboard` | Serves the dashboard (its own service runs this) |

Logs: `journalctl -u crudehouse-recorder -u crudehouse-dashboard -f`. Data is in `var/market.db`; back up that file, because
expired contracts and past quotes cannot be downloaded again.

To update: `git pull && ./deploy/install.sh`.

## The trading agent

- **Rule (version 1, not tuned):** on 15-minute bars, buy 1 lot when a bar closes above the high of
  the 20 bars before it, and sell 1 lot when it closes below their low. The opposite signal reverses
  the position.
- **No stop-loss and no loss limit.** Every position is closed 10 minutes before MCX closes.
- **Fills:** buys at the live ask and sells at the live bid. Without a quote from the last minute it
  does not trade.
- **Charges:** brokerage, exchange, CTT, SEBI, stamp duty and GST are deducted, using the rates in
  `crudehouse/paper.py`.
- **Contract:** the nearest one, changing to the next when 2 days or fewer are left to expiry.
- Every finished bar is stored in the `decisions` table with the reason, even when nothing is done.

Replay fills at the next minute's open, one tick worse. Treat replays of older days with care: a
contract trades thinly until it is the nearest one, and real fills would have been worse.

## Develop

```bash
pip install -e '.[dev]' && ruff check . && pytest
```
