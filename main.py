"""Polar Night SOL Hourly Sprint bot.

Idea, in one breath: in a three-day hourly window the expensive mistakes are
(1) sitting in the whole basket while it falls, (2) chasing one thin memecoin
whose pool impact eats the move, and (3) rebalancing so often that fees do
the trading.  So this bot re-scores the seven symbols every six tradable
bars, holds only the few with a genuinely positive risk-adjusted trend,
sizes them inversely to recent volatility under the 25% weight cap, keeps
the rest in cash when breadth is poor, and uses a hard stop between
rebalances for positions that break down.  Everything is deterministic:
no clock, no environment, no randomness, standard library only.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- tunables (chosen a priori, not fitted to any window) -------------------
REBALANCE_EVERY = 6          # tradable bars between full re-scores
MAX_HOLDINGS = 4             # 4 x 24% stays inside the 25% weight cap
WEIGHT_CAP = 0.235           # target ceiling, a hair under the 2500 bps cap
MIN_WEIGHT = 0.07            # below this a position is not worth its fees
BAND = 0.018                 # ignore drifts smaller than 1.8% of equity
STOP_LOSS = -0.07            # exit a holding down 7% from its cost basis
TREND_BREAK = -0.05          # ... or down 5% in 6h and below its slow EMA
COOLDOWN_BARS = 8            # bars before a stopped-out symbol may return
SLIPPAGE_BPS = 200           # bound on slippage + impact vs latest close
DEFENSIVE = ("SOL", "JITOSOL", "WETH")   # fallback basket when nothing trends

history = {}                 # symbol -> list of closes (raw, scale-free ratios)
peak_equity = 0
last_rebalance = -10 ** 9
pending_next = False         # a rotation whose buys wait on sell proceeds
cooldown_until = {}          # symbol -> tradable index when it may re-enter
orders_sent = 0
last_probe = -10 ** 9        # tradable index of the last reversal probe


def ema(values, span):
    if not values:
        return 0.0
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out += k * (v - out)
    return out


def ret_over(closes, bars):
    """Return over the last `bars` steps, or over all history if shorter."""
    n = min(bars, len(closes) - 1)
    if n <= 0 or closes[-1 - n] <= 0:
        return 0.0
    return closes[-1] / closes[-1 - n] - 1.0


def hourly_vol(closes, bars=12):
    rets = []
    for i in range(max(1, len(closes) - bars), len(closes)):
        if closes[i - 1] > 0:
            rets.append(math.log(closes[i] / closes[i - 1]))
    if len(rets) < 3:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return math.sqrt(var)


def score_symbol(state, symbol):
    """Risk-adjusted trend score; None when the symbol is untradeable."""
    closes = history.get(symbol, [])
    if len(closes) < 3 or closes[-1] <= 0:
        return None
    # Liquidity gate: a full-size trade must not pay ruinous pool impact.
    probe = int(0.24 * state.equity)
    impact = state.impact_bps(symbol, probe)
    if impact is not None and impact > 150:
        return None
    vol = hourly_vol(closes)
    fast = ema(closes[-18:], 6)
    slow = ema(closes[-36:], 18)
    trend = fast / slow - 1.0 if slow > 0 else 0.0
    # Recent strength counts most; the 24h leg keeps one hot hour from
    # dominating, and volatility is charged at roughly a 6h horizon.
    score = (0.45 * ret_over(closes, 6)
             + 0.35 * ret_over(closes, 12)
             + 0.20 * ret_over(closes, 24)
             + 0.50 * trend
             - 0.35 * vol * math.sqrt(6.0))
    if impact is not None and impact > 60:
        score *= 60.0 / impact          # thin pool: demand a bigger edge
    # Trend efficiency: how straight the last 12 hours travelled.  A symbol
    # that wandered up and down to end where it started is chop, and
    # momentum signals in chop are mostly noise wearing a costume.
    steps = [abs(math.log(closes[i] / closes[i - 1]))
             for i in range(max(1, len(closes) - 12), len(closes))
             if closes[i - 1] > 0]
    travelled = sum(steps)
    efficiency = abs(math.log(closes[-1] / closes[max(0, len(closes) - 13)])) / travelled if travelled > 0 else 0.0
    stretch = ret_over(closes, 3)
    if stretch > 0.05:
        score -= 0.5 * (stretch - 0.05)  # do not chase a vertical three hours
    return score, vol, ret_over(closes, 6), ret_over(closes, 12), efficiency


def pick_targets(state, tradable):
    """Desired weights {symbol: fraction of equity} for this rebalance."""
    scored = []
    for symbol in sorted(state.symbols):
        if tradable < cooldown_until.get(symbol, -1):
            continue
        got = score_symbol(state, symbol)
        if got is not None:
            scored.append((got[0], symbol, got[1], got[2], got[3], got[4]))
    scored.sort(reverse=True)
    positive = [r for r in scored if r[0] > 0.008 and r[3] > 0 and r[4] > -0.002]

    if not positive:
        # Nothing trends: a small defensive basket keeps some upside if the
        # tape turns, while most of the capital waits in cash.  Only take
        # names that are not actively falling apart.
        targets = {}
        for score, symbol, _vol, _r6, _r12, _eff in scored:
            if symbol in DEFENSIVE and score > -0.02 and len(targets) < 2:
                targets[symbol] = 0.12
        # Reversal probe: a tape with no trend at all would otherwise leave
        # the bot idle in cash for days -- under the minimum-trades
        # guardrail and blind to a turn.  Every so often, risk a small
        # position in the least-weak name; the next rebalance exits it if
        # no trend has formed, so a probe costs little and keeps the bot
        # honest about whether the fall is over.
        global last_probe
        idle_long = not targets and tradable >= 18 and tradable - last_probe >= 18
        too_quiet = orders_sent < 8 and tradable >= 36 and tradable - last_probe >= 12
        if (idle_long or too_quiet) and scored:
            for _score, symbol, _v, _a, _b, _e in scored:
                if symbol not in targets:
                    targets[symbol] = 0.08
                    last_probe = tradable
                    break
        return targets

    chosen = positive[:MAX_HOLDINGS]
    # Breadth sets gross exposure: one lonely winner gets its cap and no
    # more; four names trending together justify being nearly fully in.
    breadth = len(positive) / max(1, len(scored))
    gross = min(0.94, 0.32 + 0.80 * breadth)
    straight = sum(row[5] for row in chosen) / len(chosen)
    gross *= 0.45 + 0.55 * min(1.0, straight / 0.40)
    raw = {}
    for score, symbol, vol, _r6, _r12, _eff in chosen:
        raw[symbol] = math.sqrt(max(score, 0.004)) / (1.0 + 25.0 * vol)
    total = sum(raw.values())
    targets = {}
    for symbol, weight in raw.items():
        targets[symbol] = min(WEIGHT_CAP, gross * weight / total)
    # Drop dust targets, then let the survivors absorb the freed weight.
    targets = {s: w for s, w in targets.items() if w >= MIN_WEIGHT}
    if targets:
        scale = min(1.0, gross / sum(targets.values()))
        targets = {s: min(WEIGHT_CAP, w * scale) for s, w in targets.items()}
    return targets


def drawdown_scale(state):
    """Shrink exposure as equity falls away from its peak."""
    global peak_equity
    peak_equity = max(peak_equity, state.equity)
    if peak_equity <= 0:
        return 1.0
    dd = 1.0 - state.equity / peak_equity
    if dd > 0.12:
        return 0.25
    if dd > 0.08:
        return 0.5
    return 1.0


def stop_orders(state, tradable):
    """Between rebalances: cut broken holdings, trim euphoric ones."""
    orders = []
    for symbol in sorted(state.positions):
        holding = state.positions[symbol]
        value = state.value(symbol, holding.qty)
        if value <= 0 or holding.cost <= 0:
            continue
        pnl = value / holding.cost - 1.0
        closes = history.get(symbol, [])
        broken = pnl <= STOP_LOSS
        if len(closes) >= 7:
            broken = broken or (ret_over(closes, 6) <= TREND_BREAK
                                and closes[-1] < ema(closes[-36:], 18))
        if broken:
            orders.append({"side": "sell", "symbol": symbol,
                           "qty": holding.qty, "max_slippage_bps": SLIPPAGE_BPS})
            cooldown_until[symbol] = tradable + COOLDOWN_BARS
        elif pnl >= 0.18 and len(closes) >= 4 and ret_over(closes, 3) < 0:
            trim_qty = holding.qty // 2
            if trim_qty > 0:    # a one-unit holding cannot be halved
                orders.append({"side": "sell", "symbol": symbol,
                               "qty": trim_qty,
                               "max_slippage_bps": SLIPPAGE_BPS})
    return orders


def rebalance_orders(state, tradable):
    global pending_next
    targets = pick_targets(state, tradable)
    scale = drawdown_scale(state)
    targets = {s: w * scale for s, w in targets.items() if w * scale >= 0.04}
    equity = max(1, state.equity)
    orders = []
    wanted_buys = 0

    # Sells first: leave names that fell out, trim names above target.
    for symbol in sorted(state.positions):
        holding = state.positions[symbol]
        value = state.value(symbol, holding.qty)
        target_value = targets.get(symbol, 0.0) * equity
        excess = value - target_value
        if symbol not in targets:
            if value > 5_000_000:       # > 5 USDC, clear of min notional
                orders.append({"side": "sell", "symbol": symbol,
                               "qty": holding.qty,
                               "max_slippage_bps": SLIPPAGE_BPS})
        elif excess > BAND * equity and value > 0:
            qty = int(holding.qty * excess / value)
            if qty > 0:
                orders.append({"side": "sell", "symbol": symbol, "qty": qty,
                               "max_slippage_bps": SLIPPAGE_BPS})

    # Buys: only current cash counts -- this bar's sell proceeds land later.
    cash = state.cash
    for symbol in sorted(targets, key=lambda s: -targets[s]):
        held = state.positions.get(symbol)
        held_value = state.value(symbol, held.qty) if held else 0
        shortfall = int(targets[symbol] * equity) - held_value
        if shortfall <= BAND * equity:
            continue
        wanted_buys += shortfall
        spend = min(shortfall, cash, int(state.weight_room(symbol) * 0.99))
        if spend > 5_000_000:
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": spend,
                           "max_slippage_bps": SLIPPAGE_BPS})
            cash -= spend
    # If rotation sells starved the buys, finish the job next bar instead
    # of waiting a full cycle with the proceeds idle.
    pending_next = wanted_buys - (state.cash - cash) > 0.03 * equity and bool(orders)
    return orders[:16]


def on_batch(state, batch):
    global last_rebalance, orders_sent, pending_next
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []
    tradable = state.seq - state.warmup_bars
    have_history = max((len(v) for v in history.values()), default=0)
    if have_history < 3:
        return []

    due = tradable - last_rebalance >= REBALANCE_EVERY
    if due or pending_next:
        pending_next = False
        last_rebalance = tradable
        orders = rebalance_orders(state, tradable)
    else:
        orders = stop_orders(state, tradable)
    orders_sent += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
