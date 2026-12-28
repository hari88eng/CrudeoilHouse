"""The research agent: looks for a better rule, and proves it on days it has not seen.

Each night it does two things.

1. Search. When nothing is being tested, it replays every rule in the grid and picks the best of
   each kind, using only days up to a cutoff. These are the challengers.
2. Exam. Challengers and the current rule are compared on the days after that cutoff. After
   EXAM_DAYS days a challenger replaces the current rule if it made a profit and beat the current
   rule steadily, not through one or two lucky days. The others are rejected and a new search
   starts.

So a rule is never judged on the days that were used to choose it, and each batch of days judges
only one group of challengers. The first cutoff lies EXAM_DAYS in the past, so the first verdict
comes on the first night.
"""

from __future__ import annotations

import json
import os
import statistics
from collections.abc import Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import date

from crudehouse import session
from crudehouse.paper import Trade
from crudehouse.replay import days_by_contract, replay_contract
from crudehouse.store import Store
from crudehouse.strategy import Params
from crudehouse.upstox.instruments import Contract
from crudehouse.upstox.rest import Candle

EXAM_DAYS = 10
SEARCH_DAYS = 60  # the market changes, so older days are left out
MIN_SEARCH_DAYS = 15
MIN_SEARCH_TRADES = 15
MIN_EXAM_TRADES = 5
# How steadily a challenger must beat the current rule: a paired t-statistic of the daily results.
# On 24 random price histories, "made more money" alone promoted a useless rule 18 times. Asking
# for a profit and this lead as well, it happened twice.
MIN_LEAD = 1.5
BUSY_DAY = 0.7  # share of minutes with a trade; quieter days would give unreal fills
WORKERS = max(1, min(6, (os.cpu_count() or 2) - 2))  # leaves room for the recorder

GRID = [
    Params(bar, lookback, rule, start)
    for rule in ("breakout", "reversal", "average")
    for bar in (5, 15, 30, 60)
    for lookback in (10, 20, 40, 80)
    for start in (9, 17)
]

Daily = dict[date, list[float]]  # the net result of each trade, by day


@dataclass(frozen=True)
class Market:
    """The stored prices, reduced to the days worth replaying."""

    contracts: list[Contract]
    candles: dict[str, list[Candle]]
    days: list[date]


def load_market(store: Store, symbol: str, now: float) -> Market:
    """Finished, busy days only, each with the contract the trading agent would have used."""
    today = session.day_of(now)
    contracts = store.contracts(symbol, date(2000, 1, 1))
    candles = {c.key: store.candles(c.key) for c in contracts}
    minutes: dict[tuple[str, date], int] = {}
    for key, rows in candles.items():
        for c in rows:
            at = (key, session.day_of(c.ts))
            minutes[at] = minutes.get(at, 0) + 1
    seen = sorted({day for _, day in minutes if day < today})
    days = []
    for key, own in days_by_contract(contracts, seen).items():
        for day in own:
            full = (session.close_at(day).timestamp() - session.opens_at(day)) / 60
            if minutes.get((key, day), 0) >= BUSY_DAY * full:
                days.append(day)
    return Market(contracts, candles, sorted(days))


def results(market: Market, params: Params) -> Daily:
    """Replay one rule over every day. Days do not affect each other, so they can be split later."""
    out: Daily = {day: [] for day in market.days}
    for key, days in days_by_contract(market.contracts, market.days).items():
        contract = next(c for c in market.contracts if c.key == key)
        trades: list[Trade] = replay_contract(contract, market.candles[key], params, days)
        for t in trades:
            out[session.day_of(t.entry_ts)].append(t.net())
    return out


_market: Market | None = None


def _start_worker(market: Market) -> None:
    global _market
    _market = market


def _work(params: Params) -> Daily:
    assert _market is not None
    return results(_market, params)


def replay_all(market: Market, rules: Sequence[Params]) -> dict[Params, Daily]:
    with ProcessPoolExecutor(WORKERS, initializer=_start_worker, initargs=(market,)) as pool:
        return dict(zip(rules, pool.map(_work, rules), strict=True))


def total(daily: Daily, days: Iterable[date]) -> tuple[float, int]:
    nets = [n for day in days for n in daily[day]]
    return round(sum(nets), 2), len(nets)


def score(daily: Daily, days: Sequence[date]) -> float:
    """Average daily result divided by how much it swings: steady gains beat one lucky day."""
    each = [sum(daily[day]) for day in days]
    swing = statistics.pstdev(each)
    return statistics.fmean(each) / swing if swing else 0.0


def lead(new: Daily, current: Daily, days: Sequence[date]) -> float:
    """Average daily advantage over the current rule, divided by its uncertainty."""
    gains = [sum(new[d]) - sum(current[d]) for d in days]
    if len(gains) < 2 or not (spread := statistics.stdev(gains)):
        return 0.0
    return statistics.fmean(gains) / (spread / len(gains) ** 0.5)


def pick(found: dict[Params, Daily], current: Params, days: Sequence[date]) -> list[Params]:
    """The best rule of each kind, if it scored above both zero and the current rule."""
    bar = max(0.0, score(found[current], days))
    best: dict[str, tuple[float, Params]] = {}
    for params, daily in found.items():
        if params == current or total(daily, days)[1] < MIN_SEARCH_TRADES:
            continue
        s = score(daily, days)
        if s > bar and s > best.get(params.rule, (0.0,))[0]:
            best[params.rule] = (s, params)
    return [params for _, params in sorted(best.values(), key=lambda x: -x[0])]


