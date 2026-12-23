"""Decoder for the Upstox Market Data Feed V3 messages.

A small wire-format reader instead of generated code: the feed only needs a few
fields. Field numbers were checked against the official ``MarketDataFeedV3.proto``
(as shipped in Upstox's own Python SDK), message ``FeedResponse``:

    FeedResponse: type=1 (enum) feeds=2 (map<string, Feed>) currentTs=3 marketInfo=4
    Feed:         ltpc=1 fullFeed=2 firstLevelWithGreeks=3
    FullFeed:     marketFF=1 indexFF=2
    MarketFullFeed: ltpc=1 marketLevel=2 marketOHLC=4 atp=5 vtt=6 oi=7
    MarketLevel:  bidAskQuote=1 (repeated Quote);  Quote: bidQ=1 bidP=2 askQ=3 askP=4
    IndexFullFeed:  ltpc=1 marketOHLC=2
    FirstLevelWithGreeks: ltpc=1 vtt=4 oi=5
    LTPC:         ltp=1 (double) ltt=2 ltq=3 cp=4 (double)
    MarketInfo:   segmentStatus=1 (map<string, MarketStatus enum>)

Unknown fields are skipped, so new fields added by Upstox do not break decoding.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

TYPE_INITIAL, TYPE_LIVE, TYPE_MARKET_INFO = 0, 1, 2
MARKET_STATUS = {
    0: "PRE_OPEN_START",
    1: "PRE_OPEN_END",
    2: "NORMAL_OPEN",
    3: "NORMAL_CLOSE",
    4: "CLOSING_START",
    5: "CLOSING_END",
}


class DecodeError(Exception):
    pass


@dataclass
class Tick:
    ltp: float | None = None
    ltt_ms: int | None = None
    ltq: int | None = None
    close_price: float | None = None
    vtt: int | None = None  # volume traded today (cumulative)
    oi: float | None = None
    # Order book, best price first: (price, quantity). Empty when the feed has none.
    bids: tuple[tuple[float, int], ...] = ()
    asks: tuple[tuple[float, int], ...] = ()


@dataclass
class FeedMessage:
    type: int = TYPE_LIVE
    ticks: dict[str, Tick] = field(default_factory=dict)
    current_ts_ms: int | None = None
    segment_status: dict[str, str] = field(default_factory=dict)


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if pos >= len(buf):
            raise DecodeError("truncated varint")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
        if shift > 70:
            raise DecodeError("varint too long")


def _signed(v: int) -> int:
    return v - (1 << 64) if v >= 1 << 63 else v


def _fields(buf: bytes):  # type: ignore[no-untyped-def]
    """Yield (field_number, wire_type, value). Value is int, bytes (len-delimited) or raw bytes."""
    pos = 0
    n = len(buf)
    while pos < n:
        key, pos = _varint(buf, pos)
        num, wire = key >> 3, key & 7
        if wire == 0:
            val, pos = _varint(buf, pos)
            yield num, wire, val
        elif wire == 1:
            if pos + 8 > n:
                raise DecodeError("truncated fixed64")
            yield num, wire, buf[pos : pos + 8]
            pos += 8
        elif wire == 2:
            ln, pos = _varint(buf, pos)
            if pos + ln > n:
                raise DecodeError("truncated length-delimited field")
            yield num, wire, buf[pos : pos + ln]
            pos += ln
        elif wire == 5:
            if pos + 4 > n:
                raise DecodeError("truncated fixed32")
            yield num, wire, buf[pos : pos + 4]
            pos += 4
        else:
            raise DecodeError(f"unsupported wire type {wire}")


def _double(raw: bytes) -> float:
    return float(struct.unpack("<d", raw)[0])


def _ltpc(buf: bytes, tick: Tick) -> None:
    for num, wire, val in _fields(buf):
        if num == 1 and wire == 1:
            tick.ltp = _double(val)
        elif num == 2 and wire == 0:
            tick.ltt_ms = _signed(val)
        elif num == 3 and wire == 0:
            tick.ltq = _signed(val)
        elif num == 4 and wire == 1:
            tick.close_price = _double(val)


def _market_level(buf: bytes, tick: Tick) -> None:
    bids: list[tuple[float, int]] = []
    asks: list[tuple[float, int]] = []
    for num, wire, val in _fields(buf):
        if num != 1 or wire != 2:
            continue
        bid_q = bid_p = ask_q = ask_p = 0.0
        for n2, w2, v2 in _fields(val):
            if n2 == 1 and w2 == 0:
                bid_q = float(_signed(v2))
            elif n2 == 2 and w2 == 1:
                bid_p = _double(v2)
            elif n2 == 3 and w2 == 0:
                ask_q = float(_signed(v2))
            elif n2 == 4 and w2 == 1:
                ask_p = _double(v2)
        if bid_p > 0 and bid_q > 0:
            bids.append((bid_p, int(bid_q)))
        if ask_p > 0 and ask_q > 0:
            asks.append((ask_p, int(ask_q)))
    tick.bids, tick.asks = tuple(bids), tuple(asks)


def _market_ff(buf: bytes, tick: Tick) -> None:
    for num, wire, val in _fields(buf):
        if num == 1 and wire == 2:
            _ltpc(val, tick)
        elif num == 2 and wire == 2:
            _market_level(val, tick)
        elif num == 6 and wire == 0:
            tick.vtt = _signed(val)
        elif num == 7 and wire == 1:
            tick.oi = _double(val)


def _index_ff(buf: bytes, tick: Tick) -> None:
    for num, wire, val in _fields(buf):
        if num == 1 and wire == 2:
            _ltpc(val, tick)


def _first_level(buf: bytes, tick: Tick) -> None:
    for num, wire, val in _fields(buf):
        if num == 1 and wire == 2:
            _ltpc(val, tick)
        elif num == 4 and wire == 0:
            tick.vtt = _signed(val)
        elif num == 5 and wire == 1:
            tick.oi = _double(val)


def _feed(buf: bytes) -> Tick:
    tick = Tick()
    for num, wire, val in _fields(buf):
        if wire != 2:
            continue
        if num == 1:
            _ltpc(val, tick)
        elif num == 2:  # FullFeed
            for n2, w2, v2 in _fields(val):
                if w2 != 2:
                    continue
                if n2 == 1:
                    _market_ff(v2, tick)
                elif n2 == 2:
                    _index_ff(v2, tick)
        elif num == 3:
            _first_level(val, tick)
    return tick


def _map_entry(buf: bytes) -> tuple[str, bytes | int]:
    key = ""
    value: bytes | int = b""
    for num, wire, val in _fields(buf):
        if num == 1 and wire == 2:
            key = val.decode("utf-8", "replace")
        elif num == 2:
            value = val
    return key, value


def decode_feed_response(data: bytes) -> FeedMessage:
    msg = FeedMessage()
    try:
        for num, wire, val in _fields(data):
            if num == 1 and wire == 0:
                msg.type = int(val)
            elif num == 2 and wire == 2:
                key, value = _map_entry(val)
                if key and isinstance(value, bytes):
                    msg.ticks[key] = _feed(value)
            elif num == 3 and wire == 0:
                msg.current_ts_ms = _signed(val)
            elif num == 4 and wire == 2:  # MarketInfo
                for n2, w2, v2 in _fields(val):
                    if n2 == 1 and w2 == 2:
                        key, value = _map_entry(v2)
                        if isinstance(value, int):
                            msg.segment_status[key] = MARKET_STATUS.get(value, str(value))
    except (DecodeError, struct.error, UnicodeDecodeError) as exc:
        raise DecodeError(str(exc)) from None
    return msg
