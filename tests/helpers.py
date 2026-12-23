"""Builders for Upstox-shaped test data: feed messages, instrument master, candles."""

from __future__ import annotations

import gzip
import json
import struct
from datetime import UTC, datetime, timedelta
from typing import Any


# ---- protobuf wire encoding (the inverse of crudehouse.upstox.protobuf)
def _varint(n: int) -> bytes:
    n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def f_varint(num: int, v: int) -> bytes:
    return _varint(num << 3) + _varint(v)


def f_double(num: int, v: float) -> bytes:
    return _varint(num << 3 | 1) + struct.pack("<d", v)


def f_bytes(num: int, b: bytes) -> bytes:
    return _varint(num << 3 | 2) + _varint(len(b)) + b


def ltpc(ltp: float, ltt_ms: int, ltq: int = 1, cp: float = 0.0) -> bytes:
    return f_double(1, ltp) + f_varint(2, ltt_ms) + f_varint(3, ltq) + f_double(4, cp)


def market_ff(ltp: float, ltt_ms: int, vtt: int, oi: float) -> bytes:
    return f_bytes(1, ltpc(ltp, ltt_ms)) + f_varint(6, vtt) + f_double(7, oi)


def feed_entry(key: str, ltp: float, ltt_ms: int, vtt: int, oi: float) -> bytes:
    feed = f_bytes(2, f_bytes(1, market_ff(ltp, ltt_ms, vtt, oi)))  # Feed.fullFeed.marketFF
    return f_bytes(2, f_bytes(1, key.encode()) + f_bytes(2, feed))  # FeedResponse.feeds entry


def feed_response(
    entries: list[bytes],
    *,
    type_: int = 1,
    current_ts_ms: int = 0,
    segments: dict[str, int] | None = None,
) -> bytes:
    out = f_varint(1, type_) + b"".join(entries)
    if current_ts_ms:
        out += f_varint(3, current_ts_ms)
    if segments:
        info = b"".join(
            f_bytes(1, f_bytes(1, k.encode()) + f_varint(2, v)) for k, v in segments.items()
        )
        out += f_bytes(4, info)
    return out


# ---- instrument master
def ms(d: datetime) -> int:
    return int(d.timestamp() * 1000)


def fut_record(
    key: str, segment: str, underlying: str, expiry: datetime, **extra: Any
) -> dict[str, Any]:
    return {
        "segment": segment,
        "name": underlying,
        "exchange": segment.split("_")[0],
        "expiry": ms(expiry),
        "instrument_type": "FUT",
        "underlying_symbol": underlying,
        "instrument_key": key,
        "lot_size": 75,
        "tick_size": 5.0,
        "underlying_type": "INDEX",
        "trading_symbol": f"{underlying} FUT {expiry:%d %b %y}".upper(),
        **extra,
    }


def master_gz(records: list[dict[str, Any]]) -> bytes:
    return gzip.compress(json.dumps(records).encode())


def ist_end_of_day(d: datetime) -> datetime:
    """23:59:59 IST on the given date (how MCX/NSE expiries appear in the master)."""
    ist = timedelta(hours=5, minutes=30)
    return datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=UTC) - ist


def candle_row(
    start: datetime, o: float, h: float, low: float, c: float, v: int, oi: float
) -> list[Any]:
    ist = start.astimezone(UTC) + timedelta(hours=5, minutes=30)
    return [ist.strftime("%Y-%m-%dT%H:%M:%S") + "+05:30", o, h, low, c, v, oi]
