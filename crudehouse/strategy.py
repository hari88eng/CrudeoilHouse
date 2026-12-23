"""The trading rule. Live paper trading and replay both use exactly this code."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass

from crudehouse.upstox.rest import Candle

IST_OFFSET_S = 19800  # bars line up with the Indian clock, so an hourly bar starts at 9:00


RULES = ("breakout", "reversal", "average", "candles")


@dataclass(frozen=True)
class Params:
    """One version of the trading rule.

    breakout: buy above the high of the last ``lookback`` bars, sell below their low.
    reversal: the opposite, betting that the price comes back into the range.
    average:  buy while the average of the last quarter of the bars is above the average of all
              ``lookback`` bars, sell while it is below.
    candles:  buy after ``lookback`` green bars in a row, sell after as many red ones.
    """

    bar_minutes: int = 15
    lookback: int = 20
    rule: str = "breakout"
    start_hour: int = 9  # IST; no decisions before this hour

    def __post_init__(self) -> None:
        if self.bar_minutes < 1 or self.lookback < 2:
            raise ValueError("bar_minutes must be at least 1 and lookback at least 2")
        if self.rule not in RULES or not 0 <= self.start_hour <= 23:
            raise ValueError("unknown rule or start hour")

    def describe(self) -> str:
        start = f", from {self.start_hour}:00" if self.start_hour > 9 else ""
        if self.rule == "candles":
            return f"{self.lookback} green or red candles in a row, {self.bar_minutes} min{start}"
        name = {"breakout": "Breakout", "reversal": "Reversal", "average": "Average cross"}
        return f"{name[self.rule]}, {self.lookback} bars of {self.bar_minutes} min{start}"

    @property
    def bar_s(self) -> int:
        return self.bar_minutes * 60

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> Params:
        return cls(**json.loads(text))


@dataclass(frozen=True)
class Decision:
    target: int | None  # 1 long, -1 short, None keep whatever is open
    reason: str


def build_bars(candles: Iterable[Candle], params: Params) -> list[Candle]:
    """Combine 1-minute candles, oldest first, into bars. Minutes without trades are absent."""
    out: list[Candle] = []
    for c in candles:
        start = (c.ts + IST_OFFSET_S) // params.bar_s * params.bar_s - IST_OFFSET_S
        if out and out[-1].ts == start:
            b = out[-1]
            out[-1] = Candle(
                start, b.open, max(b.high, c.high), min(b.low, c.low), c.close,
                b.volume + c.volume, c.oi,
            )  # fmt: skip
        else:
            out.append(Candle(start, c.open, c.high, c.low, c.close, c.volume, c.oi))
    return out


def levels(bars: Sequence[Candle], params: Params) -> tuple[float, float] | None:
    """The prices the next close is compared with: (buy, sell). Some rules have none."""
    if params.rule in ("average", "candles") or len(bars) < params.lookback:
        return None
    window = bars[-params.lookback :]
    high, low = max(b.high for b in window), min(b.low for b in window)
    return (high, low) if params.rule == "breakout" else (low, high)


def decide(bars: Sequence[Candle], params: Params) -> Decision:
    """Judge the last bar, which must be finished, against the bars before it."""
    if len(bars) <= params.lookback:
        return Decision(None, f"Waiting for {params.lookback + 1} bars; there are {len(bars)}.")
    hour = (bars[-1].ts + params.bar_s + IST_OFFSET_S) // 3600 % 24
    if hour < params.start_hour:
        return Decision(None, f"This rule starts at {params.start_hour}:00.")
    if params.rule == "average":
        closes = [b.close for b in bars[-params.lookback :]]
        quick = max(1, params.lookback // 4)
        fast, slow = sum(closes[-quick:]) / quick, sum(closes) / len(closes)
        side = 1 if fast > slow else -1 if fast < slow else None
        word = {1: "above", -1: "below", None: "equal to"}[side]
        return Decision(
            side, f"The {quick}-bar average {fast:.1f} is {word} the {len(closes)}-bar {slow:.1f}."
        )
    if params.rule == "candles":
        moves = [b.close - b.open for b in bars[-params.lookback :]]
        if all(m > 0 for m in moves):
            return Decision(1, f"The last {params.lookback} candles are green.")
        if all(m < 0 for m in moves):
            return Decision(-1, f"The last {params.lookback} candles are red.")
        return Decision(None, f"The last {params.lookback} candles are not all one color.")
    before, close = bars[-params.lookback - 1 : -1], bars[-1].close
    high, low = max(b.high for b in before), min(b.low for b in before)
    trend = 1 if params.rule == "breakout" else -1
    if close > high:
        return Decision(trend, f"Close {close:g} is above the {params.lookback}-bar high {high:g}.")
    if close < low:
        return Decision(-trend, f"Close {close:g} is below the {params.lookback}-bar low {low:g}.")
    return Decision(None, f"Close {close:g} is inside the range {low:g} to {high:g}.")
