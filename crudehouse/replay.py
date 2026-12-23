"""Run a rule over stored candles: what the agent would have done."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Sequence
from datetime import date, timedelta

from crudehouse import session
from crudehouse.paper import TICK, Trade
from crudehouse.store import Store
from crudehouse.strategy import Params, build_bars, decide
from crudehouse.upstox.instruments import Contract
from crudehouse.upstox.rest import Candle

ROLL_DAYS = 3  # stop trading a contract this many days before it expires
FILL_WITHIN_S = 180  # no trade if the market does not trade again this soon


def contract_for(contracts: Sequence[Contract], day: date) -> Contract | None:
    """The nearest contract that is not about to expire. ``contracts`` are nearest first."""
    return next((c for c in contracts if (c.expiry - day).days >= ROLL_DAYS), None)


def days_by_contract(contracts: Sequence[Contract], days: Iterable[date]) -> dict[str, set[date]]:
    """Which contract key is traded on which of the days."""
    out: dict[str, set[date]] = {}
    for day in days:
        c = contract_for(contracts, day)
        if c:
            out.setdefault(c.key, set()).add(day)
    return out


def replay_contract(
    contract: Contract, candles: list[Candle], params: Params, days: set[date]
) -> list[Trade]:
    """Trade one contract on ``days``. Earlier candles only warm the rule up.

    Orders fill at the open of the next traded minute, one tick worse. A position is always
    closed the same day, so a day never depends on the one before it.
    """
    trades: list[Trade] = []
    open_trade: Trade | None = None
    times = [c.ts for c in candles]
    bars = build_bars(candles, params)

    def fill(side: int, ts: int) -> tuple[int, float] | None:
        i = bisect_left(times, ts)
        if i == len(candles) or times[i] - ts > FILL_WITHIN_S:
            return None
        return times[i], candles[i].open + side * TICK

    def flatten(until: int) -> None:
        """Close at ``until``, or at the last trade before it if the market stopped early."""
        nonlocal open_trade
        if open_trade is None:
            return
        done = fill(-open_trade.side, until)
        if done is None:
            last = candles[bisect_left(times, until) - 1]
            done = last.ts + 60, last.close - open_trade.side * TICK
        trades.append(open_trade.close(*done, "End of the trading day."))
        open_trade = None

    for i, bar in enumerate(bars):
        day = session.day_of(bar.ts)
        if day not in days:
            continue
        end, flat = bar.ts + params.bar_s, session.flat_from(day)
        if end < flat:
            d = decide(bars[max(0, i - params.lookback) : i + 1], params)
            if d.target and (open_trade is None or open_trade.side != d.target):
                done = fill(d.target, end)
                if done and done[0] < flat:
                    if open_trade:
                        trades.append(open_trade.close(*done, d.reason))
                    open_trade = Trade(
                        contract.key, contract.trading_symbol, d.target, *done, d.reason
                    )
        if i + 1 == len(bars) or session.day_of(bars[i + 1].ts) != day:
            flatten(flat)
    return trades


def replay(
    store: Store, contracts: Sequence[Contract], params: Params, first: date, last: date
) -> list[Trade]:
    """Trade every stored day from ``first`` to ``last``, using the right contract each day."""
    span = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    by_key = days_by_contract(contracts, span)
    trades = []
    for c in contracts:
        if c.key in by_key:
            trades += replay_contract(c, store.candles(c.key), params, by_key[c.key])
    return sorted(trades, key=lambda t: t.entry_ts)
