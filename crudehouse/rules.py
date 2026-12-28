"""Trading rules written as short formulas in a JSON file, so no program code has to be trusted.

A formula is worked out for every finished bar, and it can only look at that bar and earlier ones.
"""

from __future__ import annotations

import ast
import json
import operator
import re
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, fields

from crudehouse import session
from crudehouse.strategy import IST_OFFSET_S
from crudehouse.upstox.rest import Candle

GUIDE = """\
A rule is a JSON file:

{
  "name": "ema-cross-15",              lowercase letters, digits and dashes
  "idea": "Why it should work, and the card or video it came from",
  "bar_minutes": 15,                   1 to 240
  "buy": "cross_up(ema(close, 9), ema(close, 21))",
  "sell": "cross_down(ema(close, 9), ema(close, 21))",
  "exit_buy": "close < vwap()",        optional: leave a buy without selling short
  "exit_sell": "close > vwap()",       optional: leave a sell without buying
  "stop": "2 * atr(14)",               optional: points from the entry price
  "target": "3 * atr(14)",             optional: points from the entry price
  "start": "09:15",                    optional: no new trade before this time (IST)
  "end": "22:30"                       optional: no new trade after this time (IST)
}

"buy", "sell" or both are needed. Formulas are read when a bar is finished, and the order fills at
the next minute's open, 1 tick worse. A new opposite signal reverses the position. Everything is
closed 10 minutes before MCX closes. Size is always 1 lot (100 barrels).

Values:      open high low close volume, time (930 means 9:30, when the bar ends),
             day_open, prev_high prev_low prev_close (the day before)
Functions:   sma(x, n) ema(x, n) stdev(x, n) highest(x, n) lowest(x, n) (they include this bar)
             rsi(n) atr(n) vwap() (from the day's open) supertrend(n, multiple) (1 up, -1 down)
             range_high(minutes) range_low(minutes) (the opening range, once it is complete)
             cross_up(a, b) cross_down(a, b) abs(x) min(a, b) max(a, b)
Earlier bar: x[1] is x one bar ago, as in close > highest(high, 20)[1]
Combine:     + - * / < <= > >= == != and or not ( )
"""

MAX_LENGTH = 500  # of a formula
MAX_BARS = 500  # how far back a function may look

Series = list  # one value per bar; None where it is not known yet


class RuleError(ValueError):
    """The rule file has a mistake. The message says which."""


@dataclass(frozen=True)
class Rule:
    name: str
    idea: str = ""
    bar_minutes: int = 15
    buy: str = ""
    sell: str = ""
    exit_buy: str = ""
    exit_sell: str = ""
    stop: str = ""
    target: str = ""
    start: str = "09:00"
    end: str = "23:59"

    def __post_init__(self) -> None:
        for f in fields(self):
            wanted = int if f.name == "bar_minutes" else str
            if type(getattr(self, f.name)) is not wanted:
                raise RuleError(f'"{f.name}" must be a {"number" if wanted is int else "text"}')
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,39}", self.name):
            raise RuleError('"name" must be 2 to 40 lowercase letters, digits and dashes')
        if not 1 <= self.bar_minutes <= 240:
            raise RuleError('"bar_minutes" must be from 1 to 240')
        if not self.buy and not self.sell:
            raise RuleError('the rule needs a "buy" or a "sell" formula')
        for f in ("start", "end"):
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", getattr(self, f)):
                raise RuleError(f'"{f}" must be a time such as 09:15')
        for f in FORMULAS:
            if getattr(self, f):
                try:
                    evaluate(getattr(self, f), [])
                except RuleError as exc:
                    raise RuleError(f'"{f}": {exc}') from None

    @classmethod
    def from_json(cls, text: str) -> Rule:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuleError(f"this is not valid JSON: {exc}") from None
        if not isinstance(data, dict):
            raise RuleError("the file must hold one rule")
        unknown = set(data) - {f.name for f in fields(cls)}
        if unknown or "name" not in data:
            wrong = f"unknown setting {', '.join(sorted(unknown))}" if unknown else "no name"
            raise RuleError(wrong)
        return cls(**data)

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    def logic(self) -> str:
        """The part that decides trades, to recognize the same rule under another name."""
        parts = {k: v for k, v in asdict(self).items() if k not in ("name", "idea")}
        return json.dumps(
            {k: re.sub(r"\s", "", v) if k in FORMULAS else v for k, v in parts.items()},
            sort_keys=True,
        )


FORMULAS = ("buy", "sell", "exit_buy", "exit_sell", "stop", "target")


# ---- indicators: each gives one value per bar, using that bar and earlier ones only
def _window(x: Series, n: int, f: Callable[[Series], float]) -> Series:
    out: Series = []
    for i in range(len(x)):
        part = x[max(0, i - n + 1) : i + 1]
        out.append(f(part) if len(part) == n and None not in part else None)
    return out


