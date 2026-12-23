"""The few read-only Upstox calls this project needs. Nothing here can place an order."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from urllib.parse import quote

import httpx

from crudehouse.config import Settings
from crudehouse.upstox.instruments import unpack_master


class UpstoxError(Exception):
    """A failure that is safe to print: it never contains the token."""


class TokenRejected(UpstoxError):
    pass


@dataclass(frozen=True)
class Candle:
    ts: int  # start of the candle, epoch seconds UTC
    open: float
    high: float
    low: float
    close: float
    volume: int
    oi: float | None


def parse_candles(rows: Any) -> list[Candle]:
    """Upstox rows [time, open, high, low, close, volume, open interest], oldest first."""
    out = []
    for row in rows or []:
        try:
            start = datetime.fromisoformat(str(row[0]))
            if start.tzinfo is None:
                raise ValueError("time without a zone")
            oi = float(row[6]) if len(row) > 6 and row[6] is not None else None
            prices = [float(v) for v in row[1:5]]
            out.append(Candle(int(start.timestamp()), *prices, int(row[5]), oi))
        except (TypeError, ValueError, IndexError) as exc:
            raise UpstoxError(f"Upstox sent a candle this program cannot read: {exc}") from None
    return sorted(out, key=lambda c: c.ts)


def _reason(response: httpx.Response) -> str:
    try:
        error = response.json()["errors"][0]
        code = error.get("errorCode") or error.get("error_code") or ""
        return f"HTTP {response.status_code} {code} {str(error.get('message', ''))[:160]}".strip()
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return f"HTTP {response.status_code}"


class UpstoxClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._s = settings
        self._http = httpx.AsyncClient(timeout=30, transport=transport)

    async def close(self) -> None:
        await self._http.aclose()

    async def _send(self, url: str, headers: dict[str, str]) -> httpx.Response:
        for attempt in range(4):
            try:
                response = await self._http.get(url, headers=headers)
            except httpx.HTTPError as exc:
                if attempt == 3:
                    raise UpstoxError(f"could not reach Upstox: {type(exc).__name__}") from None
            else:
                if response.status_code != 429 and response.status_code < 500 or attempt == 3:
                    return response
            await asyncio.sleep(2**attempt)
        raise AssertionError("unreachable")

    async def _get(self, path: str) -> Any:
        if not self._s.token:
            raise TokenRejected("UPSTOX_ANALYTICS_TOKEN is not set in .env")
        response = await self._send(
            self._s.api_url + path,
            {"Accept": "application/json", "Authorization": f"Bearer {self._s.token}"},
        )
        if response.status_code == 401:
            raise TokenRejected("Upstox rejected the token (HTTP 401). Create a new one.")
        if response.status_code != 200:
            raise UpstoxError(_reason(response))
        try:
            return response.json()["data"]
        except (ValueError, KeyError, TypeError):
            raise UpstoxError("Upstox sent an answer without data") from None

    async def mcx_master(self) -> list[dict[str, Any]]:
        """Public file, refreshed by Upstox around 6 AM IST. Needs no token."""
        response = await self._send(f"{self._s.assets_url}/MCX.json.gz", {})
        if response.status_code != 200:
            raise UpstoxError(f"contract list download failed: HTTP {response.status_code}")
        try:
            return unpack_master(response.content)
        except (OSError, EOFError, ValueError) as exc:
            raise UpstoxError(f"contract list is unreadable: {exc}") from None

    async def _candles(self, path: str) -> list[Candle]:
        data = await self._get(path)
        if not isinstance(data, dict) or "candles" not in data:
            raise UpstoxError("Upstox sent an answer without candles")
        return parse_candles(data["candles"])

    async def history(self, key: str, start: date, end: date) -> list[Candle]:
        """1-minute candles, both dates included. Upstox allows at most one month per call."""
        return await self._candles(
            f"/v3/historical-candle/{quote(key, safe='')}/minutes/1/{end}/{start}"
        )

    async def intraday(self, key: str) -> list[Candle]:
        """Today's 1-minute candles. The last one can still be forming."""
        return await self._candles(
            f"/v3/historical-candle/intraday/{quote(key, safe='')}/minutes/1"
        )

    async def feed_url(self) -> str:
        """Single-use websocket address."""
        data = await self._get("/v3/feed/market-data-feed/authorize")
        url = data.get("authorized_redirect_uri") if isinstance(data, dict) else None
        if not isinstance(url, str) or not url.startswith("wss://"):
            raise UpstoxError("Upstox did not return a live feed address")
        return url
