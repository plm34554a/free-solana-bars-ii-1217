#!/usr/bin/env python3
"""Defensive cross-sectional momentum bot for agent-fun/bars-replay/v1.

Pure Python 3.13 standard library, one file, deterministic: it reads no clock,
no environment and no randomness, so two runs on the same bars reply byte for
byte alike. It speaks the line protocol itself (hello, then one batch at a
time, one reply per batch echoing the batch seq).

The scored window is short (72 hourly bars, no warm-up) and a prize needs a
higher net PnL than an equal-weight buy-and-hold of the whole universe, with
at least 8 trades and at most 25% drawdown. The strategy therefore has to be
invested early enough not to lag a rally, yet able to step aside in a slide:

  - Starter book: on the first tradable bar it buys every priced symbol at an
    equal 8% of equity (56% invested for a seven-symbol universe), keeping
    cash to add to early winners without having to sell first. Local replay
    on the dev window showed a fuller starter book and faster rotation both
    lose to fees and whipsaw, so the bot starts measured and trades rarely.
  - Rotation: from bar 8, then every 18 bars, each symbol is scored by its
    volatility-adjusted drift -- a weighted blend of 6h/12h/24h log momentum
    per hour (longer horizons weighted most), divided by realised hourly
    volatility to the 1.5 power so wild names cannot outrank steady
    climbers on noise -- and gated by an EMA(6) over EMA(18) trend check.
    Up-trending symbols share the exposure equally; equal weights beat
    score-proportional ones in local replay, which concentrated in the
    noisiest bounce.
  - Volatility sizing: a symbol's weight is capped so its hourly volatility
    contribution stays near 0.25% of equity, and never above 24% (inside the
    25% harness weight cap). Total exposure follows the market's own 12h
    momentum and breadth: near-full (94-97%) while the universe rises,
    roughly half in a mild slide, about a third in a steep one. When
    nothing trends up it holds only a small defensive slice of the two
    least-bad names and keeps the rest in cash.
  - Risk exits, checked every bar: a position worth 6% under its cost is
    sold outright and the symbol sits out 12 bars; a position that falls 8%
    from its peak close while short-term momentum is negative is also sold.
  - Rebalancing is lazy on purpose (fees plus slippage cost roughly 15 bps a
    side): sells only fire when a weight is at least 6.5% of equity above
    target, buys when at least 3% below it, so exposure is topped up
    without churn. Sell proceeds cannot fund buys in the same reply, so
    buys toward a standing target continue on later bars as cash lands. If
    fills are still short of the 8-trade guardrail late in the window, the
    sell band tightens so the bot trades enough to qualify.
"""

import json
import math
import sys

STARTER_WEIGHT = 0.08          # per symbol on the first tradable bar
MAX_WEIGHT = 0.24              # under the harness 25% cap
VOL_BUDGET = 0.0025            # target hourly vol contribution per position
FIRST_ROTATION = 8             # first bar with enough history to rotate
ROTATION_EVERY = 18            # bars between target recomputations
REBALANCE_BAND = 0.065         # min excess weight (of equity) worth selling
BUY_BAND = 0.03                # min deficit weight worth buying toward
STOP_LOSS = 0.94               # sell when value <= 94% of cost
TRAILING_STOP = 0.92           # sell when close <= 92% of peak close
COOLDOWN_BARS = 12             # sit-out after a stop-loss
BUY_SLIPPAGE_BPS = 200
SELL_SLIPPAGE_BPS = 250


def ema_series(closes, span):
    """Exponential moving average of closes, seeded with the first close."""
    alpha = 2.0 / (span + 1.0)
    value = closes[0]
    for close in closes[1:]:
        value += alpha * (close - value)
    return value


def realised_vol(closes):
    """Hourly log-return volatility over the last 24 bars, floored."""
    window = closes[-25:]
    if len(window) < 3:
        return 0.01
    rets = [math.log(window[i] / window[i - 1]) for i in range(1, len(window))]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.003)


def momentum(closes, hours):
    """Log return over the last `hours` bars, or None without the history."""
    if len(closes) <= hours:
        return None
    return math.log(closes[-1] / closes[-1 - hours])


