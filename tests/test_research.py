from __future__ import annotations

import json
import math
import random
from datetime import date, timedelta

import pytest

from crudehouse import research as r
from crudehouse import session
from crudehouse.store import Store
from crudehouse.strategy import Params
from crudehouse.upstox.instruments import Contract
from crudehouse.upstox.rest import Candle

FIRST = date(2026, 11, 2)
CONTRACT = Contract("K", "CRUDEOIL FUT", "CRUDEOIL", date(2027, 6, 21), 100)
CURRENT, WAVES = Params(), Params(15, 10, "average")


def add_day(store, day, kind="waves", minutes=880):
    """ "waves" swings around 5000, which suits a quick rule. "chop" swings too fast for it."""
    start, rng = session.opens_at(day), random.Random(day.toordinal())
    rows, last = [], 5000.0
    for i in range(minutes):
        move = 60 * math.sin(i / (60 if kind == "waves" else 11))
        price = round(5000 + move + rng.gauss(0, 1))
        high, low = max(last, price), min(last, price)
        rows.append(Candle(start + 60 * i, last, high, low, price, 5, None))
        last = price
    store.save_candles("K", rows)


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(r, "GRID", [WAVES, Params(15, 40)])
    monkeypatch.setattr(r, "WORKERS", 2)
    s = Store(":memory:")
    s.save_contracts([CONTRACT])
    return s


def fill(store, first, count, kind="waves"):
    for i in range(count):
        add_day(store, first + timedelta(days=i), kind)


def run(store, days_after_first):
    """A run at 00:20 on the given day, so that day itself has not happened."""
    return r.research(
        store, "CRUDEOIL", session.opens_at(FIRST + timedelta(days=days_after_first)) - 31000
    )


def test_a_better_rule_is_promoted_and_the_trading_agent_gets_it(store):
    fill(store, FIRST, 30)
    run(store, 30)
    assert store.active_strategy() == (2, WAVES)
    [won] = [c for c in store.challengers() if c["status"] == "promoted"]
    exam = json.loads(won["exam"])
    assert exam["days"] == 10 and exam["net"] > exam["current_net"]
    assert won["learned_through"] == str(FIRST + timedelta(days=19))
    assert "unseen days" in store.strategies()[0]["note"]


def test_the_exam_days_cannot_influence_the_choice(store):
    """Waves while learning, chop in the exam: it must still be chosen, and then fail."""
    fill(store, FIRST, 20)
    fill(store, FIRST + timedelta(days=20), 10, "chop")
    run(store, 30)
    assert store.active_strategy()[0] == 1
    tried = store.challengers()[-1]
    assert Params.from_json(tried["params"]) == WAVES and tried["status"] == "rejected"


def test_one_lucky_day_is_not_enough():
    days = [FIRST + timedelta(days=i) for i in range(10)]
    current = {d: [0.0] for d in days}
    lucky = {d: [50000.0 if d == FIRST else -100.0] for d in days}
    steady = {d: [1000.0 + 300 * (i % 3)] for i, d in enumerate(days)}
    assert r.lead(lucky, current, days) < r.MIN_LEAD < r.lead(steady, current, days)


def test_later_exams_wait_for_ten_new_days(store):
    fill(store, FIRST, 30, "chop")
    store.add_challenger(WAVES, 0, FIRST + timedelta(days=29), "{}")
    fill(store, FIRST + timedelta(days=30), 9)
    run(store, 39)
    [c] = store.challengers()
    assert c["status"] == "testing" and json.loads(c["exam"])["days"] == 9
    assert store.active_strategy()[0] == 1
    fill(store, FIRST + timedelta(days=39), 1)
    run(store, 40)
    assert store.active_strategy() == (2, WAVES)


def test_running_twice_changes_nothing(store):
    fill(store, FIRST, 30)
    run(store, 30)
    before = [tuple(c) for c in store.challengers()], store.active_strategy()
    run(store, 30)
    assert before == ([tuple(c) for c in store.challengers()], store.active_strategy())


def test_today_and_quiet_days_are_left_out(store):
    fill(store, FIRST, 2)
    add_day(store, FIRST + timedelta(days=2), minutes=300)
    add_day(store, FIRST + timedelta(days=3))
    noon = session.opens_at(FIRST + timedelta(days=3)) + 3 * 3600
    assert r.load_market(store, "CRUDEOIL", noon).days == [FIRST, FIRST + timedelta(days=1)]


def test_too_little_data_is_reported(store):
    fill(store, FIRST, 5)
    assert "Needs 15 busy days" in run(store, 5)[0]
    assert "Needs" in store.states()[0]["value"]


def test_grid_has_no_repeats():
    assert len(set(r.GRID)) == len(r.GRID) == 96


def test_compare_shows_every_rule_and_changes_nothing(store):
    fill(store, FIRST, 12)
    before = list(store.db.iterdump())
    lines = r.compare(store, "CRUDEOIL", session.opens_at(FIRST + timedelta(days=30)))
    assert sum("candles in a row" in x for x in lines) == 4
    assert sum("(in use)" in x for x in lines) == 1
    assert list(store.db.iterdump()) == before


def test_overlapping_runs_do_not_test_a_rule_twice(store):
    for _ in range(2):
        store.add_challenger(WAVES, 1, FIRST, "{}")
    assert len(store.challengers("testing")) == 1
    store.db.execute(  # what an older version could leave behind
        "INSERT INTO challengers (params, proposed_at, learned_through, training, status)"
        " SELECT params, proposed_at, learned_through, training, status FROM challengers"
    )
    first = store.challengers()[-1]["id"]
    store.drop_repeated_tests()
    assert [row["id"] for row in store.challengers()] == [first]
