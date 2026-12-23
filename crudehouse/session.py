"""MCX crude trading hours, in IST."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from crudehouse.config import IST

NEW_YORK = ZoneInfo("America/New_York")
FLAT_BEFORE_CLOSE = timedelta(minutes=10)


def close_at(day: date) -> datetime:
    """MCX closes at 23:30 while the US is on summer time, otherwise 23:55."""
    noon = datetime.combine(day, time(12), NEW_YORK)
    summer = bool(noon.dst())
    return datetime.combine(day, time(23, 30) if summer else time(23, 55), IST)


def day_of(ts: float) -> date:
    return datetime.fromtimestamp(ts, IST).date()


def flat_from(day: date) -> int:
    """From this moment (epoch seconds) positions are closed and none are opened."""
    return int((close_at(day) - FLAT_BEFORE_CLOSE).astimezone(UTC).timestamp())


def opens_at(day: date) -> int:
    return int(datetime.combine(day, time(9), IST).timestamp())
