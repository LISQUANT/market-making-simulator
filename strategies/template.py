"""Strategy template: copy this file, rename it, edit quote(), then load it in the simulator.

The simulator calls quote(state) once per step and quotes where you tell it to.
"""

NAME = "My strategy"          # shown in the interface (optional; defaults to the file name)


def quote(state):
    """Return (bid_price, ask_price), or None to stay out of the market this step.

    `state` is read-only and has:
        state.mid            reference price (what Avellaneda-Stoikov and FixedSpread quote around)
        state.tick_size      minimum price increment (prices are rounded to it for you)
        state.inventory      your position: > 0 long, < 0 short
        state.cash, state.pnl
        state.max_inventory  soft limit you may want to respect
        state.step, state.time
        state.best_bid, state.best_ask      top of the live book (includes your own quotes)
        state.bid_depth, state.ask_depth    ((price, volume), ...) best first, 5 levels
    """
    half_spread = 2 * state.tick_size          # quote 2 ticks either side of mid
    return state.mid - half_spread, state.mid + half_spread
