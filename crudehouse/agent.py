"""The live trading agent. It paper trades one lot, and it cannot place a real order."""

from __future__ import annotations

from datetime import timedelta

from crudehouse import session
from crudehouse.config import Settings
from crudehouse.paper import TICK, Trade
from crudehouse.replay import contract_for
from crudehouse.store import Store
from crudehouse.strategy import build_bars, decide
from crudehouse.upstox.instruments import Contract

FRESH_QUOTE_S = 60
LATE_CANDLE_S = 60  # how long to wait for a bar's last minute to arrive
ACT_WITHIN_S = 180  # an older signal is skipped, for example after a restart


class TradingAgent:
    def __init__(self, settings: Settings, store: Store):
        self.s, self.store = settings, store

    def _price(self, key: str, side: int, now: float) -> float | None:
        """Buy at the ask, sell at the bid. Without a recent quote there is no fill."""
        q = self.store.latest_quote(key)
        if q is None or not 0 <= now - q["received"] <= FRESH_QUOTE_S:
            return None
        price = q["ask"] if side > 0 else q["bid"]
        if price is None and q["ltp"] is not None:
            price = q["ltp"] + side * TICK
        return price

    def _exit(self, trade_id: int, trade: Trade, now: float, reason: str) -> str:
        price = self._price(trade.key, -trade.side, now)
        if price is None:
            return "Wants to close the position but has no fresh price."
        self.store.close_trade(trade_id, trade.close(int(now), price, reason))
        return f"Closed the position at {price:g}. {reason}"

    def _close_leftover(self, trade_id: int, trade: Trade, now: float) -> str:
        """The program was off at the close. An expired contract has no quote to wait for."""
        reason = "Left open from an earlier day."
        listed = self.store.contracts(self.s.symbol, session.day_of(now))
        if trade.key in {c.key for c in listed}:
            return self._exit(trade_id, trade, now, reason)
        last = self.store.candles(trade.key, trade.entry_ts // 60 * 60)
        price = last[-1].close if last else trade.entry_price
        reason += " The contract has expired, so its last known price is used."
        self.store.close_trade(trade_id, trade.close(int(now), price, reason))
        return reason

    def step(self, now: float) -> str:
        """Called after each candle download. Returns what the agent is doing, in words."""
        day = session.day_of(now)
        current = self.store.open_trade()
        if current and session.day_of(current[1].entry_ts) != day:
            return self._close_leftover(*current, now)
        if now >= session.flat_from(day):
            if current:
                return self._exit(*current, now, "End of the trading day.")
            return "Finished for the day."
        if now < session.opens_at(day):
            return "Waiting for the market to open."
        contract = contract_for(self.store.contracts(self.s.symbol, day), day)
        if contract is None:
            return "No contract to trade."
        return self._trade(contract, current, now)

    def _trade(self, contract: Contract, current: tuple[int, Trade] | None, now: float) -> str:
        version, params = self.store.active_strategy()
        # Enough days to fill the lookback across weekends, holidays and quiet hours.
        days = 10 + params.lookback * params.bar_minutes // 300
        since = int(now - timedelta(days=days).total_seconds())
        candles = [c for c in self.store.candles(contract.key, since) if c.ts + 60 <= now]
        bars = [b for b in build_bars(candles, params) if b.ts + params.bar_s <= now]
        if not bars:
            return "Waiting for price history."
        end = bars[-1].ts + params.bar_s
        if now - end > ACT_WITHIN_S:
            return f"Waiting for the next {params.bar_minutes}-minute bar."
        last_minute = max(c.ts for c in candles if c.ts < end)
        if last_minute + 60 < end and now - end < LATE_CANDLE_S:
            return "Waiting for the last minute of the bar."
        if self.store.has_decision(contract.key, bars[-1].ts):
            return self.store.last_decision()["reason"]

        d = decide(bars, params)
        side = current[1].side if current else 0
        action = "hold"
        if d.target and d.target != side:
            price = self._price(contract.key, d.target, now)
            if price is None:
                return f"{d.reason} Wants to trade but has no fresh price."
            action = "buy" if d.target > 0 else "sell"
            opened = Trade(
                contract.key, contract.trading_symbol, d.target, int(now), price, d.reason
            )
            closed = (current[0], current[1].close(int(now), price, d.reason)) if current else None
            self.store.switch_trade(version, opened, closed)
        self.store.save_decision(
            int(now), contract.key, bars[-1].ts, bars[-1].close, version, action, d.reason
        )
        return d.reason
