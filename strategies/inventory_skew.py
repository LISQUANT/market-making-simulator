"""Example (class form): fixed spread that leans against inventory.

Long inventory -> quotes shift down (cheaper to sell, harder to buy more); short -> shifts up.
Quotes are pulled completely if the position hits the limit on the wrong side.
"""

from mmsim.strategy_api import Strategy

NAME = "Inventory skew"
PARAMS = {"half_spread_ticks": 2.0, "skew_ticks_per_unit": 0.25}   # passed to __init__ as keyword args


class InventorySkew(Strategy):
    def __init__(self, half_spread_ticks=2.0, skew_ticks_per_unit=0.25):
        self.half_spread_ticks = half_spread_ticks
        self.skew_ticks_per_unit = skew_ticks_per_unit

    def quote(self, state):
        tick = state.tick_size
        center = state.mid - state.inventory * self.skew_ticks_per_unit * tick
        half = self.half_spread_ticks * tick
        bid, ask = center - half, center + half

        if state.inventory >= state.max_inventory:      # too long: stop buying
            bid = None
        elif state.inventory <= -state.max_inventory:   # too short: stop selling
            ask = None
        if bid is None or ask is None:
            return None                                  # simplest option: pull both sides
        return bid, ask