def _smooth(x: Series, n: int, weight: float) -> Series:
    """An average that starts as the plain average of the first ``n`` known values."""
    out: Series = []
    first: list[float] = []
    now: float | None = None
    for v in x:
        if v is not None:
            if now is not None:
                now += weight * (v - now)
            else:
                first.append(v)
                if len(first) == n:
                    now = sum(first) / n
        out.append(now)
    return out


def _ema(x: Series, n: int) -> Series:
    return _smooth(x, n, 2 / (n + 1))


def _stdev(part: Series) -> float:
    mean = sum(part) / len(part)
    return (sum((v - mean) ** 2 for v in part) / len(part)) ** 0.5


def _rsi(bars: Sequence[Candle], n: int) -> Series:
    moves = [None, *(b.close - a.close for a, b in zip(bars, bars[1:], strict=False))][: len(bars)]
    up = _smooth([None if m is None else max(m, 0) for m in moves], n, 1 / n)
    down = _smooth([None if m is None else max(-m, 0) for m in moves], n, 1 / n)
    return [
        None if u is None else 50.0 if u + d == 0 else 100 * u / (u + d)
        for u, d in zip(up, down, strict=True)
    ]


def _atr(bars: Sequence[Candle], n: int) -> Series:
    ranges = [
        max(b.high, bars[i - 1].close if i else b.high)
        - min(b.low, bars[i - 1].close if i else b.low)
        for i, b in enumerate(bars)
    ]
    return _smooth(ranges, n, 1 / n)


def _supertrend(bars: Sequence[Candle], n: int, multiple: float) -> Series:
    out: Series = []
    upper = lower = side = None
    for i, (b, a) in enumerate(zip(bars, _atr(bars, n), strict=True)):
        if a is None:
            out.append(None)
            continue
        middle, before = (b.high + b.low) / 2, bars[i - 1].close if i else b.close
        high, low = middle + multiple * a, middle - multiple * a
        old_upper, old_lower = upper, lower
        upper = high if old_upper is None or high < old_upper or before > old_upper else old_upper
        lower = low if old_lower is None or low > old_lower or before < old_lower else old_lower
        if side is None:
            side = 1 if b.close >= middle else -1
        elif side < 0 and b.close > upper:
            side = 1
        elif side > 0 and b.close < lower:
            side = -1
        out.append(side)
    return out


def _by_day(bars: Sequence[Candle]) -> list[list[int]]:
    """Positions of the bars, grouped by day."""
    days: dict = {}
    for i, b in enumerate(bars):
        days.setdefault((b.ts + IST_OFFSET_S) // 86400, []).append(i)
    return list(days.values())


def _vwap(bars: Sequence[Candle]) -> Series:
    out: Series = []
    for day in _by_day(bars):
        value = volume = 0.0
        for i in day:
            b = bars[i]
            value += (b.high + b.low + b.close) / 3 * b.volume
            volume += b.volume
            out.append(value / volume if volume else None)
    return out


def _opening_range(bars: Sequence[Candle], minutes: int, bar_s: int, high: bool) -> Series:
    out: Series = []
    for day in _by_day(bars):
        until = session.opens_at(session.day_of(bars[day[0]].ts)) + minutes * 60
        inside = [bars[i] for i in day if bars[i].ts < until]
        level = None
        if inside:
            level = max(b.high for b in inside) if high else min(b.low for b in inside)
        out += [level if bars[i].ts + bar_s >= until else None for i in day]
    return out


def _day_before(bars: Sequence[Candle], pick: Callable[[list[Candle]], float]) -> Series:
    out: Series = []
    known = None
    for day in _by_day(bars):
        out += [known] * len(day)
        known = pick([bars[i] for i in day])
    return out


# ---- formulas
_MATH = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: lambda a, b: a / b if b else None,
    ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
    ast.Eq: operator.eq, ast.NotEq: operator.ne,
}  # fmt: skip

_ARGUMENTS = {  # s: a value for each bar, n: a whole number, x: any number
    "sma": "sn", "ema": "sn", "stdev": "sn", "highest": "sn", "lowest": "sn", "rsi": "n",
    "atr": "n", "vwap": "", "supertrend": "nx", "range_high": "n", "range_low": "n",
    "cross_up": "ss", "cross_down": "ss", "abs": "s", "min": "ss", "max": "ss",
}  # fmt: skip


def _each(f: Callable, *series: Series) -> Series:
    return [None if None in row else f(*row) for row in zip(*series, strict=True)]


def _back(x: Series, n: int) -> Series:
    return [None] * min(n, len(x)) + x[: len(x) - n] if n else x


