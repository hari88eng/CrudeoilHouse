"""The trading rule. Live paper trading and replay both use exactly this code."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass

from crudehouse.upstox.rest import Candle

IST_OFFSET_S = 19800  # bars line up with the Indian clock, so an hourly bar starts at 9:00


@dataclass(frozen=True)
class Params:
    """Breakout rule: how long a bar is, and how many earlier bars it must break."""

    bar_minutes: int = 15
    lookback: int = 20

    def __post_init__(self) -> None:
        if self.bar_minutes < 1 or self.lookback < 2:
            raise ValueError("bar_minutes must be at least 1 and lookback at least 2")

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


def decide(bars: Sequence[Candle], params: Params) -> Decision:
    """Judge the last bar, which must be finished, against the ``lookback`` bars before it."""
    if len(bars) <= params.lookback:
        return Decision(None, f"Waiting for {params.lookback + 1} bars; there are {len(bars)}.")
    before = bars[-params.lookback - 1 : -1]
    high, low, close = max(b.high for b in before), min(b.low for b in before), bars[-1].close
    if close > high:
        return Decision(1, f"Close {close:g} is above the {params.lookback}-bar high {high:g}.")
    if close < low:
        return Decision(-1, f"Close {close:g} is below the {params.lookback}-bar low {low:g}.")
    return Decision(None, f"Close {close:g} is inside the range {low:g} to {high:g}.")
