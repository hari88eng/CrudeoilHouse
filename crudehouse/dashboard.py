"""The dashboard: one read-only page and the JSON behind it."""

from __future__ import annotations

import gzip
import json
import logging
import sqlite3
import time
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
from crudehouse.strategy import Params, build_bars

WEB = Path(__file__).parent / "web"
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/lightweight-charts.js": ("lightweight-charts.js", "text/javascript; charset=utf-8"),
}
BAR_MINUTES = (1, 5, 15, 60)
MAX_BARS = 1000


def _trade(trade_id: int, t: Trade, mark: float | None) -> dict[str, Any]:
    price = t.exit_price if t.exit_price is not None else mark
    return {
        "id": trade_id, "symbol": t.symbol, "side": t.side,
        "entry_ts": t.entry_ts, "entry_price": t.entry_price, "entry_reason": t.entry_reason,
        "exit_ts": t.exit_ts, "exit_price": t.exit_price, "exit_reason": t.exit_reason,
        "costs": t.costs, "net": t.net(price) if price is not None else None,
    }  # fmt: skip


def snapshot(store: Store, symbol: str, minutes: int, now: float) -> dict[str, Any]:
    """Everything the page shows, worked out from the database."""
    day = session.day_of(now)
    contract = contract_for(store.contracts(symbol, day), day)
    version, params = store.active_strategy()
    trades = store.trades()
    current = store.open_trade()

    market: dict[str, Any] = {
        "contract": None, "price": None, "price_at": None, "bid": None, "ask": None,
        "previous_close": None, "bars": [], "buy_above": None, "sell_below": None,
    }  # fmt: skip
    if contract:
        market["contract"] = contract.trading_symbol
        span = max(MAX_BARS * minutes, 10 * 24 * 60) * 60
        candles = store.candles(contract.key, int(now - span))
        bars = build_bars(candles, Params(minutes, 2))[-MAX_BARS:]
        market["bars"] = [[b.ts, b.open, b.high, b.low, b.close, b.volume] for b in bars]
        earlier = [c for c in candles if session.day_of(c.ts) < day]
        market["previous_close"] = earlier[-1].close if earlier else None
        done = [b for b in build_bars(candles, params) if b.ts + params.bar_s <= now]
        if len(done) >= params.lookback:
            market["buy_above"] = max(b.high for b in done[-params.lookback :])
            market["sell_below"] = min(b.low for b in done[-params.lookback :])
        q = store.latest_quote(contract.key)
        if q:
            market |= {"price": q["ltp"], "price_at": q["received"]}
            market |= {"bid": q["bid"], "ask": q["ask"]}
        elif candles:
            market |= {"price": candles[-1].close, "price_at": candles[-1].ts + 60}

    mark = None
    if current:  # an open position is worth what it could be closed at
        q = store.latest_quote(current[1].key)
        if q:
            mark = (q["bid"] if current[1].side > 0 else q["ask"]) or q["ltp"]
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
        "strategy": {
            "version": version, "bar_minutes": params.bar_minutes, "lookback": params.lookback,
        },
        "decisions": [dict(r) for r in store.recent_decisions(30)],
        "states": [dict(r) for r in store.states()],
    }  # fmt: skip


class Handler(BaseHTTPRequestHandler):
    server_version = "crudehouse"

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
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:;"
            " frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: HTTPStatus, data: Any) -> None:
        self._reply(status, json.dumps(data).encode(), "application/json")

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path in FILES:
            name, kind = FILES[url.path]
            cache = "max-age=604800" if name == "lightweight-charts.js" else "no-cache"
            self._reply(HTTPStatus.OK, (WEB / name).read_bytes(), kind, cache)
        elif url.path == "/api/state":
            self._state(parse_qs(url.query).get("minutes", ["15"])[0])
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

    def _state(self, minutes: str) -> None:
        if minutes not in map(str, BAR_MINUTES):
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Unknown bar length."})
            return
        try:
            store = Store(self.settings.db_path, read_only=True)
        except sqlite3.OperationalError:
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "Nothing is recorded yet."})
            return
        try:
            data = snapshot(store, self.settings.symbol, int(minutes), time.time())
        except sqlite3.OperationalError as exc:
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": f"Database: {exc}"})
            return
        finally:
            store.db.close()
        self._json(HTTPStatus.OK, data)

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
