"""A copy of the prices for other programs on this machine, such as Timon's agents.

They run as another Linux user, so they can neither open the live database nor the tokens beside
it. The copy holds contracts and candles only.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from crudehouse.store import SCHEMA

TABLES = ("contracts", "candles")


def share(source: Path, target: Path) -> int:
    """Bring the copy up to date. Returns how many rows were added or corrected."""
    db = sqlite3.connect(target.resolve().as_uri(), uri=True, timeout=30)
    try:
        db.executescript(SCHEMA)
        db.execute("ATTACH ? AS live", (source.resolve().as_uri() + "?mode=ro",))
        before = db.total_changes
        with db:
            for t in TABLES:
                db.execute(
                    f"INSERT OR REPLACE INTO main.{t}"
                    f" SELECT * FROM live.{t} EXCEPT SELECT * FROM main.{t}"
                )
        return db.total_changes - before
    finally:
        db.close()