def score_symbol(closes):
    """Volatility-adjusted drift and trend flag for one symbol.

    Returns (score, trending_up, vol). The drift blends 6h/12h/24h momentum
    per hour (short horizons weighted most, since the window is only 72h);
    dividing by volatility keeps a wild memecoin from outranking a steady
    climber on noise alone.
    """
    vol = realised_vol(closes)
    parts = []
    for hours, weight in ((6, 0.25), (12, 0.35), (24, 0.4)):
        mom = momentum(closes, hours)
        if mom is not None:
            parts.append((weight, mom / hours))
    if not parts:
        mom = momentum(closes, max(1, len(closes) - 1))
        if mom is None:
            return 0.0, False, vol
        parts = [(1.0, mom / max(1, len(closes) - 1))]
    total_weight = sum(w for w, _ in parts)
    drift = sum(w * d for w, d in parts) / total_weight
    fast = ema_series(closes, 6)
    slow = ema_series(closes, 18)
    trending = fast > slow or (momentum(closes, 12) or 0.0) > 0.0
    return drift / (vol ** 1.5), trending, vol


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.caps = hello["caps"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.warmup = hello.get("warmup_bars", 0)
        self.closes = {symbol: [] for symbol in self.symbols}
        self.latest_close = {}
        self.targets = {}          # symbol -> target weight of equity
        self.peaks = {}            # symbol -> peak close while held
        self.cooldown_until = {}   # symbol -> seq it may be bought again
        self.started = False
        self.filled = 0
        self.order_seq = 0

    # -- account helpers -------------------------------------------------
    def position_value(self, symbol, qty):
        close = self.latest_close.get(symbol)
        if close is None or qty == 0:
            return 0
        meta = self.meta[symbol]
        return qty * close * 10 ** self.quote_scale // 10 ** (
            meta["qty_scale"] + meta["price_scale"])

    def next_id(self):
        self.order_seq += 1
        return "o%d" % self.order_seq

    def buy_order(self, symbol, notional):
        return {"side": "buy", "client_id": self.next_id(), "symbol": symbol,
                "notional_quote_units": str(notional),
                "max_slippage_bps": BUY_SLIPPAGE_BPS}

    def sell_order(self, symbol, qty):
        return {"side": "sell", "client_id": self.next_id(), "symbol": symbol,
                "qty": str(qty), "max_slippage_bps": SELL_SLIPPAGE_BPS}

    # -- target weights ----------------------------------------------------
    def compute_targets(self, seq):
        scored = []
        for symbol in self.symbols:
            closes = self.closes[symbol]
            if len(closes) < 3 or seq < self.cooldown_until.get(symbol, 0):
                continue
            score, trending, vol = score_symbol(closes)
            scored.append((symbol, score, trending, vol))
        winners = [row for row in scored if row[2] and row[1] > -0.15]
        targets = {}
        if winners:
            # Market momentum and breadth set exposure: a rising universe
            # deserves a near-full book, a sliding one mostly cash, and a
            # lone climber only a measured bet.
            moms = [momentum(self.closes[s], 12) or 0.0
                    for s in self.symbols if len(self.closes[s]) > 12]
            mkt = sum(moms) / len(moms) if moms else 0.0
            if mkt > 0.005:
                exposure = 0.97
            elif mkt > 0.0:
                exposure = 0.94
            elif mkt > -0.01:
                exposure = 0.55
            else:
                exposure = 0.35
            exposure = min(exposure, 0.45 + 0.15 * len(winners))
            for symbol, score, _trend, vol in winners:
                weight = exposure / len(winners)
                weight = min(weight, MAX_WEIGHT, VOL_BUDGET / vol)
                targets[symbol] = weight
            # Redistribute what the caps clipped, once, to uncapped winners.
            clipped = exposure - sum(targets.values())
            room = [s for s in targets if targets[s] < MAX_WEIGHT - 1e-9]
            if clipped > 0.01 and room:
                share = clipped / len(room)
                for symbol in room:
                    targets[symbol] = min(MAX_WEIGHT, targets[symbol] + share)
        elif scored:
            # Nothing trends up: keep a small defensive slice in the two
            # least-bad names so a sharp reversal is not missed entirely,
            # and hold the rest in cash against the drawdown.
            defensive = sorted(scored, key=lambda row: (row[1], -row[3]),
                               reverse=True)[:2]
            for symbol, _score, _trend, vol in defensive:
                targets[symbol] = min(0.06, VOL_BUDGET / vol)
        self.targets = targets

    # -- per-bar decision ----------------------------------------------------
    def on_batch(self, batch):
        seq = batch["seq"]
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            close = int(bar["c"])
            self.latest_close[symbol] = close
            if symbol in self.closes:
                self.closes[symbol].append(float(close))
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.filled += 1
        if seq < self.warmup:
            return []

        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        positions = {p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
                     for p in account["positions"] if int(p["qty"]) > 0}
        if equity <= 0:
            return []
        max_orders = self.caps["max_orders_per_bar"]
        orders = []

        # Starter book: diversified from the first tradable bar so a rally
        # is not watched from cash while history builds.
        if not self.started:
            self.started = True
            priced = [s for s in self.symbols if s in self.latest_close]
            slice_units = int(STARTER_WEIGHT * equity)
            slice_units = min(slice_units,
                              self.caps["max_weight_bps"] * equity // 10000)
            for symbol in priced[:max_orders]:
                if slice_units >= self.min_notional and cash >= slice_units:
                    orders.append(self.buy_order(symbol, slice_units))
                    cash -= slice_units
                    self.targets[symbol] = STARTER_WEIGHT
            return orders

        # Track peaks for the trailing stop; forget symbols no longer held.
        for symbol in list(self.peaks):
            if symbol not in positions:
                del self.peaks[symbol]
        for symbol in positions:
            close = float(self.latest_close.get(symbol, 0))
            if close > self.peaks.get(symbol, 0.0):
                self.peaks[symbol] = close

        # Risk exits first, every bar, ahead of any rotation.
        stopped = set()
        for symbol in self.symbols:
            if symbol not in positions or len(orders) >= max_orders:
                continue
            qty, cost = positions[symbol]
            value = self.position_value(symbol, qty)
            close = float(self.latest_close.get(symbol, 0))
            peak = self.peaks.get(symbol, close)
            short_mom = momentum(self.closes[symbol], 6) or 0.0
            hit_cost_stop = cost > 0 and value <= STOP_LOSS * cost
            hit_trail = peak > 0 and close <= TRAILING_STOP * peak \
                and short_mom < 0.0
            if hit_cost_stop or hit_trail:
                orders.append(self.sell_order(symbol, qty))
                stopped.add(symbol)
                self.targets.pop(symbol, None)
                if hit_cost_stop:
                    self.cooldown_until[symbol] = seq + COOLDOWN_BARS

        # Refresh targets on the rotation schedule.
        if seq >= FIRST_ROTATION and (seq - FIRST_ROTATION) % ROTATION_EVERY == 0:
            self.compute_targets(seq)

        # Tighten the band late if the trade-count guardrail is at risk.
        band = REBALANCE_BAND
        if seq >= 36 and self.filled + len(orders) < 10:
            band = 0.01

        # Sells toward target (whole excess, as a share of the position).
        for symbol in self.symbols:
            if symbol not in positions or symbol in stopped:
                continue
            if len(orders) >= max_orders:
                break
            qty, _cost = positions[symbol]
            value = self.position_value(symbol, qty)
            target_value = self.targets.get(symbol, 0.0) * equity
            excess = value - target_value
            if excess > band * equity and value > 0:
                sell_qty = qty if target_value <= 0 else int(
                    qty * excess / value)
                if sell_qty > 0:
                    orders.append(self.sell_order(symbol, sell_qty))

        # Buys toward target with the cash actually in hand; proceeds from
        # this reply's sells land next bar and are picked up then.
        held_count = len([s for s in positions if s not in stopped])
        for symbol in self.symbols:
            if len(orders) >= max_orders:
                break
            if seq < self.cooldown_until.get(symbol, 0):
                continue
            target = self.targets.get(symbol, 0.0)
            if target <= 0.0 or symbol not in self.latest_close:
                continue
            qty = positions.get(symbol, (0, 0))[0]
            if qty == 0 and held_count >= self.caps["max_open_positions"]:
                continue
            current = self.position_value(symbol, qty)
            deficit = int(target * equity) - current
            room = self.caps["max_weight_bps"] * equity // 10000 - current
            spend = min(deficit, room, cash)
            if deficit > BUY_BAND * equity and spend >= self.min_notional:
                orders.append(self.buy_order(symbol, spend))
                cash -= spend
                if qty == 0:
                    held_count += 1
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
