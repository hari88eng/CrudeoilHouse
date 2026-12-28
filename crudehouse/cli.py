"""Command line for the recorder, the agents, the research and the dashboard."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from datetime import date, datetime, timedelta

from crudehouse.config import IST, Settings, load_settings
from crudehouse.dashboard import serve
from crudehouse.history import backfill, refresh_contracts
from crudehouse.paper import Trade, summarize
from crudehouse.recorder import Recorder
from crudehouse.replay import replay
from crudehouse.research import compare, research
from crudehouse.share import share
from crudehouse.store import Store
from crudehouse.upstox.feed import messages
from crudehouse.upstox.rest import UpstoxClient, UpstoxError

COMMANDS = "check backfill record status trades replay compare research dashboard share".split()


def _ist(ts: float | None) -> str:
    return datetime.fromtimestamp(ts, IST).strftime("%d %b %Y %H:%M") if ts else "-"


def _today() -> date:
    return datetime.now(IST).date()


async def _first_quote(client: UpstoxClient, key: str) -> float:
    async for m in messages(client, [key]):
        if key in m.ticks and m.ticks[key].ltp is not None:
            return m.ticks[key].ltp
    raise UpstoxError("the feed closed before sending a price")


async def check(s: Settings, client: UpstoxClient, store: Store) -> int:
    """Try each kind of data once, so a problem is found before recording starts."""
    try:
        contracts = await refresh_contracts(client, store, s.symbol, _today())
    except UpstoxError as exc:
        print(f"FAIL  contract list: {exc}")
        return 1
    front = contracts[0]
    print(
        f"OK    contract list: {len(contracts)} {s.symbol} futures, nearest {front.trading_symbol}"
    )
    failed = 0
    try:
        rows = await client.history(front.key, _today() - timedelta(days=7), _today())
        if not rows:
            raise UpstoxError("no candles for the last 7 days")
        print(f"OK    history: {len(rows)} candles in the last 7 days, newest {_ist(rows[-1].ts)}")
    except UpstoxError as exc:
        failed += 1
        print(f"FAIL  history: {exc}")
    try:
        rows = await client.intraday(front.key)
        newest = f"newest {_ist(rows[-1].ts)}" if rows else "normal before the market opens"
        print(f"OK    today: {len(rows)} candles, {newest}")
    except UpstoxError as exc:
        failed += 1
        print(f"FAIL  today: {exc}")
    try:
        price = await asyncio.wait_for(_first_quote(client, front.key), 20)
        print(f"OK    live feed: last price {price}")
    except Exception as exc:  # any failure here is a result to show, not a crash
        failed += 1
        print(f"FAIL  live feed: {str(exc) or type(exc).__name__}")
    print("All good." if not failed else f"{failed} check(s) failed.")
    return 1 if failed else 0


async def _backfill(s: Settings, client: UpstoxClient, store: Store) -> int:
    contracts = await refresh_contracts(client, store, s.symbol, _today())
    problems = await backfill(client, store, contracts, _today())
    for p in problems:
        print(f"PROBLEM  {p}")
    return 1 if problems else 0


def status(store: Store) -> int:
    for r in store.summary():
        print(
            f"{r['trading_symbol']:<28} {r['candles']:>8} candles  {_ist(r['first'])} to"
            f" {_ist(r['last'])}  {r['quotes']} quote minutes"
        )
    for r in store.states():
        print(f"{r['name']}: {r['value']} ({_ist(r['at'])})")
    return 0


def show_trades(trades: list[Trade]) -> int:
    for t in trades:
        side = "LONG " if t.side > 0 else "SHORT"
        result = f"{t.exit_price:g}  net Rs {t.net():,.0f}" if t.exit_price is not None else "open"
        print(
            f"{_ist(t.entry_ts)} to {_ist(t.exit_ts)}  {t.symbol}  {side}"
            f" {t.entry_price:g} -> {result}\n    in:  {t.entry_reason}"
        )
        if t.exit_reason:
            print(f"    out: {t.exit_reason}")
    s = summarize(trades)
    print(
        f"{s.trades} closed trades, {s.wins} winners, net Rs {s.net:,.0f} after Rs {s.costs:,.0f}"
        f" charges, worst drawdown Rs {s.worst_drawdown:,.0f}"
    )
    return 0


def show_replay(s: Settings, store: Store, days: int) -> int:
    version, params = store.active_strategy()
    first = _today() - timedelta(days=days)
    contracts = store.contracts(s.symbol, first)
    print(f"Replaying strategy version {version} {params.to_json()} since {first}")
    return show_trades(replay(store, contracts, params, first, _today()))


async def _run(command: str, s: Settings, store: Store) -> int:
    client = UpstoxClient(s)
    try:
        if command == "check":
            return await check(s, client, store)
        if command == "backfill":
            return await _backfill(s, client, store)
        await Recorder(s, store, client, time.time).run()
        return 0
    finally:
        await client.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="crudehouse", description=__doc__)
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--days", type=int, default=30, help="how far back to replay")
    args = parser.parse_args()
    command = args.command
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    s = load_settings()
    if command == "dashboard":
        try:
            sys.exit(serve(s))
        except KeyboardInterrupt:
            sys.exit(130)
    store = Store(s.db_path)
    if command == "status":
        sys.exit(status(store))
    if command == "trades":
        sys.exit(show_trades([t for _, t in store.trades()]))
    if command == "research":
        try:
            lines = research(store, s.symbol, time.time())
        except Exception as exc:  # show it on the dashboard as well as in the log
            store.set_state("research agent", f"problem: {type(exc).__name__}: {exc}", time.time())
            raise
        print("\n".join(lines))
        sys.exit(0)
    if command == "compare":
        print("\n".join(compare(store, s.symbol, time.time())))
        sys.exit(0)
    if command == "share":
        print(f"{share(s.db_path, s.share_path)} new rows in {s.share_path}")
        sys.exit(0)
    if command == "replay":
        sys.exit(show_replay(s, store, args.days))
    try:
        sys.exit(asyncio.run(_run(command, s, store)))
    except UpstoxError as exc:
        sys.exit(f"Failed: {exc}")
    except KeyboardInterrupt:
        sys.exit(130)
