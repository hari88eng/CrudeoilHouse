"""SQLite storage. Times are epoch seconds in UTC."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

from crudehouse.upstox.instruments import Contract
from crudehouse.upstox.rest import Candle

SCHEMA = """
CREATE TABLE IF NOT EXISTS contracts (
    key TEXT PRIMARY KEY, trading_symbol TEXT NOT NULL, symbol TEXT NOT NULL,
    expiry TEXT NOT NULL, lot_size INTEGER, underlying_key TEXT,
    history_through TEXT           -- history is complete up to this date
);
CREATE TABLE IF NOT EXISTS candles (
    key TEXT NOT NULL, ts INTEGER NOT NULL,
    open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
    volume INTEGER NOT NULL, oi REAL,
    PRIMARY KEY (key, ts)
) WITHOUT ROWID;
-- The last quote seen in each minute. Upstox has no history of bid and ask.
CREATE TABLE IF NOT EXISTS quotes (
    key TEXT NOT NULL, minute INTEGER NOT NULL, received REAL NOT NULL,
    ltp REAL, bid REAL, ask REAL, bid_qty INTEGER, ask_qty INTEGER, volume INTEGER, oi REAL,
    PRIMARY KEY (key, minute)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, value TEXT NOT NULL, at REAL NOT NULL);
"""


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def save_contracts(self, contracts: Iterable[Contract]) -> None:
        with self.db:
            self.db.executemany(
                "INSERT INTO contracts (key, trading_symbol, symbol, expiry, lot_size,"
                " underlying_key) VALUES (?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET"
                " trading_symbol=excluded.trading_symbol, expiry=excluded.expiry,"
                " lot_size=excluded.lot_size, underlying_key=excluded.underlying_key",
                [
                    (c.key, c.trading_symbol, c.symbol, str(c.expiry), c.lot_size, c.underlying_key)
                    for c in contracts
                ],
            )

    def contracts(self, symbol: str, today: date) -> list[Contract]:
        """Contracts that have not expired, nearest first. The expiry day itself counts."""
        rows = self.db.execute(
            "SELECT * FROM contracts WHERE symbol=? AND expiry>=? ORDER BY expiry, key",
            (symbol, str(today)),
        )
        return [
            Contract(
                r["key"], r["trading_symbol"], r["symbol"], date.fromisoformat(r["expiry"]),
                r["lot_size"], r["underlying_key"],
            )
            for r in rows
        ]  # fmt: skip

    def history_through(self, key: str) -> date | None:
        row = self.db.execute(
            "SELECT history_through FROM contracts WHERE key=?", (key,)
        ).fetchone()
        return date.fromisoformat(row[0]) if row and row[0] else None

    def save_candles(
        self, key: str, candles: Iterable[Candle], history_through: date | None = None
    ) -> int:
        """Insert or correct candles; optionally record how far history is complete."""
        rows = [(key, c.ts, c.open, c.high, c.low, c.close, c.volume, c.oi) for c in candles]
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO candles VALUES (?,?,?,?,?,?,?,?)", rows)
            if history_through:
                self.db.execute(
                    "UPDATE contracts SET history_through=? WHERE key=?",
                    (str(history_through), key),
                )
        return len(rows)

    def save_quote(self, key: str, received: float, **q: Any) -> None:
        names = ("ltp", "bid", "ask", "bid_qty", "ask_qty", "volume", "oi")
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO quotes VALUES (?,?,?,?,?,?,?,?,?,?)",
                (key, int(received) // 60 * 60, received, *(q.get(n) for n in names)),
            )

    def set_state(self, name: str, value: str, at: float) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state VALUES (?,?,?)", (name, value, at))

    def states(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM state ORDER BY name").fetchall()

    def summary(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT c.trading_symbol, c.expiry, count(k.ts) AS candles, min(k.ts) AS first,"
            " max(k.ts) AS last, (SELECT count(*) FROM quotes q WHERE q.key=c.key) AS quotes"
            " FROM contracts c LEFT JOIN candles k ON k.key=c.key"
            " GROUP BY c.key ORDER BY c.expiry"
        ).fetchall()
