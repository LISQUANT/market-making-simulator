import math
from pathlib import Path

import pytest

from mmsim.analytics import run_monte_carlo_duel
from mmsim.simulation import MarketSimulator
from mmsim.strategy_api import GuardedStrategy, InvalidQuote, MarketState, normalize_quote
from mmsim.strategy_loader import StrategyLoadError, load_strategy_from_file

REPO = Path(__file__).resolve().parent.parent


def write(tmp_path, code, name="strat.py"):
    p = tmp_path / name
    p.write_text(code)
    return p


def state(**kw):
    base = dict(step=1, time=1.0, mid=100.0, tick_size=0.05, inventory=0.0, cash=0.0, pnl=0.0, max_inventory=20.0)
    base.update(kw)
    return MarketState(**base)


# ---------- normalize_quote ----------
def test_normalize_rounds_to_tick():
    assert normalize_quote((99.93, 100.07), 0.05) == (99.95, 100.05)


@pytest.mark.parametrize("bad", [(100.0, 100.0), (101, 100), (float("nan"), 100), (-1, 100), ("99", 100),
                                 (True, 100), (1, 2, 3), 5, {"bid": 1, "ask": 2}])
def test_normalize_rejects_bad(bad):
    with pytest.raises(InvalidQuote):
        normalize_quote(bad, 0.05)


def test_normalize_none_means_no_quote():
    assert normalize_quote(None, 0.05) is None


# ---------- loading ----------
def test_load_function_form(tmp_path):
    p = write(tmp_path, "NAME='Wide'\ndef quote(state):\n    return state.mid - 0.5, state.mid + 0.5\n")
    loaded = load_strategy_from_file(p)
    assert loaded.name == "Wide" and loaded.kind == "function"
    assert loaded.make().quote(state()) == (99.5, 100.5)


def test_name_defaults_to_file_stem(tmp_path):
    p = write(tmp_path, "def quote(state):\n    return None\n", "my_algo.py")
    assert load_strategy_from_file(p).name == "my_algo"


def test_load_class_form_with_params(tmp_path):
    p = write(tmp_path, (
        "from mmsim.strategy_api import Strategy\n"
        "PARAMS = {'half': 3}\n"
        "class S(Strategy):\n"
        "    def __init__(self, half=1):\n        self.half = half\n"
        "    def quote(self, state):\n        h = self.half * state.tick_size\n        return state.mid - h, state.mid + h\n"
    ))
    loaded = load_strategy_from_file(p)
    assert loaded.kind == "class" and loaded.name == "S"
    bid, ask = loaded.make().quote(state())
    assert math.isclose(ask - bid, 0.30, abs_tol=1e-9)


def test_make_gives_independent_instances(tmp_path):
    p = write(tmp_path, (
        "from mmsim.strategy_api import Strategy\n"
        "class Counter(Strategy):\n"
        "    def __init__(self):\n        self.n = 0\n"
        "    def quote(self, state):\n        self.n += 1\n        return state.mid - self.n * 0.05, state.mid + 1\n"
    ))
    loaded = load_strategy_from_file(p)
    a, b = loaded.make(), loaded.make()
    a.quote(state()); a.quote(state())
    assert b.quote(state()) == (99.95, 101.0)        # b starts from scratch, not from a's count


def test_reload_picks_up_edits(tmp_path):
    p = write(tmp_path, "def quote(s):\n    return s.mid - 1, s.mid + 1\n")
    assert load_strategy_from_file(p).make().quote(state()) == (99.0, 101.0)
    p.write_text("def quote(s):\n    return s.mid - 2, s.mid + 2\n")
    assert load_strategy_from_file(p).make().quote(state()) == (98.0, 102.0)


