"""The whole data path against a fake Upstox: contract list, history, today, live feed."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from urllib.parse import unquote

import httpx
import pytest
import websockets

from crudehouse.config import IST, Settings, load_settings
from crudehouse.history import backfill, refresh_contracts
from crudehouse.recorder import Recorder
from crudehouse.store import Store
from crudehouse.upstox.feed import run_feed
from crudehouse.upstox.instruments import parse_contracts
from crudehouse.upstox.protobuf import FeedMessage, Tick
from crudehouse.upstox.rest import (
    Candle,
    TokenRejected,
    UpstoxClient,
    UpstoxError,
    parse_candles,
)
from tests.helpers import (
    candle_row,
    feed_entry,
    feed_response,
    fut_record,
    ist_end_of_day,
    master_gz,
)

TODAY = date(2026, 12, 23)
JAN = fut_record("MCX_FO|1", "MCX_FO", "CRUDEOIL", ist_end_of_day(datetime(2027, 1, 19)))
FEB = fut_record("MCX_FO|2", "MCX_FO", "CRUDEOIL", ist_end_of_day(datetime(2027, 2, 19)))
MINI = fut_record("MCX_FO|3", "MCX_FO", "CRUDEOILM", ist_end_of_day(datetime(2027, 1, 19)))
OLD = fut_record("MCX_FO|4", "MCX_FO", "CRUDEOIL", ist_end_of_day(datetime(2026, 12, 21)))


class FakeUpstox:
    """Answers like Upstox. One 10:00 IST candle per day; ``fail`` breaks matching addresses."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.fail: dict[str, httpx.Response] = {}
        self.intraday: list[list] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        self.calls.append(path)
        for part, response in self.fail.items():
            if part in path:
                return response
        if path.endswith("MCX.json.gz"):
            assert "authorization" not in request.headers
            return httpx.Response(200, content=master_gz([FEB, MINI, OLD, JAN]))
        assert request.headers["authorization"] == "Bearer secret"
        if "/intraday/" in path:
            return httpx.Response(200, json={"data": {"candles": self.intraday}})
        end, start = (date.fromisoformat(p) for p in path.split("/")[-2:])
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        rows = [
            candle_row(datetime(d.year, d.month, d.day, 4, 30, tzinfo=UTC), 1, 2, 0.5, 1.5, 9, 7)
            for d in days
        ]
        return httpx.Response(200, json={"data": {"candles": rows[::-1]}})


@pytest.fixture
def upstox(monkeypatch):
    monkeypatch.setattr("crudehouse.history.PAUSE_S", 0)
    return FakeUpstox()


@pytest.fixture
def client(upstox):
    return UpstoxClient(Settings(token="secret"), httpx.MockTransport(upstox))


@pytest.fixture
def store():
    return Store(":memory:")


def count(store: Store, table: str = "candles") -> int:
    return store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_only_crudeoil_futures_nearest_first():
    found = parse_contracts([FEB, MINI, JAN, {"x": 1}, "junk"], "CRUDEOIL")
    assert [(c.key, c.expiry) for c in found] == [
        ("MCX_FO|1", date(2027, 1, 19)),
        ("MCX_FO|2", date(2027, 2, 19)),
    ]


def test_backfill_covers_every_day_once_and_skips_expired(upstox, client, store):
    async def go():
        contracts = await refresh_contracts(client, store, "CRUDEOIL", TODAY)
        assert [c.key for c in contracts] == ["MCX_FO|1", "MCX_FO|2"]
        assert await backfill(client, store, contracts, TODAY, lambda _: None) == []

    asyncio.run(go())
    assert count(store) == 2 * 400  # every day from 400 days ago to yesterday, two contracts
    for path in upstox.calls[1:]:
        end, start = (date.fromisoformat(p) for p in path.split("/")[-2:])
        assert (end - start).days < 28
    assert store.history_through("MCX_FO|1") == date(2026, 12, 22)


def test_backfill_resumes_after_a_failure(upstox, client, store):
    async def go():
        contracts = await refresh_contracts(client, store, "CRUDEOIL", TODAY)
        upstox.fail["/2026-12-22/"] = httpx.Response(400, json={"errors": [{"errorCode": "X1"}]})
        problems = await backfill(client, store, contracts, TODAY, lambda _: None)
        assert len(problems) == 2 and "X1" in problems[0]
        missing = 800 - count(store)
        assert missing > 0
        upstox.fail.clear()
        upstox.calls.clear()
        assert await backfill(client, store, contracts, TODAY, lambda _: None) == []
        assert len(upstox.calls) <= 4  # only the end, not all 400 days again

    asyncio.run(go())
    assert count(store) == 800


def test_rejected_token_is_reported_without_the_token(upstox, client):
    upstox.fail["/v3/"] = httpx.Response(401)
    with pytest.raises(TokenRejected) as e:
        asyncio.run(client.intraday("MCX_FO|1"))
    assert "secret" not in str(e.value) and "secret" not in repr(Settings(token="secret"))


def test_unreadable_candle_is_an_error_not_a_silent_gap():
    with pytest.raises(UpstoxError):
        parse_candles([["2026-12-23T10:00:00+05:30", 1, 2]])


