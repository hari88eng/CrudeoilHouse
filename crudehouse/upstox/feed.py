"""Live prices over the Upstox V3 websocket."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable

import websockets

from crudehouse.upstox.protobuf import DecodeError, FeedMessage, decode_feed_response
from crudehouse.upstox.rest import TokenRejected, UpstoxClient, UpstoxError


async def messages(client: UpstoxClient, keys: list[str]) -> AsyncIterator[FeedMessage]:
    """One connection: subscribe, then yield messages until Upstox closes it."""
    async with websockets.connect(await client.feed_url(), max_size=4 * 1024 * 1024) as ws:
        frame = {
            "guid": uuid.uuid4().hex[:20],
            "method": "sub",
            "data": {"mode": "full", "instrumentKeys": keys},
        }
        await ws.send(json.dumps(frame).encode())  # Upstox requires a binary frame
        async for raw in ws:
            if isinstance(raw, bytes):
                yield decode_feed_response(raw)


async def run_feed(
    client: UpstoxClient,
    keys: list[str],
    on_message: Callable[[FeedMessage], None],
    on_state: Callable[[str], None],
) -> None:
    """Stay connected until cancelled, waiting longer after each failure in a row."""
    wait = 1
    while True:
        reason = "closed by Upstox"
        try:
            on_state("connecting")
            async for message in messages(client, keys):
                if wait:
                    on_state("connected")
                    wait = 0
                on_message(message)
        except TokenRejected as exc:
            reason, wait = str(exc), 60
        except (UpstoxError, DecodeError) as exc:
            reason = str(exc)
        except (websockets.WebSocketException, OSError) as exc:
            reason = type(exc).__name__
        wait = min(max(wait, 1) * 2, 60)
        on_state(f"disconnected: {reason}")
        await asyncio.sleep(wait)
