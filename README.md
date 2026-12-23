# CrudeoilHouse

MCX crude oil paper trading hub on free Upstox data. **Paper only: there is no order code.**
The plan is in [docs/PLAN.md](docs/PLAN.md). Step 1, the data, is built.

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

4. If all is good, start recording now and on every boot:

   ```bash
   ./deploy/install.sh
   ```

## Commands

| Command | What it does |
| --- | --- |
| `crudehouse check` | Tries the contract list, history, today's candles and the live feed |
| `crudehouse backfill` | Downloads all available 1-minute history; a rerun continues where it stopped |
| `crudehouse record` | Records until stopped, including a daily history top-up (what the service runs) |
| `crudehouse status` | Shows what is stored and whether anything has a problem |

Logs: `journalctl -u crudehouse-recorder -f`. Data is in `var/market.db`; back up that file, because
expired contracts and past quotes cannot be downloaded again.

## Develop

```bash
pip install -e '.[dev]' && ruff check . && pytest
```
