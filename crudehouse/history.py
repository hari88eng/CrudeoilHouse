"""Download the contract list and all the 1-minute history Upstox has for it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import date, timedelta

from crudehouse.store import Store
from crudehouse.upstox.instruments import Contract, known_symbols, parse_contracts
from crudehouse.upstox.rest import TokenRejected, UpstoxClient, UpstoxError

LOOKBACK_DAYS = 400  # longer than any listed crude contract has been trading
CHUNK_DAYS = 28  # Upstox allows one month of 1-minute candles per call
OVERLAP_DAYS = 3  # fetched again each time, to pick up late corrections
PAUSE_S = 0.25  # stays under 500 calls a minute


async def refresh_contracts(
    client: UpstoxClient, store: Store, symbol: str, today: date
) -> list[Contract]:
    records = await client.mcx_master()
    found = parse_contracts(records, symbol)
    if not found:
        raise UpstoxError(
            f"no {symbol} futures in the contract list; it has: {', '.join(known_symbols(records))}"
        )
    store.save_contracts(found)
    return store.contracts(symbol, today)


async def backfill(
    client: UpstoxClient,
    store: Store,
    contracts: list[Contract],
    today: date,
    log: Callable[[str], None] = print,
) -> list[str]:
    """Fill history up to yesterday. Returns the problems; a rerun continues where it stopped."""
    problems = []
    yesterday = today - timedelta(days=1)
    for c in contracts:
        done = store.history_through(c.key)
        start = (
            done - timedelta(days=OVERLAP_DAYS) if done else today - timedelta(days=LOOKBACK_DAYS)
        )
        saved = 0
        while start <= yesterday:
            end = min(start + timedelta(days=CHUNK_DAYS - 1), yesterday)
            try:
                candles = await client.history(c.key, start, end)
            except TokenRejected:
                raise
            except UpstoxError as exc:
                problems.append(f"{c.trading_symbol} from {start} to {end}: {exc}")
                break
            saved += store.save_candles(c.key, candles, history_through=end)
            start = end + timedelta(days=1)
            await asyncio.sleep(PAUSE_S)
        log(f"{c.trading_symbol}: {saved} candles saved")
    return problems
