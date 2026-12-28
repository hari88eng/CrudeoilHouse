"""The paper desk: paper accounts for rules that Timon's agents write.

Commands: help, test FILE, start FILE, results, trades NAME, stop NAME REASON.

A started rule is frozen and trades 1 lot on paper from that moment. Its trades are worked out from
the recorded prices, so nothing has to keep running and no agent can change a result. After
EXAM_DAYS full days it is judged once, against a simple breakout on the same days.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from crudehouse import session
from crudehouse.config import IST
from crudehouse.paper import TICK, Trade, summarize
from crudehouse.replay import FILL_WITHIN_S, days_by_contract
from crudehouse.research import EXAM_DAYS, MIN_EXAM_TRADES, MIN_LEAD, lead, load_market
from crudehouse.rules import GUIDE, Rule, RuleError, evaluate
from crudehouse.store import Store
from crudehouse.strategy import Params, build_bars
from crudehouse.upstox.rest import Candle

SYMBOL = "CRUDEOIL"
MAX_TESTING = 5  # each extra rule is another chance to pass by luck
STALE_S = 4 * 86400  # a long weekend is fine

BASELINE = Rule(
    "baseline",
    "The breakout rule CrudeoilHouse started with. Every rule has to beat it.",
    15,
    buy="close > highest(high, 20)[1]",
    sell="close < lowest(low, 20)[1]",
)


def _clock(text: str) -> int:
    return int(text[:2]) * 60 + int(text[3:])


def trade_contract(
    key: str,
    symbol: str,
    candles: list[Candle],
    rule: Rule,
    days: set[date],
    since: float = 0,
    now: float = float("inf"),
) -> list[Trade]:
    """Paper trade one contract on ``days``, with decisions from ``since`` on.

    Orders fill at the open of the next traded minute, one tick worse. When a minute touches both
    the stop and the target, the stop counts. A position still open at ``now`` is returned open.
    """
    candles = candles[: bisect_right(candles, now - 60, key=lambda c: c.ts)]
    bar_s = rule.bar_minutes * 60
    bars = build_bars(candles, Params(rule.bar_minutes))
    say = {
        f: evaluate(getattr(rule, f), bars, bar_s) if getattr(rule, f) else [None] * len(bars)
        for f in ("buy", "sell", "exit_buy", "exit_sell", "stop", "target")
    }
    times = [c.ts for c in candles]
    trades: list[Trade] = []
    held: Trade | None = None
    stop = target = None

    def fill(side: int, ts: int) -> tuple[int, float] | None:
        i = bisect_left(times, ts)
        if i == len(candles) or times[i] - ts > FILL_WITHIN_S:
            return None
        return times[i], candles[i].open + side * TICK

    def leave(ts: int, price: float, reason: str) -> None:
        nonlocal held
        trades.append(held.close(ts, price, reason))
        held = None

    def watch(first: int, until: int) -> None:
        """Look for the stop and the target, minute by minute."""
        for c in candles[bisect_left(times, first) : bisect_left(times, until)]:
            side = held.side
            if stop is not None and (c.low <= stop if side > 0 else c.high >= stop):
                worst = min(c.open, stop) if side > 0 else max(c.open, stop)
                return leave(c.ts, worst - side * TICK, f"Stop at {stop:g}.")
            if target is not None and (c.high > target if side > 0 else c.low < target):
                return leave(c.ts, target, f"Target at {target:g}.")

    for i, bar in enumerate(bars):
        day = session.day_of(bar.ts)
        if day not in days:
            continue
        end, flat = bar.ts + bar_s, session.flat_from(day)
        if held:
            watch(max(bar.ts, held.entry_ts), min(end, flat))
        if since <= end < flat and end <= now:
            buy, sell = bool(say["buy"][i]), bool(say["sell"][i])
            side = 0 if buy == sell else 1 if buy else -1
            minute = (end - session.opens_at(day)) // 60 + 9 * 60
            distance = {f: say[f][i] for f in ("stop", "target")}
            ready = all(
                not getattr(rule, f) or (v is not None and v > 0) for f, v in distance.items()
            )
            enter = side and ready and _clock(rule.start) <= minute <= _clock(rule.end)
            if held and side == -held.side:
                done, why = fill(side, end), "Opposite signal."
            elif held and say["exit_buy" if held.side > 0 else "exit_sell"][i]:
                done, why, enter = fill(-held.side, end), "Exit signal.", False
            else:
                done, why = (fill(side, end), "") if enter and not held else (None, "")
            if done and done[0] < flat:
                if held:
                    leave(*done, why)
                if enter:
                    held = Trade(key, symbol, side, *done, "Buy signal." if buy else "Sell signal.")
                    stop, target = (
                        None if v is None else held.entry_price - way * side * v
                        for v, way in ((distance["stop"], 1), (distance["target"], -1))
                    )
        last_bar = i + 1 == len(bars) or session.day_of(bars[i + 1].ts) != day
        if held and last_bar and now >= flat:
            watch(max(end, held.entry_ts), flat)
            if held:
                last = candles[bisect_left(times, flat) - 1]
                done = fill(-held.side, flat) or (last.ts + 60, last.close - held.side * TICK)
                leave(*done, "End of the trading day.")
    return trades + ([held] if held else [])


@dataclass(frozen=True)
class Prices:
    contracts: list
    candles: dict[str, list[Candle]]
    busy: list[date]  # finished days with normal trading, for tests on the past
    through: int

    @classmethod
    def load(cls, path: Path, now: float) -> Prices:
        if not path.is_file():
            raise RuleError(
                f"There are no prices at {path}. Ask the owner to check crudehouse-share."
            )
        market = load_market(Store(path, read_only=True), SYMBOL, now)
        last = [rows[-1].ts + 60 for rows in market.candles.values() if rows]
        if not last:
            raise RuleError("No prices have been recorded yet.")
        return cls(market.contracts, market.candles, market.days, max(last))

    def trade(
        self, rule: Rule, days: Sequence[date], since: float = 0, now: float = float("inf")
    ) -> list[Trade]:
        trades = []
        for key, own in days_by_contract(self.contracts, days).items():
            symbol = next(c.trading_symbol for c in self.contracts if c.key == key)
            trades += trade_contract(key, symbol, self.candles[key], rule, own, since, now)
        return sorted(trades, key=lambda t: t.entry_ts)


def _daily(trades: list[Trade], days: Sequence[date]) -> dict[date, list[float]]:
    out: dict[date, list[float]] = {d: [] for d in days}
    for t in trades:
        day = session.day_of(t.entry_ts)
        if day in out and t.exit_ts is not None:
            out[day].append(t.net())
    return out


class Book:
    """Which rules were tried and started. Rows are only ever added, or marked as stopped."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            "CREATE TABLE IF NOT EXISTS rules (name TEXT PRIMARY KEY, rule TEXT NOT NULL,"
            " logic TEXT NOT NULL UNIQUE, started REAL NOT NULL, stopped REAL, reason TEXT);"
            "CREATE TABLE IF NOT EXISTS tests (logic TEXT PRIMARY KEY, name TEXT NOT NULL,"
            " at REAL NOT NULL);"
        )

    def tested(self, rule: Rule, now: float) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO tests VALUES (?,?,?)", (rule.logic(), rule.name, now)
            )

    def tests(self) -> int:
        return self.db.execute("SELECT count(*) FROM tests").fetchone()[0]

    def was_tested(self, rule: Rule) -> bool:
        sql = "SELECT 1 FROM tests WHERE logic=?"
        return self.db.execute(sql, (rule.logic(),)).fetchone() is not None

    def rules(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM rules ORDER BY started").fetchall()

    def find(self, name: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM rules WHERE name=?", (name,)).fetchone()
        if row is None:
            raise RuleError(f"No rule called {name} was started.")
        return row

    def start(self, rule: Rule, now: float) -> None:
        for row in self.rules():
            if row["name"] == rule.name:
                raise RuleError(f"The name {rule.name} is taken. A started rule cannot be changed.")
            if row["logic"] == rule.logic():
                raise RuleError(f"This is the same rule as {row['name']}.")
        with self.db:
            self.db.execute(
                "INSERT INTO rules (name, rule, logic, started) VALUES (?,?,?,?)",
                (rule.name, rule.to_json(), rule.logic(), now),
            )

    def stop(self, name: str, reason: str, now: float) -> None:
        with self.db:
            self.db.execute(
                "UPDATE rules SET stopped=?, reason=? WHERE name=?", (now, reason, name)
            )


@dataclass(frozen=True)
class Account:
    """What a started rule has done so far."""

    name: str
    status: str  # testing, passed, failed or stopped
    note: str
    days: int
    trades: list[Trade]
    baseline: list[Trade]


def account(row: sqlite3.Row, prices: Prices, now: float) -> Account:
    rule, since = Rule.from_json(row["rule"]), row["started"]
    until = min(now, row["stopped"] or now)
    first, last = session.day_of(since), session.day_of(until)
    seen = {session.day_of(c.ts) for rows in prices.candles.values() for c in rows if c.ts >= since}
    days = sorted(d for d in seen if first <= d <= last)
    full = [
        d
        for d in days
        if since <= session.opens_at(d)
        and session.flat_from(d) <= until
        and prices.through >= session.flat_from(d) - 1800  # the last minutes can be quiet
    ]
    exam = full[:EXAM_DAYS]
    mine, base = (prices.trade(r, days, since, until) for r in (rule, BASELINE))
    status, note = "testing", f"{len(exam)} of {EXAM_DAYS} full days done"
    if len(exam) == EXAM_DAYS:
        own, other = _daily(mine, exam), _daily(base, exam)
        nets = [n for day in exam for n in own[day]]
        ahead = lead(own, other, exam)
        if len(nets) < MIN_EXAM_TRADES:
            status, note = "failed", f"only {len(nets)} trades in {EXAM_DAYS} days"
        elif sum(nets) <= 0:
            status, note = "failed", f"lost Rs {-sum(nets):,.0f} in {EXAM_DAYS} days"
        elif ahead < MIN_LEAD:
            status, note = "failed", "made money, but did not clearly beat the baseline"
        else:
            status, note = "passed", f"made Rs {sum(nets):,.0f} and clearly beat the baseline"
        if status == "failed":  # it stops trading the day it is judged
            mine, base = (
                [t for t in ts if session.day_of(t.entry_ts) <= exam[-1]] for ts in (mine, base)
            )
    if row["stopped"]:
        if status == "testing":
            status = "stopped"
        note += f"; stopped by hand: {row['reason']}"
        price = _last_price(prices, until)
        mine, base = (
            [_settle(t, price, until) if t.exit_ts is None else t for t in ts]
            for ts in (mine, base)
        )
    return Account(row["name"], status, note, len(exam), mine, base)


def _last_price(prices: Prices, at: float) -> dict[str, float]:
    out = {}
    for key, rows in prices.candles.items():
        i = bisect_right(rows, at - 60, key=lambda c: c.ts)
        if i:
            out[key] = rows[i - 1].close
    return out


def _settle(t: Trade, price: dict[str, float], at: float) -> Trade:
    return t.close(int(at), price[t.key] - t.side * TICK, "The rule was stopped.")


def _money(x: float) -> str:
    return f"Rs {x:,.0f}"


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts, IST).strftime("%d %b %Y %H:%M")


def _line(label: str, trades: list[Trade]) -> str:
    s = summarize(trades)
    won = f"{s.wins / s.trades:.0%} winners" if s.trades else "no trades"
    return (
        f"  {label:<12} {_money(s.net):>12}  {s.trades:>4} trades, {won},"
        f" worst fall {_money(s.worst_drawdown)}, charges {_money(s.costs)}"
    )


def show_test(rule: Rule, prices: Prices, tried: int) -> list[str]:
    days = prices.busy
    if len(days) < 4:
        raise RuleError(f"There are only {len(days)} full days of prices. Wait for more.")
    half = days[len(days) // 2]
    lines = [
        f"{rule.name} on {len(days)} past days, {days[0]:%d %b %Y} to {days[-1]:%d %b %Y}."
        " 1 lot, after charges and slippage."
    ]
    for label, r in (("this rule", rule), ("baseline", BASELINE)):
        trades = prices.trade(r, days)
        early = [t for t in trades if session.day_of(t.entry_ts) < half]
        lines += [
            _line(label, trades),
            f"  {'':<12} first half {_money(summarize(early).net)},"
            f" second half {_money(summarize(trades[len(early) :]).net)}",
        ]
    lines.append(
        f"These days are already known, so this proves nothing. Rules tested"
        f" on them so far: {tried}. The more you try, the more likely the best one is luck."
    )
    return lines


def show_results(book: Book, prices: Prices, now: float) -> list[str]:
    lines = [f"Prices up to {_when(prices.through)}."]
    if now - prices.through > STALE_S:
        lines.append("WARNING: these prices are old. Tell the owner the recorder may be off.")
    marks = _last_price(prices, now)
    accounts = [account(r, prices, now) for r in book.rules()]
    for a in accounts:
        lines += [f"\n{a.name}: {a.status.upper()}, {a.note}.", _line("this rule", a.trades)]
        lines.append(_line("baseline", a.baseline))
        for t in a.trades:
            if t.exit_ts is None:
                lines.append(
                    f"  Open now: {'long' if t.side > 0 else 'short'} {t.symbol} from"
                    f" {t.entry_price:g}, now {marks[t.key]:g}: {_money(t.net(marks[t.key]))}"
                )
    judged = sum(a.status in ("passed", "failed") for a in accounts)
    lines.append(
        f"\n{len(accounts)} rules started, {judged} judged,"
        f" {sum(a.status == 'passed' for a in accounts)} passed."
        if accounts
        else "No rule has been started yet."
    )
    return lines


def show_trades(row: sqlite3.Row, prices: Prices, now: float) -> list[str]:
    lines = []
    for t in account(row, prices, now).trades:
        out = "open" if t.exit_ts is None else f"{_when(t.exit_ts)} at {t.exit_price:g}"
        net = "" if t.exit_ts is None else f"  {_money(t.net())}  {t.exit_reason}"
        side = "long " if t.side > 0 else "short"
        lines.append(f"{_when(t.entry_ts)} {side} at {t.entry_price:g} to {out}{net}")
    return lines or ["No trades yet."]


def waiting(book: Book, folder: Path) -> list[str]:
    """Rule files nobody has tested yet, so that no handed over idea is forgotten."""
    lines = []
    for f in sorted(folder.glob("*.json")):
        try:
            if not book.was_tested(Rule.from_json(f.read_text())):
                lines.append(f"Not tested yet: {f.name}")
        except (OSError, UnicodeDecodeError, RuleError) as exc:
            lines.append(f"Has a mistake: {f.name}: {exc}")
    return lines


def _read(path: str) -> Rule:
    try:
        return Rule.from_json(Path(path).read_text())
    except (OSError, UnicodeDecodeError) as exc:
        raise RuleError(f"cannot read {path}: {exc}") from None


def run(args: argparse.Namespace, folder: Path, prices_path: Path, now: float) -> list[str]:
    if args.command == "help":
        return [__doc__.strip(), "", GUIDE]
    book = Book(folder / "desk.db")
    if args.command == "test":
        rule = _read(args.file)
        prices = Prices.load(prices_path, now)
        book.tested(rule, now)
        return show_test(rule, prices, book.tests())
    prices = Prices.load(prices_path, now)
    if args.command == "start":
        rule = _read(args.file)
        if not book.was_tested(rule):
            raise RuleError("Test this rule first.")
        busy = sum(account(r, prices, now).status == "testing" for r in book.rules())
        if busy >= MAX_TESTING:
            raise RuleError(f"{MAX_TESTING} rules are being tested. Wait, or stop one.")
        book.start(rule, now)
        return [f"{rule.name} trades on paper from {_when(now)}. It cannot be changed any more."]
    if args.command == "stop":
        row = book.find(args.name)
        if row["stopped"] or account(row, prices, now).status == "failed":
            raise RuleError(f"{args.name} is not trading any more.")
        book.stop(args.name, " ".join(args.reason), now)
        return [f"{args.name} is stopped. Its results stay in the list."]
    if args.command == "trades":
        return show_trades(book.find(args.name), prices, now)
    return show_results(book, prices, now) + waiting(book, folder / "rules")


def main(argv: list[str] | None = None, now: float | None = None) -> int:
    parser = argparse.ArgumentParser(prog="desk", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("help", help="how to write a rule")
    commands.add_parser("results", help="every started rule, and rule files waiting for a test")
    for name, text in (("test", "try a rule on past days"), ("start", "start paper trading it")):
        commands.add_parser(name, help=text).add_argument("file")
    commands.add_parser("trades", help="the trades of one rule").add_argument("name")
    stop = commands.add_parser("stop", help="end a rule early")
    stop.add_argument("name")
    stop.add_argument("reason", nargs="+")
    args = parser.parse_args(argv)
    folder = Path(os.environ.get("DESK_DIR", "."))
    prices = Path(os.environ.get("DESK_PRICES", "/var/lib/crudehouse/prices.db"))
    try:
        print("\n".join(run(args, folder, prices, now or time.time())))
    except RuleError as exc:
        print(f"Error: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
