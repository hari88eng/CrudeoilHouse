"""MCX contract list: which crude futures exist and when they expire."""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from crudehouse.config import IST


@dataclass(frozen=True)
class Contract:
    key: str
    trading_symbol: str
    symbol: str
    expiry: date  # IST calendar date
    lot_size: int | None
    underlying_key: str | None = None


def unpack_master(content: bytes) -> list[dict[str, Any]]:
    data = json.loads(gzip.decompress(content))
    if not isinstance(data, list):
        raise ValueError("the contract file has an unexpected layout")
    return data


def _futures(records: Iterable[Any]) -> list[dict[str, Any]]:
    return [
        r
        for r in records
        if isinstance(r, dict)
        and r.get("instrument_type") == "FUT"
        and r.get("segment") == "MCX_FO"
    ]


def parse_contracts(records: Iterable[Any], symbol: str) -> list[Contract]:
    """Futures of exactly ``symbol`` (CRUDEOIL never matches CRUDEOILM), nearest expiry first."""
    out = []
    for r in _futures(records):
        expiry, key = r.get("expiry"), r.get("instrument_key")
        if r.get("underlying_symbol") != symbol or not isinstance(key, str):
            continue
        if isinstance(expiry, bool) or not isinstance(expiry, int | float) or expiry <= 0:
            continue
        lot = r.get("lot_size")
        out.append(
            Contract(
                key=key,
                trading_symbol=str(r.get("trading_symbol") or key),
                symbol=symbol,
                expiry=datetime.fromtimestamp(expiry / 1000, tz=UTC).astimezone(IST).date(),
                lot_size=int(lot) if isinstance(lot, int | float) else None,
                underlying_key=r.get("underlying_key"),
            )
        )
    return sorted(out, key=lambda c: (c.expiry, c.key))


def known_symbols(records: Iterable[Any]) -> list[str]:
    return sorted({str(r.get("underlying_symbol")) for r in _futures(records)})
