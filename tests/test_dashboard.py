from __future__ import annotations

import gzip
import json
import re
import sqlite3
import threading
import urllib.error
import urllib.request
import zlib
from contextlib import contextmanager

import pytest

from crudehouse.config import Settings, load_settings
from crudehouse.dashboard import WEB, make_server, snapshot
from crudehouse.paper import Trade
from crudehouse.store import Store
from tests.test_trading import FEB, JAN, at, flat


@pytest.fixture
def path(tmp_path):
    path = tmp_path / "market.db"
    s = Store(path)
    s.save_contracts([JAN, FEB])
    yesterday = at(9) - 86400
    s.save_candles("K1", [flat(yesterday + 60 * i, 4990) for i in range(330)])
    s.save_candles("K1", [flat(at(9) + 60 * i, 5000) for i in range(60)])
    win = Trade("K1", JAN.trading_symbol, 1, yesterday, 4980, "in").close(yesterday + 60, 4990, "x")
    s.switch_trade(1, win, None)
    s.close_trade(1, win)
    s.switch_trade(1, Trade("K1", JAN.trading_symbol, -1, at(9, 30), 5000, "in"), None)
    s.save_quote("K1", at(10), ltp=4989, bid=4988, ask=4990)
    return path


def test_numbers_on_the_page(path):
    d = snapshot(Store(path, read_only=True), "CRUDEOIL", 15, at(10))
    closed, position = d["trades"][1], d["position"]
    assert position["net"] == pytest.approx(1000 - position["costs"])  # valued at the ask, 4990
    assert d["today_net"] == position["net"]
    assert d["summary"]["net"] == closed["net"] == d["equity"][-1][1]
    m = d["market"]
    assert (m["price"], m["previous_close"], m["buy_at"], m["sell_at"]) == (
        4989, 4990, 5000, 4990,
    )  # fmt: skip
    assert m["bars"][-1][:5] == [at(9, 45), 5000, 5000, 5000, 5000]
    assert d["open"]


def test_page_works_before_anything_is_recorded():
    d = snapshot(Store(":memory:"), "CRUDEOIL", 15, at(10))
    assert d["market"]["contract"] is None and d["trades"] == [] and d["position"] is None


def test_dashboard_cannot_change_the_database(path):
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        Store(path, read_only=True).set_state("x", "y", 1)


@contextmanager
def running(db, **settings):
    server = make_server(Settings(token="secret", db_path=db, dashboard_port=0, **settings))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def get(url, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class Viewer:
    """Reads the live stream the way a browser does."""

    def __init__(self, url, headers=None):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.r = opener.open(urllib.request.Request(url, headers=headers or {}), timeout=10)

    def next(self):
        name = self.r.readline().decode().removeprefix("event: ").strip()
        data = json.loads(self.r.readline().decode().removeprefix("data: "))
        self.r.readline()
        return name, data


def test_page_works_under_another_path():
    """Behind ngrok with Timon the page is at /crude/, so its own links must be relative."""
    page = (WEB / "index.html").read_text() + (WEB / "app.js").read_text()
    assert not re.search(r'(?:href|src)="/|EventSource\(["`\']/', page)


def test_pages(path):
    with running(path) as url:
        assert b"CrudeoilHouse" in get(url + "/")[1]
        for name in ("/app.js", "/app.css", "/lightweight-charts.js"):
            assert get(url + name)[0] == 200
        packed = get(url + "/app.js", {"Accept-Encoding": "gzip"})[1]
        assert gzip.decompress(packed) == get(url + "/app.js")[1]
        assert get(url + "/api/live?minutes=7")[0] == 400
        assert get(url + "/../config.py")[0] == 404


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr("crudehouse.dashboard.TICK_S", 0.02)
    monkeypatch.setattr("crudehouse.dashboard.time.time", lambda: at(10))


def test_live_stream_sends_all_then_only_changes(path, fast):
    store = Store(path)
    with running(path) as url:
        v = Viewer(url + "/api/live?minutes=5")
        name, first = v.next()
        assert name == "state" and first["position"]["side"] == -1
        assert "secret" not in json.dumps(first)
        store.save_quote("K1", at(10, 0, 1), ltp=4980, bid=4979, ask=4981)
        name, t = v.next()
        assert name == "tick" and (t["price"], t["bid"], t["ask"]) == (4980, 4979, 4981)
        assert t["position_net"] == pytest.approx(first["position"]["net"] + 900)
        store.set_state("trading agent", "Something new.", at(10))
        name, second = v.next()
        assert name == "state" and second["states"][0]["value"] == "Something new."
        v.r.close()


def test_timon_address_reaches_the_page(path, fast, tmp_path):
    env = tmp_path / ".env"
    env.write_text("TIMON_URL=https://lab.example.ts.net\n")
    with running(path, timon_url=load_settings(env).timon_url) as url:
        v = Viewer(url + "/api/live")
        assert v.next()[1]["timon_url"] == "https://lab.example.ts.net"
        v.r.close()


def test_live_stream_can_be_compressed(path, fast):
    with running(path) as url:
        v = Viewer(url + "/api/live", {"Accept-Encoding": "gzip"})
        text = zlib.decompressobj(31).decompress(v.r.read1(1 << 20))
        assert text.startswith(b"event: state") and text.endswith(b"\n\n")
        v.r.close()


def test_live_stream_starts_once_there_is_something_to_show(tmp_path, fast):
    with running(tmp_path / "new.db") as url:
        v = Viewer(url + "/api/live")
        assert v.next() == ("problem", "Nothing is recorded yet.")
        Store(tmp_path / "new.db")
        assert v.next()[0] == "state"
        v.r.close()


def test_a_database_still_being_created_counts_as_nothing_recorded(tmp_path, fast):
    sqlite3.connect(tmp_path / "new.db").execute("CREATE TABLE contracts (key)")
    with running(tmp_path / "new.db") as url:
        v = Viewer(url + "/api/live")
        assert v.next() == ("problem", "Nothing is recorded yet.")
        v.r.close()


def test_viewers_are_limited(path, fast, monkeypatch):
    monkeypatch.setattr("crudehouse.dashboard.Handler.viewers", threading.BoundedSemaphore(1))
    with running(path) as url:
        v = Viewer(url + "/api/live")
        v.next()
        assert get(url + "/api/live")[0] == 503
        v.r.close()
