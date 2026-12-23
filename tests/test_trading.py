"""The rule, the money, the live agent, and the live agent against the replay."""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta

import pytest

from crudehouse import session
from crudehouse.agent import TradingAgent
from crudehouse.config import IST, Settings
from crudehouse.paper import TICK, Trade, charges, summarize
from crudehouse.replay import contract_for, replay
from crudehouse.store import Store
from crudehouse.strategy import Params, build_bars, decide
from crudehouse.upstox.instruments import Contract
from crudehouse.upstox.rest import Candle

JAN = Contract("K1", "CRUDEOIL FUT 19 JAN 27", "CRUDEOIL", date(2027, 1, 19), 100)
FEB = Contract("K2", "CRUDEOIL FUT 19 FEB 27", "CRUDEOIL", date(2027, 2, 19), 100)
DAY = date(2026, 12, 23)


REVERSAL = Params(15, 3, "reversal")


def at(hour: int, minute: int = 0, second: int = 0, day: date = DAY) -> int:
    return int(datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=IST).timestamp())


def flat(ts: int, price: float) -> Candle:
    return Candle(ts, price, price, price, price, 1, None)


@pytest.fixture
def store():
    s = Store(":memory:")
    s.save_contracts([JAN, FEB])
    return s


@pytest.fixture
def agent(store):
    return TradingAgent(Settings(), store)


def quote(store, now, bid, ask, key="K1"):
    store.save_quote(key, now, ltp=(bid + ask) / 2, bid=bid, ask=ask)


def ready_to_buy(store):
    """21 finished 15-minute bars at 5000, then one closing at 5010 at 14:30."""
    store.save_candles("K1", [flat(at(9) + 60 * i, 5000) for i in range(315)])
    store.save_candles("K1", [flat(at(14, 15) + 60 * i, 5010) for i in range(15)])


# ------------------------------------------------------------------ rule
def test_hourly_bars_start_on_the_indian_hour():
    bars = build_bars([flat(at(9, 59), 1), flat(at(10), 2), flat(at(10, 59), 3)], Params(60, 2))
    assert [(b.ts, b.close) for b in bars] == [(at(9), 1), (at(10), 3)]


@pytest.mark.parametrize("last,target", [(103, 1), (97, -1), (100, None), (102, None), (98, None)])
def test_breakout_needs_a_close_outside_the_earlier_range(last, target):
    bars = [Candle(at(10) + 900 * i, 100, 102, 98, 100, 1, None) for i in range(3)]
    d = decide([*bars, Candle(at(10, 45), 100, 110, 90, last, 1, None)], Params(15, 3))
    assert d.target == target
    opposite = decide([*bars, Candle(at(10, 45), 100, 110, 90, last, 1, None)], REVERSAL)
    assert opposite.target == (-target if target else None)


@pytest.mark.parametrize("closes,target", [((1, 1, 1, 5), 1), ((5, 5, 5, 1), -1), ((2,) * 4, None)])
def test_average_rule_follows_the_newest_quarter(closes, target):
    bars = [flat(at(9, 45), 3), *(flat(at(10) + 900 * i, c) for i, c in enumerate(closes))]
    assert decide(bars, Params(15, 4, "average")).target == target


@pytest.mark.parametrize(
    ("moves", "target"),
    [([-1, 2, 1], 1), ([1, -2, -1], -1), ([1, 1, -1], None), ([1, 1, 0], None), ([1, -1, 1], None)],
)
def test_two_candles_of_one_color_decide(moves, target):
    bars = [Candle(at(10, 15 * i), 100, 103, 97, 100 + m, 1, 0) for i, m in enumerate(moves)]
    assert decide(bars, Params(15, 2, "candles")).target == target


def test_rule_with_a_start_hour_stays_out_until_then():
    def last_bar(start):
        bars = [flat(start - 900 * i, 100) for i in (3, 2, 1)] + [flat(start, 200)]
        return decide(bars, Params(15, 3, "breakout", 17)).target

    assert last_bar(at(16, 30)) is None  # this bar ends at 16:45
    assert last_bar(at(16, 45)) == 1  # and this one at 17:00


def test_rules_saved_before_the_new_settings_still_load():
    assert Params.from_json('{"bar_minutes": 15, "lookback": 20}') == Params()


def test_rule_waits_for_enough_bars():
    assert decide([flat(0, 1)] * 3, Params(15, 3)).target is None


# ----------------------------------------------------------------- money
def test_charges_match_a_hand_calculation():
    # turnover 5,00,000: (20 + 10.50 exchange + 0.50 SEBI) x 1.18 GST = 36.58
    assert charges(1, 5000) == 46.58  # plus stamp duty 10
    assert charges(-1, 5000) == 86.58  # plus CTT 50


def test_net_profit_and_drawdown():
    def trade(side, start, end, ts):
        return Trade("K", "S", side, ts, start, "").close(ts + 1, end, "")

    win, loss = trade(1, 5000, 5010, 1), trade(-1, 5000, 5010, 2)
    assert win.net() == pytest.approx(1000 - win.costs)
    assert loss.net() == pytest.approx(-1000 - loss.costs)
    s = summarize([win, loss, Trade("K", "S", 1, 9, 1.0, "still open")])
    assert (s.trades, s.wins) == (2, 1)
    assert s.worst_drawdown == pytest.approx(-loss.net())