# ---------- friendly errors ----------
@pytest.mark.parametrize("code, fragment", [
    ("def quote(state)\n    return None\n", "Syntax error"),
    ("raise RuntimeError('boom')\n", "boom"),
    ("x = 1\n", "No strategy found"),
    ("def quote(s):\n    return 1, 2, 3\n", "failed on a test state"),
    ("def quote(s):\n    return s.mid + 1, s.mid - 1\n", "bid must be below ask"),
    ("def quote(s):\n    return s.inventory / 0\n", "ZeroDivisionError"),
    ("PARAMS = [1]\ndef quote(s):\n    return None\n", "PARAMS must be a dict"),
    ("from mmsim.strategy_api import Strategy\nclass A(Strategy):\n    def quote(s, st): return None\n"
     "class B(Strategy):\n    def quote(s, st): return None\n", "several Strategy classes"),
    ("from mmsim.strategy_api import Strategy\nPARAMS={'nope': 1}\nclass A(Strategy):\n"
     "    def quote(s, st): return None\n", "keyword arguments"),
])
def test_load_errors_are_readable(tmp_path, code, fragment):
    with pytest.raises(StrategyLoadError) as err:
        load_strategy_from_file(write(tmp_path, code))
    assert fragment in str(err.value)


def test_missing_and_wrong_extension(tmp_path):
    with pytest.raises(StrategyLoadError, match="not found"):
        load_strategy_from_file(tmp_path / "nope.py")
    p = tmp_path / "s.txt"
    p.write_text("def quote(s): return None")
    with pytest.raises(StrategyLoadError, match=r"\.py"):
        load_strategy_from_file(p)


def test_error_message_includes_line_number(tmp_path):
    p = write(tmp_path, "def quote(s):\n    y = 1\n    return s.inventory / 0\n")
    with pytest.raises(StrategyLoadError, match="line 3"):
        load_strategy_from_file(p)


# ---------- runtime guard ----------
def test_guard_swallows_errors_and_disables():
    class Bad:
        def quote(self, s):
            raise ValueError("nope")

    g = GuardedStrategy(Bad(), max_consecutive_errors=3)
    for _ in range(5):
        assert g.quote(state()) is None
    assert g.disabled and g.error_count == 3 and "ValueError: nope" in g.last_error


def test_guard_recovers_from_a_single_error():
    class Flaky:
        n = 0
        def quote(self, s):
            self.n += 1
            if self.n == 1:
                raise RuntimeError("once")
            return s.mid - 1, s.mid + 1

    g = GuardedStrategy(Flaky())
    assert g.quote(state()) is None
    assert g.quote(state()) == (99.0, 101.0) and not g.disabled


# ---------- integration with the simulator ----------
def test_simulator_quotes_where_the_strategy_says(tmp_path):
    p = write(tmp_path, "def quote(s):\n    return s.mid - 0.50, s.mid + 0.50\n")
    sim = MarketSimulator(initial_price=100.0, tick_size=0.05)
    sim.set_strategy(load_strategy_from_file(p).make())
    sim.step(auto_quote=True)
    assert sim.strategy_name == "strat"
    book = sim.book
    bid_node = book._orders[sim.mm.active_bid_id].order
    ask_node = book._orders[sim.mm.active_ask_id].order
    assert math.isclose(ask_node.price - bid_node.price, 1.0, abs_tol=0.11)   # fair price moves within the step


def test_strategy_returning_none_pulls_quotes(tmp_path):
    p = write(tmp_path, "def quote(s):\n    return None\n")
    sim = MarketSimulator()
    sim.step(auto_quote=True)
    assert sim.mm.active_bid_id is not None            # built-in quotes were resting
    sim.set_strategy(load_strategy_from_file(p).make())
    sim.step(auto_quote=True)
    assert sim.mm.active_bid_id is None and sim.mm.active_ask_id is None


def test_set_strategy_none_restores_builtin():
    sim = MarketSimulator()
    sim.set_strategy(None)
    assert sim.strategy_name == "Avellaneda-Stoikov"


def test_monte_carlo_with_loaded_strategy_is_reproducible_with_seed():
    loaded = load_strategy_from_file(REPO / "strategies" / "inventory_skew.py")
    a = run_monte_carlo_duel(n_paths=4, n_steps=60, strategy_factory=loaded.make, seed=7)
    b = run_monte_carlo_duel(n_paths=4, n_steps=60, strategy_factory=loaded.make, seed=7)
    assert a.as_mtms == b.as_mtms and a.fixed_mtms == b.fixed_mtms
    assert len(a.as_mtms) == 4


def test_shipped_example_strategies_load():
    for name in ("template.py", "inventory_skew.py"):
        assert load_strategy_from_file(REPO / "strategies" / name).make().quote(state()) is not None
