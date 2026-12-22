"""Deterministic paper-trading bot for make.fun's solana-bars-1h template.

Strategy summary (no clock, no network, no randomness; every decision is a
pure function of the hello/batch lines received so far):

- Bar 0 deploys a diversified core basket across all seven symbols, tilted
  toward the lower-beta names (SOL, JITOSOL, WETH), so the bot is never
  sitting in cash while the buy-and-hold baseline runs.
- Every 12 scored bars it tilts the core basket by blended trailing
  momentum (12-bar and 6-bar returns): the top 3 names gain weight, the
  bottom 3 lose it, and gross exposure scales by market breadth, the share
  of symbols with a positive 12-bar return. A broadly falling tape cuts
  exposure instead of averaging down. Tilting instead of rotating wholesale
  keeps turnover low, because a round trip costs about 30 bps in fees,
  slippage and pool impact.
- Rebalancing sells first and buys on the next bar, because a sell's
  proceeds cannot fund a buy in the same reply. A 5%-of-equity dead band
  keeps churn down further.
- A 6% trailing stop per position runs between rebalances.
- Nothing new is bought in the last 3 bars of a 72-bar window; the harness
  flattens whatever is held at the final close.

Run: python3 main.py  (speaks agent-fun/bars-replay/v1 on stdin/stdout)
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# Initial core weights (fractions of equity). Sum is 0.98; each name is well
# under the 25% single-name cap.
CORE_WEIGHTS = {
    "SOL": 0.20,
    "JITOSOL": 0.18,
    "WETH": 0.18,
    "RAY": 0.12,
    "POPCAT": 0.10,
    "WIF": 0.10,
    "FARTCOIN": 0.10,
}

REBALANCE_EVERY = 12       # scored bars between rebalances
TILT = 0.06                # weight shifted from bottom 3 to top 3 names
DEAD_BAND = 0.05           # ignore target changes under 5% of equity
TRAILING_STOP = 0.06       # sell a position 6% below its peak close
MAX_SLIPPAGE_BPS = 300
LAST_BUY_BAR = 68          # no fresh buys after this scored bar (72-bar window)


class Strategy:
    def __init__(self):
        self.closes = {}       # symbol -> list of float closes, oldest first
        self.peaks = {}        # symbol -> highest close since it was held
        self.pending_target = None  # weights to buy toward on the next bar

    # -- helpers ---------------------------------------------------------
    def _price(self, state, symbol):
        bar = state.latest.get(symbol)
        if bar is None:
            return None
        scale = state.symbols[symbol]["price_scale"]
        return int(bar["c"]) / (10 ** scale)

    def _ret(self, symbol, bars):
        hist = self.closes.get(symbol) or []
        if len(hist) <= bars or hist[-1 - bars] <= 0:
            return None
        return hist[-1] / hist[-1 - bars] - 1.0

    def _target_weights(self, state, scored):
        symbols = [s for s in state.symbols if self._price(state, s) is not None]
        if scored == 0 or len(self.closes.get(symbols[0], [])) < 7:
            return {s: CORE_WEIGHTS.get(s, 0.10) for s in symbols}

        scored_names = []
        rets12 = []
        for s in symbols:
            r6 = self._ret(s, 6)
            r12 = self._ret(s, 12)
            if r6 is None:
                continue
            if r12 is None:
                r12 = r6
            rets12.append(r12)
            scored_names.append((0.6 * r12 + 0.4 * r6, s))
        if not scored_names:
            return {s: CORE_WEIGHTS.get(s, 0.10) for s in symbols}

        breadth = sum(1 for r in rets12 if r > 0) / len(rets12)
        exposure = 0.55 + 0.43 * breadth
        ordered = sorted(rets12)
        median12 = ordered[len(ordered) // 2]
        if median12 < -0.03:
            exposure *= 0.65
        exposure = min(exposure, 0.98)

        scored_names.sort(reverse=True)
        ranked = [s for _score, s in scored_names]
        weights = {s: CORE_WEIGHTS.get(s, 0.10) for s in symbols}
        for s in ranked[:3]:
            weights[s] += TILT
        for s in ranked[-3:]:
            weights[s] = max(0.02, weights[s] - TILT)
        total = sum(weights.values())
        return {
            s: min(w / total * exposure, 0.24)
            for s, w in weights.items()
        }

    def _sell_orders(self, state, target):
        orders = []
        equity = state.equity
        for symbol, holding in sorted(state.positions.items()):
            price = self._price(state, symbol)
            if price is None or holding.qty <= 0:
                continue
            value = state.value(symbol, holding.qty)
            want = int(target.get(symbol, 0.0) * equity)
            excess = value - want
            if excess > DEAD_BAND * equity and value > 0:
                qty = min(holding.qty, holding.qty * excess // value)
                if qty > 0:
                    orders.append({
                        "side": "sell",
                        "symbol": symbol,
                        "qty": qty,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
        return orders

    def _buy_orders(self, state, target):
        orders = []
        equity = state.equity
        cash = state.cash
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        for symbol in sorted(target, key=lambda s: -target[s]):
            holding = state.positions.get(symbol)
            held_value = state.value(symbol, holding.qty) if holding else 0
            want = int(target[symbol] * equity)
            need = want - held_value
            if need <= DEAD_BAND * equity:
                continue
            spend = min(need, int(cash * 0.98), state.weight_room(symbol))
            if spend < max(min_notional, int(0.01 * equity)):
                continue
            orders.append({
                "side": "buy",
                "symbol": symbol,
                "notional_quote_units": spend,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
            cash -= spend
        return orders

    # -- main callback ---------------------------------------------------
    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            scale = state.symbols[symbol]["price_scale"]
            price = int(bar["c"]) / (10 ** scale)
            self.closes.setdefault(symbol, []).append(price)
            if symbol in state.positions:
                self.peaks[symbol] = max(self.peaks.get(symbol, price), price)
            else:
                self.peaks.pop(symbol, None)

        if state.warming_up:
            return []
        scored = state.seq - state.warmup_bars

        # Trailing stops run every bar and take priority over rebalancing.
        stops = []
        for symbol, holding in sorted(state.positions.items()):
            price = self._price(state, symbol)
            peak = self.peaks.get(symbol)
            if price is not None and peak and price < peak * (1.0 - TRAILING_STOP):
                stops.append({
                    "side": "sell",
                    "symbol": symbol,
                    "qty": holding.qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                self.peaks.pop(symbol, None)
        if stops:
            self.pending_target = None
            return stops

        # Buys queued by yesterday's sells execute now, funded by the cash
        # those sells actually delivered.
        if self.pending_target is not None:
            target, self.pending_target = self.pending_target, None
            if scored <= LAST_BUY_BAR:
                return self._buy_orders(state, target)
            return []

        if scored % REBALANCE_EVERY != 0 or scored > LAST_BUY_BAR:
            return []

        target = self._target_weights(state, scored)
        sells = self._sell_orders(state, target)
        if sells:
            self.pending_target = target
            return sells
        return self._buy_orders(state, target)


_strategy = Strategy()


def on_batch(state, batch):
    return _strategy.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