# --------------------------------------------------------------- session
def test_close_follows_us_summer_time():
    assert session.close_at(date(2026, 12, 23)).strftime("%H:%M") == "23:55"
    assert session.close_at(date(2026, 7, 1)).strftime("%H:%M") == "23:30"


def test_contract_changes_three_days_before_expiry():
    assert contract_for([JAN, FEB], date(2027, 1, 16)) == JAN
    assert contract_for([JAN, FEB], date(2027, 1, 17)) == FEB


# ------------------------------------------------------------ live agent
def test_buys_at_the_ask_once_and_explains_why(agent, store):
    ready_to_buy(store)
    now = at(14, 30, 5)
    quote(store, now, 5010, 5012)
    assert "above" in agent.step(now)
    agent.step(now + 20)
    [(_, t)] = store.trades()
    assert (t.side, t.entry_price, t.exit_ts) == (1, 5012, None)
    assert "above the 20-bar high 5000" in t.entry_reason
    d = store.last_decision()
    assert (d["action"], d["version"], d["close"]) == ("buy", 1, 5010)


def test_a_new_agent_after_a_restart_does_not_repeat_the_trade(agent, store):
    ready_to_buy(store)
    quote(store, at(14, 30, 5), 5010, 5012)
    agent.step(at(14, 30, 5))
    TradingAgent(Settings(), store).step(at(14, 30, 30))
    assert len(store.trades()) == 1


def test_no_trade_without_a_fresh_quote_then_trades_when_it_arrives(agent, store):
    ready_to_buy(store)
    quote(store, at(14, 28), 5010, 5012)
    assert "no fresh price" in agent.step(at(14, 30, 5))
    assert store.trades() == []
    quote(store, at(14, 31, 5), 5010, 5013)
    agent.step(at(14, 31, 5))
    assert store.trades()[0][1].entry_price == 5013


def test_old_signal_is_not_traded(agent, store):
    ready_to_buy(store)
    quote(store, at(14, 40), 5010, 5012)
    assert "next 15-minute bar" in agent.step(at(14, 40))
    assert store.trades() == []


def test_waits_for_a_late_last_minute(agent, store):
    ready_to_buy(store)
    store.db.execute("DELETE FROM candles WHERE ts=?", (at(14, 29),))
    quote(store, at(14, 30, 5), 5010, 5012)
    assert "last minute" in agent.step(at(14, 30, 5))
    quote(store, at(14, 31, 5), 5010, 5012)
    agent.step(at(14, 31, 5))
    assert len(store.trades()) == 1


def test_position_is_closed_before_the_market_closes(agent, store):
    ready_to_buy(store)
    quote(store, at(14, 30, 5), 5010, 5012)
    agent.step(at(14, 30, 5))
    quote(store, at(23, 45, 5), 5020, 5022)
    agent.step(at(23, 45, 5))
    t = store.trades()[0][1]
    assert (t.exit_price, t.exit_reason) == (5020, "End of the trading day.")
    assert agent.step(at(23, 46, 5)) == "Finished for the day."


def test_position_left_in_an_expired_contract_is_closed(agent, store):
    store.save_candles("K1", [flat(at(9), 5030)])
    store.switch_trade(1, Trade("K1", "S", 1, at(9), 5000, ""), None)
    agent.step(at(10, day=date(2027, 1, 25)))
    assert store.trades()[0][1].exit_price == 5030


def test_two_open_trades_are_impossible(store):
    t = Trade("K1", "S", 1, 1, 5000, "")
    store.switch_trade(1, t, None)
    with pytest.raises(Exception, match="UNIQUE"):
        store.switch_trade(1, t, None)


# ------------------------------------------------------- live equals replay
def test_live_agent_and_replay_make_the_same_trades(agent, store):
    """Three days of random prices, stepped minute by minute and then replayed."""
    fast = Params(5, 6)
    store.db.execute("UPDATE strategies SET params=?", (fast.to_json(),))
    rng, price, candles = random.Random(7), 5000.0, []
    days = [DAY + timedelta(days=i) for i in range(3)]
    for day in days:
        for i in range((at(23, 55, day=day) - at(9, day=day)) // 60):
            start = price
            price += rng.choice([-3, -2, -1, 0, 1, 2, 3])
            candles.append(
                Candle(
                    at(9, day=day) + 60 * i,
                    start,
                    max(start, price),
                    min(start, price),
                    price,
                    5,
                    None,
                )
            )
    for i, c in enumerate(candles):
        store.save_candles("K1", [c])
        if i + 1 < len(candles):
            following = candles[i + 1].open
            quote(store, c.ts + 65, following - TICK, following + TICK)
        agent.step(c.ts + 65)

    def view(trades):
        return [
            (t.side, t.entry_ts // 60, t.entry_price, t.exit_ts // 60, t.exit_price, t.entry_reason)
            for t in trades
        ]

    live = view(t for _, t in store.trades())
    assert len(live) >= 20 and {t[0] for t in live} == {1, -1}
    assert live == view(replay(store, [JAN, FEB], fast, days[0], days[-1]))
