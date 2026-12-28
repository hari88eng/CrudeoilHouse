from __future__ import annotations

import json
import random
import re
import sqlite3
from datetime import date, datetime, timedelta

import pytest

from crudehouse import desk, session
from crudehouse.config import IST
from crudehouse.desk import BASELINE, trade_contract
from crudehouse.replay import replay_contract
from crudehouse.rules import GUIDE, Rule, RuleError, evaluate
from crudehouse.share import share
from crudehouse.store import Store
from crudehouse.strategy import Params, build_bars
from crudehouse.upstox.instruments import Contract
from crudehouse.upstox.rest import Candle

START = date(2026, 11, 2)  # a Monday
CONTRACT = Contract("K1", "CRUDEOIL FUT 18 FEB 27", "CRUDEOIL", date(2027, 2, 18), 100, "U")


def weekdays(count):
    days = [START + timedelta(days=i) for i in range(count * 2)]
    return [d for d in days if d.weekday() < 5][:count]


def noise(days, seed=1):
    """A random walk with a candle for every minute."""
    r, price, out = random.Random(seed), 6000.0, []
    for day in days:
        for i in range(885):
            start, price = price, price + r.choice((-4, -2, -1, 0, 1, 2, 4))
            high, low = max(start, price) + r.randint(0, 2), min(start, price) - r.randint(0, 2)
            out.append(
                Candle(session.opens_at(day) + i * 60, start, high, low, price, r.randint(1, 9), 1)
            )
    return out


def at(day, hour, minute=0):
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST).timestamp())


def path(*prices, day=START):
    """One candle a minute from 9:00, each moving from the price before to the next one."""
    return [
        Candle(at(day, 9) + i * 60, a, max(a, b), min(a, b), b, 1, 1)
        for i, (a, b) in enumerate(zip(prices, prices[1:], strict=False))
    ]


# ---------------------------------------------------------------- formulas
EVERY = [
    "sma(close, 5)", "ema(close, 5)", "stdev(close, 5)", "highest(high, 5)", "lowest(low, 5)[2]",
    "rsi(14)", "atr(14)", "vwap()", "supertrend(10, 3)", "range_high(30)", "range_low(30)",
    "cross_up(close, sma(close, 9))", "cross_down(close, vwap())", "prev_high", "prev_low",
    "prev_close", "day_open", "time >= 930 and not close > open", "min(open, close) - abs(-2.5)",
    "100 < close < 9000 or volume / 2 == 1",
]  # fmt: skip


@pytest.mark.parametrize("formula", EVERY)
def test_no_formula_can_see_the_future(formula):
    bars = build_bars(noise(weekdays(3)), Params(15))
    whole = evaluate(formula, bars)
    assert len(whole) == len(bars) and whole[-1] is not None
    for n in (1, 7, 60, 100, 130):
        assert evaluate(formula, bars[:n]) == whole[:n]


def test_formulas_match_hand_calculations():
    bars = path(10, 12, 11, 15, 15)
    assert evaluate("close", bars) == [12, 11, 15, 15]
    assert evaluate("sma(close, 2)", bars) == [None, 11.5, 13, 15]
    assert evaluate("ema(close, 3)", bars)[-2:] == [pytest.approx(38 / 3), pytest.approx(83 / 6)]
    assert evaluate("close > highest(high, 2)[1]", bars) == [None, None, True, False]
    assert evaluate("cross_up(close, 14)", bars) == [None, False, True, False]
    assert evaluate("rsi(3)", bars)[-1] == pytest.approx(80)  # up 4, down 1
    assert evaluate("atr(2)", bars)[1:] == [1.5, 2.75, 1.375]
    assert evaluate("close / 0", bars) == [None] * 4


def test_the_opening_range_and_the_day_before():
    bars = build_bars(noise(weekdays(2)), Params(15))
    first, second = bars[:59], bars[59:]
    assert evaluate("range_high(30)", bars)[59:61] == [None, max(b.high for b in second[:2])]
    assert evaluate("prev_low", bars)[58:60] == [None, min(b.low for b in first)]
    assert evaluate("time", bars)[59] == 915