def _number(node: ast.expr, whole: bool) -> float:
    ok = isinstance(node, ast.Constant) and type(node.value) in ((int,) if whole else (int, float))
    if not ok or not 0 < node.value <= MAX_BARS:
        kind = "a whole number" if whole else "a number"
        raise RuleError(f"{ast.unparse(node)} must be {kind} from 1 to {MAX_BARS}")
    return node.value


class _Formula:
    def __init__(self, bars: Sequence[Candle], bar_s: int):
        self.bars, self.bar_s = bars, bar_s

    def value(self, name: str) -> Series:
        bars = self.bars
        if name in ("open", "high", "low", "close", "volume"):
            return [getattr(b, name) for b in bars]
        if name == "time":
            ends = [(b.ts + self.bar_s + IST_OFFSET_S) % 86400 // 60 for b in bars]
            return [m // 60 * 100 + m % 60 for m in ends]
        if name == "day_open":
            return [bars[day[0]].open for day in _by_day(bars) for _ in day]
        if name == "prev_high":
            return _day_before(bars, lambda d: max(b.high for b in d))
        if name == "prev_low":
            return _day_before(bars, lambda d: min(b.low for b in d))
        if name == "prev_close":
            return _day_before(bars, lambda d: d[-1].close)
        raise RuleError(f"unknown value {name}")

    def call(self, name: str, nodes: list[ast.expr]) -> Series:
        kinds = _ARGUMENTS.get(name)
        if kinds is None:
            raise RuleError(f"unknown function {name}")
        if len(nodes) != len(kinds):
            raise RuleError(f"{name} needs {len(kinds)} values in the brackets")
        a = [
            self.run(node) if kind == "s" else _number(node, kind == "n")
            for node, kind in zip(nodes, kinds, strict=True)
        ]
        bars = self.bars
        match name:
            case "sma":
                return _window(a[0], a[1], lambda p: sum(p) / len(p))
            case "ema":
                return _ema(*a)
            case "stdev":
                return _window(a[0], a[1], _stdev)
            case "highest":
                return _window(a[0], a[1], max)
            case "lowest":
                return _window(a[0], a[1], min)
            case "rsi":
                return _rsi(bars, a[0])
            case "atr":
                return _atr(bars, a[0])
            case "vwap":
                return _vwap(bars)
            case "supertrend":
                return _supertrend(bars, *a)
            case "range_high" | "range_low":
                return _opening_range(bars, a[0], self.bar_s, name == "range_high")
            case "cross_up":
                return _each(lambda x, y, p, q: x > y and p <= q, *a, *(_back(s, 1) for s in a))
            case "cross_down":
                return _each(lambda x, y, p, q: x < y and p >= q, *a, *(_back(s, 1) for s in a))
        return _each({"abs": abs, "min": min, "max": max}[name], *a)

    def run(self, node: ast.expr) -> Series:
        match node:
            case ast.Constant(value=bool() | int() | float()):
                return [node.value] * len(self.bars)
            case ast.Name():
                return self.value(node.id)
            case ast.Call(func=ast.Name(), keywords=[]):
                return self.call(node.func.id, node.args)
            case ast.Subscript():
                return _back(self.run(node.value), int(_number(node.slice, True)))
            case ast.UnaryOp(op=ast.USub()):
                return _each(operator.neg, self.run(node.operand))
            case ast.UnaryOp(op=ast.Not()):
                return _each(operator.not_, self.run(node.operand))
            case ast.BinOp() if type(node.op) in _MATH:
                return _each(_MATH[type(node.op)], self.run(node.left), self.run(node.right))
            case ast.BoolOp():
                join = all if isinstance(node.op, ast.And) else any
                return _each(lambda *row: join(row), *(self.run(v) for v in node.values))
            case ast.Compare() if all(type(op) in _MATH for op in node.ops):
                sides = [self.run(v) for v in (node.left, *node.comparators)]
                steps = [
                    _each(_MATH[type(op)], sides[i], sides[i + 1]) for i, op in enumerate(node.ops)
                ]
                return _each(lambda *row: all(row), *steps)
        raise RuleError(f"{ast.unparse(node)} is not allowed in a formula")


def evaluate(formula: str, bars: Sequence[Candle], bar_s: int = 900) -> Series:
    """The formula's value for each bar, or None where it needs more history."""
    if len(formula) > MAX_LENGTH:
        raise RuleError(f"a formula can have at most {MAX_LENGTH} characters")
    try:
        tree = ast.parse(formula.strip(), mode="eval")
    except (SyntaxError, ValueError):
        raise RuleError(f"cannot read the formula {formula!r}") from None
    return _Formula(bars, bar_s).run(tree.body)
