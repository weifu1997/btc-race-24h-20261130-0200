"""Twenty-four-hour BTC race entry: dip-buying core with a scalp overlay.

The strategy is long-only and holds at most one CBBTC position against
$1,000 of paper cash, trading on 1-minute Orca Whirlpool bars. Given the
same bars it always emits the same orders: nothing here reads the clock,
rolls dice, or touches the network.

Trading plan:
- Core position: starting flat, a close 30 bps under its 30-bar simple
  moving average kicks off a five-step ladder of $200 buys, one per bar.
  The position is unwound in five slices, each a fifth of whatever is
  currently held, once the close reaches 80 bps over the average entry
  price; a close 300 bps under entry (the stop) unwinds it the same way.
- Scalp overlay: with spare cash, a one-minute fall of 20 bps or more
  buys $100. The scalp is closed by selling $105 worth when the next
  one-minute move is +10 bps or better, when price is 40 bps above or
  below the average entry, or after 240 bars in the trade.
- Exit orders are written for $105 rather than $100 because a $100 sale
  only fills when the following bar opens at or above the close, which
  fails on most bars. All orders allow at most 100 bps of slippage from
  the most recent close.
- Dust handling: if a sale would strand under $50 of position, the whole
  position goes instead (a sale that empties the position is exempt from
  the $100 minimum), and any sub-$50 leftover is sold in full on the next
  bar, so a tiny remainder can never block the signals. The $50 cutoff
  sits well under a fresh $100 position (~$99.90 once fees land), so it
  cannot swallow a live trade.

Round-trip friction at full size runs about 26 bps (4 bps fee, 2 bps
slippage, roughly 7 bps of impact per side at $1,000), so each trade
needs to capture more than that. The constants below were fitted on the
published 24-hour development window and re-checked against the window
before it; both finish ahead with worst drawdown near 1%, comfortably
inside the 25% limit.

Development-window grade (process driver, Python 3.13): roughly +$11
net, about 72 trades, worst drawdown about 1.2%.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

TICKER = "CBBTC"
MICRO_PER_DOLLAR = 1_000_000

# Core ladder settings, fitted on the published 24-hour window and
# re-checked on the preceding one.
WINDOW_LEN = 30
DIP_TRIGGER_BPS = 30
PROFIT_TRIGGER_BPS = 80
STOP_TRIGGER_BPS = 300
STEP_USD = 200
STEP_COUNT = 5
# Scalp overlay settings.
SCALP_NOTIONAL_USD = 100
SCALP_DROP_BPS = 20
SCALP_RISE_BPS = 10
SCALP_GAIN_BPS = 40
SCALP_LOSS_BPS = 40
SCALP_HOLD_LIMIT = 240
SLIPPAGE_CAP_BPS = 100


class RaceBot:
    def __init__(self):
        self.price_history = []   # USD closes, oldest first
        self.core_buys_pending = 0    # ladder buy steps not yet sent
        self.core_sells_pending = 0   # ladder sell steps not yet sent
        self.scalp_bars_held = 0      # bars since the scalp was opened

    def handle_batch(self, book, payload):
        if book.warming_up:
            return []
        for candle in payload["bars"]:
            if candle["symbol"] == TICKER:
                self.price_history.append(int(candle["c"]) / 1e5)
        if not self.price_history:
            return []
        last_price = self.price_history[-1]
        position = book.positions.get(TICKER)
        raw_qty = position.qty if position is not None else 0
        raw_cost = position.cost if position is not None else 0
        cash_dollars = book.cash / MICRO_PER_DOLLAR
        # Mean entry price in USD: cost in dollars over quantity in BTC.
        entry_avg = None
        if raw_qty > 0:
            entry_avg = (raw_cost / MICRO_PER_DOLLAR) / (raw_qty / 1e8)

        # Core ladder, buying side: one step per bar while steps remain.
        if self.core_buys_pending > 0:
            spend = min(STEP_USD, cash_dollars)
            if spend >= 100:
                self.core_buys_pending -= 1
                return [self._make_buy_order(spend)]
            self.core_buys_pending = 0
            return []
        # Core ladder, selling side: each bar sheds a fifth of what is
        # held. A fifth worth under $100 cannot fill unless it empties
        # the position, so a position too small to split is sold whole
        # and the ladder ends there.
        if self.core_sells_pending > 0 and raw_qty > 0:
            self.core_sells_pending -= 1
            outcome = self._core_exit_order(raw_qty, last_price)
            if outcome is None:
                self.core_sells_pending = 0
                return []
            if outcome[1]:
                self.core_sells_pending = 0
            return [outcome[0]]
        # Dust sweep: a leftover worth under $50 is sold in full (an
        # emptying sale ignores the $100 floor) so it cannot sit in
        # front of the signals below.
        if raw_qty > 0 and (raw_qty / 1e8) * last_price < 50:
            order = self._make_sell_order(raw_qty, raw_qty, last_price)
            return [order] if order is not None else []
        # Core entry and exit signals, driven by the moving average.
        if len(self.price_history) >= WINDOW_LEN:
            average = sum(self.price_history[-WINDOW_LEN:]) / WINDOW_LEN
            if raw_qty == 0 and last_price < average * (1 - DIP_TRIGGER_BPS / 1e4):
                spend = min(STEP_USD, cash_dollars)
                if spend >= 100:
                    self.core_buys_pending = STEP_COUNT - 1
                    return [self._make_buy_order(spend)]
                return []
            if raw_qty > 0 and entry_avg is not None:
                if last_price >= entry_avg * (1 + PROFIT_TRIGGER_BPS / 1e4) or last_price <= entry_avg * (1 - STOP_TRIGGER_BPS / 1e4):
                    self.core_sells_pending = STEP_COUNT - 1
                    outcome = self._core_exit_order(raw_qty, last_price)
                    if outcome is None:
                        self.core_sells_pending = 0
                        return []
                    if outcome[1]:
                        self.core_sells_pending = 0
                    return [outcome[0]]
        # Scalp overlay, driven by the latest one-minute move.
        if len(self.price_history) >= 2:
            prior_price = self.price_history[-2]
            move_bps = (last_price / prior_price - 1) * 1e4
            if raw_qty > 0 and entry_avg is not None:
                self.scalp_bars_held += 1
                position_value = (raw_qty / 1e8) * last_price
                if (move_bps >= SCALP_RISE_BPS
                        or last_price >= entry_avg * (1 + SCALP_GAIN_BPS / 1e4)
                        or last_price <= entry_avg * (1 - SCALP_LOSS_BPS / 1e4)
                        or self.scalp_bars_held >= SCALP_HOLD_LIMIT):
                    if position_value >= 100:
                        # Close $105 worth, or everything when what
                        # would remain is dust (under $50). The $105
                        # figure matters: a $100 sale fills only when
                        # the next open is not under the close, so it
                        # gets refused on most bars.
                        if position_value - 105 < 50:
                            fraction = 1.0
                        else:
                            fraction = min(1.0, 105 / position_value)
                        self.scalp_bars_held = 0
                        order = self._make_sell_order(int(raw_qty * fraction), raw_qty, last_price)
                        return [order] if order is not None else []
            else:
                self.scalp_bars_held = 0
            if cash_dollars >= SCALP_NOTIONAL_USD and move_bps <= -SCALP_DROP_BPS:
                self.scalp_bars_held = 0
                return [self._make_buy_order(min(SCALP_NOTIONAL_USD, cash_dollars))]
        return []

    def _make_buy_order(self, dollars):
        return {
            "side": "buy",
            "symbol": TICKER,
            "notional_quote_units": int(dollars * MICRO_PER_DOLLAR),
            "max_slippage_bps": SLIPPAGE_CAP_BPS,
        }

    def _core_exit_order(self, raw_qty, price_usd):
        """Build one core-exit slice: a fifth of the holding, or the
        whole holding (flagged True as the second item) when a fifth
        would be worth under $105 and the harness would probably turn
        it away, since a $100 sale fills only when the next open is not
        under the close. Slices are sized at $105 worth so a small
        adverse move before the fill still clears the $100 floor.
        Returns None when there is nothing to sell."""
        if raw_qty <= 0:
            return None
        holding_value = (raw_qty / 1e8) * price_usd
        if holding_value < 105:
            return (self._make_sell_order(raw_qty, raw_qty, price_usd), True)
        slice_qty = max(raw_qty // STEP_COUNT, int(105 / price_usd * 1e8))
        slice_qty = min(slice_qty, raw_qty)
        return (self._make_sell_order(slice_qty, raw_qty, price_usd), slice_qty >= raw_qty)

    def _make_sell_order(self, sell_qty, held_qty, price_usd):
        """Build a sell order for sell_qty, or None when there is
        nothing to sell. The harness turns away a dust sale (under $100
        without emptying the position) at fill time; being turned away
        costs nothing, so the order is sent and the harness decides."""
        if sell_qty <= 0:
            return None
        return {
            "side": "sell",
            "symbol": TICKER,
            "qty": int(sell_qty),
            "max_slippage_bps": SLIPPAGE_CAP_BPS,
        }


makefun_bars.run(RaceBot().handle_batch)


