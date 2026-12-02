"""Load a user-written strategy from a ``.py`` file (the backend of a "Load Strategy" button).

A strategy file can look like either of these.

Function form (simplest):

    NAME = "Wide spread"
    def quote(state):
        half = 3 * state.tick_size
        return state.mid - half, state.mid + half

Class form (parameters and memory between steps):

    from mmsim.strategy_api import Strategy
    NAME = "Inventory skew"
    PARAMS = {"half_spread_ticks": 2, "skew": 0.5}      # passed to __init__ as keyword arguments
    class InventorySkew(Strategy):
        def __init__(self, half_spread_ticks=2, skew=0.5): ...
        def quote(self, state): ...

Optional module constants: ``NAME`` (display name), ``PARAMS`` (dict), and ``STRATEGY`` (which class
or function to use when the file defines several).

SECURITY: loading a file RUNS its code with the same permissions as this program. Only load strategy
files you wrote or trust. There is no sandbox.
"""

from __future__ import annotations

import importlib.util
import sys
import traceback
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Union

from mmsim.strategy_api import (
    FunctionStrategy,
    GuardedStrategy,
    MarketState,
    Strategy,
    normalize_quote,
)


class StrategyLoadError(Exception):
    """A strategy file could not be loaded. The message is meant to be shown to the user."""


@dataclass
class LoadedStrategy:
    """A validated strategy file. Call ``make()`` for a fresh, guarded instance (one per simulation)."""

    name: str
    path: Path
    kind: str                       # "function" or "class"
    params: dict
    _factory: Callable[[], object]

    def make(self) -> GuardedStrategy:
        try:
            inner = self._factory()
        except Exception as exc:
            raise StrategyLoadError(f"Could not create the strategy: {type(exc).__name__}: {exc}") from exc
        return GuardedStrategy(inner, name=self.name)


def _probe_states() -> list[MarketState]:
    """Representative states used to smoke-test a strategy before it enters a simulation."""
    base = dict(step=1, time=1.0, mid=100.0, tick_size=0.05, cash=0.0, pnl=0.0, max_inventory=20.0,
                best_bid=99.9, best_ask=100.1, bid_depth=((99.9, 10.0),), ask_depth=((100.1, 10.0),))
    return [MarketState(inventory=0.0, **base), MarketState(inventory=10.0, **{**base, "step": 2}),
            MarketState(inventory=-10.0, **{**base, "step": 3})]


def _where_in_file(exc: BaseException, path: Path) -> str:
    """Return 'line N' for the deepest traceback frame that is inside the user's file."""
    line = None
    for frame in traceback.extract_tb(exc.__traceback__):
        if frame.filename == str(path):
            line = frame.lineno
    return f" (line {line})" if line else ""


def _import_file(path: Path):
    source = path.read_text(encoding="utf-8")
    try:
        code = compile(source, str(path), "exec")
    except SyntaxError as exc:
        raise StrategyLoadError(f"Syntax error in {path.name}, line {exc.lineno}: {exc.msg}") from exc

    module_name = f"_mmsim_user_strategy_{path.stem}_{uuid.uuid4().hex[:8]}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise StrategyLoadError(f"Cannot import {path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module      # dataclasses and pickling look the module up here
    try:
        exec(code, module.__dict__)
    except Exception as exc:
        sys.modules.pop(module_name, None)
        raise StrategyLoadError(
            f"Error while running {path.name}{_where_in_file(exc, path)}: {type(exc).__name__}: {exc}"
        ) from exc
    return module


def _find_target(module) -> tuple[str, object]:
    """Decide what in the module is the strategy. Returns (kind, object)."""
    explicit = getattr(module, "STRATEGY", None)
    if explicit is not None:
        if isinstance(explicit, type):
            return "class", explicit
        if callable(explicit):
            return "function", explicit
        raise StrategyLoadError("STRATEGY must be a class or a function")

    classes = [
        obj for obj in vars(module).values()
        if isinstance(obj, type) and issubclass(obj, Strategy) and obj is not Strategy
        and obj.__module__ == module.__name__
    ]
    if len(classes) > 1:
        names = ", ".join(c.__name__ for c in classes)
        raise StrategyLoadError(f"Found several Strategy classes ({names}). Add STRATEGY = YourClass to pick one.")
    if classes:
        return "class", classes[0]

    func = getattr(module, "quote", None)
    if callable(func):
        return "function", func

    raise StrategyLoadError(
        "No strategy found. Define a function `quote(state)` that returns (bid, ask), "
        "or a class that subclasses mmsim.strategy_api.Strategy."
    )


def load_strategy_from_file(path: Union[str, Path]) -> LoadedStrategy:
    """Load and validate a strategy file. Raises StrategyLoadError with a readable message on any problem.

    The file is re-executed on every call, so editing it and loading again picks up the changes.
    """
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise StrategyLoadError(f"File not found: {path}")
    if path.suffix != ".py":
        raise StrategyLoadError(f"Strategy files must be Python files (.py), got {path.name}")

    module = _import_file(path)
    kind, target = _find_target(module)

    params = getattr(module, "PARAMS", {})
    if not isinstance(params, dict):
        raise StrategyLoadError("PARAMS must be a dict, e.g. PARAMS = {'half_spread_ticks': 2}")
    params = dict(params)

    name = getattr(module, "NAME", None)
    if kind == "class":
        cls = target
        name = name or (getattr(cls, "name", None) if getattr(cls, "name", "Custom strategy") != "Custom strategy" else None) or cls.__name__
        if not hasattr(cls, "quote"):
            raise StrategyLoadError(f"Class {cls.__name__} has no quote(self, state) method")
        factory: Callable[[], object] = lambda: cls(**params)  # noqa: E731
    else:
        func = target
        name = name or path.stem
        factory = lambda: FunctionStrategy(func, name=str(name))  # noqa: E731

    loaded = LoadedStrategy(name=str(name), path=path, kind=kind, params=params, _factory=factory)

    # Smoke test on a throw-away instance, so a broken strategy is rejected at load time.
    try:
        probe = loaded._factory()
    except TypeError as exc:
        raise StrategyLoadError(
            f"Could not create {name}: {exc}. The class must accept the keys of PARAMS as keyword arguments."
        ) from exc
    except Exception as exc:
        raise StrategyLoadError(f"Could not create {name}: {type(exc).__name__}: {exc}") from exc

    for state in _probe_states():
        try:
            normalize_quote(probe.quote(state), state.tick_size)  # type: ignore[attr-defined]
        except Exception as exc:
            raise StrategyLoadError(
                f"{name} failed on a test state (inventory {state.inventory:+.0f}, mid {state.mid}): "
                f"{type(exc).__name__}: {exc}{_where_in_file(exc, path)}"
            ) from exc

    return loaded