@pytest.mark.parametrize(
    "formula",
    [
        "__import__('os')", "close.real", "close[-1]", "close[0]", "ema(close, 0)", "ema(close)",
        "sma(close, 1.5)", "open(1)", "[1]", "close if 1 else 2", "9 ** 9", "'a'", "", "price",
        "lambda: 1", "sma(close, 501)", "close and " * 60 + "close",
    ],
)  # fmt: skip
def test_anything_but_a_formula_is_refused(formula):
    with pytest.raises(RuleError):
        evaluate(formula, noise(weekdays(1))[:9])


@pytest.mark.parametrize(
    "change",
    [
        {"name": "../x"}, {"name": None}, {"bar_minutes": "15"}, {"bar_minutes": 0}, {"buy": ""},
        {"start": "9"}, {"size": 5}, {"stop": "atr(x)"},
    ],
)  # fmt: skip
def test_a_rule_file_with_a_mistake_is_refused(change):
    good = {"name": "good", "buy": "close > open"}
    assert Rule.from_json(json.dumps(good)).bar_minutes == 15
    with pytest.raises(RuleError):
        Rule.from_json(json.dumps(good | change))


# ------------------------------------------------------------------ trading
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_baseline_trades_exactly_like_the_main_program(seed):
    days, candles = weekdays(5), noise(weekdays(5), seed)
    expected = replay_contract(CONTRACT, candles, Params(), set(days))
    trades = trade_contract("K1", "S", candles, BASELINE, set(days))
    assert len(expected) > 5
    assert [t.net() for t in trades] == [t.net() for t in expected]
    assert [t.entry_ts for t in trades] == [t.entry_ts for t in expected]


def one(rule, candles, **more):
    return trade_contract("K1", "S", candles, Rule("rule", bar_minutes=1, **rule), {START}, **more)


def test_stop_target_and_the_worse_of_the_two():
    up = {"buy": "close == 101", "stop": "5", "target": "5"}
    [t] = one(up, path(100, 101, 103, 107, 108))  # in at 102, target 107
    assert (t.entry_price, t.exit_price, t.exit_reason) == (102, 107, "Target at 107.")
    [t] = one(up, path(100, 101, 99, 96))
    assert (t.exit_price, t.exit_reason) == (96, "Stop at 97.")
    both = [*path(100, 101), Candle(at(START, 9, 1), 101, 120, 80, 100, 1, 1)]
    assert one(up, both)[0].exit_reason == "Stop at 97."
    gap = [*path(100, 101, 101), Candle(at(START, 9, 2), 90, 91, 89, 90, 1, 1)]
    assert one(up, gap)[0].exit_price == 89


def test_exit_signal_leaves_without_the_opposite_trade():
    rule = {"buy": "close == 101", "exit_buy": "close == 105"}
    [t] = one(rule, path(100, 101, 105, 105, 106))
    assert (t.exit_price, t.exit_reason) == (104, "Exit signal.")


def test_no_new_trade_outside_the_hours():
    candles = path(100, 101, 102, 103, 104, 105, 106)
    assert one({"buy": "close > open", "start": "09:30"}, candles) == []
    [t] = one({"buy": "close > open", "start": "09:03"}, candles)
    assert t.entry_ts == at(START, 9, 3)


