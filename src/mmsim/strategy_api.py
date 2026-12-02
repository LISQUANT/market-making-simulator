"""Public API for user-written market-making strategies.

A strategy is anything with a ``quote(state)`` method (or a plain ``quote(state)`` function)
that looks at a read-only :class:`MarketState` and returns where to quote:

    return bid_price, ask_price      # quote both sides
    return None                      # pull quotes this step (stay out of the market)

The simulator calls it once per step. Everything the strategy may use is in ``MarketState``;
it cannot touch the order book or the simulator directly.

Notes on what the strategy sees:
  * ``mid`` is the simulator's reference price. It is the same price the built-in
    Avellaneda-Stoikov and FixedSpread strategies quote around, so comparisons are fair.
  * ``best_bid`` / ``best_ask`` / depth come from the live book and INCLUDE your own resting quotes.
  * Prices are rounded to ``tick_size`` for you, and invalid output (NaN, negative, bid >= ask,
    wrong type) is rejected by :class:`GuardedStrategy` instead of crashing the simulation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from numbers import Real
from typing import Callable, Optional

Quote = tuple[float, float]


@dataclass(frozen=True)
class MarketState:
    """Read-only snapshot handed to a strategy on every step."""

    step: int                      # 1, 2, 3, ... number of simulation steps so far
    time: float                    # simulation clock (seconds)
    mid: float                     # reference / fair price
    tick_size: float               # minimum price increment
    inventory: float               # current position (+ long, - short)
    cash: float                    # cash balance
    pnl: float                     # mark-to-market PnL (cash + inventory * mid)
    max_inventory: float           # soft inventory limit of the market maker
    best_bid: Optional[float] = None
    best_ask: Optional[float] = None
    bid_depth: tuple = ()          # ((price, volume), ...) best first, up to 5 levels
    ask_depth: tuple = ()


class Strategy:
    """Optional base class for strategies that need parameters or memory between steps.

        class MyStrategy(Strategy):
            name = "My strategy"
            def __init__(self, half_spread_ticks=2):
                self.half = half_spread_ticks
            def quote(self, state):
                h = self.half * state.tick_size
                return state.mid - h, state.mid + h
    """

    name: str = "Custom strategy"

    def quote(self, state: MarketState) -> Optional[Quote]:  # pragma: no cover - interface
        raise NotImplementedError("Strategy.quote(state) must be implemented")


class FunctionStrategy(Strategy):
    """Adapter so a plain ``quote(state)`` function can be used like a Strategy."""

    def __init__(self, func: Callable[[MarketState], Optional[Quote]], name: str = "Custom strategy"):
        self._func = func
        self.name = name

    def quote(self, state: MarketState) -> Optional[Quote]:
        return self._func(state)


class InvalidQuote(ValueError):
    """Raised when a strategy returns something that is not a usable (bid, ask) pair."""


def normalize_quote(raw: object, tick_size: float) -> Optional[Quote]:
    """Validate a strategy's return value and round it to the tick grid.

    Returns ``None`` (no quote) or ``(bid, ask)`` with bid < ask. Raises InvalidQuote otherwise.
    """
    if raw is None:
        return None
    try:
        bid, ask = raw  # type: ignore[misc]
    except (TypeError, ValueError):
        raise InvalidQuote(f"quote() must return (bid, ask) or None, got {raw!r}") from None

    for label, value in (("bid", bid), ("ask", ask)):
        if isinstance(value, bool) or not isinstance(value, Real):
            raise InvalidQuote(f"{label} must be a number, got {value!r}")
        if not math.isfinite(value) or value <= 0:
            raise InvalidQuote(f"{label} must be a positive finite number, got {value!r}")

    bid = round(round(float(bid) / tick_size) * tick_size, 8)
    ask = round(round(float(ask) / tick_size) * tick_size, 8)
    if bid >= ask:
        raise InvalidQuote(f"bid must be below ask after rounding to the tick grid (bid={bid}, ask={ask})")
    return bid, ask


class GuardedStrategy:
    """Runs a user strategy safely inside the simulation loop.

    * Exceptions or invalid output never crash the simulation: that step simply has no quotes.
    * The last error is kept in ``last_error`` so the GUI can show it.
    * After ``max_consecutive_errors`` failures in a row the strategy is switched off.

    Note: this cannot stop a strategy that loops forever, so keep ``quote`` fast.
    """

    def __init__(self, inner: object, name: Optional[str] = None, max_consecutive_errors: int = 25):
        self.inner = inner
        self.name = name or getattr(inner, "name", None) or type(inner).__name__
        self.max_consecutive_errors = max_consecutive_errors
        self.calls = 0
        self.error_count = 0
        self.consecutive_errors = 0
        self.last_error: Optional[str] = None
        self.disabled = False

    def quote(self, state: MarketState) -> Optional[Quote]:
        if self.disabled:
            return None
        self.calls += 1
        try:
            result = normalize_quote(self.inner.quote(state), state.tick_size)  # type: ignore[attr-defined]
        except Exception as exc:  # user code: anything can happen
            self.error_count += 1
            self.consecutive_errors += 1
            self.last_error = f"step {state.step}: {type(exc).__name__}: {exc}"
            if self.consecutive_errors >= self.max_consecutive_errors:
                self.disabled = True
            return None
        self.consecutive_errors = 0
        return result
