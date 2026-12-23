from __future__ import annotations

import gzip
import json
import sqlite3
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager

import pytest

from crudehouse.config import Settings
from crudehouse.dashboard import make_server, snapshot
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
    assert (m["price"], m["previous_close"], m["buy_above"], m["sell_below"]) == (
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
def running(db):
    server = make_server(Settings(token="secret", db_path=db, dashboard_port=0))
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


def test_server(path, tmp_path):
    with running(path) as url:
        assert b"CrudeoilHouse" in get(url + "/")[1]
        for name in ("/app.js", "/app.css", "/lightweight-charts.js"):
            assert get(url + name)[0] == 200
        status, body = get(url + "/api/state?minutes=5")
        assert status == 200 and json.loads(body)["position"]["side"] == -1
        assert b"secret" not in body
        packed = get(url + "/app.js", {"Accept-Encoding": "gzip"})[1]
        assert gzip.decompress(packed) == get(url + "/app.js")[1]
        assert get(url + "/api/state?minutes=7")[0] == 400
        assert get(url + "/../config.py")[0] == 404
    with running(tmp_path / "missing.db") as url:
        assert get(url + "/api/state")[0] == 503
