"""Runs all day: live quotes, finished candles, the trading agent, and a daily history top-up."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from datetime import date, datetime
from datetime import time as clock

from crudehouse.agent import TradingAgent
from crudehouse.config import IST, Settings
from crudehouse.history import backfill, refresh_contracts
from crudehouse.store import Store
from crudehouse.upstox.feed import run_feed
from crudehouse.upstox.instruments import Contract
from crudehouse.upstox.protobuf import FeedMessage
from crudehouse.upstox.rest import UpstoxClient, UpstoxError

log = logging.getLogger("crudehouse.recorder")

LIVE_CONTRACTS = 2  # the current contract and the next, so a rollover has no gap
POLL_FROM, POLL_TO = clock(9, 0), clock(23, 58)  # IST; MCX crude closes 23:30 or 23:55
NEW_LIST_AT = clock(6, 30)  # Upstox publishes the day's contract list around 6 AM
RETRY_SETUP_S = 300


class Recorder:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        client: UpstoxClient,
        now: Callable[[], float] = time.time,
    ):
        self.s, self.store, self.client, self.now = settings, store, client, now
        self._last_write: dict[str, float] = {}
        self.agent = TradingAgent(settings, store)

    def _state(self, name: str, value: str) -> None:
        log.info("%s: %s", name, value)
        self.store.set_state(name, value, self.now())

    def on_message(self, message: FeedMessage) -> None:
        now = self.now()
        for key, t in message.ticks.items():
            if t.ltp is None or now - self._last_write.get(key, 0) < 1:
                continue
            self._last_write[key] = now
            bid, bid_qty = t.bids[0] if t.bids else (None, None)
            ask, ask_qty = t.asks[0] if t.asks else (None, None)
            self.store.save_quote(
                key, now, ltp=t.ltp, bid=bid, ask=ask, bid_qty=bid_qty, ask_qty=ask_qty,
                volume=t.vtt, oi=t.oi,
            )  # fmt: skip

    async def poll_candles(self, contracts: list[Contract]) -> None:
        """Save today's finished 1-minute candles. The one still forming is left out."""
        for c in contracts:
            try:
                candles = await self.client.intraday(c.key)
            except UpstoxError as exc:
                self._state("candles", f"problem: {c.trading_symbol}: {exc}")
                return
            self.store.save_candles(c.key, [k for k in candles if k.ts + 60 <= self.now()])
        self.store.set_state("candles", "ok", self.now())

    def run_agent(self) -> None:
        """A bug in the agent must not stop the recording, so it is reported instead."""
        try:
            doing = self.agent.step(self.now())
        except Exception as exc:
            log.exception("trading agent failed")
            doing = f"problem: {type(exc).__name__}: {exc}"
        self.store.set_state("trading agent", doing, self.now())

    async def _poll_loop(self, contracts: list[Contract]) -> None:
        while True:
            at = datetime.fromtimestamp(self.now(), IST).time()
            if POLL_FROM <= at <= POLL_TO:
                await self.poll_candles(contracts)
                self.run_agent()
            await asyncio.sleep(65 - self.now() % 60)  # 5 s after the next minute starts

    def trading_day(self) -> date:
        """The IST date, except that a day only starts once its contract list is out."""
        now = datetime.fromtimestamp(self.now(), IST)
        if now.time() >= NEW_LIST_AT:
            return now.date()
        return date.fromordinal(now.date().toordinal() - 1)

    async def setup(self, day: date) -> tuple[list[Contract], bool]:
        """Contracts to follow, and whether the daily download fully worked."""
        try:
            contracts = await refresh_contracts(self.client, self.store, self.s.symbol, day)
            problems = await backfill(self.client, self.store, contracts, day, log.info)
        except UpstoxError as exc:
            problems = [str(exc)]
        self._state("history", "problem: " + "; ".join(problems) if problems else "ok")
        return self.store.contracts(self.s.symbol, day)[:LIVE_CONTRACTS], not problems

    async def run(self) -> None:
        while True:
            day = self.trading_day()
            live, complete = await self.setup(day)
            tasks = []
            if live:
                self._state("recording", ", ".join(c.trading_symbol for c in live))
                tasks = [
                    asyncio.create_task(self._poll_loop(live)),
                    asyncio.create_task(
                        run_feed(
                            self.client,
                            [c.key for c in live],
                            self.on_message,
                            lambda s: self._state("live feed", s),
                        )
                    ),
                ]
            try:
                retry_at = self.now() + RETRY_SETUP_S
                while self.trading_day() == day and (complete or self.now() < retry_at):
                    await asyncio.sleep(5)
                    for t in tasks:
                        if t.done():
                            t.result()  # a crash must stop the service, so systemd restarts it
            finally:
                for t in tasks:
                    t.cancel()
                for t in tasks:
                    with contextlib.suppress(asyncio.CancelledError):
                        await t
