from __future__ import annotations

import pytest

from crudehouse.upstox.protobuf import DecodeError, decode_feed_response
from tests.helpers import f_bytes, f_varint, feed_entry, feed_response

T0 = 1_763_000_000_000


def test_decodes_a_full_feed_tick() -> None:
    data = feed_response(
        [feed_entry("NSE_FO|10", 25123.5, T0, 1234567, 98765.0)], current_ts_ms=T0 + 5
    )
    msg = decode_feed_response(data)
    tick = msg.ticks["NSE_FO|10"]
    assert tick.ltp == 25123.5
    assert tick.ltt_ms == T0
    assert tick.vtt == 1234567
    assert tick.oi == 98765.0
    assert msg.current_ts_ms == T0 + 5


def test_decodes_market_status() -> None:
    data = feed_response([], type_=2, segments={"NSE_FO": 2, "MCX_FO": 3})
    msg = decode_feed_response(data)
    assert msg.type == 2
    assert msg.segment_status == {"NSE_FO": "NORMAL_OPEN", "MCX_FO": "NORMAL_CLOSE"}


def test_several_instruments_in_one_message() -> None:
    data = feed_response([feed_entry("A", 1.5, T0, 10, 1.0), feed_entry("B", 2.5, T0, 20, 2.0)])
    assert set(decode_feed_response(data).ticks) == {"A", "B"}


def test_unknown_fields_are_skipped() -> None:
    data = feed_response([feed_entry("A", 1.5, T0, 10, 1.0)]) + f_varint(99, 7) + f_bytes(98, b"zz")
    assert decode_feed_response(data).ticks["A"].ltp == 1.5


def test_truncated_data_raises_a_clear_error() -> None:
    data = feed_response([feed_entry("A", 1.5, T0, 10, 1.0)])
    with pytest.raises(DecodeError):
        decode_feed_response(data[:-5])


def test_empty_message_is_fine() -> None:
    assert decode_feed_response(b"").ticks == {}
