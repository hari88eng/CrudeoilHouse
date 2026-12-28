"""SQLite storage. Times are epoch seconds in UTC."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

from crudehouse.paper import Trade
from crudehouse.strategy import Params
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
CREATE TABLE IF NOT EXISTS strategies (
    version INTEGER PRIMARY KEY, params TEXT NOT NULL, note TEXT NOT NULL, active INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active ON strategies (active) WHERE active = 1;
INSERT OR IGNORE INTO strategies VALUES
    (1, '{"bar_minutes": 15, "lookback": 20}', 'Starting rule, not tuned.', 1);
-- One row for every finished bar the agent judged, including the ones it did nothing on.
CREATE TABLE IF NOT EXISTS decisions (
    key TEXT NOT NULL, bar INTEGER NOT NULL, at INTEGER NOT NULL, close REAL NOT NULL,
    version INTEGER NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL,
    PRIMARY KEY (key, bar)
);
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY, version INTEGER NOT NULL, key TEXT NOT NULL, symbol TEXT NOT NULL,
    side INTEGER NOT NULL, entry_ts INTEGER NOT NULL, entry_price REAL NOT NULL,
    entry_reason TEXT NOT NULL, exit_ts INTEGER, exit_price REAL, exit_reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open ON trades ((exit_ts IS NULL)) WHERE exit_ts IS NULL;
-- Rules the research agent is testing or has judged. Results are JSON.
CREATE TABLE IF NOT EXISTS challengers (
    id INTEGER PRIMARY KEY, params TEXT NOT NULL, proposed_at INTEGER NOT NULL,
    learned_through TEXT NOT NULL,  -- it was chosen using days up to this one only
    training TEXT NOT NULL, exam TEXT, status TEXT NOT NULL, judged_at INTEGER
);
CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, value TEXT NOT NULL, at REAL NOT NULL);
"""


class Store:
    def __init__(self, path: Path | str, read_only: bool = False):
        if read_only:  # used by the dashboard, which must never change anything
            uri = Path(path).resolve().as_uri() + "?mode=ro"
            self.db = sqlite3.connect(uri, uri=True, timeout=5)
            self.db.row_factory = sqlite3.Row
            return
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

    def latest_quote(self, key: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM quotes WHERE key=? ORDER BY minute DESC LIMIT 1", (key,)
        ).fetchone()

    def candles(self, key: str, since: int = 0) -> list[Candle]:
        rows = self.db.execute(
            "SELECT ts, open, high, low, close, volume, oi FROM candles"
            " WHERE key=? AND ts>=? ORDER BY ts",
            (key, since),
        )
        return [Candle(*r) for r in rows]

    def active_strategy(self) -> tuple[int, Params]:
        row = self.db.execute("SELECT version, params FROM strategies WHERE active=1").fetchone()
        return row["version"], Params.from_json(row["params"])

    def strategies(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM strategies ORDER BY version DESC").fetchall()

    def challengers(self, status: str | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM challengers WHERE ? IS NULL OR status=? ORDER BY id DESC"
        return self.db.execute(sql, (status, status)).fetchall()

    def add_challenger(self, params: Params, at: int, learned_through: date, training: str) -> None:
        """Start testing a rule, unless it is being tested already: two runs can overlap."""
        rule = params.to_json()
        with self.db:
            self.db.execute(
                "INSERT INTO challengers (params, proposed_at, learned_through, training, status)"
                " SELECT ?,?,?,?,'testing' WHERE NOT EXISTS"
                " (SELECT 1 FROM challengers WHERE status='testing' AND params=?)",
                (rule, at, str(learned_through), training, rule),
            )

    def drop_repeated_tests(self) -> None:
        """Keep the first copy of each rule under test, in case an older version added two."""
        with self.db:
            self.db.execute(
                "DELETE FROM challengers WHERE status='testing' AND id NOT IN"
                " (SELECT MIN(id) FROM challengers WHERE status='testing' GROUP BY params)"
            )

    def save_exam(self, challenger_id: int, exam: str) -> None:
        with self.db:
            self.db.execute("UPDATE challengers SET exam=? WHERE id=?", (exam, challenger_id))

    def judge(self, at: int, winner: int | None, note: str) -> int | None:
        """End the current tests. The winner becomes the active rule; returns its version."""
        with self.db:
            self.db.execute(
                "UPDATE challengers SET judged_at=?,"
                " status = CASE WHEN id=? THEN 'promoted' ELSE 'rejected' END"
                " WHERE status='testing'",
                (at, winner),
            )
            if winner is None:
                return None
            self.db.execute("UPDATE strategies SET active=0")
            return self.db.execute(
                "INSERT INTO strategies (params, note, active)"
                " SELECT params, ?, 1 FROM challengers WHERE id=?",
                (note, winner),
            ).lastrowid

    def has_decision(self, key: str, bar: int) -> bool:
        sql = "SELECT 1 FROM decisions WHERE key=? AND bar=?"
        return self.db.execute(sql, (key, bar)).fetchone() is not None

    def last_decision(self) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM decisions ORDER BY at DESC LIMIT 1").fetchone()

    def recent_decisions(self, limit: int) -> list[sqlite3.Row]:
        sql = "SELECT * FROM decisions ORDER BY at DESC LIMIT ?"
        return self.db.execute(sql, (limit,)).fetchall()

    def save_decision(
        self, at: int, key: str, bar: int, close: float, version: int, action: str, reason: str
    ) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO decisions VALUES (?,?,?,?,?,?,?)",
                (key, bar, at, close, version, action, reason),
            )

    def trades(self) -> list[tuple[int, Trade]]:
        """All paper trades with their ids, oldest first."""
        rows = self.db.execute(
            "SELECT id, key, symbol, side, entry_ts, entry_price, entry_reason,"
            " exit_ts, exit_price, exit_reason FROM trades ORDER BY id"
        )
        return [(r[0], Trade(*r[1:])) for r in rows]

    def open_trade(self) -> tuple[int, Trade] | None:
        return next((t for t in self.trades() if t[1].exit_ts is None), None)

    def _close(self, trade_id: int, t: Trade) -> None:
        self.db.execute(
            "UPDATE trades SET exit_ts=?, exit_price=?, exit_reason=? WHERE id=?",
            (t.exit_ts, t.exit_price, t.exit_reason, trade_id),
        )

    def close_trade(self, trade_id: int, t: Trade) -> None:
        with self.db:
            self._close(trade_id, t)

    def switch_trade(self, version: int, opened: Trade, closed: tuple[int, Trade] | None) -> None:
        """Open a trade and close the opposite one, both or neither."""
        with self.db:
            if closed:
                self._close(*closed)
            self.db.execute(
                "INSERT INTO trades (version, key, symbol, side, entry_ts, entry_price,"
                " entry_reason) VALUES (?,?,?,?,?,?,?)",
                (
                    version, opened.key, opened.symbol, opened.side, opened.entry_ts,
                    opened.entry_price, opened.entry_reason,
                ),
            )  # fmt: skip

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
