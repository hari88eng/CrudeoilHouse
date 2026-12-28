"""The dashboard: one read-only page and the JSON behind it."""

from __future__ import annotations

import gzip
import json
import logging
import sqlite3
import threading
import time
import zlib
from collections.abc import Iterator
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from crudehouse import session
from crudehouse.config import Settings
from crudehouse.paper import Trade, summarize
from crudehouse.replay import contract_for
from crudehouse.store import Store
from crudehouse.strategy import Params, build_bars, levels

WEB = Path(__file__).parent / "web"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/lightweight-charts.js": ("lightweight-charts.js", "text/javascript; charset=utf-8"),
}
BAR_MINUTES = (1, 5, 15, 60)
MAX_BARS = 1000
TICK_S = 1.0
PING_S = 15  # an idle stream still proves it is alive, and a closed tab is noticed
MAX_VIEWERS = 40  # the page has no login, so a flood of viewers must not hurt the recorder


def _trade(trade_id: int, t: Trade, mark: float | None) -> dict[str, Any]:
    price = t.exit_price if t.exit_price is not None else mark
    return {
        "id": trade_id, "symbol": t.symbol, "side": t.side,
        "entry_ts": t.entry_ts, "entry_price": t.entry_price, "entry_reason": t.entry_reason,
        "exit_ts": t.exit_ts, "exit_price": t.exit_price, "exit_reason": t.exit_reason,
        "costs": t.costs, "net": t.net(price) if price is not None else None,
    }  # fmt: skip


def _mark(store: Store, t: Trade) -> float | None:
    q = store.latest_quote(t.key)
    return ((q["bid"] if t.side > 0 else q["ask"]) or q["ltp"]) if q else None


def _research(store: Store) -> dict[str, Any]:
    return {
        "challengers": [
            {
                "id": r["id"],
                "text": Params.from_json(r["params"]).describe(),
                "status": r["status"],
                "learned_through": r["learned_through"],
                "training": json.loads(r["training"]),
                "exam": json.loads(r["exam"]) if r["exam"] else None,
            }
            for r in store.challengers()[:12]
        ],
        "versions": [
            {
                "version": r["version"],
                "text": Params.from_json(r["params"]).describe(),
                "note": r["note"],
                "active": bool(r["active"]),
            }
            for r in store.strategies()[:12]
        ],
    }


def snapshot(store: Store, symbol: str, minutes: int, now: float) -> dict[str, Any]:
    """Everything the page shows, worked out from the database."""
    day = session.day_of(now)
    contract = contract_for(store.contracts(symbol, day), day)
    version, params = store.active_strategy()
    trades = store.trades()
    current = store.open_trade()

    market: dict[str, Any] = {
        "key": None, "contract": None, "price": None, "price_at": None, "bid": None, "ask": None,
        "previous_close": None, "bars": [], "buy_at": None, "sell_at": None,
    }  # fmt: skip
    if contract:
        market |= {"key": contract.key, "contract": contract.trading_symbol}
        span = max(MAX_BARS * minutes, 10 * 24 * 60) * 60
        candles = store.candles(contract.key, int(now - span))
        bars = build_bars(candles, Params(minutes, 2))[-MAX_BARS:]
        market["bars"] = [[b.ts, b.open, b.high, b.low, b.close, b.volume] for b in bars]
        earlier = [c for c in candles if session.day_of(c.ts) < day]
        market["previous_close"] = earlier[-1].close if earlier else None
        done = [b for b in build_bars(candles, params) if b.ts + params.bar_s <= now]
        edge = levels(done, params)
        if edge:
            market |= {"buy_at": edge[0], "sell_at": edge[1]}
        q = store.latest_quote(contract.key)
        if q:
            market |= {"price": q["ltp"], "price_at": q["received"]}
            market |= {"bid": q["bid"], "ask": q["ask"]}
        elif candles:
            market |= {"price": candles[-1].close, "price_at": candles[-1].ts + 60}

    mark = None
    if current:  # an open position is worth what it could be closed at
        mark = _mark(store, current[1])
    rows = [_trade(i, t, mark) for i, t in trades]
    total = summarize(t for _, t in trades)
    today = [r for r in rows if session.day_of(r["exit_ts"] or now) == day]
    equity, running = [], 0.0
    for r in rows:
        if r["exit_ts"]:
            running = round(running + r["net"], 2)
            equity.append([r["exit_ts"], running])
    return {
        "now": now,
        "open": session.opens_at(day) <= now < session.close_at(day).timestamp(),
        "market": market,
        "position": next((r for r in rows if r["exit_ts"] is None), None),
        "today_net": round(sum(r["net"] or 0 for r in today), 2),
        "summary": {
            "trades": total.trades, "wins": total.wins, "net": total.net,
            "costs": total.costs, "worst_drawdown": total.worst_drawdown,
        },
        "equity": equity,
        "trades": rows[::-1][:200],
        "strategy": {"version": version, "rule": params.rule, "text": params.describe()},
        "research": _research(store),
        "decisions": [dict(r) for r in store.recent_decisions(30)],
        "states": [dict(r) for r in store.states()],
    }  # fmt: skip