# -------------------------------------------------------------------- desk
@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Runs desk commands against prices copied from a live database, as on the real machine."""
    monkeypatch.setenv("DESK_DIR", str(tmp_path / "shared"))
    monkeypatch.setenv("DESK_PRICES", str(tmp_path / "prices.db"))
    (tmp_path / "shared" / "rules").mkdir(parents=True)
    live = Store(tmp_path / "live.db")
    live.save_contracts([CONTRACT])
    candles = noise(weekdays(40))

    def go(now, *args, fails=False):
        live.save_candles("K1", [c for c in candles if c.ts + 60 <= now])
        share(tmp_path / "live.db", tmp_path / "prices.db")
        assert desk.main(list(args), now) == int(fails)
        return capsys.readouterr().out

    go.folder = tmp_path / "shared" / "rules"
    return go


def write(run, name, **rule):
    f = run.folder / f"{name}.json"
    f.write_text(json.dumps({"name": name, **rule}))
    return str(f)


ALWAYS = {"buy": "close > open", "sell": "close < open", "bar_minutes": 60}


def test_a_rule_goes_from_file_to_verdict(run):
    days = weekdays(40)
    f = write(run, "swing", **ALWAYS)
    now = at(days[20], 12)
    assert "Not tested yet: swing.json" in run(now, "results")
    assert "Test this rule first" in run(now, "start", f, fails=True)
    out = run(now, "test", f)
    assert "on 20 past days" in out and "so far: 1." in out
    assert "cannot be changed" in run(now, "start", f)
    assert "0 of 10 full days" in run(now + 60, "results")
    later = run(at(days[22], 12), "results")
    assert "1 of 10 full days" in later and "Open now" in later and "Not tested" not in later
    final = run(at(days[31], 12), "results")
    assert "1 judged" in final and "swing: FAILED" in final
    # Judged once: later days change nothing, and it trades no more.
    assert run(at(days[36], 12), "results").splitlines()[1:] == final.splitlines()[1:]
    assert "not trading" in run(at(days[36], 12), "stop", "swing", "old", fails=True)


def test_only_prices_after_the_start_count(run):
    days = weekdays(40)
    f, now = write(run, "swing", **ALWAYS), at(days[20], 12)
    run(now, "test", f)
    run(now, "start", f)
    assert "No trades yet." in run(now, "trades", "swing")
    first = run(at(days[21], 20), "trades", "swing").splitlines()
    assert first[0].startswith(f"{days[20]:%d %b %Y} 1")
    # What happened stays the same when more days arrive; only the open trade can close.
    assert run(at(days[23], 12), "trades", "swing").splitlines()[: len(first) - 1] == first[:-1]


def test_a_started_rule_is_frozen_and_repeats_are_refused(run):
    now = at(weekdays(40)[20], 12)
    f = write(run, "swing", **ALWAYS)
    run(now, "test", f)
    run(now, "start", f)
    write(run, "swing", **ALWAYS | {"bar_minutes": 30})
    run(now, "test", f)
    assert "name swing is taken" in run(now, "start", f, fails=True)
    copy = write(run, "copy", **ALWAYS | {"buy": "close>open"})
    assert "same rule as swing" in run(now, "start", copy, fails=True)


def test_five_at_a_time_and_a_stopped_rule_stays_visible(run):
    days = weekdays(40)
    now = at(days[20], 12)
    files = [write(run, f"r{i}", **ALWAYS | {"bar_minutes": 10 + i}) for i in range(6)]
    for f in files:
        run(now, "test", f)
    for f in files[:5]:
        run(now, "start", f)
    assert "5 rules are being tested" in run(now, "start", files[5], fails=True)
    run(at(days[21], 13, 7), "stop", "r0", "too", "slow")
    run(at(days[21], 13, 7), "start", files[5])
    out = run(at(days[23], 12), "results")
    assert "r0: STOPPED, 0 of 10 full days done; stopped by hand: too slow." in out
    last = run(at(days[23], 12), "trades", "r0").splitlines()[-1]
    assert f"{days[21]:%d %b %Y} 13:07" in last and "The rule was stopped." in last


def test_help_needs_no_prices_and_missing_prices_are_explained(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DESK_DIR", str(tmp_path))
    monkeypatch.setenv("DESK_PRICES", str(tmp_path / "none.db"))
    assert desk.main(["help"]) == 0
    assert "cross_up" in capsys.readouterr().out
    assert desk.main(["results"]) == 1
    assert "There are no prices" in capsys.readouterr().out


def test_the_example_in_the_help_is_a_valid_rule():
    example = GUIDE[GUIDE.index("{") : GUIDE.index("}") + 1]
    settings = re.sub(r"(?<=\S)    +.*", "", example)  # drop the explanations
    assert Rule.from_json(settings).stop == "2 * atr(14)"


# ------------------------------------------------------------------- copy
def test_the_copy_holds_prices_only_and_follows_corrections(tmp_path):
    live = Store(tmp_path / "live.db")
    live.save_contracts([CONTRACT])
    candles = path(10, 11, 12)
    live.save_candles("K1", candles)
    live.set_state("secret", "x", 1)
    copy = tmp_path / "prices.db"
    assert share(tmp_path / "live.db", copy) == 3
    assert share(tmp_path / "live.db", copy) == 0
    live.save_candles("K1", [Candle(candles[0].ts, 1, 2, 1, 2, 5, 1)])
    assert share(tmp_path / "live.db", copy) == 1
    db = sqlite3.connect(copy)
    assert db.execute("SELECT count(*) FROM state").fetchone() == (0,)
    assert Store(copy, read_only=True).candles("K1") == live.candles("K1")
    assert db.execute("PRAGMA journal_mode").fetchone() == ("delete",)  # readable by other users
