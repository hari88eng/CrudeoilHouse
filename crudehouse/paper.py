"""Paper trades: size, simulated fills, charges and results. Money is in rupees."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace

LOTS = 1
BARRELS = 100 * LOTS  # one CRUDEOIL lot is 100 barrels
TICK = 1.0

# Charges per order, as used in TradingSystem and CrudeResearchDesk (checked November 2026).
BROKERAGE = 20.0
EXCHANGE = 0.000021  # both sides
CTT = 0.0001  # sell side
SEBI = 0.000001  # both sides
STAMP = 0.00002  # buy side
GST = 0.18  # on brokerage, exchange and SEBI fees


def charges(side: int, price: float) -> float:
    """Charges for one order; ``side`` is 1 for a buy and -1 for a sell."""
    turnover = price * BARRELS
    fees = BROKERAGE + turnover * (EXCHANGE + SEBI)
    return round(fees * (1 + GST) + turnover * (STAMP if side > 0 else CTT), 2)


@dataclass(frozen=True)
class Trade:
    key: str
    symbol: str
    side: int
    entry_ts: int
    entry_price: float
    entry_reason: str
    exit_ts: int | None = None
    exit_price: float | None = None
    exit_reason: str | None = None

    def close(self, ts: int, price: float, reason: str) -> Trade:
        return replace(self, exit_ts=ts, exit_price=price, exit_reason=reason)

    @property
    def costs(self) -> float:
        """Charges so far: the entry, plus the exit once closed."""
        total = charges(self.side, self.entry_price)
        if self.exit_price is not None:
            total += charges(-self.side, self.exit_price)
        return round(total, 2)

    def net(self, price: float | None = None) -> float:
        """Profit after charges, at the exit price or else at ``price``."""
        at = self.exit_price if self.exit_price is not None else price
        if at is None:
            raise ValueError("an open trade needs a price")
        return round((at - self.entry_price) * self.side * BARRELS - self.costs, 2)


@dataclass(frozen=True)
class Summary:
    trades: int
    wins: int
    net: float
    costs: float
    worst_drawdown: float  # largest fall of the running total, counted at each exit


def summarize(trades: Iterable[Trade]) -> Summary:
    closed = sorted((t for t in trades if t.exit_ts is not None), key=lambda t: t.exit_ts or 0)
    total = peak = worst = 0.0
    for t in closed:
        total += t.net()
        peak = max(peak, total)
        worst = max(worst, peak - total)
    return Summary(
        len(closed), sum(t.net() > 0 for t in closed), round(total, 2),
        round(sum(t.costs for t in closed), 2), round(worst, 2),
    )  # fmt: skip
