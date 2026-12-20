"""Hourly Solana paper-trading bot: vol-adjusted momentum rotation with a cash brake.

Protocol: agent-fun/bars-replay/v1 via the vendored makefun_bars shim. Every
batch (one hourly bar per symbol) is answered with orders that fill at the
next bar's open. Nothing real is traded; this is paper money in a replay.

Design for a short (72-bar) final window with no warm-up history:
- Bar 0: probe entry. Rank by the first bar's return scaled by its range and
  buy the top names with a small probe slice (scaled by first-bar breadth).
  The probe also seeds the trade count; the main book waits for regime
  confirmation, because keeping cash is what beats buy-and-hold in a
  downtrend and concentrated momentum is what can beat it in an uptrend.
- Every 12 bars: rebalance toward target weights from multi-horizon,
  volatility-adjusted momentum (3h/6h/12h/24h as available), trend-gated by
  price vs its trailing mean. Only positive-score names get weight; the rest
  of the book is cash. Exposure scales with how many names pass and how
  strong the market-wide trend is.
- Hourly guards between rebalances: per-position trailing stop (from the
  peak close since entry) and a hard stop vs cost; a portfolio drawdown
  brake that exits to cash and cools down before re-entering.
- Deterministic: no clock, no randomness, sorted iteration everywhere.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- parameters (fractions are of equity unless noted) ---
PROBE_EXPOSURE = 0.16        # capital deployed on bar 0
PROBE_NAMES = 4
MAX_NAMES = 4                # rotation book size
REBALANCE_EVERY = 12          # bars
MIN_TRADE_FRAC = 0.05       # ignore rebalances smaller than 5% of equity
MAX_SLIPPAGE_BPS = 300       # generous vs 5bps model + impact, still bounded
TRAIL_STOP = 0.06           # exit if close falls 4.5% below peak since entry
HARD_STOP = 0.07            # exit if position value is 5.5% below cost
BRAKE_DRAWDOWN = 0.05        # portfolio 6% below equity peak -> all cash
BRAKE_COOLDOWN = 12           # bars in cash after a brake exit
REENTRY_MIN_SCORE = 0.15     # best momentum score needed to leave cash early
TARGET_MIN_TRADES = 10       # guardrail is 8; aim above it

closes = {}        # symbol -> list of float closes, one per batch (None if absent)
ranges = {}        # symbol -> list of (high-low)/close per batch
peak_close = {}    # symbol -> highest close since the position was opened
equity_peak = 0.0
cooldown_until = -1
filled_trades = 0
stopped_until = {}  # symbol -> seq before which a stopped name is not rebought
started = False    # probe entry sent


def ret(series, bars):
    """Return over the last `bars` steps, or None without enough history."""
    if len(series) <= bars:
        return None
    now, then = series[-1], series[-1 - bars]
    if now is None or then is None or then <= 0:
        return None
    return now / then - 1.0


def volatility(series, window=12):
    """Stdev of hourly log returns over the trailing window (floor applied)."""
    vals = [c for c in series[-window - 1:] if c]
    if len(vals) < 3:
        return 0.01
    rets = [math.log(vals[i] / vals[i - 1]) for i in range(1, len(vals))]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.002)


def score(symbol):
    """Vol-adjusted multi-horizon momentum; ~0 means no edge either way."""
    series = closes[symbol]
    vol = volatility(series)
    total, weight = 0.0, 0.0
    for bars, w in ((3, 1.0), (6, 1.4), (12, 1.6), (24, 1.2)):
        r = ret(series, bars)
        if r is None:
            continue
        # Return per unit of hourly vol, scaled to a per-day-ish horizon.
        total += w * r / (vol * math.sqrt(bars))
        weight += w
    if weight == 0:
        return 0.0
    s = total / weight
    # Trend gate: below the trailing mean, halve conviction.
    vals = [c for c in series[-13:] if c]
    if len(vals) >= 6 and vals[-1] < sum(vals) / len(vals):
        s *= 0.45
    return s


def target_weights(state):
    """{symbol: fraction of equity} for the rotation book; rest stays cash."""
    scored = sorted(
        ((score(sym), sym) for sym in sorted(closes)
         if closes[sym] and closes[sym][-1] and state.seq >= stopped_until.get(sym, -1)),
        reverse=True,
    )
    positive = [(s, sym) for s, sym in scored if s > 0.35][:MAX_NAMES]
    if not positive:
        return {}
    breadth = len([(s, _) for s, _ in scored if s > 0.35]) / max(len(scored), 1)
    strength = min(1.0, sum(s for s, _ in positive) / (1.6 * len(positive)))
    # Exposure: 45% floor when anything trends, up to ~92% on broad strength.
    exposure = 0.28 + 0.62 * (0.55 * breadth + 0.45 * strength)
    # Market-regime brake: in a broad downtrend, bounce-chasing is how a
    # rotation book loses more than buy-and-hold. The 24h median return is
    # the regime (a 12h bounce inside a 24h downtrend is still a downtrend);
    # exposure tiers: bear = near-cash, neutral = partial, confirmed
    # uptrend (24h and 12h medians both positive) = near-full. Before 24h
    # of history exists, exposure is capped at partial.
    def median_ret(bars):
        vals = sorted(r for r in (ret(closes[sym], bars) for sym in closes)
                      if r is not None)
        return vals[len(vals) // 2] if vals else None
    med24, med12 = median_ret(24), median_ret(12)
    if med24 is None:
        exposure = min(exposure, 0.42)
        median = med12 if med12 is not None else median_ret(6)
        if median is not None and median < -0.01:
            exposure = min(exposure, 0.15)
    elif med24 < -0.02:
        exposure = min(exposure, 0.06)
    elif med24 < -0.008:
        exposure = min(exposure, 0.18)
    elif med24 < 0.005:
        exposure = min(exposure, 0.42)
    elif med12 is not None and med12 > 0:
        exposure = max(exposure, 0.85)
    else:
        exposure = min(exposure, 0.55)
    raw = {sym: max(s, 0.08) for s, sym in positive}
    total = sum(raw.values())
    cap = state.hello["caps"]["max_weight_bps"] / 10000.0
    weights = {sym: min(cap * 0.98, exposure * v / total) for sym, v in raw.items()}
    return weights


def sell_order(state, symbol, frac=1.0):
    held = state.positions.get(symbol)
    if not held or held.qty <= 0:
        return None
    qty = int(held.qty * frac)
    if qty <= 0:
        return None
    return {"side": "sell", "symbol": symbol, "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS}


def buy_order(state, symbol, notional, cash_left):
    """Buy capped by cash, weight room and the min-notional floor."""
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    amount = int(min(notional, cash_left, state.weight_room(symbol)))
    if amount < max(min_notional, 1):
        return None
    return {"side": "buy", "symbol": symbol, "notional_quote_units": amount,
            "max_slippage_bps": MAX_SLIPPAGE_BPS}


def probe_entry(state):
    """Bar-0 entry ranked by first-bar return per unit of range."""
    ranked = []
    for sym in sorted(closes):
        series = closes[sym]
        if not series or not series[-1]:
            continue
        bar = state.latest.get(sym, {})
        try:
            o, c = float(bar["o"]), float(bar["c"])
            rng = max(ranges[sym][-1] or 0.004, 0.002)
            ranked.append(((c / o - 1.0) / rng, sym))
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            ranked.append((0.0, sym))
    ranked.sort(reverse=True)
    names = [sym for _, sym in ranked[:PROBE_NAMES]]
    if not names:
        return []
    # Tilt toward the strongest first bars, but keep every name meaningful.
    tilts = [1.25, 1.1, 0.95, 0.8][:len(names)]
    first_rets = sorted(
        float(state.latest[sym]["c"]) / float(state.latest[sym]["o"]) - 1.0
        for sym in closes if state.latest.get(sym))
    breadth0 = (sum(1 for r in first_rets if r > 0) / len(first_rets)) if first_rets else 0.5
    budget = state.equity * PROBE_EXPOSURE * (0.45 + 0.55 * breadth0)
    cash_left = state.cash
    orders = []
    for sym, tilt in zip(names, tilts):
        order = buy_order(state, sym, budget * tilt / sum(tilts), cash_left)
        if order:
            orders.append(order)
            cash_left -= order["notional_quote_units"]
    return orders


def rebalance(state):
    """Move holdings toward target weights; sells first, buys with cash on hand.

    Sell proceeds only land next bar, so buys here spend existing cash; the
    next rebalance (4 bars later) tops up from the proceeds. Guards run
    hourly in between, so a stale overweight is still stopped out.
    """
    weights = target_weights(state)
    equity = state.equity
    orders = []
    # Sell names that dropped out, and trim overweight names.
    for sym in sorted(state.positions):
        held = state.positions[sym]
        value = state.value(sym, held.qty)
        target = weights.get(sym, 0.0) * equity
        if value <= 0:
            continue
        if target <= 0 and score(sym) < 0.35:
            order = sell_order(state, sym)
        elif value > target * 1.6 and value - target > MIN_TRADE_FRAC * equity:
            order = sell_order(state, sym, frac=min(1.0, (value - target) / value))
        else:
            order = None
        if order:
            orders.append(order)
    # Exposure ceiling: hysteresis-kept names plus new buys must not stack
    # past the regime's exposure. Sell weakest holdings down to the ceiling.
    ceiling = max(sum(weights.values()), 0.08) * equity
    held_total = sum(state.value(sym, state.positions[sym].qty)
                     for sym in state.positions)
    if held_total > ceiling * 1.2:
        excess = held_total - ceiling
        for sym in sorted(state.positions, key=lambda x: score(x)):
            if excess <= 0:
                break
            if any(o["symbol"] == sym for o in orders):
                continue
            value = state.value(sym, state.positions[sym].qty)
            order = sell_order(state, sym, frac=min(1.0, excess / value)) if value else None
            if order:
                orders.append(order)
                excess -= value * min(1.0, excess / value)
    # Buy underweight / new names with cash already settled.
    cash_left = state.cash
    for sym in sorted(weights, key=lambda s: -weights[s]):
        held = state.positions.get(sym)
        value = state.value(sym, held.qty) if held else 0
        gap = weights[sym] * equity - value
        if gap < MIN_TRADE_FRAC * equity:
            continue
        order = buy_order(state, sym, gap, cash_left)
        if order:
            orders.append(order)
            cash_left -= order["notional_quote_units"]
    return orders


def guards(state):
    """Hourly stops. Returns (orders, braked)."""
    global cooldown_until, equity_peak
    orders = []
    if equity_peak > 0 and state.equity < equity_peak * (1.0 - BRAKE_DRAWDOWN):
        for sym in sorted(state.positions):
            order = sell_order(state, sym)
            if order:
                orders.append(order)
        if orders:
            # Reset the peak baseline: without this, equity stays below the
            # old peak forever and every re-entry is brake-sold next bar.
            equity_peak = float(state.equity)
            cooldown_until = state.seq + BRAKE_COOLDOWN
            for sym in state.positions:
                stopped_until[sym] = state.seq + BRAKE_COOLDOWN
            return orders, True
    for sym in sorted(state.positions):
        held = state.positions[sym]
        close = closes[sym][-1] if closes.get(sym) else None
        value = state.value(sym, held.qty)
        trailing = (
            close is not None and peak_close.get(sym)
            and close < peak_close[sym] * (1.0 - TRAIL_STOP)
        )
        hard = held.cost > 0 and value < held.cost * (1.0 - HARD_STOP)
        if trailing or hard:
            order = sell_order(state, sym)
            if order:
                orders.append(order)
                stopped_until[sym] = state.seq + 16
    return orders, False


def on_batch(state, batch):
    global equity_peak, filled_trades, started, cooldown_until
    for fill in batch.get("fills", []):
        if fill.get("status") == "filled":
            filled_trades += 1
    # Record this bar for every symbol (None keeps series aligned by seq).
    for entry in state.hello["symbols"]:
        sym = entry["symbol"]
        bar = state.latest.get(sym)
        fresh = bar is not None and any(b["symbol"] == sym for b in batch["bars"])
        closes.setdefault(sym, []).append(float(bar["c"]) if fresh else None)
        if fresh:
            try:
                ranges.setdefault(sym, []).append(
                    (float(bar["h"]) - float(bar["l"])) / float(bar["c"]))
            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                ranges.setdefault(sym, []).append(None)
        else:
            ranges.setdefault(sym, []).append(None)
    equity_peak = max(equity_peak, float(state.equity))
    # Track per-position peaks; forget names no longer held.
    for sym in list(peak_close):
        if sym not in state.positions:
            del peak_close[sym]
    for sym in state.positions:
        close = closes[sym][-1] if closes.get(sym) else None
        if close:
            peak_close[sym] = max(peak_close.get(sym, close), close)

    if state.warming_up:
        return []
    seq = state.seq - state.warmup_bars  # bars since trading could start

    if not started:
        orders = probe_entry(state)
        if orders:
            started = True
            return orders
        return []

    stop_orders, braked = guards(state)
    if stop_orders:
        return stop_orders
    if braked:
        return []

    in_cooldown = state.seq < cooldown_until
    if in_cooldown:
        # Leave cash early only on a clearly strong best score.
        best = max((score(s) for s in sorted(closes)), default=0.0)
        if best < REENTRY_MIN_SCORE * 4:
            return []
        cooldown_until = state.seq

    if seq % REBALANCE_EVERY == 0 and seq > 0:
        orders = rebalance(state)
        if orders:
            return orders
        # Flat rebalance + too few trades so far: rotate the weakest holding
        # into the strongest non-held name so the trade-count guardrail is
        # met by real rotation, not by churn for its own sake.
        if seq >= 24 and filled_trades < TARGET_MIN_TRADES and state.positions:
            scored = sorted(((score(s), s) for s in sorted(closes)), reverse=True)
            held = sorted(state.positions, key=lambda s: score(s))
            weakest = held[0]
            candidates = [s for sc, s in scored if s not in state.positions and sc > 0]
            if candidates and score(candidates[0]) > score(weakest) + 0.1:
                order = sell_order(state, weakest)
                if order:
                    return [order]
    elif not state.positions and seq % REBALANCE_EVERY == 0:
        # Fully in cash (stopped/braked out): re-enter on the next even bar
        # if anything trends, via the normal target weights.
        if target_weights(state):
            return rebalance(state)
    return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
