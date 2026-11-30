"""BTC race bot for the 24-hour race: dip-buy core + mean-reversion scalp.

Long only, one CBBTC position, $1,000 of paper cash, 1-minute Orca
Whirlpool bars. The bot is a pure function of the bars seen so far: no
randomness, no wall clock, no network, so two runs on the same window
produce identical action logs.

How it trades:
- Core: when flat and the close sits 30 bps below its 30-bar simple
  moving average, scale in with five $200 buys on consecutive bars. Exit
  the whole position in five 20%-of-current tranches once the close is
  80 bps above the average entry price, or 300 bps below it (stop).
- Scalp overlay: while cash remains, buy $100 on a 1-minute drop of
  20 bps or more; sell $105 when the next 1-minute move is +10 bps or
  more, the price is 40 bps above the average entry, 40 bps below it,
  or the scalp has been held 240 bars.
- Sells are sized to $105, not $100: a $100 sell fills only when the
  next bar's open is not below the close, so it would be refused most
  bars. Every order caps slippage at 100 bps from the latest close.
- Dust: a sale that would leave less than $50 of the position behind
  sells the whole position instead (emptying is exempt from the $100
  minimum), so no dust remainder can jam the signals; a leftover dust
  position is sold whole on the next bar. The $50 line is far below a
  fresh $100 position (~$99.90 after fees), so it never catches a live
  trade.

A full-size round trip pays about 26 bps in fees, slippage and impact
(4 bps fee + 2 bps slippage + ~7 bps impact each way at $1,000 size),
so a trade has to catch a move larger than that. The parameters were
tuned on the published 24-hour dev window and cross-checked on the
previous 24-hour window: both end in profit with a maximum drawdown
around 1% (the bar is 25%).

Local grade on the published dev window (process driver, Python 3.13):
net PnL about +$11, ~72 trades, max drawdown ~1.2%.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
QUOTE_UNITS_PER_USD = 1_000_000

# Core parameters, tuned on the published 24-hour dev window and
# cross-checked on the previous 24-hour window.
SMA_BARS = 30
DIP_BPS = 30
TARGET_BPS = 80
STOP_BPS = 300
TRANCHE_USD = 200
N_TRANCHES = 5
# Scalp overlay parameters.
SCALP_SIZE_USD = 100
SCALP_BUY_DROP_BPS = 20
SCALP_SELL_RISE_BPS = 10
SCALP_TARGET_BPS = 40
SCALP_STOP_BPS = 40
SCALP_MAX_HOLD_BARS = 240
MAX_SLIPPAGE_BPS = 100


class Bot:
    def __init__(self):
        self.closes = []          # closes in USD (float), oldest first
        self.buy_left = 0         # core buy-ladder tranches still to send
        self.sell_left = 0        # core sell-ladder tranches still to send
        self.scalp_age = 0        # bars since the scalp position was opened

    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        for bar in batch["bars"]:
            if bar["symbol"] == SYMBOL:
                self.closes.append(int(bar["c"]) / 1e5)
        if not self.closes:
            return []
        close = self.closes[-1]
        held = state.positions.get(SYMBOL)
        qty_raw = held.qty if held is not None else 0
        cost_micro = held.cost if held is not None else 0
        cash_usd = state.cash / QUOTE_UNITS_PER_USD
        # Average entry price in USD: cost (USD) / quantity (BTC).
        avg = None
        if qty_raw > 0:
            avg = (cost_micro / QUOTE_UNITS_PER_USD) / (qty_raw / 1e8)

        # Core buy ladder: keep scaling in on consecutive bars.
        if self.buy_left > 0:
            amt = min(TRANCHE_USD, cash_usd)
            if amt >= 100:
                self.buy_left -= 1
                return [self._buy(amt)]
            self.buy_left = 0
            return []
        # Core sell ladder: sell a fifth of the current position per bar.
        # A tranche worth under $100 would be refused (below the minimum
        # unless it empties the position), so a position too small to split
        # is sold whole and the ladder stops.
        if self.sell_left > 0 and qty_raw > 0:
            self.sell_left -= 1
            order = self._ladder_sell(qty_raw, close)
            if order is None:
                self.sell_left = 0
                return []
            if order[1]:
                self.sell_left = 0
            return [order[0]]
        # Dust cleanup: a leftover position worth under $50 is sold whole
        # (emptying is exempt from the $100 minimum) so it cannot jam the
        # signals below.
        if qty_raw > 0 and (qty_raw / 1e8) * close < 50:
            order = self._sell_qty(qty_raw, qty_raw, close)
            return [order] if order is not None else []
        # Core entry / exit signals.
        if len(self.closes) >= SMA_BARS:
            sma = sum(self.closes[-SMA_BARS:]) / SMA_BARS
            if qty_raw == 0 and close < sma * (1 - DIP_BPS / 1e4):
                amt = min(TRANCHE_USD, cash_usd)
                if amt >= 100:
                    self.buy_left = N_TRANCHES - 1
                    return [self._buy(amt)]
                return []
            if qty_raw > 0 and avg is not None:
                if close >= avg * (1 + TARGET_BPS / 1e4) or close <= avg * (1 - STOP_BPS / 1e4):
                    self.sell_left = N_TRANCHES - 1
                    order = self._ladder_sell(qty_raw, close)
                    if order is None:
                        self.sell_left = 0
                        return []
                    if order[1]:
                        self.sell_left = 0
                    return [order[0]]
        # Scalp layer.
        if len(self.closes) >= 2:
            prev = self.closes[-2]
            r1_bps = (close / prev - 1) * 1e4
            if qty_raw > 0 and avg is not None:
                self.scalp_age += 1
                value_usd = (qty_raw / 1e8) * close
                if (r1_bps >= SCALP_SELL_RISE_BPS
                        or close >= avg * (1 + SCALP_TARGET_BPS / 1e4)
                        or close <= avg * (1 - SCALP_STOP_BPS / 1e4)
                        or self.scalp_age >= SCALP_MAX_HOLD_BARS):
                    if value_usd >= 100:
                        # Sell $105 worth, or the whole position when the
                        # remainder would be dust (under $50). $105, not
                        # $100: a $100 sell fills only when the next open is
                        # not below the close, so it is refused most bars.
                        if value_usd - 105 < 50:
                            frac = 1.0
                        else:
                            frac = min(1.0, 105 / value_usd)
                        self.scalp_age = 0
                        order = self._sell_qty(int(qty_raw * frac), qty_raw, close)
                        return [order] if order is not None else []
            else:
                self.scalp_age = 0
            if cash_usd >= SCALP_SIZE_USD and r1_bps <= -SCALP_BUY_DROP_BPS:
                self.scalp_age = 0
                return [self._buy(min(SCALP_SIZE_USD, cash_usd))]
        return []

    def _buy(self, usd):
        return {
            "side": "buy",
            "symbol": SYMBOL,
            "notional_quote_units": int(usd * QUOTE_UNITS_PER_USD),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def _ladder_sell(self, qty_raw, close_usd):
        """One core-exit tranche: a fifth of the position, or the whole
        position (second item True) when a fifth would be worth under $105
        and the harness would likely refuse it (a $100 sell fills only when
        the next open is not below the close). A tranche is sized to $105
        worth so a small adverse move at the fill still leaves it above the
        $100 minimum. None when there is nothing to sell."""
        if qty_raw <= 0:
            return None
        pos_value = (qty_raw / 1e8) * close_usd
        if pos_value < 105:
            return (self._sell_qty(qty_raw, qty_raw, close_usd), True)
        tranche = max(qty_raw // N_TRANCHES, int(105 / close_usd * 1e8))
        tranche = min(tranche, qty_raw)
        return (self._sell_qty(tranche, qty_raw, close_usd), tranche >= qty_raw)

    def _sell_qty(self, qty_raw, held_qty_raw, close_usd):
        """A sell order for qty_raw, or None when there is nothing to sell.
        The harness refuses a dust sell (below $100 without emptying the
        position) at fill time; that refusal costs nothing, so the bot sends
        the order and lets the harness decide."""
        if qty_raw <= 0:
            return None
        return {
            "side": "sell",
            "symbol": SYMBOL,
            "qty": int(qty_raw),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }


makefun_bars.run(Bot().on_batch)