def test_corrected_candle_replaces_the_old_one(store):
    store.save_candles("k", [Candle(60, 1, 2, 0, 1, 5, None)])
    store.save_candles("k", [Candle(60, 1, 3, 0, 2, 6, None)])
    assert [tuple(r) for r in store.db.execute("SELECT high, volume FROM candles")] == [(3, 6)]


def recorder(store, client, at: datetime) -> Recorder:
    return Recorder(Settings(token="secret"), store, client, lambda: at.timestamp())


def test_candle_still_forming_is_not_saved(upstox, client, store):
    ten = datetime(2026, 12, 23, 10, 0, tzinfo=IST)
    upstox.intraday = [
        candle_row(ten + timedelta(minutes=i), 1, 2, 0.5, 1.5, 9, 7) for i in (0, 1, 2)
    ]
    r = recorder(store, client, ten + timedelta(minutes=2, seconds=5))
    contracts = parse_contracts([JAN], "CRUDEOIL")
    asyncio.run(r.poll_candles(contracts))
    assert count(store) == 2


def test_quotes_keep_the_last_price_of_each_minute(store, client):
    at = datetime(2026, 12, 23, 10, 0, 1, tzinfo=IST)
    r = recorder(store, client, at)
    for second, price in ((0, 5000.0), (0.2, 5001.0), (30, 5002.0), (60, 5003.0)):
        r.now = lambda s=second: at.timestamp() + s
        tick = Tick(ltp=price, bids=((price - 1, 3),), asks=((price + 1, 4),))
        r.on_message(FeedMessage(ticks={"MCX_FO|1": tick}))
    rows = store.db.execute("SELECT ltp, bid, ask, bid_qty FROM quotes ORDER BY minute").fetchall()
    assert [tuple(x) for x in rows] == [(5002, 5001, 5003, 3), (5003, 5002, 5004, 3)]


def test_new_day_starts_after_the_contract_list_is_published(store, client):
    early = recorder(store, client, datetime(2026, 12, 23, 6, 0, tzinfo=IST))
    late = recorder(store, client, datetime(2026, 12, 23, 6, 31, tzinfo=IST))
    assert early.trading_day() == date(2026, 12, 22)
    assert late.trading_day() == TODAY


def test_saved_contracts_are_used_when_the_list_cannot_be_downloaded(upstox, client, store):
    r = recorder(store, client, datetime(2026, 12, 23, 10, 0, tzinfo=IST))

    async def go():
        live, ok = await r.setup(TODAY)
        assert ok and len(live) == 2
        upstox.fail["MCX.json.gz"] = httpx.Response(404)
        live, ok = await r.setup(TODAY)
        assert not ok and len(live) == 2

    asyncio.run(go())


def test_live_feed_subscribes_and_reconnects_over_a_real_socket(monkeypatch):
    frames, prices, states = [], [], []
    real_sleep = asyncio.sleep
    monkeypatch.setattr("crudehouse.upstox.feed.asyncio.sleep", lambda _: real_sleep(0))

    async def serve(ws):
        frame = await ws.recv()
        assert isinstance(frame, bytes)
        frames.append(json.loads(frame))
        await ws.send(feed_response([feed_entry("MCX_FO|1", 5000.0 + len(frames), 1, 2, 3.0)]))
        # returning closes the connection, so the client has to reconnect

    async def go():
        async with websockets.serve(serve, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]

            class Client:
                async def feed_url(self):
                    return f"ws://127.0.0.1:{port}"

            done = asyncio.Event()

            def on_message(m):
                prices.append(m.ticks["MCX_FO|1"].ltp)
                if len(prices) == 2:
                    done.set()

            task = asyncio.create_task(run_feed(Client(), ["MCX_FO|1"], on_message, states.append))
            await asyncio.wait_for(done.wait(), 10)
            task.cancel()

    asyncio.run(go())
    assert prices == [5001.0, 5002.0]
    assert frames[0]["method"] == "sub" and frames[0]["data"]["instrumentKeys"] == ["MCX_FO|1"]
    assert states[:2] == ["connecting", "connected"]


def test_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("UPSTOX_ANALYTICS_TOKEN", raising=False)
    (tmp_path / ".env").write_text("# note\nUPSTOX_ANALYTICS_TOKEN='abc=='\n")
    assert load_settings(tmp_path / ".env").token == "abc=="


def test_recorder_runs_everything_together(upstox, client, store, monkeypatch):
    now = datetime(2026, 12, 23, 10, 5, 30, tzinfo=IST)
    upstox.intraday = [candle_row(now.replace(minute=0, second=0), 1, 2, 0.5, 1.5, 9, 7)]

    async def fake_feed(client, keys, on_message, on_state):
        on_state("connected")
        on_message(FeedMessage(ticks={k: Tick(ltp=5000.0) for k in keys}))
        await asyncio.Event().wait()

    monkeypatch.setattr("crudehouse.recorder.run_feed", fake_feed)

    async def go():
        task = asyncio.create_task(recorder(store, client, now).run())
        while count(store, "quotes") < 2 or count(store, "state") < 5:
            assert not task.done(), task.exception()
            await asyncio.sleep(0.01)
        task.cancel()

    asyncio.run(asyncio.wait_for(go(), 10))
    states = {r["name"]: r["value"] for r in store.states()}
    assert not states["trading agent"].startswith("problem")
    assert states["history"] == "ok" and states["live feed"] == "connected"