def compare(store: Store, symbol: str, now: float) -> list[str]:
    """Two ideas and the current rule over every stored busy day. Changes nothing."""
    _, current = store.active_strategy()
    market = load_market(store, symbol, now)
    if not market.days:
        return ["There are no full days of prices yet."]
    minutes = (5, 15, 30, 60)
    ideas = [Params(m, 2, "candles") for m in minutes] + [Params(m) for m in minutes]
    found = replay_all(market, list(dict.fromkeys([*ideas, current])))
    recent = market.days[-EXAM_DAYS:]
    lines = [
        f"{len(market.days)} days, {market.days[0]:%d %b %Y} to {market.days[-1]:%d %b %Y}."
        " 1 lot, net Rs after charges and 1 tick of slippage per order.",
        f"{'Rule':<44}{'Trades':>7}{'Winners':>9}{'Net':>12}{'Worst day':>12}"
        f"{f'Last {len(recent)} days':>14}",
    ]
    for params, daily in found.items():
        nets = [n for day in market.days for n in daily[day]]
        won = sum(n > 0 for n in nets) / len(nets) if nets else 0
        worst = min(sum(daily[day]) for day in market.days)
        name = params.describe() + (" (in use)" if params == current else "")
        lines.append(
            f"{name:<44}{len(nets):>7}{won:>9.0%}{sum(nets):>12,.0f}{worst:>12,.0f}"
            f"{total(daily, recent)[0]:>14,.0f}"
        )
    return lines


def _exam(store: Store, found: dict[Params, Daily], current: Params, days: list[date]) -> list[str]:
    """Compare the challengers with the current rule on the days since they were chosen."""
    testing = store.challengers("testing")
    unseen = [d for d in days if str(d) > testing[0]["learned_through"]]
    current_net, _ = total(found[current], unseen)
    lines, passed = [], []
    for row in testing:
        params = Params.from_json(row["params"])
        net, trades = total(found[params], unseen)
        ahead = lead(found[params], found[current], unseen)
        exam = {
            "days": len(unseen), "needed": EXAM_DAYS, "net": net, "trades": trades,
            "current_net": current_net,
            "lead": round(ahead, 2), "lead_needed": MIN_LEAD,
        }  # fmt: skip
        store.save_exam(row["id"], json.dumps(exam))
        lines.append(
            f"{params.describe()}: Rs {net:,.0f} in {trades} trades over {len(unseen)} unseen days."
            f" Current rule: Rs {current_net:,.0f}."
        )
        if trades >= MIN_EXAM_TRADES and net > 0 and ahead >= MIN_LEAD:
            passed.append((net, row["id"], params))
    return (
        lines if len(unseen) < EXAM_DAYS else lines + [_judge(store, passed, current_net, unseen)]
    )


def _judge(
    store: Store, passed: list[tuple[float, int, Params]], current_net: float, unseen: list[date]
) -> str:
    at = int(session.close_at(unseen[-1]).timestamp())
    if not passed:
        store.judge(at, None, "")
        return "No new rule clearly beat the current one, so it stays."
    net, winner, params = max(passed, key=lambda x: x[0])
    note = (
        f"Made Rs {net:,.0f} against Rs {current_net:,.0f} for the rule before it,"
        f" on {len(unseen)} unseen days to {unseen[-1]:%d %b %Y}."
    )
    version = store.judge(at, winner, note)
    return f"Version {version} is now in use: {params.describe()}. {note}"


def _search(
    store: Store, found: dict[Params, Daily], current: Params, days: list[date], now: float
) -> str:
    """Choose new challengers. The first time, the newest days are held back as their exam."""
    first = not store.challengers()
    known = (days[:-EXAM_DAYS] if first else days)[-SEARCH_DAYS:]
    if len(known) < MIN_SEARCH_DAYS:
        return f"Needs {MIN_SEARCH_DAYS} busy days to search; there are {max(0, len(known))}."
    chosen = pick(found, current, known)
    for params in chosen:
        net, trades = total(found[params], known)
        training = {"days": len(known), "net": net, "trades": trades}
        store.add_challenger(params, int(now), known[-1], json.dumps(training))
    tried = f"Tried {len(found)} rules on {len(known)} days"
    if not chosen:
        return f"{tried}. None looked better than the current one."
    return f"{tried} and is testing: {'; '.join(p.describe() for p in chosen)}."


def research(store: Store, symbol: str, now: float) -> list[str]:
    """One night's work. Running it twice on the same day changes nothing."""
    store.drop_repeated_tests()
    _, current = store.active_strategy()
    market = load_market(store, symbol, now)
    testing = [Params.from_json(r["params"]) for r in store.challengers("testing")]
    rules = list(dict.fromkeys([current, *testing, *GRID]))
    found = replay_all(market, rules)
    lines = []
    if not testing:
        lines.append(_search(store, found, current, market.days, now))
    if store.challengers("testing"):
        lines += _exam(store, found, current, market.days)
        if not store.challengers("testing"):  # judged, so look for the next ones
            _, current = store.active_strategy()
            lines.append(_search(store, found, current, market.days, now))
            if store.challengers("testing"):
                _exam(store, found, current, market.days)
    verdict = next((x for x in lines if x.startswith(("Version", "No new rule"))), "")
    store.set_state("research agent", f"{verdict} {_doing(store, lines)}".strip(), now)
    return lines


def _doing(store: Store, lines: list[str]) -> str:
    testing = store.challengers("testing")
    if not testing:
        return lines[-1]
    exam = json.loads(testing[0]["exam"])
    rules = "1 new rule" if len(testing) == 1 else f"{len(testing)} new rules"
    return f"Testing {rules}: {exam['days']} of {EXAM_DAYS} unseen days done."