def tick(store: Store, contract_key: str | None) -> dict[str, Any]:
    """The few numbers that move every second."""
    q = store.latest_quote(contract_key) if contract_key else None
    current = store.open_trade()
    mark = _mark(store, current[1]) if current else None
    return {
        "price": q["ltp"] if q else None, "price_at": q["received"] if q else None,
        "bid": q["bid"] if q else None, "ask": q["ask"] if q else None,
        "position_net": current[1].net(mark) if current and mark is not None else None,
    }  # fmt: skip


def updates(settings: Settings, minutes: int, stop: threading.Event) -> Iterator[tuple[str, Any]]:
    """What one viewer is sent: everything first, then only what changes.

    A full "state" follows whenever the recorder or the agent reports something, about once a
    minute. In between, a small "tick" follows each new price.
    """
    store: Store | None = None
    shown = last_tick = last_problem = None
    sent = 0.0
    try:
        while not stop.is_set():
            problem = None
            try:
                store = store or Store(settings.db_path, read_only=True)
                now = time.time()
                reported = [tuple(r) for r in store.states()]
                if reported != shown or last_problem:
                    data = snapshot(store, settings.symbol, minutes, now)
                    data["timon_url"] = settings.timon_url
                    yield "state", data
                    shown, last_problem, sent = reported, None, now
                    last_tick = tick(store, data["market"]["key"])
                    key = data["market"]["key"]
                else:
                    fresh = tick(store, key)
                    if fresh != last_tick:
                        yield "tick", fresh
                        last_tick, sent = fresh, now
                if now - sent >= PING_S:
                    yield "ping", None
                    sent = now
            except sqlite3.Error as exc:
                started = store and "no such table" not in str(exc)  # else it is being created
                problem = f"Database: {exc}" if started else "Nothing is recorded yet."
            if problem and (problem != last_problem or time.time() - sent >= PING_S):
                yield "problem", problem
                last_problem, sent = problem, time.time()
            stop.wait(TICK_S)
    finally:
        if store:
            store.db.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "crudehouse"
    timeout = 30  # give up on a viewer that stops reading
    viewers = threading.BoundedSemaphore(MAX_VIEWERS)
    stop = threading.Event()

    def __init__(self, settings: Settings, *args: Any, **kwargs: Any):
        self.settings = settings
        super().__init__(*args, **kwargs)

    def _reply(self, status: HTTPStatus, body: bytes, kind: str, cache: str = "no-cache") -> None:
        self.send_response(status)
        if "gzip" in self.headers.get("Accept-Encoding", ""):
            body = gzip.compress(body, 5)
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self._common()
        self.end_headers()
        self.wfile.write(body)

    def _common(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Robots-Tag", "noindex")  # keep search engines away
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:;"
            " frame-ancestors 'none'",
        )

    def _json(self, status: HTTPStatus, data: Any) -> None:
        self._reply(status, json.dumps(data).encode(), "application/json")

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path in FILES:
            name, kind = FILES[url.path]
            cache = "max-age=604800" if name == "lightweight-charts.js" else "no-cache"
            self._reply(HTTPStatus.OK, (WEB / name).read_bytes(), kind, cache)
        elif url.path == "/api/live":
            self._live(parse_qs(url.query).get("minutes", ["15"])[0])
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

    def _live(self, minutes: str) -> None:
        """Server-sent events: one request that stays open and carries every update."""
        if minutes not in map(str, BAR_MINUTES):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Unknown bar length."})
            return
        if not self.viewers.acquire(blocking=False):
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Too many viewers."})
            return
        try:
            packed = "gzip" in self.headers.get("Accept-Encoding", "")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            if packed:
                self.send_header("Content-Encoding", "gzip")
            self._common()
            self.end_headers()
            pack = zlib.compressobj(6, zlib.DEFLATED, 31)  # 31 makes it a gzip stream
            for name, data in updates(self.settings, int(minutes), self.stop):
                text = f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()
                if packed:
                    text = pack.compress(text) + pack.flush(zlib.Z_SYNC_FLUSH)
                self.wfile.write(text)
                self.wfile.flush()
        except OSError:
            pass  # the viewer left
        finally:
            self.viewers.release()

    def log_message(self, format: str, *args: Any) -> None:
        logging.getLogger("crudehouse.dashboard").debug(format, *args)


def make_server(settings: Settings) -> ThreadingHTTPServer:
    address = (settings.dashboard_host, settings.dashboard_port)
    return ThreadingHTTPServer(address, partial(Handler, settings))


def serve(settings: Settings) -> int:
    server = make_server(settings)
    print(f"Dashboard on http://{settings.dashboard_host}:{settings.dashboard_port}")
    server.serve_forever()
    return 0
