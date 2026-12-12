#!/usr/bin/env python3
"""
NexIntel Intraday Engine — hourly buy/sell signals for crypto.
Runs separately from the swing engine (nexintel.py).

Strategy: hourly momentum + mean-reversion on top 50 coins by market cap.
Horizon: 1-4 hours. Tighter stops than swing (0.8x hourly vol).
"""
import hashlib, json, os, math, sys, tempfile, time, urllib.error, urllib.request, subprocess
from datetime import datetime, timezone

try:
    import funding as funding_feed  # Feed #2: Binance funding rates (fail-open)
except ImportError:  # engine must never die on a feed import
    funding_feed = None
try:
    import oi_flow  # Feed #3: open-interest flow (fail-open)
except ImportError:
    oi_flow = None
try:
    import econ_features as econ_feed  # Milestone 2: econ candidate pack (display only)
except ImportError:
    econ_feed = None
try:
    import pattern_feed  # Price-action research track, Phase 1 (display only)
except ImportError:
    pattern_feed = None
try:
    import cycle_feed  # Cycle research track, Phase 1 (display only)
except ImportError:
    cycle_feed = None
try:
    import cmi_feed  # Manipulation research track, Phase 1 (display only)
except ImportError:
    cmi_feed = None
try:
    import stock_feed  # Stocks research track, Phase 1 (display only)
except ImportError:
    stock_feed = None
try:
    import commodity_feed  # Commodities track (Nic 2026-12-06, display only)
except ImportError:
    commodity_feed = None
try:
    import okx_feed  # OKX derivatives track, Phase 1 (display only)
except ImportError:
    okx_feed = None
try:
    import deribit_feed  # Deribit options track, Phase 1 (display only)
except ImportError:
    deribit_feed = None
try:
    import defillama_feed  # DeFiLlama stablecoin/TVL track (display only)
except ImportError:
    defillama_feed = None
try:
    import fred_feed  # FRED macro track, Phase 1 (display only)
except ImportError:
    fred_feed = None
try:
    import psych_feed  # Psychology/big-data track, Phase 1 (display only)
except ImportError:
    psych_feed = None
try:
    import grants_feed  # Grants.gov radar, platform layer (display only)
except ImportError:
    grants_feed = None
try:
    import positioning_feed  # Hyperliquid + FINRA legs (shadow only)
except ImportError:
    positioning_feed = None
try:
    import playbook as playbook_mod  # Crowd Cup playbook (Nic Dec 11)
except ImportError:
    playbook_mod = None
try:
    import mover_gate  # Mover BUY gate: fresh recheck + coil/trap (Dec 12)
except ImportError:
    mover_gate = None
try:
    import coil_gate  # Coil-first BUY gate (Dec 12 rebuild)
except ImportError:
    coil_gate = None
try:
    import signal_gate  # Signal confirmation gate (Dec 12 fix)
except ImportError:
    signal_gate = None
try:
    import coil_timing  # Coil timing fix: charge windows (Dec 12)
except ImportError:
    coil_timing = None

# Trade Signal Gate v3.0 (Nic 2026-11-04): true-net return math + circuit
# breaker. First-party modules in this directory — hard import on purpose:
# if they are ever absent something is deeply wrong, and failing loudly
# beats silently running the weaker gross-only gate while v3.0 is believed
# live.
from gate_math import evaluate_net_gate, tick_for_price
import gate_circuit

# --- Trade Signal Gate v3.0: rejection events ---------------------------
# Events accumulate in-memory during a run; main() merges them with the
# prior run's events carried in intraday.json['gate_events'] (the
# committed file — ephemeral runners would lose a separate state file)
# and stamps the computed breaker state in out['gate_circuit'].
_GATE_EVENTS = []


def _record_gate_rejection(reason):
    """Append one gate-rejection event for this run. Only systemic
    reasons (missing cost data, stale feeds) can trip the breaker;
    per-plan profitability rejections are the gate working as designed
    and are diagnostic-only (see gate_circuit). In-memory, never raises,
    never touches the filesystem (safe inside unit tests)."""
    global _GATE_EVENTS
    try:
        _GATE_EVENTS = gate_circuit.record_event(
            _GATE_EVENTS, reason,
            systemic=(reason in gate_circuit.SYSTEMIC_REASONS))
    except Exception:
        pass  # bookkeeping must never kill the engine


def _apply_net_gate(entry, target, stop, direction, current_price):
    """Binding net-return gate for a raw (unrounded) plan. Returns
    (gate, order_type, order_note); on rejection the failure is recorded
    for the circuit breaker and (None, None, None) is returned.
    clears_fee_floor stays the cheap pre-check; this is the binding one."""
    gate = evaluate_net_gate(entry, target, stop, direction=direction,
                             current_price=current_price,
                             price_tick=tick_for_price(entry))
    if not gate['passed']:
        _record_gate_rejection(gate['reason'])
        return None, None, None
    return gate, gate['order_type'], gate['order_note']

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '..', 'data')
# Resolve relative to repo root
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(REPO_ROOT, 'data')
# --check (dry run): all file I/O is redirected to a throwaway temp dir, so a
# local smoke test can never overwrite the data/intraday.json the scheduled
# loop publishes (same guard the swing engine got in the 2026-11-02 review).
CHECK_MODE = '--check' in sys.argv[1:]

def _retry_delay(status, headers, attempt):
    """Seconds to wait before retrying a throttled fetch, or None.

    Only 429 (rate limit) and 503 (transient unavailable) retry — a 404
    or a timeout will not fix itself in seconds. Retry-After is honored
    when sane, capped so one throttled feed cannot stall the hourly run.
    """
    if status not in (429, 503) or attempt >= 2:
        return None
    retry_after = None
    if headers is not None:
        try:
            retry_after = float(headers.get('Retry-After'))
        except (TypeError, ValueError):
            retry_after = None
    if retry_after is not None and 0 < retry_after <= 30:
        return retry_after
    return (2.0, 6.0)[attempt]


def fetch_json(url, timeout=30, _opener=None, _sleep=None):
    # Bounded retry on 429/503 (2026-12-11 review): CoinGecko free-tier
    # throttling returned None on the first 429, which silently emptied
    # the shadow tail (Dec 10) and nulled cycle dominance for a day
    # (Dec 5-10). Two short retries recover most throttles; anything
    # still failing returns None exactly as before (fail-open).
    opener = _opener or urllib.request.urlopen
    sleep = _sleep or time.sleep
    for attempt in range(3):
        req = urllib.request.Request(
            url, headers={'User-Agent': 'NexIntel-Intraday/1.0'})
        try:
            with opener(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            delay = _retry_delay(e.code, e.headers, attempt)
            if delay is None:
                print(f'  [warn] {url[:70]}... failed: {e}')
                return None
            print(f'  [warn] {url[:70]}... HTTP {e.code}, '
                  f'retry {attempt + 1}/2 in {delay:.0f}s')
            sleep(delay)
        except Exception as e:
            print(f'  [warn] {url[:70]}... failed: {e}')
            return None
    return None

def fetch_text(url, timeout=30):
    # Plain-text twin of fetch_json for CSV endpoints (FRED).
    # None on any failure — the caller treats it as "no data".
    # stlouisfed.org stalls Python urllib (verified 2026-11-10: both
    # urllib and requests hang until timeout while curl returns in
    # <1s — the same block the swing engine works around with curl
    # for the Fed blog RSS), so that host goes straight to curl.
    if 'stlouisfed.org' in url:
        try:
            out = subprocess.run(
                ['curl', '-sL', '--max-time', str(timeout), url],
                capture_output=True, text=True, timeout=timeout + 5)
            return out.stdout or None
        except Exception as e:
            print(f'  [warn] {url[:70]}... failed: {e}')
            return None
    req = urllib.request.Request(url, headers={'User-Agent': 'NexIntel-Intraday/1.0'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode()
    except Exception as e:
        print(f'  [warn] {url[:70]}... failed: {e}')
        return None

def hourly_features(prices):
    """Extract intraday features from hourly price series (24 points)."""
    if len(prices) < 5:
        return None
    closes = [p[1] for p in prices]
    now = closes[-1]
    chg_1h = (now - closes[-2]) / closes[-2] * 100 if closes[-2] else 0
    chg_4h = (now - closes[-5]) / closes[-5] * 100 if len(closes) >= 5 and closes[-5] else 0
    chg_24h = (now - closes[0]) / closes[0] * 100 if closes[0] else 0

    # Hourly volatility (std of hourly returns)
    rets = [(closes[i] - closes[i-1]) / closes[i-1] * 100 for i in range(1, len(closes)) if closes[i-1]]
    vol = (sum(r*r for r in rets) / len(rets)) ** 0.5 if rets else 1.0

    # RSI proxy (14h)
    gains = [max(r, 0) for r in rets[-14:]]
    losses = [abs(min(r, 0)) for r in rets[-14:]]
    avg_g = sum(gains) / 14 if gains else 0
    avg_l = sum(losses) / 14 if losses else 0.001
    rsi = 100 - 100 / (1 + avg_g / avg_l) if avg_l else 50

    # Distance from 24h high/low (breakout signal)
    hi = max(closes)
    lo = min(closes)
    rng = hi - lo if hi != lo else 1
    pos_in_range = (now - lo) / rng  # 0 = at low, 1 = at high

    # Acceleration: is momentum speeding up?
    accel = chg_1h - (sum(rets[-4:-1]) / 3 if len(rets) >= 4 else 0)

    return {
        'chg_1h': chg_1h, 'chg_4h': chg_4h, 'chg_24h': chg_24h,
        'vol': max(vol, 0.3), 'rsi': rsi,
        'pos_in_range': pos_in_range, 'accel': accel, 'price': now,
    }

def score_intraday(f):
    """Score: positive = long, negative = short. Weighted intraday signals."""
    score = 0
    # Hourly momentum (strongest signal intraday)
    score += f['chg_1h'] * 3.0
    score += f['chg_4h'] * 1.5
    # RSI mean-reversion at extremes
    if f['rsi'] < 30: score += (30 - f['rsi']) * 0.5   # oversold bounce
    if f['rsi'] > 70: score -= (f['rsi'] - 70) * 0.5    # overbought fade
    # Breakout: near highs with momentum = continuation
    if f['pos_in_range'] > 0.9 and f['chg_1h'] > 0: score += 2.0
    if f['pos_in_range'] < 0.1 and f['chg_1h'] < 0: score -= 2.0
    # Acceleration confirms
    score += f['accel'] * 2.0
    # Don't fight the 24h trend too hard
    if (score > 0) != (f['chg_24h'] > 0):
        score *= 0.6
    return score

# ------------------------------------------- AUCTION MARKET BALANCE SCORE
# Auction Market Theory (Nic 2026-10-31 — "anticipate the spike before it
# happens"): markets alternate between BALANCE (both sides agree on price —
# rotational, choppy) and IMBALANCE (one side wins — directional, trending).
# The edge is the transition. A "coiled" setup = narrow recent range +
# steady volume + low directional efficiency = the readable pre-breakout
# state.
#
# The coil feeds ONE thing: the coil plan (build_coil_plan, Nic
# 2026-12-06: "notify me before it happens") — a coiled coin gets an
# entry at the current price, before the move, recorded in the Proof
# Book as a setup so it is graded. It never feeds a buy gate, alert
# threshold for a BUY verdict, or the score — changing what triggers a
# BUY is Nic's decision, never the engine's. Missing/insufficient data
# fails open: returns (None, {}) and the asset ships balance_score:
# null, coiled: false.
BALANCE_WEIGHTS = {'compression': 0.45, 'efficiency': 0.30, 'volume': 0.25}
BALANCE_WEIGHTS_NOVOL = {'compression': 0.60, 'efficiency': 0.40}
COILED_THRESHOLD = 0.70
BALANCE_MIN_POINTS = 12  # need at least 12 hourly closes for a real read

def _clamp01(x):
    try:
        return max(0.0, min(1.0, float(x)))
    except (TypeError, ValueError):
        return 0.0

def balance_score(closes, volumes=None, closes_7d=None):
    """Auction-market balance score in [0,1].

    1.0 = tightly coiled balance (compressed range, steady volume, choppy
    rotation) — breakout watch. 0.0 = already in imbalance (trending /
    expanded range). Components:
      compression (0.45): 24h range / 7d range; a low ratio = coiled.
      efficiency  (0.30): |net 24h move| / path length of hourly moves;
                          low = rotational chop, high = directional.
      volume      (0.25): mean volume of the last 6h / mean 24h volume;
                          ~1 = steady (accumulation), collapsed = dead
                          market, not coiled.
    Without hourly volumes the weights renormalize to 0.60 / 0.40
    (documented in BALANCE_WEIGHTS_NOVOL).
    Dead-market veto: when hourly volume has collapsed (recent-6h mean <=
    30% of the 24h mean) the market is quiet, not coiled — the score is
    capped at 0.50 regardless of compression, so dead markets can never
    read as coiled.
    Returns (score, parts) or (None, {}) when data is insufficient —
    fail open, never a misleading number.
    """
    closes = [x for x in (closes or []) if x is not None]
    c7 = [x for x in (closes_7d or []) if x is not None]
    if len(closes) < BALANCE_MIN_POINTS or len(c7) < 48:
        return None, {}
    try:
        rng24 = max(closes) - min(closes)
        rng7 = max(c7) - min(c7)
        if rng7 <= 0:
            return None, {}
        comp = _clamp01(1.0 - (rng24 / rng7) / 0.5)
        diffs = [abs(closes[i] - closes[i - 1]) for i in range(1, len(closes))]
        path = sum(diffs)
        net = abs(closes[-1] - closes[0])
        eff = _clamp01(1.0 - (net / path if path > 0 else 0.0))
        parts = {'compression': round(comp, 3), 'efficiency': round(eff, 3),
                 'volume': None}
        vols = [x for x in (volumes or []) if x is not None]
        vol_raw = None
        if len(vols) >= BALANCE_MIN_POINTS:
            base = sum(vols) / len(vols)
            recent = sum(vols[-6:]) / 6
            vratio = recent / base if base > 0 else 0.0
            vol_raw = _clamp01((vratio - 0.3) / 0.7)
            parts['volume'] = round(vol_raw, 3)
            w = BALANCE_WEIGHTS
            score = (w['compression'] * comp + w['efficiency'] * eff
                     + w['volume'] * vol_raw)
        else:
            w = BALANCE_WEIGHTS_NOVOL
            score = w['compression'] * comp + w['efficiency'] * eff
        score = _clamp01(score)
        if vol_raw == 0.0:
            # Dead-market veto: volume collapsed — quiet, not coiled.
            score = min(score, 0.5)
        return round(score, 3), parts
    except (TypeError, ValueError, ZeroDivisionError):
        return None, {}

# --- Coil Charge (Nic 2026-12-12, display-only) --------------------------
# How LOADED a coil is, not just how quiet: compression duration
# (consecutive trailing hours the balance read stayed coiled), range
# tightness (24h range as % of price), and volume dry-up when hourly
# volumes exist (the markets payload carries none, so volume reads
# None and weights renormalize — never guessed). 0-100. Display-only:
# never a buy gate, alert, or confidence input. Sealed into proof
# entries and graded in the shadow ledger (days-to-break / fake-out)
# before any influence is proposed — calibration rule applies.
def coil_charge(closes_7d, volumes=None):
    """Coil Charge dict or None (fail open, like balance_score)."""
    spark = [x for x in (closes_7d or []) if x is not None]
    if len(spark) < 48:
        return None
    try:
        bs, parts = balance_score(spark[-24:], closes_7d=spark)
        if bs is None:
            return None
        # Compression duration: walk trailing hourly windows back
        # while the balance read stays at/above the coiled threshold.
        duration_h = 0
        for end in range(len(spark), 47, -1):
            w_bs, _ = balance_score(
                spark[end - 24:end],
                closes_7d=spark[max(0, end - 168):end])
            if w_bs is None or w_bs < COILED_THRESHOLD:
                break
            duration_h += 1
            if duration_h >= 120:
                break
        last = spark[-1]
        rng24_pct = ((max(spark[-24:]) - min(spark[-24:])) / last * 100
                     if last else None)
        tightness = _clamp01(1.0 - (rng24_pct or 0) / 10.0)
        duration_score = _clamp01(duration_h / 72.0)
        vols = [x for x in (volumes or []) if x is not None]
        dryup = None
        if len(vols) >= 48:
            recent = sum(vols[-24:]) / 24
            prior = sum(vols[-48:-24]) / 24
            if prior > 0:
                ratio = recent / prior
                # Dry-up peaks near half volume: quieter than before
                # but not dead (dead-market veto lives in balance).
                dryup = _clamp01(1.0 - abs(ratio - 0.5))
        if dryup is not None:
            score = (0.40 * duration_score + 0.40 * tightness
                     + 0.20 * dryup)
        else:
            score = 0.50 * duration_score + 0.50 * tightness
        score = round(_clamp01(score) * 100)
        label = ('fully loaded' if score >= 75 else
                 'loading' if score >= 50 else 'early coil')
        return {
            'score': score,
            'label': label,
            'duration_h': duration_h,
            'range_24h_pct': round(rng24_pct, 2)
                if rng24_pct is not None else None,
            'parts': {'duration': round(duration_score, 3),
                      'tightness': round(tightness, 3),
                      'volume_dryup': round(dryup, 3)
                          if dryup is not None else None},
            'line': (f"Coil charge {score}/100 ({label}) — coiled "
                     f"~{duration_h}h, 24h range "
                     f"{rng24_pct:.1f}% of price."),
        }
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def round_price(p):
    """Adaptive price precision — mirrors nexintel.py's round_price():
    sub-cent coins keep enough decimals that entry/target/stop stay
    distinct (a flat round(…, 4) collapses a $0.0024 coin's plan to
    target == entry == stop, which reads as 'no plan' downstream)."""
    if not p: return 0
    if p >= 100: return round(p, 2)
    if p >= 1: return round(p, 4)
    if p >= 0.01: return round(p, 6)
    return round(p, 8)

def _round_plan(entry, target, stop):
    """Round a plan's three levels with round_price(); if rounding still
    collapses them (values no longer distinct, or the target/stop sides
    flipped), fall back to 10 decimals so the order survives."""
    e, t, s = round_price(entry), round_price(target), round_price(stop)
    def _sign(x):
        return (x > 0) - (x < 0)
    if (len({e, t, s}) < 3
            or _sign(t - e) != _sign(target - entry)
            or _sign(s - e) != _sign(stop - entry)):
        e, t, s = round(entry, 10), round(target, 10), round(stop, 10)
    return e, t, s

def build_intraday_thesis(sym, f, score):
    direction = 'LONG' if score > 0 else 'SHORT'
    vol = f['vol']
    price = f['price']
    if not clears_fee_floor(vol):
        # Same fee gate as build_mover_plan: a sub-fee target is a
        # guaranteed net loser even when the direction call is right.
        _record_gate_rejection('FEE_FLOOR_GROSS')
        return None
    if direction == 'LONG':
        stop = price * (1 - vol / 100 * 0.8)
        target = price * (1 + vol / 100 * 1.2)
    else:
        stop = price * (1 + vol / 100 * 0.8)
        target = price * (1 - vol / 100 * 1.2)
    gate, order_type, order_note = _apply_net_gate(
        price, target, stop, direction, current_price=price)
    if gate is None:
        # Net gate (binding): sub-2.8%-net or required-sell miss — the
        # caller shows the fee note, same as the gross floor.
        return None
    entry_r, target_r, stop_r = _round_plan(price, target, stop)

    now = datetime.now(timezone.utc)
    # Intraday horizon: 2 hours typical
    from datetime import timedelta
    exit_time = now + timedelta(hours=2)

    exp_ret = abs(target - price) / price * 100
    max_loss = abs(price - stop) / price * 100

    bull, bear = [], []
    if f['chg_1h'] > 1: bull.append(f"+{f['chg_1h']:.1f}% last hour momentum")
    if f['chg_1h'] < -1: bear.append(f"{f['chg_1h']:.1f}% last hour drop")
    if f['rsi'] < 30: bull.append(f"RSI {f['rsi']:.0f} — oversold bounce setup")
    if f['rsi'] > 70: bear.append(f"RSI {f['rsi']:.0f} — overbought, fade setup")
    if f['pos_in_range'] > 0.9: bull.append("breaking 24h highs")
    if f['pos_in_range'] < 0.1: bear.append("breaking 24h lows")

    return {
        'direction': direction,
        'entry': entry_r,
        'stop_loss': stop_r,
        'take_profit': target_r,
        'entry_time': now.strftime('%H:%M UTC'),
        'exit_by': exit_time.strftime('%H:%M UTC'),
        'horizon': '1-4 hours',
        'expected_return_pct': round(exp_ret, 2),
        'max_loss_pct': round(max_loss, 2),
        'order_type': order_type,
        'order_note': order_note,
        'net_return_pct': round(gate['net_return'] * 100, 2),
        'rsi': round(f['rsi'], 0),
        'chg_1h': round(f['chg_1h'], 2),
        'bull_case': bull or ['intraday momentum alignment'],
        'bear_case': bear or ['intraday momentum divergence'],
    }

def sparkline_vol(prices, points=48):
    """Hourly volatility (%) from a CoinGecko sparkline price series —
    the same RMS-of-hourly-returns math as hourly_features, floored at
    0.3. Uses the last `points` prices (~48h of hourly points). Returns
    None when the series is missing or too short to trust."""
    if not prices:
        return None
    closes = [p for p in prices[-points:] if p]
    if len(closes) < 5:
        return None
    rets = [(closes[i] - closes[i-1]) / closes[i-1] * 100
            for i in range(1, len(closes)) if closes[i-1]]
    if not rets:
        return None
    vol = (sum(r * r for r in rets) / len(rets)) ** 0.5
    return max(vol, 0.3)

def sparkline_rsi(prices, period=14):
    """Hourly RSI(14) from a CoinGecko sparkline price series (168 hourly
    points in sparkline_in_7d). Same Wilder's RSI math as hourly_features.
    Returns None when the series is too short to trust (needs period + 1
    closes)."""
    if not prices:
        return None
    closes = [p for p in prices[-(period + 1):] if p]
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    avg_g = sum(gains) / period
    avg_l = sum(losses) / period
    rsi = 100 - 100 / (1 + avg_g / avg_l) if avg_l else 50
    return rsi

def sparkline_vol_map(universe):
    """{coin_id: hourly vol %} from each coin's sparkline embedded in the
    markets payload, plus the universe median — the fallback for coins
    whose own sparkline is missing or too short. Returns ({}, None) when
    no coin in the universe carries a usable sparkline."""
    vol_by_id = {}
    for c in universe:
        v = sparkline_vol((c.get('sparkline_in_7d') or {}).get('price'))
        if v:
            vol_by_id[c.get('id')] = v
    vols = sorted(vol_by_id.values())
    median = vols[len(vols) // 2] if vols else None
    return vol_by_id, median

# --- Fee-aware plan floor (Nic 2026-11-01: a +1.02% gross winner netted
# -$1.90 after $6.96 round-trip fees on ~$500 — 1.4% cost drag).
# No plan is emitted whose gross target can't clear twice the round-trip
# cost. Measured from his fills: 0.9% taker entry + 0.5% maker exit on
# Coinbase Advanced (US intro tier, post-Sept-2026 schedule). If he commits to maker-only entries,
# drop FEE_ROUNDTRIP_PCT to 1.0.
FEE_ROUNDTRIP_PCT = 1.4
FEE_TARGET_MULT = 2.0
FEE_TARGET_FLOOR_PCT = FEE_ROUNDTRIP_PCT * FEE_TARGET_MULT  # 2.8

# --- Minimum target floor (Nic 2026-12-06: "Find the solution reverse
# engineer do what you have to do correct the math") ---
# A "good trade" is gross dollar upside >= $25 on a $250 max position
# (PROTECT cap). That needs the target at least 10% above the entry on
# $250 (25% on $100, 50% on $50). Every plan builder floors its target
# percentage at MIN_TARGET_PCT: target_pct = max(computed, 10%). The
# stop is NOT widened to match — a bigger target with the same stop is
# a better reward:risk, and the stop is the risk control. The fee floor
# and net gate still apply: a plan that cannot clear them returns None.
# The $25 floor itself lives in the notifier cron (picks-buy-notify),
# not here — this is only the engine-side target math.
MIN_TARGET_PCT = 10.0

def clears_fee_floor(vol):
    """True when the plan's gross target (vol x 2.4) clears the fee floor.

    vol is hourly RMS %; both plan builders target vol x 2.4. A plan that
    can't gross twice its round-trip cost is a guaranteed net loser even
    when the direction call is right — so it is never emitted."""
    return vol is not None and vol * 2.4 >= FEE_TARGET_FLOOR_PCT

# --- Plain-English watch_for (Nic 2026-12-06) ---
# Kelly walks Nic through a trade in complete English (what to watch
# for, why) but the system only gave numbers (entry/target/stop). Every
# plan now carries a watch_for string built the same way: name the key
# levels, what confirms the move, what kills it — plain English, no
# jargon, no math the reader has to do. Explanation only: it never
# changes the plan numbers. The notifier includes it verbatim in alerts.
_WATCH_FOR_SETUP = {
    'coil': ('is coiling',
             'squeezed tight, barely moving, before it breaks up'),
    'mover': ('is already moving up',
              'momentum is carrying it higher'),
    'accum': ('is setting up',
              'volume is building while the price stays quiet'),
    'swing': ('is a 7-day swing',
              'it has a week to reach the target, not hours'),
    'stock': ('is a stock swing',
              'stocks move slower than crypto, so this plan gives it 7 days'),
    'commodity': ('is a commodity swing',
                  'commodities move slower than crypto, so this plan gives it 7 days'),
}


def _fmt_price(p):
    """Short human price for watch_for strings: $665, $11.42, $0.05358."""
    try:
        p = float(p)
    except (TypeError, ValueError):
        return str(p)
    if p >= 100:
        return f'${p:,.2f}'
    if p >= 1:
        return f'${p:.4f}'.rstrip('0').rstrip('.')
    if p >= 0.01:
        return f'${p:.6f}'.rstrip('0').rstrip('.')
    return f'${p:.8f}'.rstrip('0').rstrip('.')


def _watch_for_text(asset, kind, entry, target, stop, direction='LONG'):
    """Plain-English watch_for for one plan. 2-3 short sentences:
    the setup, the three levels, what confirms the move, what kills it."""
    name = asset or 'This trade'
    verb, why = _WATCH_FOR_SETUP.get(
        kind, ('is setting up', 'the setup is forming'))
    e, t, s = _fmt_price(entry), _fmt_price(target), _fmt_price(stop)
    kill = kind if kind in ('coil', 'mover', 'accum', 'swing') else 'setup'
    if (direction or 'LONG').upper() == 'SHORT':
        return (f"{name} {verb} at {e} — {why}. "
                f"Sell at {e}, buy it back at {t}, stop at {s}. "
                f"If it falls below {t} it is still weak; "
                f"if it climbs above {s} the {kill} is dead.")
    return (f"{name} {verb} at {e} — {why}. "
            f"Buy at {e}, sell at {t}, stop at {s}. "
            f"If it holds above {t} it is still strong; "
            f"if it drops below {s} the {kill} is dead.")

# --- Runner / stretch target (Nic 2026-10-29: HYPE printed its +1.6% target
# then ran to +6% — "a little quick on the sell"). When hourly momentum is
# strong and the coin is NOT overbought, the plan carries a second, farther
# target: sell half at the base target, ride the rest to the runner. The base
# target stays the graded one (Proof Book scores against take_profit); the
# runner is a bonus line, shown only when the tape supports it.
STRETCH_1H_PCT = 1.5    # hourly momentum strong enough to support a runner
STRETCH_24H_PCT = 10     # already a genuine mover, not a twitch
STRETCH_RSI_CAP = 70     # not overbought — no runner into an RSI ceiling
STRETCH_VOL_MULT = 3.2   # runner sits one more vol-step past the base target
    # (base 2.4 + 0.8 — the same 0.8-vol gap as the old 1.2 -> 2.0; the
    # guard below requires the runner to sit strictly above the base
    # target, so it must track the base target's multiplier)

# --- Coinbase prices for plan levels (Nic 2026-12-06) ---
# The engine built plans on CoinGecko prices, but Nic trades on
# Coinbase — and for thin coins the two differ by ~4% (RITUAL:
# CoinGecko $0.0559 vs Coinbase $0.0536 at the same moment, so the
# plan's entry was a price that doesn't exist on Coinbase and its stop
# was already breached there when the alert arrived). The live price
# tape already reads Coinbase (api.exchange.coinbase.com/products/stats,
# no key) — the plans use the same source, so the entry is a price Nic
# can actually trade at. One bulk call, no per-coin requests.
COINBASE_STATS_URL = 'https://api.exchange.coinbase.com/products/stats'

def _attach_playbook(plan, direction='LONG', spot=None):
    """Attach the Crowd Cup playbook card to a plan (trap trigger,
    invalidation, trail schedule, take-half, plain-English card).
    Fail-open: a plan without a playbook still ships."""
    if plan and playbook_mod is not None:
        try:
            pb = playbook_mod.build_playbook(plan, direction, spot=spot)
            if pb:
                plan['playbook'] = pb
        except Exception:
            pass
    return plan


def fetch_coinbase_prices(fetch_fn=None):
    """{SYMBOL: last-price} from the Coinbase Exchange public stats —
    the same source the ticker tape reads. Returns ({}, False) on any
    failure (fail-open: the caller falls back to CoinGecko and flags
    it). `last` is the last traded price on Coinbase for the -USD
    product."""
    fn = fetch_fn or fetch_json
    try:
        data = fn(COINBASE_STATS_URL)
    except Exception as e:
        print(f'  [warn] Coinbase stats failed: {e}')
        return {}, False
    if not isinstance(data, dict):
        return {}, False
    out = {}
    for pid, row in data.items():
        if not isinstance(pid, str) or not pid.endswith('-USD'):
            continue
        try:
            last = float(((row or {}).get('stats_24hour') or {}).get('last'))
        except (TypeError, ValueError):
            continue
        if last and last > 0:
            out[pid[:-4].upper()] = last
    return out, bool(out)

def resolve_plan_price(asset, cg_price, cb_prices):
    """The price a plan is built on: the Coinbase spot when the coin
    trades there (what Nic can actually get), else the CoinGecko price
    with a 'coingecko' flag — never silently build a plan on a price
    Nic can't trade at. Returns (price, source)."""
    sym = (asset or '').upper()
    cb = (cb_prices or {}).get(sym)
    if cb and cb > 0:
        return cb, 'coinbase'
    return cg_price, 'coingecko'

def build_mover_plan(price, vol, chg_1h=None, chg_24h=None, rsi=None,
                     funding_score=None, funding_ann_pct=None,
                     oi_score=None, oi_chg_1h_pct=None, asset=None):
    """LONG trade plan for an UP mover: stop = entry x (1 - vol x 0.6),
    target = entry x (1 + vol x 2.4) — 4:1 reward:risk (Nic 2026-11-10:
    2:1 was too low). Volatility comes from the markets payload's sparkline
    (sparkline_vol_map; the caller applies the universe-median fallback) —
    never a per-coin chart fetch: CoinGecko's free tier throttles those,
    and on 2026-10-20 every UP mover plan silently died that way. Returns
    None when no volatility is available from anywhere, so the caller can
    show the honest hiccup note instead of a fabricated plan.

    Runner: when chg_1h/chg_24h/rsi are passed and the stretch gate holds
    (hourly momentum >= STRETCH_1H_PCT, 24h >= STRETCH_24H_PCT, RSI below
    STRETCH_RSI_CAP — a missing RSI fails open, the momentum gates still
    bind), the plan also carries stretch_target = entry x (1 + vol x 3.2).
    The base take_profit remains the graded target; the runner is bonus.

    Funding gate (Feed #2): when funding_score is passed and the longs are
    crowded past the suppression line, the runner is withheld — no riding
    into a crowded-long ceiling. OI gate (Feed #3): when oi_score is passed
    and open-interest flow is strongly adverse, the runner is withheld too.
    The plan records stretch_suppressed=True with an explanatory
    stretch_note so the card can say why. Missing feed data fails open
    (runner allowed; momentum gates still bind)."""
    from datetime import timedelta
    if not price or not vol:
        return None
    if not clears_fee_floor(vol):
        # Target (vol x 2.4) can't clear twice the round-trip fee — emitting
        # it would be a guaranteed net loser. Caller shows the fee note.
        _record_gate_rejection('FEE_FLOOR_GROSS')
        return None
    entry = price
    # Adaptive target: the multiple follows live tape strength instead of
    # forcing 4:1. Strong 1h/24h momentum with RSI headroom earns a larger
    # target; weak tape gets a smaller honest target and must still clear
    # the net gate below.
    _strength = 0.35
    if chg_1h is not None: _strength += max(0.0, min(0.30, chg_1h / 5 * 0.30))
    if chg_24h is not None: _strength += max(0.0, min(0.25, chg_24h / 25 * 0.25))
    if rsi is not None: _strength += 0.10 if rsi < 70 else -0.15
    if funding_score is not None: _strength += max(-0.10, min(0.10, funding_score * 0.10))
    if oi_score is not None: _strength += max(-0.10, min(0.10, oi_score * 0.10))
    _strength = max(0.0, min(1.0, _strength))
    _target_mult = round(max(1.2, min(3.2, 1.2 + _strength * 2.0)), 2)
    # Minimum target floor (Nic 2026-12-06): the target is at least 10%
    # above the entry — $25 on a $250 position. The stop is NOT widened
    # to match (same stop + bigger target = better reward:risk).
    _target_pct = max(vol * _target_mult, MIN_TARGET_PCT)
    _floored = _target_pct > vol * _target_mult
    stop = entry * (1 - vol / 100 * 0.6)
    target = entry * (1 + _target_pct / 100)
    gate, order_type, order_note = _apply_net_gate(
        entry, target, stop, 'LONG', current_price=price)
    if gate is None:
        # Net gate (binding): sub-2.8%-net or required-sell miss.
        return None
    exit_time = datetime.now(timezone.utc) + timedelta(hours=3)
    # Adaptive precision (round_price, as in the swing engine) so sub-cent
    # plans keep entry < target / entry > stop visibly distinct.
    entry_r, target_r, stop_r = _round_plan(entry, target, stop)
    plan = {
        'entry': entry_r,
        'take_profit': target_r,
        'stop_loss': stop_r,
        'exit_by': exit_time.strftime('%H:%M UTC'),
        'horizon': '1-4 hours',
        'expected_return_pct': round(abs(target - entry) / entry * 100, 2),
        'max_loss_pct': round(abs(entry - stop) / entry * 100, 2),
        'order_type': order_type,
        'order_note': order_note,
        'net_return_pct': round(gate['net_return'] * 100, 2),
        'info_rr': round(_target_pct / (vol * 0.6), 2),
        'expected_value_pct': round(0.60 * abs(target - entry) / entry * 100 - 0.40 * abs(entry - stop) / entry * 100, 2),
        'plan_basis': f'adaptive tape strength {_strength:.2f} (1h {chg_1h}, 24h {chg_24h}, RSI {rsi})' + (' — target floored at 10% minimum ($25 on $250)' if _floored else ''),
        'watch_for': _watch_for_text(asset, 'mover', entry_r, target_r, stop_r),
    }
    # Runner: only when the tape supports reaching higher.
    momentum_ok = (chg_1h is not None and chg_1h >= STRETCH_1H_PCT
                   and chg_24h is not None and chg_24h >= STRETCH_24H_PCT)
    not_overbought = rsi is None or rsi < STRETCH_RSI_CAP
    if funding_feed is not None:
        funding_ok = funding_feed.runner_allowed(funding_score)
    else:
        funding_ok = True  # feed unavailable — fail open
    if oi_flow is not None:
        oi_ok = oi_flow.runner_ok(oi_score)
    else:
        oi_ok = True  # feed unavailable — fail open
    if momentum_ok and not_overbought and funding_ok and oi_ok:
        stretch = entry * (1 + vol / 100 * STRETCH_VOL_MULT)
        _, stretch_r, _ = _round_plan(entry, stretch, stop)
        # Guard: the runner must sit strictly above the base target.
        if stretch_r > target_r:
            plan['stretch_target'] = stretch_r
            plan['stretch_return_pct'] = round(
                abs(stretch - entry) / entry * 100, 2)
            bits = [f"+{chg_1h:.1f}% last hour"]
            if rsi is not None:
                bits.append(f"RSI {rsi:.0f}")
            plan['stretch_note'] = (", ".join(bits)
                                    + " — momentum supports a runner")
    elif momentum_ok and not_overbought and not (funding_ok and oi_ok):
        # The tape wanted a runner but positioning says don't ride it.
        blocks = []
        if not funding_ok:
            ann = (f"{funding_ann_pct:+.0f}%/yr"
                   if funding_ann_pct is not None else "high")
            blocks.append(f"crowded longs (funding {ann})")
        if not oi_ok:
            ox = (f"{oi_chg_1h_pct:+.0f}%/1h"
                  if oi_chg_1h_pct is not None else "adverse")
            blocks.append(f"adverse OI flow (OI {ox})")
        plan['stretch_suppressed'] = True
        plan['stretch_note'] = "; ".join(blocks)
    return _attach_playbook(plan, 'LONG', spot=price)

def build_accum_plan(price, vol, range_high=None, asset=None):
    """Trigger plan for a setting-up (accumulation) entry — the levels a
    resting limit buy needs BEFORE the move starts (Nic 2026-10-21: "I
    need to be before the jump up"). Same hourly-vol machinery as mover
    plans: target = trigger x (1 + vol x 2.4), stop = trigger x
    (1 - vol x 0.6) — 4:1 reward:risk (Nic 2026-11-10), exit +3h like mover plans.

    Trigger: the recent range high (24h high) when it sits within 5%
    above spot — a genuine near-term breakout level — otherwise spot x
    (1 + 0.5 x hourly vol), one half-vol step above spot as the
    confirmation level. Returns None when no volatility is available
    from anywhere, so the caller ships plan: null and the alert falls
    back to a WATCH card instead of invented numbers. Also returns None
    when the gross target (vol x 2.4) can't clear the fee floor — same
    gate as thesis/mover plans (Nic 2026-11-01: a sub-fee target is a
    guaranteed net loser even when the direction call is right)."""
    from datetime import timedelta
    if not price or not vol:
        return None
    if not clears_fee_floor(vol):
        # Target (vol x 2.4) can't clear twice the round-trip fee —
        # emitting it would be a guaranteed net loser. Caller shows WATCH.
        _record_gate_rejection('FEE_FLOOR_GROSS')
        return None
    if range_high and price < range_high <= price * 1.05:
        trigger = range_high
    else:
        trigger = price * (1 + vol / 100 * 0.5)
    _trigger_gap = abs(trigger - price) / price * 100 if price else 0
    _strength = max(0.0, min(1.0, 0.45 + min(0.25, vol / 4 * 0.25) + (0.15 if _trigger_gap <= 2 else 0)))
    _target_mult = round(max(1.2, min(3.2, 1.2 + _strength * 2.0)), 2)
    # Minimum target floor (Nic 2026-12-06): the target is at least 10%
    # above the trigger — $25 on a $250 position. Stop unchanged.
    _target_pct = max(vol * _target_mult, MIN_TARGET_PCT)
    _floored = _target_pct > vol * _target_mult
    target = trigger * (1 + _target_pct / 100)
    stop = trigger * (1 - vol / 100 * 0.6)
    gate, order_type, order_note = _apply_net_gate(
        trigger, target, stop, 'LONG', current_price=price)
    if gate is None:
        # Net gate (binding): sub-2.8%-net or required-sell miss — the
        # trigger sits above spot, so this labels STOP_BUY when it passes.
        return None
    # Trigger window 72h (Dec 12 timing fix): 316 of 366 expired
    # setups never triggered inside the old 3h window.
    exit_time = datetime.now(timezone.utc) + timedelta(hours=72)
    trigger_r, target_r, stop_r = _round_plan(trigger, target, stop)
    return _attach_playbook({
        'trigger_price': trigger_r,
        'entry': trigger_r,  # a fill happens at the trigger
        'take_profit': target_r,
        'stop_loss': stop_r,
        'exit_by': exit_time.strftime('%H:%M UTC'),
        'exit_at': exit_time.isoformat(),
        'horizon_h': 72,
        'trigger_window_h': 72,
        'horizon': 'pre-move setup',
        'expected_return_pct': round(abs(target - trigger) / trigger * 100, 2),
        'max_loss_pct': round(abs(trigger - stop) / trigger * 100, 2),
        'order_type': order_type,
        'order_note': order_note,
        'net_return_pct': round(gate['net_return'] * 100, 2),
        'info_rr': round(_target_pct / (vol * 0.6), 2),
        'expected_value_pct': round(0.55 * abs(target - trigger) / trigger * 100 - 0.45 * abs(trigger - stop) / trigger * 100, 2),
        'plan_basis': f'adaptive setup strength {_strength:.2f}' + (' — target floored at 10% minimum ($25 on $250)' if _floored else ''),
        'watch_for': _watch_for_text(asset, 'accum', trigger_r, target_r, stop_r),
    }, 'LONG', spot=price)

def build_coil_plan(price, vol, asset=None, charge_score=None):
    """Immediate-entry plan for a coiled (pre-move) setup — the levels a
    buy needs BEFORE the move starts (Nic 2026-12-06: "notify me before
    it happens"). Entry is the CURRENT price — buy the squeeze now —
    not a breakout trigger above it. The accum trigger plan sits above
    spot and mostly never fires (324 of 369 setups expired: the price
    never reached the trigger), so a coiled coin gets a plan it can
    actually act on at the moment it is flagged.

    Stop gap (Nic 2026-12-06, Dec 6 fine-tune — "stop losses are the
    biggest"): the stop is a FULL TWO hourly stds (2.0x), not 1.0x.
    The old 1.0x stop sat inside the normal hourly wiggle — the p90
    hourly range is ~1.5-2.0x the hourly RMS vol — so a moderately
    volatile hour tagged it by noise (Dec 6: AR's 1.12% stop was hit
    by a 1.7% hourly swing, then the coin recovered; WLFI's low came
    within 0.17% of its stop). A 2.0x gap sits at/above the p90 range,
    so a normal dip (downfall) does not catch it immediately. The
    target stays 4.0x (floored at 10%) — the reward:risk narrows to
    ~2:1 on the base leg, but the stop gets hit far less often and the
    runner (below) captures the upside the base target used to leave
    behind.

    Take profit and let it run (Nic 2026-12-06, Dec 6 fine-tune):
    the plan carries a runner — sell HALF at the base target, let the
    other half run to runner_target (6.0x vol, floored at 15%) behind
    a trailing stop (trail_gap_pct = 2.0x vol below the peak, only
    moves up — you can see it on the rise). RITUAL hit its +20.7%
    target and ran to +55%, but the old plan banked everything at the
    target; the runner keeps half in the move. The Proof Book grades
    the partial exit (see _proof_grade_setup_runner).

    Let it ride (Nic 2026-12-06): exit +6h, not +3h. Compression
    takes longer than 3h to resolve, and a position that is not
    threatening its stop should not be cut short by the clock. The
    grader extends a green riding position instead of force-selling
    it at the window (same "ride the win" rule as the plain path).

    Fee-floor and net gates are identical (a plan that can't clear
    fees is never emitted). Because entry == spot, the net gate labels
    the order IMMEDIATE, not STOP_BUY — there is nothing to wait for.
    Returns None when no volatility is available or the gates reject,
    so the caller ships plan: null instead of invented numbers."""
    from datetime import timedelta
    if not price or not vol:
        return None
    if not clears_fee_floor(vol):
        # Target (vol x 4.0) can't clear twice the round-trip fee —
        # emitting it would be a guaranteed net loser.
        _record_gate_rejection('FEE_FLOOR_GROSS')
        return None
    entry = price
    # Minimum target floor (Nic 2026-12-06): the target is at least 10%
    # above the entry — $25 on a $250 position. The stop stays a full
    # TWO hourly stds (2.0x) and the target stays 4.0x when vol earns
    # it — the Dec 6 fix is untouched; the floor only lifts a small
    # target.
    _target_pct = max(vol * 4.0, MIN_TARGET_PCT)
    _floored = _target_pct > vol * 4.0
    target = entry * (1 + _target_pct / 100)
    # Stop gap: 2.0x hourly vol — outside the p90 hourly range, so a
    # normal dip does not catch it immediately (Dec 6 fine-tune).
    stop = entry * (1 - vol / 100 * 2.0)
    # Runner: 6.0x vol, floored at 15% — meaningfully above the base
    # target, so the half that rides has somewhere to go.
    _runner_pct = max(vol * 6.0, 15.0)
    runner = entry * (1 + _runner_pct / 100)
    gate, order_type, order_note = _apply_net_gate(
        entry, target, stop, 'LONG', current_price=price)
    if gate is None:
        # Net gate (binding): sub-2.8%-net or required-sell miss.
        return None
    # Window by coil charge (Dec 12 timing fix): loaded 24h,
    # loading 72h, early 7d — the old 6h window expired coils
    # before compression resolved. Provisional until the sealed
    # 24h/72h/7d shadow variants pick a winner by proof.
    horizon_h = (coil_timing.horizon_for_charge(charge_score)
                 if coil_timing is not None else 72)
    exit_time = datetime.now(timezone.utc) + timedelta(hours=horizon_h)
    entry_r, target_r, stop_r = _round_plan(entry, target, stop)
    _, runner_r, _ = _round_plan(entry, runner, stop)
    _wf = _watch_for_text(asset, 'coil', entry_r, target_r, stop_r)
    _wf += (f" Sell half at {_fmt_price(target_r)}, let the rest run to "
            f"{_fmt_price(runner_r)} — the stop trails up behind it, so a dip "
            f"doesn't catch it on the way up.")
    return _attach_playbook({
        'trigger_price': entry_r,  # entry IS the trigger — price is already there
        'entry': entry_r,
        'take_profit': target_r,
        'stop_loss': stop_r,
        'exit_by': exit_time.strftime('%H:%M UTC'),
        'exit_at': exit_time.isoformat(),
        'horizon_h': horizon_h,
        'trigger_window_h': horizon_h,
        'horizon': 'pre-move coil',
        'expected_return_pct': round(abs(target - entry) / entry * 100, 2),
        'max_loss_pct': round(abs(entry - stop) / entry * 100, 2),
        'order_type': order_type,
        'order_note': order_note,
        'net_return_pct': round(gate['net_return'] * 100, 2),
        'info_rr': round(_target_pct / (vol * 2.0), 2),
        'expected_value_pct': round(0.55 * abs(target - entry) / entry * 100 - 0.45 * abs(entry - stop) / entry * 100, 2),
        'plan_basis': 'coil entry at spot, 4.0x target / 2.0x stop (hourly vol) — stop gap is two hourly stds, outside routine noise (Nic 2026-12-06 fine-tune)' + (' — target floored at 10% minimum ($25 on $250)' if _floored else ''),
        'watch_for': _wf,
        # Take profit and let it run: sell half at the base target,
        # let the other half ride to the runner behind a trailing stop.
        'runner_target': runner_r,
        'runner_return_pct': round(abs(runner - entry) / entry * 100, 2),
        'trail_gap_pct': round(vol * 2.0, 2),
        'take_profit_pct': 50,
    }, 'LONG', spot=price)

# Stock 7-day swing plan levels (Nic 2026-12-07) and commodity 7-day
# swing plan levels (Nic 2026-12-08): the thesis levels are
# hourly-scaled (stop 0.8x / target 1.2x hourly vol) for the short
# Proof Book grade, but the plan is a 7-day swing — hourly levels sit
# inside a single day's normal move (CMG Dec 7: stop -0.51%, target
# +0.77% vs daily vol 2.63% and p90 daily range 5.03%; commodities
# Dec 8: first three graded outcomes all lost on ~0.25% stops).
# The swing plan is therefore sized from DAILY volatility, same 2:1
# construction as the Dec 6 coil fix (stop 2.0x vol / target 4.0x
# vol, Dec 6 commit f7bfcc8) — the stop sits at/above the p90 daily
# range, the target is a real 7-day swing.
STOCK_PLAN_STOP_DAILY_MULT = 2.0    # stock swing stop = 2.0x daily vol
STOCK_PLAN_TARGET_DAILY_MULT = 4.0  # stock swing target = 4.0x daily vol
COMMODITY_PLAN_STOP_DAILY_MULT = 2.0    # commodity swing stop = 2.0x daily vol
COMMODITY_PLAN_TARGET_DAILY_MULT = 4.0  # commodity swing target = 4.0x daily vol


def _plan_from_thesis(sig, asset_type, floor_pct=None, horizon='7-day swing',
                      exit_days=7, price_source='yahoo', basis_note=''):
    """Build a plan dict from a signal's thesis levels (stock/commodity
    tracks, Nic 2026-12-06). The thesis already carries entry/stop/
    take-profit from its own fee tier (stock shadow tier: commission-
    free, 0.5% net floor); this only reframes it as a plan: a 7-day
    swing horizon (stocks/commodities move slower than intraday crypto,
    so the thesis target gets a week, not 2 hours), an optional
    minimum-target floor, and a plain-English watch_for. For stocks
    (Nic 2026-12-07) and commodities (Nic 2026-12-08), the plan's
    stop/target are sized from DAILY volatility when the signal
    carries one — the thesis levels are hourly-scaled for the short
    grade and sit inside a day's normal move. Returns None when the
    thesis has no usable levels or the (possibly floored) target fails
    the shadow net gate. Never touches a buy gate."""
    from datetime import timedelta
    th = (sig or {}).get('thesis') or {}
    try:
        entry = float(th.get('entry') or 0)
        tp = float(th.get('take_profit') or 0)
        sl = float(th.get('stop_loss') or 0)
    except (TypeError, ValueError):
        return None
    if not (entry > 0 and tp > 0 and sl > 0):
        return None
    direction = (th.get('direction')
                 or (sig or {}).get('direction') or 'LONG').upper()
    # Swing levels from daily vol (stocks Nic 2026-12-07, commodities
    # Nic 2026-12-08): when the signal carries a daily vol, the plan's
    # stop/target are rebuilt from it — stop 2.0x daily vol, target
    # 4.0x daily vol (2:1 reward:risk, same construction as the Dec 6
    # coil fix). The thesis itself is untouched, so the short-horizon
    # ledger keeps grading the intraday signal. A signal without a
    # daily vol keeps its thesis levels (backward compatible).
    rescaled = False
    dvol = None
    if asset_type in ('stock', 'commodity'):
        try:
            dvol = float((sig or {}).get('daily_vol') or 0) or None
        except (TypeError, ValueError):
            dvol = None
        if dvol and dvol > 0:
            rescaled = True
            if asset_type == 'stock':
                _stop_mult = STOCK_PLAN_STOP_DAILY_MULT
                _tgt_mult = STOCK_PLAN_TARGET_DAILY_MULT
            else:
                _stop_mult = COMMODITY_PLAN_STOP_DAILY_MULT
                _tgt_mult = COMMODITY_PLAN_TARGET_DAILY_MULT
            if direction == 'LONG':
                sl = entry * (1 - _stop_mult * dvol / 100)
                tp = entry * (1 + _tgt_mult * dvol / 100)
            else:
                sl = entry * (1 + _stop_mult * dvol / 100)
                tp = entry * (1 - _tgt_mult * dvol / 100)
    floored = False
    if floor_pct:
        pct = abs(tp - entry) / entry * 100
        if pct < floor_pct:
            floored = True
            if direction == 'LONG':
                tp = entry * (1 + floor_pct / 100)
            else:
                tp = entry * (1 - floor_pct / 100)
    # Re-check the (possibly floored / rescaled) target against the
    # stock shadow fee tier — the same tier the thesis was built under.
    # A floored or rescaled target is bigger, so it still passes; this
    # is a safety net, not a second gate. When the stock feed is
    # unavailable, trust the thesis's own net figure instead of
    # inventing a rejection.
    if stock_feed is not None:
        try:
            passed, net_pct, _reason = stock_feed.stock_net_gate(
                entry, tp, sl, direction)
        except Exception:
            passed, net_pct = True, th.get('net_return_pct') or 0.0
        if not passed:
            return None
    else:
        net_pct = th.get('net_return_pct') or 0.0
    entry_r, tp_r, sl_r = _round_plan(entry, tp, sl)
    exit_by = (datetime.now(timezone.utc)
               + timedelta(days=exit_days)).strftime('%Y-%m-%d')
    _basis = basis_note
    if floored:
        _basis += ' — target floored at 10% minimum ($25 on $250)'
    if rescaled:
        _when = '2026-12-07' if asset_type == 'stock' else '2026-12-08'
        _basis += (' — levels from daily volatility (stop 2.0x / target'
                   ' 4.0x daily vol), so the stop sits below a normal'
                   f" day's move, not inside hourly noise (Nic {_when})")
    plan = {
        'entry': entry_r,
        'take_profit': tp_r,
        'stop_loss': sl_r,
        'exit_by': exit_by,
        'horizon': horizon,
        'expected_return_pct': round(abs(tp - entry) / entry * 100, 2),
        'max_loss_pct': round(abs(entry - sl) / entry * 100, 2),
        'order_type': th.get('order_type') or 'LIMIT',
        'order_note': th.get('order_note')
                      or 'Shadow — paper only, never a live order',
        'net_return_pct': round(net_pct, 2),
        'price_source': price_source,
        'asset_type': asset_type,
        'plan_basis': _basis,
        'watch_for': _watch_for_text((sig or {}).get('asset'), asset_type,
                                     entry_r, tp_r, sl_r,
                                     direction=direction),
    }
    if rescaled:
        plan['daily_vol_pct'] = round(dvol, 2)
    return _attach_playbook(plan, direction, spot=entry)

def _sig(v):
    """Round to 6 significant digits — keeps accum_history payloads lean."""
    return float(f'{v:.6g}') if v else 0

def accum_reason(hist, vol_ratio, vol_q90, chg_1h, now):
    """Pre-move accumulation detector (pure function — unit-tested).
    hist = stored observations for one coin INCLUDING the current run's
    observation as the last element. Needs >= 3 observations spanning
    >= 2 hours; returns (reason, vol_growth_pct, price_drift_pct) or None.
    Patterns:
      A) Quiet volume build — 24h volume up >= 20% vs the observation ~3h
         ago while price over the same span stayed within +/-2.5%.
      B) Ratio climb — vol_ratio in the top 10% of the universe AND above
         the previous run's value, with |chg_1h| < 2% (price still calm).
    """
    if len(hist) < 3:
        return None
    def ts(o):
        return datetime.fromisoformat(o['t'])
    if (ts(hist[-1]) - ts(hist[0])).total_seconds() / 3600 < 2:
        return None
    cur = hist[-1]
    # Reference observation ~3h back: oldest candidates are >= 2h old,
    # pick the one whose age is closest to 3h.
    cands = [o for o in hist[:-1] if (ts(cur) - ts(o)).total_seconds() / 3600 >= 2]
    if not cands:
        return None
    ref = min(cands, key=lambda o: abs((ts(cur) - ts(o)).total_seconds() / 3600 - 3))
    ref_age_h = (ts(cur) - ts(ref)).total_seconds() / 3600
    growth = drift = None
    if ref.get('vol24h'):
        growth = (cur['vol24h'] - ref['vol24h']) / ref['vol24h'] * 100
        drift = (cur['price'] - ref['price']) / ref['price'] * 100 if ref.get('price') else 0
        if growth >= 20 and abs(drift) <= 2.5:
            return (f"Volume building {growth:+.0f}% in {ref_age_h:.0f}h, price still quiet"
                    " — accumulation pattern", round(growth, 1), round(drift, 2))
    prev = hist[-2]
    if vol_ratio >= vol_q90 and vol_ratio > (prev.get('vol_ratio') or 0) and abs(chg_1h) < 2:
        return ("Volume in top 10% for its size and still climbing, price quiet"
                " — accumulation pattern",
                round(growth, 1) if growth is not None else 0.0,
                round(drift, 2) if drift is not None else 0.0)
    return None

def track_reason(hist, vol_ratio, vol_med, chg_1h, now):
    """Stair-step track detector (Nic 2026-12-04, ZEC case): price is
    already climbing in steps — higher lows, shallow pullbacks, last
    price near the high — before it becomes a headline mover. Uses the
    same hourly observation history as accumulation. Returns
    (reason, vol_growth_pct, gain_pct) or None. This is a setup/track
    flag only; it does not loosen any buy gate."""
    if len(hist) < 4:
        return None
    def ts(o):
        return datetime.fromisoformat(o['t'])
    if (ts(hist[-1]) - ts(hist[0])).total_seconds() / 3600 < 3:
        return None
    prices = [o.get('price') or 0 for o in hist]
    if not all(prices):
        return None
    first, last = prices[0], prices[-1]
    gain = (last - first) / first * 100 if first else 0
    if gain < 5:
        return None
    peak = prices[0]
    max_dd = 0.0
    ups = downs = 0
    for i in range(1, len(prices)):
        if prices[i] > prices[i - 1]:
            ups += 1
        elif prices[i] < prices[i - 1]:
            downs += 1
        peak = max(peak, prices[i])
        if peak:
            max_dd = max(max_dd, (peak - prices[i]) / peak * 100)
    if last < max(prices) * 0.985:
        return None
    if max_dd > 3.5 or ups <= downs:
        return None
    if chg_1h is not None and chg_1h < 0:
        return None
    if vol_med != float('inf') and vol_ratio < vol_med:
        return None
    growth = 0.0
    if hist[0].get('vol24h') and hist[-1].get('vol24h'):
        growth = (hist[-1]['vol24h'] - hist[0]['vol24h']) / hist[0]['vol24h'] * 100
    return (f"Track: stair-step higher lows, +{gain:.1f}% over {len(prices)} checks, pullbacks shallow"
            " — track forming", round(growth, 1), round(gain, 2))

def strong_day(chg24, chg1, vol_ratio, vol_med):
    """Strong-day watch predicate (pure function — unit-tested): a coin
    grinding >= 8% over 24h in steps — no single explosive hour — counts
    as setting up IF the current hour is still moving the same direction
    (>= +0.5% / <= -0.5%) AND its volume ratio is at least the universe
    median. Case study: CVX +9.24% 24h on 2026-10-20 tripped no tier."""
    if chg24 >= 8:
        return chg1 >= 0.5 and vol_ratio >= vol_med
    if chg24 <= -8:
        return chg1 <= -0.5 and vol_ratio >= vol_med
    return False

# ---------------------------------------------------------------------------
# 📒 Proof Book — a public paper-trading ledger of every intraday call.
#
# Persistence route: the intraday workflow commits ONLY data/intraday.json
# (see .github/workflows/intraday-loop.yml, `git add data/intraday.json`),
# so a separate data/proof.json would never survive a production run. The
# ledger therefore rides inside data/intraday.json under the `proof` key —
# the same precedent as accum_history above. The Reports page reads it
# from there.
#
# Conventions: every call is graded as if $1,000 rode it (paper money).
# A call that touches its target first is 'won' (+expected_return_pct);
# one that touches its stop first is 'lost' (-max_loss_pct) — EXCEPT a
# stop trailed to breakeven or better: the Oct 30 ride-the-win trail
# can put the stop past entry (max_loss_pct <= 0), so a stop touch
# there locks a profit (or a scratch) and grades 'won' at the locked-in
# result. The W/L label must agree with the P&L column: a profitable
# exit is never a loss. One that reaches its exit time + 2h grace
# untouched is 'expired' and graded at the actual price drift. Anything
# unresolved after 7 days expires too.
# Grading walks the hourly price path SINCE ENTRY (main() tops up chart
# fetches so every open call's asset has one, not just the top-50 signal
# universe); first touch in time order decides. If no chart is
# available, the fallback is extremes actually observed run over run
# (current-price snapshots accumulated on the entry) — the markets
# payload's trailing-24h high/low is trusted ONLY once a call is >= 24h
# old, because before that the window mostly predates the call (a local
# end-to-end test graded 17/17 fresh calls instantly against pre-entry
# movement — exactly what a proof book must never do). Where both levels
# are crossed inside one observation gap, order is unknowable and the
# call is graded a loss: the book never credits an ambiguous win.
# Simplification: the hourly path is hourly closes, so a spike that
# fully reverted inside a single hour can be missed.
#
# Scenario cells (2026-10-21): every record is tagged type x direction
# x confidence band x regime at entry; proof_cells reports win/loss
# per cell, all-time, by merging the visible ledger with `cumulative`
# — per-cell counters stored in this same payload that absorb graded
# entries when the 100-record cap trims them, so the cell record
# never stops growing. Setting-up (accum) entries carrying a trigger
# plan record as kind 'setup': a setup whose trigger never fills
# inside its window expires at result 0 (never a loss — no position
# was taken); once triggered it grades like a LONG call entered at
# the trigger.
# ---------------------------------------------------------------------------
PAPER_USD = 1000

def _iso_parse(s):
    try:
        return datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except Exception:
        return None

# --- Freshness guard (Queen B, 2026-12-12) -------------------------------
# Overwrite bug: a fresh local run got replaced by older pulled data
# because freshness was judged by `generated` (publish time, stamped at
# the END of a run) instead of `data_pulled_at` (when the market data
# was actually fetched, near the START). A slow/queued run that pulled
# data hours ago publishes with a brand-new `generated` and silently
# regresses data/intraday.json. Rule: compare data-pulled time, keep
# the newest, never regress the file to an older generation.
def feed_pulled_at(feed):
    """When a feed's data was actually pulled: data_pulled_at first,
    generated/published_at only as legacy fallback. None if unknown."""
    if not isinstance(feed, dict):
        return None
    for key in ('data_pulled_at', 'generated', 'published_at'):
        ts = _iso_parse(feed.get(key) or '')
        if ts is not None:
            return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    return None

def would_regress(new_feed, existing_feed):
    """True when writing new_feed would replace fresher existing data
    with an older pull. Unknown timestamps never block a write."""
    new_ts, old_ts = feed_pulled_at(new_feed), feed_pulled_at(existing_feed)
    return bool(new_ts and old_ts and new_ts < old_ts)

def write_intraday_feed(out, path):
    """Write data/intraday.json unless the file on disk already holds
    a newer data pull. Returns True when written, False when the
    freshness guard kept the existing (fresher) file."""
    try:
        with open(path) as f:
            existing = json.load(f)
    except Exception:
        existing = None
    if would_regress(out, existing):
        print(f"  Freshness guard: keeping existing intraday.json "
              f"(pulled {existing.get('data_pulled_at') or existing.get('generated')}) "
              f"over this run's older pull ({out.get('data_pulled_at')}) — "
              f"not regressing the feed.")
        return False
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w') as f:
        json.dump(out, f, indent=2)
    return True

# --- Scenario cells -------------------------------------------------------
# Every Proof Book record is tagged into a scenario cell:
#   type (signal / mover / setup) x direction x confidence band x regime.
# Win/loss is reported PER CELL (proof_cells) so the daily review can see
# WHICH scenario families actually pay — the aggregate win rate hides
# exactly the thing Nic asked to improve (2026-10-21: "running as many
# scenarios as possible to bring the win/loss ratio higher"). Live alerts
# are never changed by this build; cells only feed the review's
# recommendation log.
def conf_band(conf):
    """Confidence band label for a 0-100 confidence value. Movers and
    setups carry no confidence — their band is 'na'."""
    if conf is None:
        return 'na'
    if conf < 50: return '40s'
    if conf < 60: return '50s'
    if conf < 70: return '60s'
    if conf < 80: return '70s'
    return '80+'

# Swing-engine regime tokens -> Proof Book cell tags (lowercase). The
# DISPLAY labels live in nexintel.REGIME_LABELS and are applied at
# render time — raw codes never reach the page (site language rule).
PROOF_REGIME_TAGS = {'RISK_ON': 'risk_on', 'NEUTRAL': 'neutral',
                     'RISK_OFF': 'risk_off'}

def current_regime_tag(now):
    """The market regime in force, read from the swing engine's
    data/latest.json (published every ~6h): the intraday engine keeps
    no regime model of its own, so a new scenario is tagged with the
    swing regime at entry. 'unknown' when the file is missing or
    older than 12h."""
    try:
        with open(os.path.join(DATA_DIR, 'latest.json')) as f:
            latest = json.load(f)
        gen = _iso_parse(latest.get('generated') or '')
        if gen and (now - gen).total_seconds() <= 12 * 3600:
            return PROOF_REGIME_TAGS.get(latest.get('regime'), 'unknown')
    except Exception:
        pass
    return 'unknown'

def proof_cell_key(e):
    """(type, direction, band, regime) for a ledger entry. Legacy
    entries predate the tags: missing band reads 'na', missing regime
    reads 'unknown' — never guessed after the fact."""
    return (e.get('kind') or 'signal',
            e.get('direction') or 'LONG',
            e.get('band') or 'na',
            e.get('regime') or 'unknown')

# --- Calibration report (Nic 2026-12-12) ---------------------------------
# 60% calls must hit ~60%. Buckets by STATED confidence vs ACTUAL
# win rate (wins / decisive; expired shown separately, never in the
# denominator). New entries store exact confidence; older entries
# only kept the band, so 60s/70s fold into their buckets and legacy
# 80+ stays its own unsplit row — never split after the fact.
# Cumulative (rolled-off) counters fold in by band the same way.
# A bucket under CALIB_MIN_DECISIVE decisive calls reads too_few:
# sample, not record. Display-only; raising the buy bar toward 90%
# is Nic's call once calibration earns it.
CALIB_BUCKETS = (('60-69', 60, 70, 65), ('70-79', 70, 80, 75),
                 ('80-89', 80, 90, 85), ('90+', 90, 101, 95))
CALIB_MIN_DECISIVE = 30
_CALIB_BAND_BUCKET = {'60s': '60-69', '70s': '70-79',
                      '80+': '80+ (legacy, unsplit)'}

def proof_calibration(record, cumulative=None):
    """{'buckets': [...], 'line': plain-English, ...} — pure."""
    rows = {}
    def bucket(label, stated):
        return rows.setdefault(label, {
            'bucket': label, 'stated_mid_pct': stated, 'graded': 0,
            'wins': 0, 'losses': 0, 'expired': 0, 'open': 0})
    for label, _lo, _hi, mid in CALIB_BUCKETS:
        bucket(label, mid)
    bucket('80+ (legacy, unsplit)', 85)
    def add(label, status, n=1):
        if label not in rows:
            return
        r = rows[label]
        if status == 'open':
            r['open'] += n
        elif status in ('won', 'lost', 'expired'):
            r['graded'] += n
            r[{'won': 'wins', 'lost': 'losses',
               'expired': 'expired'}[status]] += n
    for e in record or []:
        conf = e.get('confidence')
        if isinstance(conf, (int, float)) and conf >= 60:
            for label, lo, hi, _mid in CALIB_BUCKETS:
                if lo <= conf < hi:
                    add(label, e.get('status'))
                    break
        else:
            add(_CALIB_BAND_BUCKET.get(e.get('band') or ''),
                e.get('status'))
    for key, c in (cumulative or {}).items():
        parts = str(key).split('|')
        if len(parts) != 4:
            continue
        label = _CALIB_BAND_BUCKET.get(parts[2])
        if not label:
            continue
        add(label, 'won', c.get('wins', 0))
        add(label, 'lost', c.get('losses', 0))
        add(label, 'expired', c.get('expired', 0))
    out = []
    for r in rows.values():
        decisive = r['wins'] + r['losses']
        actual = (round(r['wins'] / decisive * 100, 1)
                  if decisive else None)
        r = dict(r)
        r['decisive'] = decisive
        r['actual_win_rate'] = actual
        r['gap_pts'] = (round(actual - r['stated_mid_pct'], 1)
                        if actual is not None else None)
        r['too_few'] = decisive < CALIB_MIN_DECISIVE
        out.append(r)
    proven = [r for r in out if not r['too_few']]
    if proven:
        worst = max(proven, key=lambda r: abs(r['gap_pts']))
        line = (f"Calibration: {worst['bucket']} calls stated "
                f"~{worst['stated_mid_pct']}% and hit "
                f"{worst['actual_win_rate']}% over "
                f"{worst['decisive']} decisive calls "
                f"({worst['gap_pts']:+.1f} pts).")
    else:
        total = sum(r['decisive'] for r in out)
        line = (f"Calibration: too few decisive calls yet "
                f"({total} across buckets; need "
                f"{CALIB_MIN_DECISIVE} in a bucket) — sample, "
                f"not record.")
    return {'buckets': out, 'line': line,
            'min_decisive': CALIB_MIN_DECISIVE}


# --- Tamper-evident seal (Nic 2026-12-12) ---------------------------------
# Every new call is sealed at creation, BEFORE its outcome is known:
# a SHA-256 hash of the call's canonical fields (id, kind, symbol,
# direction, entry, target, stop, timestamp) is stored on the entry
# together with a snapshot of those fields and the seal timestamp.
# Anyone can recompute the hash from the snapshot (proof-book.js does
# it in the browser; proof_verify_entry does it here) — if a single
# digit of the original call were edited after the fact, the hash
# would not match. The snapshot matters because grading legitimately
# trails stop_loss / take_profit / exit_by on live entries: the seal
# preserves the call AS MADE, and verify checks the snapshot, not the
# possibly-trailed live fields.
#
# Entries that predate the seal are backfilled once with legacy=True
# and the backfill timestamp. A legacy seal proves the entry has not
# changed SINCE the backfill — it does not claim the call was sealed
# before its outcome, and the page labels it that way.
#
# Canonical form (must match proof-book.js exactly):
#   proof-v1|<id>|<kind>|<asset>|<direction>|<entry>|<tp>|<sl>|<ts_open>
# Prices are scaled to integers (floor(v * 1e12 + 0.5)) so Python and
# JavaScript produce byte-identical strings — float repr differs
# between the languages, integer arithmetic on the same IEEE doubles
# does not.
PROOF_SEAL_VERSION = 1

def _proof_seal_scaled(v):
    return str(int(math.floor(float(v) * 1e12 + 0.5)))

def proof_seal_canonical(fields):
    """Canonical string for a seal-fields snapshot dict."""
    return '|'.join([
        f"proof-v{PROOF_SEAL_VERSION}",
        str(fields.get('id') or ''),
        str(fields.get('kind') or ''),
        str(fields.get('asset') or ''),
        str(fields.get('direction') or ''),
        _proof_seal_scaled(fields.get('entry')),
        _proof_seal_scaled(fields.get('take_profit')),
        _proof_seal_scaled(fields.get('stop_loss')),
        str(fields.get('ts_open') or ''),
    ] + ([f"conf={_proof_seal_scaled(fields['confidence'])}"]
         if fields.get('confidence') is not None else [])
      + ([f"charge={_proof_seal_scaled(fields['coil_charge'])}"]
         if fields.get('coil_charge') is not None else []))

def proof_seal_fields(entry):
    """Snapshot of the sealed fields from a ledger entry."""
    return {
        'id': entry.get('id'),
        'kind': entry.get('kind'),
        'asset': entry.get('asset'),
        'direction': entry.get('direction'),
        'entry': entry.get('entry'),
        'take_profit': entry.get('take_profit'),
        'stop_loss': entry.get('stop_loss'),
        'ts_open': entry.get('ts_open'),
        'confidence': entry.get('confidence'),
        'coil_charge': (entry.get('coil_charge') or {}).get('score')
            if isinstance(entry.get('coil_charge'), dict)
            else entry.get('coil_charge'),
    }

def proof_seal_entry(entry, now, legacy=False):
    """Seal one entry in place. Returns True if a seal was added.
    Never re-seals: an existing seal is the record, even a legacy one."""
    if not isinstance(entry, dict) or entry.get('seal'):
        return False
    fields = proof_seal_fields(entry)
    try:
        digest = hashlib.sha256(
            proof_seal_canonical(fields).encode('utf-8')).hexdigest()
    except (TypeError, ValueError):
        return False
    entry['seal'] = {
        'v': PROOF_SEAL_VERSION,
        'algo': 'sha256',
        'hash': digest,
        'sealed_at': now.isoformat(),
        'legacy': bool(legacy),
        'fields': fields,
    }
    return True

def proof_verify_entry(entry):
    """'verified' | 'legacy_verified' | 'mismatch' | 'unsealed'.
    Recomputes the hash from the sealed snapshot. A mismatch means
    the snapshot (or the stored hash) was altered after sealing."""
    seal = (entry or {}).get('seal') if isinstance(entry, dict) else None
    if not seal or not seal.get('hash') or not seal.get('fields'):
        return 'unsealed'
    try:
        digest = hashlib.sha256(
            proof_seal_canonical(seal['fields']).encode('utf-8')).hexdigest()
    except (TypeError, ValueError):
        return 'mismatch'
    if digest != seal['hash']:
        return 'mismatch'
    return 'legacy_verified' if seal.get('legacy') else 'verified'

def proof_seal_legacy(records, now):
    """Backfill seals onto pre-seal entries across ledgers. `records`
    is an iterable of ledger lists. Returns how many were sealed."""
    n = 0
    for record in records:
        for e in record or []:
            if proof_seal_entry(e, now, legacy=True):
                n += 1
    return n

def proof_seal_summary(records):
    """Counts by verify status across ledgers, for the payload."""
    summary = {'verified': 0, 'legacy_verified': 0,
               'mismatch': 0, 'unsealed': 0}
    for record in records:
        for e in record or []:
            summary[proof_verify_entry(e)] += 1
    summary['total'] = sum(summary.values())
    return summary

def _proof_candidate(kind, asset, name, direction, plan, now, horizon_h,
                     tags=None, gate_src=None, extra=None):
    """Normalize a signal thesis / mover plan / accum trigger plan into
    a ledger entry. horizon_h matches the builders: signals exit at +2h
    (build_intraday_thesis), mover and accum plans at +3h
    (build_mover_plan / build_accum_plan). `tags` carries the scenario
    cell tags ({'band': ..., 'regime': ...}) stamped at entry.
    `gate_src` carries the source object's own gate inputs at this
    moment ({confidence, tradable, news_flag, chg_1h, chg_24h} —
    whichever the family really has) for the shadow codeword gate;
    the gate is measurement only and never feeds back into the
    candidate itself. `extra` stamps research-track fields (pattern
    kinds carry {'pattern'/'patterns', 'horizon': '6h'/'24h'}); the
    horizon also joins the entry id so a 6h and a 24h candidate for
    the same asset in the same run stay distinct entries."""
    from datetime import timedelta
    if not plan:
        return None
    try:
        entry = float(plan.get('entry'))
        tp = float(plan.get('take_profit'))
        sl = float(plan.get('stop_loss'))
    except (TypeError, ValueError):
        return None
    if not entry or entry <= 0:
        return None
    exp_ret = plan.get('expected_return_pct')
    if exp_ret is None:
        exp_ret = round(abs(tp - entry) / entry * 100, 2)
    max_loss = plan.get('max_loss_pct')
    if max_loss is None:
        max_loss = round(abs(entry - sl) / entry * 100, 2)
    entry_id = f'{kind}:{asset}:{int(now.timestamp())}'
    if extra and extra.get('horizon'):
        entry_id += f":{extra['horizon']}"
    if extra and extra.get('variable'):
        entry_id += f":{extra['variable']}"
    if extra and extra.get('cell'):
        # CMI regime rows: MANIP grades as both a LONG cell and a
        # SHORT-bias cell for the same asset+horizon — the cell joins
        # the id so the two rows stay distinct entries.
        entry_id += f":{extra['cell']}"
    entry_out = {
        'id': entry_id,
        'ts_open': now.isoformat(),
        'kind': kind,
        'asset': asset,
        'name': name or asset,
        'direction': direction or 'LONG',
        'entry': entry,
        'take_profit': tp,
        'stop_loss': sl,
        'exit_by': (now + timedelta(hours=horizon_h)).isoformat(),
        'expected_return_pct': exp_ret,
        'max_loss_pct': max_loss,
        'status': 'open',
        'result_pct': None,
        'paper_pnl': None,
        'ts_closed': None,
        'last_price': entry,
    }
    tags = tags or {}
    entry_out['band'] = tags.get('band') or 'na'
    entry_out['regime'] = tags.get('regime') or 'unknown'
    if plan.get('runner_target'):
        # Take profit and let it run (coil plans, Dec 6 fine-tune):
        # the grader scores the partial exit (see
        # _proof_grade_setup_runner). Plans without a runner (accum,
        # mover) grade the old way — these fields are simply absent.
        entry_out['runner_target'] = plan['runner_target']
        entry_out['runner_return_pct'] = plan.get('runner_return_pct')
        entry_out['trail_gap_pct'] = plan.get('trail_gap_pct')
        entry_out['take_profit_pct'] = plan.get('take_profit_pct', 50)
    if extra:
        # Research-track fields only (pattern kinds). Plain dict merge
        # — never overwrites the core fields above (no shared keys).
        for k, v in extra.items():
            entry_out.setdefault(k, v)
    if kind == 'setup':
        # A setup is a resting limit buy at the trigger: entry IS the
        # trigger price, and grading must know whether price ever got
        # there (see _proof_grade_setup).
        entry_out['trigger_price'] = plan.get('trigger_price') or entry
        entry_out['triggered'] = False
        entry_out['never_triggered'] = False
    src = gate_src or {}
    if src.get('confidence') is not None:
        entry_out['confidence'] = src['confidence']
    if (extra or {}).get('coil_charge'):
        entry_out['coil_charge'] = extra['coil_charge']
    entry_out['gate'] = proof_gate(
        kind, entry_out['direction'], entry, tp, sl,
        entry_out['regime'],
        confidence=src.get('confidence'), band=entry_out.get('band'),
        tradable=src.get('tradable'), news_flag=src.get('news_flag'),
        chg_1h=src.get('chg_1h'), chg_24h=src.get('chg_24h'),
        volume_24h_usd=src.get('volume_24h_usd'),
        market_cap=src.get('market_cap'),
        data_age_min=src.get('data_age_min'))
    # Tamper-evident seal: hash the call as made, before any outcome
    # exists (see proof_seal_entry). Every ledger flows through here,
    # so every new call in every ledger is sealed at creation.
    proof_seal_entry(entry_out, now, legacy=False)
    return entry_out

def proof_record_new(record, candidates, now):
    """Prepend fresh calls to the ledger (kept newest-first). Dedup: the
    same asset+kind is never re-recorded while an entry is still open,
    nor within 24h of a previous entry — movers re-fire every hour and
    must not flood the book. Pattern kinds carry two horizons per
    firing (6h and 24h), so the dedup key includes the horizon: a 6h
    and a 24h candidate for the same asset are distinct entries."""
    fresh = []
    for cand in candidates:
        if not cand:
            continue
        dup = False
        for e in record:
            if e.get('asset') != cand['asset'] or e.get('kind') != cand['kind']:
                continue
            if (e.get('horizon') or '') != (cand.get('horizon') or ''):
                continue
            # Cycle rows carry a variable: a halving row and a month row
            # for the same asset+kind+horizon are distinct entries.
            if (e.get('variable') or '') != (cand.get('variable') or ''):
                continue
            if e.get('status') == 'open':
                dup = True
                break
            opened = _iso_parse(e.get('ts_open') or '')
            if opened and (now - opened).total_seconds() < 24 * 3600:
                dup = True
                break
        if not dup:
            fresh.append(cand)
    record[:] = fresh + record
    return len(fresh)

def _proof_grade_setup(e, mkt, charts_by_sym, now, opened, cur):
    """Grade one setup (accumulation trigger) entry — a resting limit
    buy at the trigger, LONG-only. Returns (status, result_pct) or
    (None, None) to stay open.

    Phase 1 — not triggered: if the plan window closes (exit_by + 2h
    grace, the same convention as every other call; 7-day hard cap)
    with price never reaching the trigger, the scenario EXPIRES with
    result 0 and never_triggered set. No position was ever taken, so
    it is never a loss — 'expired' is its own bucket and stays out of
    the win-rate denominator.

    Phase 2 — triggered: from the first observation at/above the
    trigger, target/stop first-touch decides, exactly like a LONG call
    entered at the trigger; window end grades at the exit drift from
    the trigger. Once triggered, only observations at/after the
    trigger count — a pre-trigger dip can never grade as a stop-out
    (the stop sits between spot and trigger by construction).

    Coil entries carry a runner (take half at the base target, let the
    rest run to the runner target behind a trailing stop — Dec 6
    fine-tune). They grade in two phases (see
    _proof_grade_setup_runner): the base-target touch banks half and
    the remainder rides; the runner touch or the trailing stop closes
    the second half. An accum setup (no runner) grades the old way
    (full position at first touch)."""
    from datetime import timedelta
    tp, sl = e['take_profit'], e['stop_loss']
    trigger = e.get('trigger_price') or e['entry']
    exit_by = _iso_parse(e.get('exit_by') or '')
    window_over = bool(exit_by and now > exit_by + timedelta(hours=2)) or \
        bool(opened and (now - opened).total_seconds() > 7 * 86400)
    pts = []
    chart = charts_by_sym.get(e['asset'])
    if chart and opened:
        opened_ms = opened.timestamp() * 1000
        pts = [pr for ts, pr in chart if ts >= opened_ms]
        if e.get('triggered') and e.get('ts_triggered'):
            trig = _iso_parse(e['ts_triggered'])
            if trig:
                trig_ms = trig.timestamp() * 1000
                pts = [pr for ts, pr in chart if ts >= trig_ms]
        if e.get('riding') and e.get('trail_ts_ms'):
            # Riding: only prices after the ride started count — a
            # pre-target dip must never retro-trigger the trailing
            # stop (same rule as the plain path's trail_ts_ms).
            pts = [pr for ts, pr in chart if ts >= e['trail_ts_ms']]
    series = pts + ([cur] if cur else [])
    if not e.get('triggered'):
        if series:
            hit_at = next((i for i, p in enumerate(series) if p >= trigger), None)
            if hit_at is None:
                if window_over:
                    e['never_triggered'] = True
                    return 'expired', 0.0
                return None, None
            e['triggered'] = True
            e['ts_triggered'] = now.isoformat()
            series = series[hit_at:]
        else:
            # No price path at all: extremes actually observed since
            # open (same trust rules as the main grader).
            if not cur:
                return None, None
            hi = max(e.get('obs_hi') or cur, cur)
            lo = min(e.get('obs_lo') or cur, cur)
            if opened and (now - opened).total_seconds() >= 24 * 3600:
                if mkt.get('high_24h') is not None:
                    hi = max(hi, mkt['high_24h'])
                if mkt.get('low_24h') is not None:
                    lo = min(lo, mkt['low_24h'])
            e['obs_hi'], e['obs_lo'] = hi, lo
            if hi < trigger:
                if window_over:
                    e['never_triggered'] = True
                    return 'expired', 0.0
                return None, None
            e['triggered'] = True
            e['ts_triggered'] = now.isoformat()
            # Only the current observation is provably post-trigger —
            # restart the extremes here so pre-trigger dips can never
            # grade as a stop-out.
            e['obs_hi'] = e['obs_lo'] = cur
            series = [cur]
    # Triggered: first touch of target / stop from the trigger onward.
    # A coil entry carries a runner — it grades the partial exit
    # (bank half at the base target, let the rest run), not the full
    # position at first touch. See _proof_grade_setup_runner.
    if e.get('runner_target'):
        return _proof_grade_setup_runner(
            e, series, pts, cur, now, opened, window_over, trigger)
    for p in series:
        if p >= tp:
            return 'won', e['expected_return_pct']
        if p <= sl:
            return 'lost', -e['max_loss_pct']
    if not pts and cur:
        # Chart-less run: extremes observed since the trigger (reset
        # at flip time); both crossed in the gap = conservative loss,
        # the same rule as the main grader.
        hi = max(e.get('obs_hi') or cur, cur)
        lo = min(e.get('obs_lo') or cur, cur)
        e['obs_hi'], e['obs_lo'] = hi, lo
        if hi >= tp and lo <= sl:
            return 'lost', -e['max_loss_pct']
        if hi >= tp:
            return 'won', e['expected_return_pct']
        if lo <= sl:
            return 'lost', -e['max_loss_pct']
    if window_over:
        last = series[-1] if series else (e.get('last_price') or trigger)
        return 'expired', (last - trigger) / trigger * 100
    return None, None


def _proof_grade_setup_runner(e, series, pts, cur, now, opened,
                              window_over, trigger):
    """Two-phase partial-exit grading for a coil setup with a runner
    (take profit and let it run — Nic 2026-12-06, Dec 6 fine-tune).
    Returns (status, result_pct) or (None, None) to stay open.

    Phase A — not riding: first touch of the base target banks
    take_profit_pct (half) at the base target and the rest rides;
    first touch of the initial stop loses the FULL position (nothing
    banked yet). The ride state (riding / banked_pct / peak /
    trail_ts_ms) is stamped on the entry so it persists across runs.

    Phase B — riding: the banked half is locked. The remainder rides
    to the runner target behind a trailing stop — the stop sits
    trail_gap_pct below the highest price since the target and only
    moves UP (you can see it on the rise). Runner touch wins the
    second half at runner_return_pct; trailing-stop touch exits the
    second half at the trailing stop; window close while riding exits
    the second half at the last price (expired) — unless the riding
    position is green, in which case the window extends +24h instead
    of force-selling (let it ride — same "ride the win" rule as the
    plain path, Nic 2026-10-30). The result is the blend:
    bank_frac x banked + ride_frac x second-half outcome.

    The riding phase only sees prices from the target touch onward —
    a pre-target dip must never move the peak or retro-trigger the
    trailing stop. When the entry flips to riding mid-series, the
    loop continues from the touch onward; on later runs the caller
    filters the chart to trail_ts_ms."""
    from datetime import timedelta
    tp = e['take_profit']
    sl = e['stop_loss']
    runner = e['runner_target']
    runner_ret = e.get('runner_return_pct')
    if runner_ret is None:
        runner_ret = e['expected_return_pct']
    trail_gap = e.get('trail_gap_pct')
    if trail_gap is None:
        trail_gap = e['max_loss_pct']
    bank_frac = (e.get('take_profit_pct') or 50) / 100.0
    ride_frac = 1.0 - bank_frac
    entry = e['entry']
    riding = bool(e.get('riding'))
    banked = e.get('banked_pct')
    peak = e.get('peak')
    # Walk the series in time order. When Phase A flips to riding at
    # the target touch, the loop continues from the touch onward, so
    # only post-target prices feed the peak and the trailing stop.
    for p in series:
        if not riding:
            if p >= tp:
                riding = True
                banked = e['expected_return_pct']
                peak = tp
                e['riding'] = True
                e['banked_pct'] = banked
                e['peak'] = peak
                e['trail_ts_ms'] = now.timestamp() * 1000
                # Restart the extremes so pre-target dips can never
                # grade the ride (same rule as the trigger flip).
                e['obs_hi'] = e['obs_lo'] = None
                continue
            if p <= sl:
                return 'lost', -e['max_loss_pct']
            continue
        # Riding: the peak only moves up; the trailing stop trails it.
        if peak is None or p > peak:
            peak = p
            e['peak'] = peak
        trail_stop = peak * (1 - trail_gap / 100.0)
        if p >= runner:
            total = bank_frac * banked + ride_frac * runner_ret
            return 'won', total
        if p <= trail_stop:
            trail_result = (trail_stop - entry) / entry * 100
            total = bank_frac * banked + ride_frac * trail_result
            return ('won' if total >= 0 else 'lost'), total
    # No touch in the chart series. Chart-less: extremes observed
    # since the trigger (or since the ride started — the extremes were
    # reset at the flip), same trust rules as the main grader.
    if not pts and cur:
        hi = max(e.get('obs_hi') or cur, cur)
        lo = min(e.get('obs_lo') or cur, cur)
        e['obs_hi'], e['obs_lo'] = hi, lo
        if not riding:
            if hi >= tp and lo <= sl:
                return 'lost', -e['max_loss_pct']
            if hi >= tp:
                riding = True
                banked = e['expected_return_pct']
                e['riding'] = True
                e['banked_pct'] = banked
                e['trail_ts_ms'] = now.timestamp() * 1000
                e['obs_hi'] = e['obs_lo'] = None
                # The current price is the only provably post-target
                # observation — the peak starts there.
                peak = max(tp, cur)
                e['peak'] = peak
            elif lo <= sl:
                return 'lost', -e['max_loss_pct']
        if riding:
            if peak is None or cur > peak:
                peak = cur
                e['peak'] = peak
            trail_stop = peak * (1 - trail_gap / 100.0)
            if hi >= runner:
                total = bank_frac * banked + ride_frac * runner_ret
                return 'won', total
            if lo <= trail_stop:
                trail_result = (trail_stop - entry) / entry * 100
                total = bank_frac * banked + ride_frac * trail_result
                return ('won' if total >= 0 else 'lost'), total
    if window_over:
        last = series[-1] if series else (e.get('last_price') or trigger)
        if riding:
            # Let it ride: a green riding position is NOT force-sold
            # at the window — the trailing stop already guards the
            # riding half, so extend the window +24h and keep riding.
            # Flat/red still exits at the drift.
            if last > entry * 1.002:
                e['exit_by'] = (now + timedelta(hours=24)).isoformat()
                e['trail_note'] = (
                    f"riding green at exit ({last}) — stop trails "
                    f"behind the peak, +24h window")
                return None, None
            drift = (last - entry) / entry * 100
            total = bank_frac * banked + ride_frac * drift
            return 'expired', total
        return 'expired', (last - trigger) / trigger * 100
    return None, None

# --- Price-action pattern track, Phase 2 (shadow grading, spec §4) ---
# A pattern candidate is a fixed-horizon, cost-aware paper bet: entry =
# the price at detection, direction per the pattern, two fixed horizons
# (6h and 24h). WIN if the +4.2% gross level is touched before the
# -2.1% adverse level inside the horizon (4.2% = 2.8% net target +
# 1.4% round-trip costs); LOSS if the adverse level hits first.
# Dollars ($1,000 paper, matching book convention): WIN -> +$28
# (2.8% net), LOSS -> -$35 (2.1% adverse + 1.4% costs).
# EXPIRED (neither level hit by the horizon end, exit_by + 2h grace —
# the same window convention as every other call, and the same
# projected-exit discipline as the Nov 5 swing grading-horizon fix):
# graded at the horizon close — a WIN iff the direction-signed drift
# covers costs (LONG: close >= entry x 1.014), else a LOSS, with
# result_pct = drift_pct - 1.4, i.e. $1,000 x (close/entry - 1 - 0.014).
# The entry carries pattern_expired=True so the horizon close stays
# distinguishable from a target/stop exit in the record. The ride-the-
# win trail logic of the main grader does NOT apply to pattern entries
# (their levels are the spec's fixed test, not a live plan).
# Grading walks hourly closes since entry (the same simplification as
# the main grader: an intra-hour spike that fully reverts is missed).
PATTERN_WIN_GROSS_PCT = 4.2
PATTERN_ADVERSE_PCT = 2.1
PATTERN_COST_PCT = 1.4
PATTERN_KINDS = ('pattern', 'pattern_confluence')
PATTERN_HORIZONS_H = (6, 24)


def _fixed_level_grade(e, charts_by_sym, now, opened, cur, max_age_days,
                       expired_flag):
    """Shared fixed-level grader for the research tracks (pattern and
    cycle — both spec §4): WIN if the +4.2% gross level is touched
    before the -2.1% adverse level inside the horizon; LOSS if the
    adverse level hits first; EXPIRED (neither level hit by exit_by +
    2h grace, or the `max_age_days` hard cap) grades at the horizon
    close — a WIN iff the direction-signed drift covers the 1.4%
    costs. The entry carries `{expired_flag}=True` so the horizon
    close stays distinguishable from a target/stop exit. Returns
    (status, result_pct) or (None, None) to stay open. Never raises."""
    from datetime import timedelta
    try:
        entry = float(e['entry'])
        is_long = e.get('direction') != 'SHORT'
        if not entry or entry <= 0:
            return None, None
        win_px = entry * (1 + PATTERN_WIN_GROSS_PCT / 100) if is_long \
            else entry * (1 - PATTERN_WIN_GROSS_PCT / 100)
        adv_px = entry * (1 - PATTERN_ADVERSE_PCT / 100) if is_long \
            else entry * (1 + PATTERN_ADVERSE_PCT / 100)
        pts = []
        chart = charts_by_sym.get(e['asset'])
        if chart and opened:
            opened_ms = opened.timestamp() * 1000
            pts = [pr for ts, pr in chart if ts >= opened_ms]
        series = pts + ([cur] if cur else [])
        for p in series:
            if is_long:
                if p >= win_px:
                    return 'won', PATTERN_WIN_GROSS_PCT - PATTERN_COST_PCT
                if p <= adv_px:
                    return 'lost', -(PATTERN_ADVERSE_PCT + PATTERN_COST_PCT)
            else:
                if p <= win_px:
                    return 'won', PATTERN_WIN_GROSS_PCT - PATTERN_COST_PCT
                if p >= adv_px:
                    return 'lost', -(PATTERN_ADVERSE_PCT + PATTERN_COST_PCT)
        exit_by = _iso_parse(e.get('exit_by') or '')
        window_over = bool(exit_by and now > exit_by + timedelta(hours=2)) or \
            bool(opened and (now - opened).total_seconds() > max_age_days * 86400)
        if not window_over:
            return None, None
        last = series[-1] if series else (e.get('last_price') or entry)
        drift = ((last - entry) / entry * 100) if is_long \
            else ((entry - last) / entry * 100)
        result = round(drift - PATTERN_COST_PCT, 2)
        e[expired_flag] = True
        return ('won' if result >= 0 else 'lost'), result
    except Exception:
        return None, None


def _proof_grade_pattern(e, charts_by_sym, now, opened, cur):
    """Grade one pattern / pattern_confluence entry. Returns
    (status, result_pct) or (None, None) to stay open. Never raises."""
    return _fixed_level_grade(e, charts_by_sym, now, opened, cur, 7,
                              'pattern_expired')


def _proof_grade_cycle(e, charts_by_sym, now, opened, cur):
    """Grade one cycle entry (same fixed levels as the pattern track,
    spec §4). The hard cap is 8 days, not 7: a 7d-horizon entry must
    survive until exit_by + 2h grace, which a 7-day cap would cut
    ~2h short. Returns (status, result_pct) or (None, None) to stay
    open. Never raises."""
    return _fixed_level_grade(e, charts_by_sym, now, opened, cur, 8,
                              'cycle_expired')


def _proof_pattern_plan(entry, direction):
    """The spec §4 plan for a pattern candidate: +4.2% gross target /
    -2.1% adverse stop, with the cost-aware paper outcomes baked in
    as expected_return_pct (+2.8 net) and max_loss_pct (-3.5)."""
    if direction == 'SHORT':
        return {'entry': entry,
                'take_profit': entry * (1 - PATTERN_WIN_GROSS_PCT / 100),
                'stop_loss': entry * (1 + PATTERN_ADVERSE_PCT / 100),
                'expected_return_pct': round(
                    PATTERN_WIN_GROSS_PCT - PATTERN_COST_PCT, 2),
                'max_loss_pct': round(
                    PATTERN_ADVERSE_PCT + PATTERN_COST_PCT, 2)}
    return {'entry': entry,
            'take_profit': entry * (1 + PATTERN_WIN_GROSS_PCT / 100),
            'stop_loss': entry * (1 - PATTERN_ADVERSE_PCT / 100),
            'expected_return_pct': round(
                PATTERN_WIN_GROSS_PCT - PATTERN_COST_PCT, 2),
            'max_loss_pct': round(
                PATTERN_ADVERSE_PCT + PATTERN_COST_PCT, 2)}


def proof_pattern_candidates(patterns_by_asset, mkt_by_sym, name_by_sym,
                            now, regime_tag):
    """Ledger candidates for one run's pattern firings. One candidate
    per (asset, direction, horizon): two horizons (6h, 24h) per firing.
    Confluence rule (spec §3 + §4): when >= 2 same-direction patterns
    fire on an asset, the firing is graded ONLY as a cluster
    (kind='pattern_confluence', tagged with the pattern set) — the
    single-pattern cells are never polluted by cluster membership.
    A lone firing grades as kind='pattern'. Returns [candidates]."""
    cands = []
    for asset, tags in (patterns_by_asset or {}).items():
        if not tags:
            continue
        mkt = (mkt_by_sym or {}).get(asset) or {}
        try:
            entry = float(mkt.get('price') or 0)
        except (TypeError, ValueError):
            entry = 0
        if not entry or entry <= 0:
            continue
        by_dir = {}
        for t in tags:
            by_dir.setdefault((t or {}).get('direction') or 'LONG',
                              []).append(t)
        for direction, dtags in sorted(by_dir.items()):
            pnames = sorted({(t or {}).get('pattern') or '?'
                             for t in dtags})
            if len(dtags) >= 2:
                kind = 'pattern_confluence'
                extra_base = {'pattern': '+'.join(pnames),
                              'patterns': pnames}
            else:
                kind = 'pattern'
                extra_base = {'pattern': pnames[0], 'patterns': pnames}
            for horizon_h in PATTERN_HORIZONS_H:
                extra = dict(extra_base)
                extra['horizon'] = f'{horizon_h}h'
                cand = _proof_candidate(
                    kind, asset, (name_by_sym or {}).get(asset) or asset,
                    direction, _proof_pattern_plan(entry, direction),
                    now, horizon_h,
                    tags={'band': 'na', 'regime': regime_tag},
                    gate_src={},
                    extra=extra)
                if cand:
                    cands.append(cand)
    return cands


def wilson_lower(wins, n, z=1.96):
    """Wilson score 95% CI lower bound on a win rate (fraction, not
    percent). Mirrors self_tune.wilson_interval — duplicated here so
    the intraday engine does not import the tuning module. None when
    n == 0. Recorded honestly in the scoreboard; per Nic (2026-11-05)
    the 95% belt is loosened, so it is NEVER a gate in Phase 1/2."""
    if not n:
        return None
    try:
        import math as _math
        p = wins / n
        denom = 1.0 + z * z / n
        center = (p + z * z / (2.0 * n)) / denom
        half = z * _math.sqrt(p * (1.0 - p) / n
                             + z * z / (4.0 * n * n)) / denom
        return max(0.0, center - half)
    except Exception:
        return None


def pattern_cell_key(e):
    """(pattern-or-cluster, direction, horizon) for a pattern ledger
    entry. The cluster key is the '+'-joined sorted pattern set."""
    names = e.get('patterns')
    if not names:
        names = [e.get('pattern')] if e.get('pattern') else ['?']
    return ('+'.join(sorted(names)),
            e.get('direction') or 'LONG',
            e.get('horizon') or '?')

def pattern_scoreboard(record, cumulative=None):
    """Per-pattern-cell scoreboard (spec §4 cells, §5 promotion bar,
    reported — never gated). Each row: pattern, direction, horizon,
    graded, wins, losses, expired-horizon closes, win rate, Wilson
    95% CI lower bound (percent), expectancy in $ per $1,000 paper
    (mean paper P&L), and max drawdown on a running $1,000 bankroll
    per cell (each graded outcome added in close order; the spec does
    not define the drawdown denominator, so this is the conservative
    display-only choice — Nic can redefine it). Drawdown is computed
    from the visible ledger only: cumulative rows carry no time
    series, so their drawdown is None and the row says so.
    Promotion flags (sample n >= 100, expectancy >= +$20) are reported
    as facts; promotion itself is Nic's call, never automatic."""
    cells = {}

    def bucket(key):
        return cells.setdefault(key, {'graded': 0, 'wins': 0, 'losses': 0,
                                      'expired': 0, 'paper_pnl_total': 0.0,
                                      'pnls': []})
    for e in record or []:
        if e.get('kind') not in PATTERN_KINDS:
            continue
        if e.get('status') not in ('won', 'lost', 'expired'):
            continue
        b = bucket(pattern_cell_key(e))
        b['graded'] += 1
        if e.get('status') == 'won':
            b['wins'] += 1
        elif e.get('status') == 'lost':
            b['losses'] += 1
        if e.get('pattern_expired'):
            b['expired'] += 1
        b['paper_pnl_total'] += e.get('paper_pnl') or 0
        b['pnls'].append((e.get('ts_closed') or '', e.get('paper_pnl') or 0))
    for key_str, c in (cumulative or {}).items():
        parts = key_str.split('|')
        if len(parts) != 3:
            continue
        b = bucket(tuple(parts))
        for f in ('graded', 'wins', 'losses', 'expired'):
            b[f] += c.get(f, 0)
        b['paper_pnl_total'] += c.get('paper_pnl_total', 0)
    rows = []
    for (pattern, direction, horizon), b in sorted(cells.items()):
        wl = b['wins'] + b['losses']
        lo = wilson_lower(b['wins'], wl)
        dd = None
        if b['pnls']:
            bankroll, peak, worst = 1000.0, 1000.0, 0.0
            for _, pnl in sorted(b['pnls']):
                bankroll += pnl
                peak = max(peak, bankroll)
                worst = max(worst, (peak - bankroll) / peak * 100
                            if peak > 0 else 0.0)
            dd = round(worst, 1)
        rows.append({
            'pattern': pattern, 'direction': direction, 'horizon': horizon,
            'graded': b['graded'], 'wins': b['wins'], 'losses': b['losses'],
            'expired': b['expired'],
            'win_rate': round(b['wins'] / wl * 100, 1) if wl else None,
            'wilson_lower_95': round(lo * 100, 1) if lo is not None else None,
            'expectancy_per_1000': round(b['paper_pnl_total'] / b['graded'], 2)
                                   if b['graded'] else None,
            'paper_pnl_total': round(b['paper_pnl_total'], 2),
            'max_drawdown_pct': dd,
            'drawdown_visible_only': True,
            'meets_sample_n100': b['graded'] >= 100,
            'meets_expectancy_20': (b['paper_pnl_total'] / b['graded'] >= 20
                                    if b['graded'] else False),
        })
    return rows


def proof_roll_pattern_cumulative(cumulative, dropped):
    """Fold closed pattern entries that are about to roll off the
    capped ledger into persistent per-pattern-cell counters (same
    shape as proof_roll_cumulative, keyed by pattern_cell_key). Open
    entries are never rolled."""
    out = {k: dict(v) for k, v in (cumulative or {}).items()}
    for e in dropped:
        if e.get('kind') not in PATTERN_KINDS:
            continue
        st = e.get('status')
        if st not in ('won', 'lost', 'expired'):
            continue
        key = '|'.join(pattern_cell_key(e))
        c = out.setdefault(key, {'graded': 0, 'wins': 0, 'losses': 0,
                                 'expired': 0, 'paper_pnl_total': 0.0})
        c['graded'] += 1
        c['wins' if st == 'won' else 'losses' if st == 'lost' else 'expired'] += 1
        if e.get('pattern_expired'):
            c['expired'] += 1
        c['paper_pnl_total'] = round(c['paper_pnl_total'] +
                                     (e.get('paper_pnl') or 0), 2)
    return out


def proof_drop_pattern_cells(cumulative):
    """Pattern-flood fix (Nic 2026-12-08): drop the 4-part kind cells
    for pattern kinds from a main cumulative store. Pattern outcomes
    live on in pattern_cumulative (3-part pattern cells), so no
    history is lost — the main cumulative (and the headline stats
    built on it) just stop carrying the pattern drag. Pure: returns
    a new dict, inputs untouched."""
    return {k: v for k, v in (cumulative or {}).items()
            if str(k).split('|')[0] not in PATTERN_KINDS}


def proof_split_pattern_ledger(prior_record, prior_pattern_record):
    """Pattern-flood fix (Nic 2026-12-08): split pattern-kind entries
    out of a prior main record into the pattern ledger. Returns
    (main_record, pattern_record, n_migrated). Pattern entries that
    rode in the main record before the split keep their full history
    (status, grades, post-exit windows) — they just grade in the
    pattern ledger from here on. Recency order is preserved in both
    lists (newest-first). Pure: inputs are never mutated."""
    migrated = [e for e in (prior_record or [])
                if (e or {}).get('kind') in PATTERN_KINDS]
    main_record = [e for e in (prior_record or [])
                   if (e or {}).get('kind') not in PATTERN_KINDS]
    pattern_record = migrated + list(prior_pattern_record or [])
    return main_record, pattern_record, len(migrated)


# --- Cycle research track, Phase 2 (shadow grading, spec §4) ---
# A cycle candidate is a fixed-horizon, cost-aware paper bet: entry =
# the asset's close on the observation day, direction per spec §1
# (cycle_feed.direction_for), two fixed horizons (24h and 7d). Same
# levels as the pattern track: WIN if +4.2% gross is touched before
# -2.1% adverse; LOSS if the adverse level hits first; EXPIRED grades
# at the horizon close (win iff the drift covers the 1.4% costs).
# Dollars ($1,000 paper): WIN -> +$28, LOSS -> -$35.
# Cells: variable x band x horizon x direction. One asset-day
# contributes one row per variable (seven rows per asset-day) — cells
# are never mixed across variables. Rows live in a SEPARATE cycle
# ledger (proof.cycle_record, cap 2000), not the 100-entry main
# ledger: 14 rows per asset-day would flood it and evict live calls.
# The separate ledger is graded by the same proof_grade machinery.
# Universe is bounded (BTC first, then this run's card assets, cap 20
# — see CYCLE_MAX_ASSETS): the full scanned universe at 14 rows/day
# would still flood even the separate ledger.
# Base rates (spec §4): every cell is graded against the all-days
# base rate for its horizon AND its variable's control band
# (FNG_N for fear bands, DOM_FLAT for dominance). Variables without
# a control band grade against the all-days base rate alone.
CYCLE_KINDS = ('cycle',)
CYCLE_HORIZONS_H = (24, 168)   # labels '24h' and '7d'
CYCLE_MAX_ASSETS = 20          # BTC + card assets per run (see above)
CYCLE_RECORD_CAP = 2000        # separate cycle ledger cap


def proof_cycle_candidates(cycle_state, assets, mkt_by_sym, name_by_sym,
                           now, regime_tag):
    """Ledger candidates for one day's cycle state. One candidate per
    (asset, variable, horizon): seven variables x two horizons per
    asset-day, minus the cells direction_for() rules out (DOM_UP on
    altcoins, DOM_DOWN on BTC, any variable whose band is "no data").
    The plan is the spec §4 fixed-level plan (+4.2% / -2.1%,
    +$28 / -$35) — _proof_pattern_plan, shared with the pattern
    track. Returns [candidates]."""
    cands = []
    if not cycle_state:
        return cands
    variables = (cycle_feed.VARIABLES if cycle_feed is not None
                 else ('halving', 'month', 'dom', 'fng', 'dow', 'dd'))
    for asset in (assets or []):
        mkt = (mkt_by_sym or {}).get(asset) or {}
        try:
            entry = float(mkt.get('price') or 0)
        except (TypeError, ValueError):
            entry = 0
        if not entry or entry <= 0:
            continue
        for variable in variables:
            band = (cycle_feed.state_band(cycle_state, variable)
                    if cycle_feed is not None else None)
            if band is None:
                continue
            direction = (cycle_feed.direction_for(variable, band, asset)
                         if cycle_feed is not None else None)
            if direction is None:
                continue
            for horizon_h in CYCLE_HORIZONS_H:
                label = '24h' if horizon_h == 24 else '7d'
                cand = _proof_candidate(
                    'cycle', asset,
                    (name_by_sym or {}).get(asset) or asset,
                    direction, _proof_pattern_plan(entry, direction),
                    now, horizon_h,
                    tags={'band': band, 'regime': regime_tag},
                    gate_src={},
                    extra={'variable': variable, 'horizon': label})
                if cand:
                    cands.append(cand)
    return cands


def proof_record_cycle(record, candidates, now):
    """Prepend fresh cycle rows to the cycle ledger (newest-first).
    Dedup: the same asset+variable+horizon is never re-recorded
    within 24h of a previous entry. Unlike proof_record_new there is
    NO open-block: spec §4 wants one row per asset-day per variable,
    so overlapping 7d windows are intended — a 7d row opened
    yesterday does not block today's 7d row for the same cell."""
    fresh = []
    for cand in candidates:
        if not cand:
            continue
        dup = False
        for e in record:
            if e.get('asset') != cand['asset'] or e.get('kind') != cand['kind']:
                continue
            if (e.get('variable') or '') != (cand.get('variable') or ''):
                continue
            if (e.get('horizon') or '') != (cand.get('horizon') or ''):
                continue
            opened = _iso_parse(e.get('ts_open') or '')
            if opened and (now - opened).total_seconds() < 24 * 3600:
                dup = True
                break
        if not dup:
            fresh.append(cand)
    record[:] = fresh + record
    return len(fresh)


def cycle_cell_key(e):
    """(variable, band, direction, horizon) for a cycle ledger entry."""
    return (e.get('variable') or '?', e.get('band') or 'na',
            e.get('direction') or 'LONG', e.get('horizon') or '?')


def cycle_scoreboard(record, cumulative=None):
    """Per-cycle-cell scoreboard (spec §4 cells, §5 promotion bar,
    reported — never gated). Each row: variable, band, direction,
    horizon, graded, wins, losses, expired-horizon closes, win rate,
    Wilson 95% CI lower bound (percent), expectancy in $ per $1,000
    paper (mean paper P&L), max drawdown on a running $1,000 bankroll
    per cell (visible ledger only — cumulative rows carry no time
    series, so their drawdown is None), the all-days base rate for
    the horizon, the control-band rate for the variable (None where
    the variable has no control band), and whether the cell beats
    each. Promotion flags (sample n >= 100, expectancy >= +$20) are
    reported as facts; promotion itself is Nic's call, never
    automatic. Per Nic (2026-11-05) the 95% belt is loosened: the
    Wilson lower bound is shown, never a gate. Halving rows carry the
    cross-asset disclosure (BTC itself contributes n<=4 per band)."""
    cells = {}

    def bucket(key):
        return cells.setdefault(key, {'graded': 0, 'wins': 0, 'losses': 0,
                                      'expired': 0, 'paper_pnl_total': 0.0,
                                      'pnls': []})
    for e in record or []:
        if e.get('kind') not in CYCLE_KINDS:
            continue
        if e.get('status') not in ('won', 'lost', 'expired'):
            continue
        b = bucket(cycle_cell_key(e))
        b['graded'] += 1
        if e.get('status') == 'won':
            b['wins'] += 1
        elif e.get('status') == 'lost':
            b['losses'] += 1
        if e.get('cycle_expired'):
            b['expired'] += 1
        b['paper_pnl_total'] += e.get('paper_pnl') or 0
        b['pnls'].append((e.get('ts_closed') or '', e.get('paper_pnl') or 0))
    for key_str, c in (cumulative or {}).items():
        parts = key_str.split('|')
        if len(parts) != 4:
            continue
        b = bucket(tuple(parts))
        for f in ('graded', 'wins', 'losses', 'expired'):
            b[f] += c.get(f, 0)
        b['paper_pnl_total'] += c.get('paper_pnl_total', 0)

    def _win_rate(wins, losses):
        wl = wins + losses
        return round(wins / wl * 100, 1) if wl else None

    # All-days base rate per horizon (all cycle cells at that horizon).
    base = {}
    for (variable, band, direction, horizon), b in cells.items():
        h = base.setdefault(horizon, {'wins': 0, 'losses': 0})
        h['wins'] += b['wins']
        h['losses'] += b['losses']
    base_rate = {h: _win_rate(v['wins'], v['losses'])
                 for h, v in base.items()}
    # Control-band rate per (variable, horizon).
    control = {}
    for (variable, band, direction, horizon), b in cells.items():
        ctrl = (cycle_feed.CONTROL_BANDS.get(variable)
                if cycle_feed is not None else None)
        if ctrl and band == ctrl:
            c = control.setdefault((variable, horizon),
                                   {'wins': 0, 'losses': 0})
            c['wins'] += b['wins']
            c['losses'] += b['losses']
    control_rate = {k: _win_rate(v['wins'], v['losses'])
                    for k, v in control.items()}

    rows = []
    for (variable, band, direction, horizon), b in sorted(cells.items()):
        wl = b['wins'] + b['losses']
        lo = wilson_lower(b['wins'], wl)
        dd = None
        if b['pnls']:
            bankroll, peak, worst = 1000.0, 1000.0, 0.0
            for _, pnl in sorted(b['pnls']):
                bankroll += pnl
                peak = max(peak, bankroll)
                worst = max(worst, (peak - bankroll) / peak * 100
                            if peak > 0 else 0.0)
            dd = round(worst, 1)
        wr = _win_rate(b['wins'], b['losses'])
        br = base_rate.get(horizon)
        cr = control_rate.get((variable, horizon))
        exp = (round(b['paper_pnl_total'] / b['graded'], 2)
               if b['graded'] else None)
        row = {
            'variable': variable, 'band': band, 'direction': direction,
            'horizon': horizon,
            'graded': b['graded'], 'wins': b['wins'],
            'losses': b['losses'], 'expired': b['expired'],
            'win_rate': wr,
            'wilson_lower_95': round(lo * 100, 1) if lo is not None else None,
            'expectancy_per_1000': exp,
            'paper_pnl_total': round(b['paper_pnl_total'], 2),
            'max_drawdown_pct': dd,
            'drawdown_visible_only': True,
            'base_rate': br,
            'control_rate': cr,
            'beats_base': (wr is not None and br is not None
                           and wr > br),
            'beats_control': (None if cr is None else
                              (wr is not None and wr > cr)),
            'meets_sample_n100': b['graded'] >= 100,
            'meets_expectancy_20': (exp is not None and exp >= 20),
        }
        if variable == 'halving':
            row['note'] = ('Cross-asset evidence only — BTC itself '
                           'contributes n≤4 per band; never "the halving '
                           'cycle works".')
            row['frequency_note'] = ('Slow accumulator — each band '
                                     'recurs once per 4-year cycle.')
        rows.append(row)
    return rows


def proof_roll_cycle_cumulative(cumulative, dropped):
    """Fold closed cycle entries that are about to roll off the capped
    cycle ledger into persistent per-cycle-cell counters (same shape
    as proof_roll_pattern_cumulative, keyed by cycle_cell_key). Open
    entries are never rolled."""
    out = {k: dict(v) for k, v in (cumulative or {}).items()}
    for e in dropped:
        if e.get('kind') not in CYCLE_KINDS:
            continue
        st = e.get('status')
        if st not in ('won', 'lost', 'expired'):
            continue
        key = '|'.join(cycle_cell_key(e))
        c = out.setdefault(key, {'graded': 0, 'wins': 0, 'losses': 0,
                                 'expired': 0, 'paper_pnl_total': 0.0})
        c['graded'] += 1
        c['wins' if st == 'won' else 'losses' if st == 'lost' else 'expired'] += 1
        if e.get('cycle_expired'):
            c['expired'] += 1
        c['paper_pnl_total'] = round(c['paper_pnl_total'] +
                                     (e.get('paper_pnl') or 0), 2)
    return out


# --- Manipulation research track, Phase 2 (shadow grading, spec §4) ---
# Three kinds, one separate ledger (proof.cmi_record, cap 2000) — the
# same shape as the cycle ledger, so the 100-entry main ledger is
# never flooded by research rows.
#   kind='cmi_regime': one candidate per asset-day per band, LONG in
#     CLEAN and CAUTION, horizons 24h + 7d. MANIP grades TWICE — as a
#     LONG cell and as a SHORT-bias cell (the video's contrarian
#     claim) — both reported, neither assumed.
#   kind='cmi_confluence': one candidate per SuperTrend flip with
#     CMI < 0.30, direction per the flip, horizons 6h + 24h. The
#     CMI > 0.50 exit trigger applies during the horizon: if CMI
#     crosses 0.50 before either level hits, the position closes at
#     that candle's close and grades as EXPIRED at that price
#     (cmi_exit=True). This tests the video's exit rule directly.
#     At a candle where a level AND the trigger both hit, the level
#     decides first (conservative: a target actually touched is a
#     win, not an exit-suggestion close).
#   kind='cmi_trap': SuperTrend flips with CMI >= 0.30, direction =
#     the flip direction, horizons 6h + 24h — the video claims these
#     reverse; the grading tests whether fading them or simply
#     avoiding them is the profitable response.
# Levels and dollars match the pattern/cycle tracks (+4.2% / -2.1%,
# +$28 / -$35 on $1,000 paper; EXPIRED grades at the horizon close,
# win iff the direction-signed drift covers the 1.4% costs).
# The exit trigger needs a CMI series, not just prices: main()
# builds cmi_by_sym = {asset: [[ts_ms, cmi], ...]} from the shared
# pattern_candles store (cmi_feed.cmi_series) and passes it to
# proof_grade. A missing series degrades to plain fixed-level
# grading (the trigger simply never fires) — fail-open, never an
# exception.
CMI_KINDS = ('cmi_regime', 'cmi_confluence', 'cmi_trap')
CMI_REGIME_HORIZONS_H = (24, 168)   # labels '24h' and '7d'
CMI_SIGNAL_HORIZONS_H = (6, 24)     # labels '6h' and '24h'
CMI_RECORD_CAP = 2000               # separate CMI ledger cap
CMI_EXIT_TRIGGER = 0.50             # spec §1b: CMI > 0.50 exit trigger

# Shadow universe expansion (Phase 1, 2026-11-05): the signal scan covers
# the top SIGNAL_UNIVERSE_N by market cap (live); ranks
# SHADOW_UNIVERSE_START..SHADOW_UNIVERSE_END are scanned the same way
# but SHADOW-graded only — they never join longs/shorts (no cards, no
# bar, no alerts, no pattern symbols). Promotion to the live universe
# is Nic's call, on the shadow scoreboard's evidence. Measured cost:
# ~0.53s per coin (CoinGecko market_chart, 199/200 ok, no throttling
# at ~2 calls/sec), so +300 coins is ~+160s on an hourly loop.
# MEASURED (2026-11-06 check run): the slice is 300 coins but the
# $100M floor in _scan_coin admits only ~67 of them — the floor binds
# at rank ~267 by market cap, so ranks 201-500 yield 62 charted coins
# (233 under the floor, 4 symbol collisions with live, 1 failed fetch).
# Extending the slice to 1,000 adds nothing at this floor (still 67).
# DECIDED (Nic, 2026-11-05): shadow floor lowered to $50M — at $50M
# the effective shadow universe is ~238 coins (measured in the
# expansion report). The LIVE floor stays $100M; only the shadow scan
# passes min_mcap=SHADOW_MCAP_FLOOR to _scan_coin.
#
# Phase 2 (Nic, 2026-11-11): the shadow tail widens to rank 10,000.
# The full 10,000 cannot be fetched every 30-min run inside the
# CoinGecko free tier (40 pages/run x 48 runs/day), so the tail
# ROTATES: SHADOW_TAIL_PAGES_PER_RUN fresh pages per run, 36 pages
# per pass, a full pass every ~9h (~2.6x/day). Each page's coins are
# scored fresh from that page's sparklines (zero extra calls beyond
# the page fetches). No market-cap floor at this depth — the $50M
# floor admits nothing past rank ~500 — so the guards are data
# quality instead (usable sparkline, price > 0, 24h volume > 0, not
# pegged/wrapped, not blocked). MEASURED (2026-11-11 live probe):
# rank 10,000 sits at ~$16k-18k market cap (page 40: min $16,404,
# median $17,209); 207/250 coins on the last page carry a usable
# sparkline and 145/250 have volume > 0. The effective floor (the
# smallest admitted mcap) is reported per run in shadow_tail_diag.
# Tail signals join the same shadow_signals list and the same top-5
# shadow ledger as the near shadow — the ledger, the scoreboard and
# the grading are unchanged; only the universe feeding them widens.
SIGNAL_UNIVERSE_N = 200             # live signal universe (top N by mcap)
SHADOW_UNIVERSE_START = 200         # shadow starts where live ends
SHADOW_UNIVERSE_END = 500           # shadow covers ranks 201-500
SHADOW_MCAP_FLOOR = 50_000_000      # shadow floor (Nic 2026-11-05);
                                    # live floor stays $100M
SHADOW_TAIL_END = 10000             # Phase 2: tail covers ranks 501-10,000
SHADOW_TAIL_FIRST_PAGE = 5          # CoinGecko markets pages, 250/page
SHADOW_TAIL_LAST_PAGE = 40          # page 40 = ranks 9,751-10,000
SHADOW_TAIL_PAGES_PER_RUN = 4       # fresh tail pages per 30-min run
SHADOW_TAIL_MIN_MCAP = 0            # no mcap floor at this depth;
                                    # data-quality guards instead
SHADOW_RECORD_CAP = 2000            # separate shadow ledger cap

# Stocks research track, Phase 1: separate stock ledger cap (same
# pattern as the shadow ledger — stock rows must not flood the
# 100-entry main ledger).
STOCK_RECORD_CAP = 2000

# Commodities research track, Phase 1 (Nic 2026-12-07, NinjaTrader
# build): separate commodity ledger cap — same pattern as the stock
# ledger. Commodity plans are 7-day swings and grade over a week, so
# they must not flood the 100-entry main ledger either; the 2,000 cap
# also leaves room for the later NinjaTrader-fed ledger to sit beside
# this Yahoo-fed one for a head-to-head comparison.
COMMODITY_RECORD_CAP = 2000

# Pattern research track, Phase 2 (Nic 2026-12-08, pattern-flood
# fix): separate pattern ledger cap — same pattern as the commodity
# ledger. Pattern calls fired every run and flooded the 100-entry
# main ledger (66 of 100 open entries on Dec 8), dragging the
# headline win rate / P&L with them; they grade in their own ledger
# now, and the main record holds only the kinds that produce alerts
# and decisions (signal, mover, setup/coil).
PATTERN_RECORD_CAP = 2000


# --- Shadow tail helpers (Phase 2, pure functions — no network) ---
_PEGGED_SYMBOLS = {'WBTC', 'WETH', 'STETH', 'WSTETH', 'RETH', 'CBETH',
                    'WEETH', 'XAUT', 'PAXG'}
_PEGGED_NAME_MARKERS = ('WRAPPED', 'STABLECOIN', 'STABLE COIN', 'TETHER',
                        'USD COIN', 'BINANCE USD', 'STAKED ETHER',
                        'STAKED ETH', 'LIQUID STAKED')


def is_pegged_or_wrapped(c):
    """True when a markets-payload coin is a stablecoin, pegged token
    or wrapped/staked derivative — cash or a peg, not a trade. Four
    checks: a known wrapped symbol, a peg/wrapped marker in the name,
    a USD marker in the symbol trading near $1 (a depeg wobble moves a
    stablecoin past the flat rule — APXUSD at $0.972, 2026-11-27), or
    the behavior rule (sits within 2% of $1.00 with a 7d range
    under 1% — a flat $1 coin cannot signal anyway, so the rule is
    nearly free). Pure function — no network."""
    sym = (c.get('symbol') or '').upper()
    if sym in _PEGGED_SYMBOLS:
        return True
    name = (c.get('name') or '').upper()
    if any(m in name for m in _PEGGED_NAME_MARKERS):
        return True
    price = c.get('current_price') or 0
    if 'USD' in sym and price and abs(price - 1.0) < 0.05:
        return True
    spark = [p for p in ((c.get('sparkline_in_7d') or {}).get('price') or [])
             if p]
    if price and abs(price - 1.0) / 1.0 < 0.02 and len(spark) >= 24:
        lo, hi = min(spark), max(spark)
        if lo > 0 and (hi - lo) / lo < 0.01:
            return True
    return False


def tail_coin_eligible(c, blocked):
    """Data-quality gate for a shadow-tail coin (ranks 501-10,000).
    No market-cap floor at this depth — instead: a symbol, not
    blocked, not pegged/wrapped, a positive price, and positive 24h
    volume (a coin nobody traded has no usable signal). Returns
    (eligible, reason); reason is None when eligible. Pure function."""
    sym = (c.get('symbol') or '').upper()
    if not sym or sym in blocked:
        return False, 'blocked'
    if is_pegged_or_wrapped(c):
        return False, 'pegged_wrapped'
    if not (c.get('current_price') or 0) > 0:
        return False, 'no_price'
    if not (c.get('total_volume') or 0) > 0:
        return False, 'no_volume'
    return True, None


def shadow_tail_pages(next_page, per_run=SHADOW_TAIL_PAGES_PER_RUN):
    """Rotating CoinGecko markets pages for the shadow tail (ranks
    501-10,000 = pages SHADOW_TAIL_FIRST_PAGE..SHADOW_TAIL_LAST_PAGE
    at 250/page). Returns (pages, new_next_page); wraps to the first
    tail page after the last. Pure function."""
    first, last = SHADOW_TAIL_FIRST_PAGE, SHADOW_TAIL_LAST_PAGE
    if not isinstance(next_page, int) or not (first <= next_page <= last):
        next_page = first
    pages, p = [], next_page
    for _ in range(per_run):
        pages.append(p)
        p = p + 1 if p < last else first
    return pages, p


def _proof_grade_cmi_confluence(e, charts_by_sym, cmi_by_sym, now,
                                opened, cur):
    """Grade one cmi_confluence entry: the spec §4 fixed levels plus
    the CMI > 0.50 exit trigger. Walks hourly closes since entry in
    time order; at each observation the win/adverse levels decide
    first, then the trigger (the latest CMI value at or before that
    observation). A trigger close grades as EXPIRED at that candle's
    close (win iff the direction-signed drift covers the 1.4%
    costs) with cmi_exit=True. Past the window (exit_by + 2h grace
    or the 7-day hard cap) with neither level nor trigger hit, the
    plain horizon-close rule applies. Returns (status, result_pct)
    or (None, None) to stay open. Never raises."""
    from datetime import timedelta
    try:
        entry = float(e['entry'])
        is_long = e.get('direction') != 'SHORT'
        if not entry or entry <= 0:
            return None, None
        win_px = entry * (1 + PATTERN_WIN_GROSS_PCT / 100) if is_long \
            else entry * (1 - PATTERN_WIN_GROSS_PCT / 100)
        adv_px = entry * (1 - PATTERN_ADVERSE_PCT / 100) if is_long \
            else entry * (1 + PATTERN_ADVERSE_PCT / 100)
        pts = []
        chart = charts_by_sym.get(e['asset'])
        if chart and opened:
            opened_ms = opened.timestamp() * 1000
            pts = [(ts, pr) for ts, pr in chart if ts >= opened_ms]
        series = list(pts)
        if cur:
            series.append((int(now.timestamp() * 1000), cur))
        cmi_pts = sorted((cmi_by_sym or {}).get(e['asset']) or [])
        cmi_at = {}
        for ts, px in series:
            # Latest CMI value at or before this observation.
            val = None
            for cts, cv in cmi_pts:
                if cts <= ts:
                    val = cv
                else:
                    break
            cmi_at[ts] = val
        for ts, p in series:
            if is_long:
                if p >= win_px:
                    return 'won', PATTERN_WIN_GROSS_PCT - PATTERN_COST_PCT
                if p <= adv_px:
                    return 'lost', -(PATTERN_ADVERSE_PCT + PATTERN_COST_PCT)
            else:
                if p <= win_px:
                    return 'won', PATTERN_WIN_GROSS_PCT - PATTERN_COST_PCT
                if p >= adv_px:
                    return 'lost', -(PATTERN_ADVERSE_PCT + PATTERN_COST_PCT)
            cmi = cmi_at.get(ts)
            if cmi is not None and cmi > CMI_EXIT_TRIGGER:
                drift = ((p - entry) / entry * 100) if is_long \
                    else ((entry - p) / entry * 100)
                result = round(drift - PATTERN_COST_PCT, 2)
                e['cmi_expired'] = True
                e['cmi_exit'] = True
                return ('won' if result >= 0 else 'lost'), result
        exit_by = _iso_parse(e.get('exit_by') or '')
        window_over = bool(exit_by and now > exit_by + timedelta(hours=2)) or \
            bool(opened and (now - opened).total_seconds() > 7 * 86400)
        if not window_over:
            return None, None
        last = series[-1][1] if series else (e.get('last_price') or entry)
        drift = ((last - entry) / entry * 100) if is_long \
            else ((entry - last) / entry * 100)
        result = round(drift - PATTERN_COST_PCT, 2)
        e['cmi_expired'] = True
        return ('won' if result >= 0 else 'lost'), result
    except Exception:
        return None, None


def _proof_grade_cmi_regime(e, charts_by_sym, now, opened, cur):
    """Grade one cmi_regime entry (24h/7d fixed levels). Hard cap 8
    days, like the cycle track — a 7d-horizon entry must survive
    until exit_by + 2h grace. Returns (status, result_pct) or
    (None, None). Never raises."""
    return _fixed_level_grade(e, charts_by_sym, now, opened, cur, 8,
                              'cmi_expired')


def _proof_grade_cmi_trap(e, charts_by_sym, now, opened, cur):
    """Grade one cmi_trap entry (6h/24h fixed levels, 7-day hard
    cap like the pattern track). Returns (status, result_pct) or
    (None, None). Never raises."""
    return _fixed_level_grade(e, charts_by_sym, now, opened, cur, 7,
                              'cmi_expired')


def proof_cmi_regime_candidates(cmi_map, assets, mkt_by_sym, name_by_sym,
                                now, regime_tag):
    """Ledger candidates for one run's CMI bands. One candidate per
    (asset, direction, horizon): LONG in CLEAN/CAUTION, and in MANIP
    BOTH a LONG row and a SHORT-bias row (same band, opposite
    directions — the 'cell' extra keeps their entry ids distinct).
    Horizons 24h + 7d (regime is a slow variable — spec §8 default).
    Returns [candidates]."""
    cands = []
    for asset in (assets or []):
        band = ((cmi_map or {}).get(asset) or {}).get('band')
        if band not in ('CLEAN', 'CAUTION', 'MANIP'):
            continue
        mkt = (mkt_by_sym or {}).get(asset) or {}
        try:
            entry = float(mkt.get('price') or 0)
        except (TypeError, ValueError):
            entry = 0
        if not entry or entry <= 0:
            continue
        directions = ('LONG',) if band != 'MANIP' else ('LONG', 'SHORT')
        for direction in directions:
            for horizon_h in CMI_REGIME_HORIZONS_H:
                label = '24h' if horizon_h == 24 else '7d'
                cand = _proof_candidate(
                    'cmi_regime', asset,
                    (name_by_sym or {}).get(asset) or asset,
                    direction, _proof_pattern_plan(entry, direction),
                    now, horizon_h,
                    tags={'band': band, 'regime': regime_tag},
                    gate_src={},
                    extra={'horizon': label,
                           'cell': f'{band}:{direction}'})
                if cand:
                    cands.append(cand)
    return cands


def proof_cmi_confluence_candidates(cmi_map, mkt_by_sym, name_by_sym,
                                    now, regime_tag):
    """Ledger candidates for one run's confluence flips (SuperTrend
    flip + CMI < 0.30 at the flip close). One candidate per (asset,
    horizon): 6h + 24h, direction per the flip. Returns [candidates]."""
    cands = []
    for asset, row in (cmi_map or {}).items():
        direction = (row or {}).get('confluence')
        if direction not in ('LONG', 'SHORT'):
            continue
        mkt = (mkt_by_sym or {}).get(asset) or {}
        try:
            entry = float(mkt.get('price') or 0)
        except (TypeError, ValueError):
            entry = 0
        if not entry or entry <= 0:
            continue
        band = (row or {}).get('band') or 'na'
        for horizon_h in CMI_SIGNAL_HORIZONS_H:
            cand = _proof_candidate(
                'cmi_confluence', asset,
                (name_by_sym or {}).get(asset) or asset,
                direction, _proof_pattern_plan(entry, direction),
                now, horizon_h,
                tags={'band': band, 'regime': regime_tag},
                gate_src={},
                extra={'horizon': f'{horizon_h}h',
                       'cell': 'confluence'})
            if cand:
                cands.append(cand)
    return cands


def proof_cmi_trap_candidates(cmi_map, mkt_by_sym, name_by_sym,
                              now, regime_tag):
    """Ledger candidates for one run's trap flips (SuperTrend flip
    with CMI >= 0.30). Direction = the flip direction, horizons
    6h + 24h. Returns [candidates]."""
    cands = []
    for asset, row in (cmi_map or {}).items():
        if not (row or {}).get('trap'):
            continue
        direction = 'LONG' if (row or {}).get('supertrend') == 'bullish' \
            else 'SHORT'
        mkt = (mkt_by_sym or {}).get(asset) or {}
        try:
            entry = float(mkt.get('price') or 0)
        except (TypeError, ValueError):
            entry = 0
        if not entry or entry <= 0:
            continue
        band = (row or {}).get('band') or 'na'
        for horizon_h in CMI_SIGNAL_HORIZONS_H:
            cand = _proof_candidate(
                'cmi_trap', asset,
                (name_by_sym or {}).get(asset) or asset,
                direction, _proof_pattern_plan(entry, direction),
                now, horizon_h,
                tags={'band': band, 'regime': regime_tag},
                gate_src={},
                extra={'horizon': f'{horizon_h}h', 'cell': 'trap'})
            if cand:
                cands.append(cand)
    return cands


def proof_record_cmi(record, candidates, now):
    """Prepend fresh CMI rows to the CMI ledger (newest-first).
    Dedup: the same asset+kind+cell+horizon is never re-recorded
    within 24h of a previous entry. Like the cycle ledger there is
    NO open-block: one row per asset-day is intended, so overlapping
    7d windows do not block each other."""
    fresh = []
    for cand in candidates:
        if not cand:
            continue
        dup = False
        for e in record:
            if e.get('asset') != cand['asset'] or e.get('kind') != cand['kind']:
                continue
            if (e.get('cell') or '') != (cand.get('cell') or ''):
                continue
            if (e.get('horizon') or '') != (cand.get('horizon') or ''):
                continue
            opened = _iso_parse(e.get('ts_open') or '')
            if opened and (now - opened).total_seconds() < 24 * 3600:
                dup = True
                break
        if not dup:
            fresh.append(cand)
    record[:] = fresh + record
    return len(fresh)


def cmi_cell_key(e):
    """(kind, band, direction, horizon) for a CMI ledger entry."""
    return (e.get('kind') or '?', e.get('band') or 'na',
            e.get('direction') or 'LONG', e.get('horizon') or '?')


def cmi_scoreboard(record, cumulative=None):
    """Per-CMI-cell scoreboard (spec §4 cells, §5 promotion bar,
    reported — never gated). Each row: kind, band, direction,
    horizon, graded, wins, losses, expired-horizon closes (of which
    cmi_exits closed by the CMI > 0.50 trigger), win rate, Wilson
    95% CI lower bound (percent), expectancy in $ per $1,000 paper
    (mean paper P&L), max drawdown on a running $1,000 bankroll per
    cell (visible ledger only), occurrences per week + the
    insufficient-frequency flag (spec §4: a band averaging < 1
    occurrence/week — judged only once a cell spans >= 14 days, so
    a young cell reads None, not a false flag). Promotion flags
    (sample n >= 100, expectancy >= +$20) are reported as facts;
    promotion itself is Nic's call, never automatic. Per Nic
    (2026-11-05) the 95% belt is loosened: the Wilson lower bound
    is shown, never a gate."""
    cells = {}

    def bucket(key):
        return cells.setdefault(key, {'graded': 0, 'wins': 0, 'losses': 0,
                                      'expired': 0, 'cmi_exits': 0,
                                      'paper_pnl_total': 0.0, 'pnls': [],
                                      'opened': []})
    for e in record or []:
        if e.get('kind') not in CMI_KINDS:
            continue
        if e.get('status') not in ('won', 'lost', 'expired'):
            continue
        b = bucket(cmi_cell_key(e))
        b['graded'] += 1
        if e.get('status') == 'won':
            b['wins'] += 1
        elif e.get('status') == 'lost':
            b['losses'] += 1
        if e.get('cmi_expired'):
            b['expired'] += 1
        if e.get('cmi_exit'):
            b['cmi_exits'] += 1
        b['paper_pnl_total'] += e.get('paper_pnl') or 0
        b['pnls'].append((e.get('ts_closed') or '', e.get('paper_pnl') or 0))
        opened = _iso_parse(e.get('ts_open') or '')
        if opened:
            b['opened'].append(opened)
    for key_str, c in (cumulative or {}).items():
        parts = key_str.split('|')
        if len(parts) != 4:
            continue
        b = bucket(tuple(parts))
        for f in ('graded', 'wins', 'losses', 'expired', 'cmi_exits'):
            b[f] += c.get(f, 0)
        b['paper_pnl_total'] += c.get('paper_pnl_total', 0)
    rows = []
    for (kind, band, direction, horizon), b in sorted(cells.items()):
        wl = b['wins'] + b['losses']
        lo = wilson_lower(b['wins'], wl)
        dd = None
        if b['pnls']:
            bankroll, peak, worst = 1000.0, 1000.0, 0.0
            for _, pnl in sorted(b['pnls']):
                bankroll += pnl
                peak = max(peak, bankroll)
                worst = max(worst, (peak - bankroll) / peak * 100
                            if peak > 0 else 0.0)
            dd = round(worst, 1)
        freq = None
        insufficient = None
        if len(b['opened']) >= 2:
            span_days = (max(b['opened']) - min(b['opened'])) \
                .total_seconds() / 86400
            if span_days >= 14:
                freq = round(b['graded'] / (span_days / 7), 2)
                insufficient = freq < 1.0
        exp = (round(b['paper_pnl_total'] / b['graded'], 2)
               if b['graded'] else None)
        rows.append({
            'kind': kind, 'band': band, 'direction': direction,
            'horizon': horizon,
            'graded': b['graded'], 'wins': b['wins'],
            'losses': b['losses'], 'expired': b['expired'],
            'cmi_exits': b['cmi_exits'],
            'win_rate': round(b['wins'] / wl * 100, 1) if wl else None,
            'wilson_lower_95': round(lo * 100, 1) if lo is not None else None,
            'expectancy_per_1000': exp,
            'paper_pnl_total': round(b['paper_pnl_total'], 2),
            'max_drawdown_pct': dd,
            'drawdown_visible_only': True,
            'occurrences_per_week': freq,
            'insufficient_frequency': insufficient,
            'meets_sample_n100': b['graded'] >= 100,
            'meets_expectancy_20': (exp is not None and exp >= 20),
        })
    return rows


def proof_roll_cmi_cumulative(cumulative, dropped):
    """Fold closed CMI entries that are about to roll off the capped
    CMI ledger into persistent per-CMI-cell counters (same shape as
    proof_roll_pattern_cumulative, keyed by cmi_cell_key). Open
    entries are never rolled."""
    out = {k: dict(v) for k, v in (cumulative or {}).items()}
    for e in dropped:
        if e.get('kind') not in CMI_KINDS:
            continue
        st = e.get('status')
        if st not in ('won', 'lost', 'expired'):
            continue
        key = '|'.join(cmi_cell_key(e))
        c = out.setdefault(key, {'graded': 0, 'wins': 0, 'losses': 0,
                                 'expired': 0, 'cmi_exits': 0,
                                 'paper_pnl_total': 0.0})
        c['graded'] += 1
        c['wins' if st == 'won' else 'losses' if st == 'lost' else 'expired'] += 1
        if e.get('cmi_expired'):
            c['expired'] += 1
        if e.get('cmi_exit'):
            c['cmi_exits'] += 1
        c['paper_pnl_total'] = round(c['paper_pnl_total'] +
                                     (e.get('paper_pnl') or 0), 2)
    return out


# --- Psychology track, Phase 1 (shadow grading, Nic 2026-12-12) ---
# kind='psych_scare': when the Scare Score confirms >= 3 of the 4
# stages (fear headline -> panic -> accumulation -> relief), one
# LONG BTC candidate per horizon (24h + 7d) joins its own ledger
# (proof.psych_record, cap 2000 — same shape as the CMI ledger, so
# the 100-entry main ledger is never flooded). Fixed levels match
# the pattern/cycle/CMI tracks (+4.2% / -2.1%, +$28 / -$35 on
# $1,000 paper; EXPIRED grades at the horizon close). Display-only:
# no gate, no alert, no confidence input. Calibration rule applies:
# scare calls must hit at their stated rate over >= 30 graded calls
# before any gate influence is even proposed to Nic.
PSYCH_KINDS = ('psych_scare', 'hl_coil', 'finra_squeeze', 'coil_charge',
               'playbook_trap', 'raw_chase', 'mover_fakeout',
               'mover_shadow', 'mover_retest', 'mover_chase',
               'signal_confirmed', 'signal_raw', 'coil_timing')
PSYCH_HORIZONS_H = (24, 168)    # labels '24h' and '7d'
PSYCH_RECORD_CAP = 2000         # separate psych ledger cap
PSYCH_MIN_SCORE = 3             # stages confirmed to record a call


def _proof_grade_psych(e, charts_by_sym, now, opened, cur):
    """Grade one psych_scare entry (24h/7d fixed levels, 8-day hard
    cap like cmi_regime). Returns (status, result_pct) or
    (None, None). Never raises."""
    return _fixed_level_grade(e, charts_by_sym, now, opened, cur, 8,
                              'psych_expired')


def proof_psych_candidates(snapshot, mkt_by_sym, name_by_sym, now,
                           regime_tag):
    """Ledger candidates for one run's Scare Score. Below
    PSYCH_MIN_SCORE stages: no call — the pattern is not confirmed
    and the book does not grade maybes. LONG BTC only in v1 (the
    accumulation leg is BTC ETF dollars; ETH joins when a keyless
    ETH flow source exists). One row per horizon; the band carries
    the score ('scare3'/'scare4') so the scoreboard can tell a
    3-stage call from a 4-stage one."""
    cands = []
    score = (snapshot or {}).get('scare_score') or 0
    if score < PSYCH_MIN_SCORE:
        return cands
    mkt = (mkt_by_sym or {}).get('BTC') or {}
    try:
        entry = float(mkt.get('price') or 0)
    except (TypeError, ValueError):
        entry = 0
    if not entry or entry <= 0:
        return cands
    for horizon_h in PSYCH_HORIZONS_H:
        label = '24h' if horizon_h == 24 else '7d'
        cand = _proof_candidate(
            'psych_scare', 'BTC',
            (name_by_sym or {}).get('BTC') or 'BTC',
            'LONG', _proof_pattern_plan(entry, 'LONG'),
            now, horizon_h,
            tags={'band': f'scare{score}', 'regime': regime_tag},
            gate_src={},
            extra={'horizon': label, 'cell': f'scare{score}:LONG',
                   'scare_score': score,
                   'stages': (snapshot or {}).get('stages')})
        if cand:
            cands.append(cand)
    return cands


def proof_positioning_candidates(coils, hl_map, stock_items,
                                 finra_rows, name_by_sym, now,
                                 regime_tag):
    """Shadow candidates from the positioning legs (display-only,
    sealed at creation, graded in the psych ledger's own cells —
    never a BUY input). HL: a coil whose perp funding is extreme
    grades LONG (shorts crowded) or SHORT (longs crowded), 24h+7d.
    FINRA: a scanned stock whose short-VOLUME ratio says squeeze
    fuel grades LONG, 24h+7d (volume is not interest — the band
    name says fuel, not position)."""
    cands = []
    if positioning_feed is None:
        return cands
    for co in coils or []:
        sym = (co.get('asset') or '').upper()
        row = (hl_map or {}).get(sym)
        direction, band = positioning_feed.hl_shadow_signal(row)
        if not direction:
            continue
        try:
            entry = float(co.get('price') or 0)
        except (TypeError, ValueError):
            entry = 0
        if not entry or entry <= 0:
            continue
        for horizon_h in PSYCH_HORIZONS_H:
            label = '24h' if horizon_h == 24 else '7d'
            cand = _proof_candidate(
                'hl_coil', sym,
                (name_by_sym or {}).get(sym) or co.get('name') or sym,
                direction, _proof_pattern_plan(entry, direction),
                now, horizon_h,
                tags={'band': band, 'regime': regime_tag},
                gate_src={},
                extra={'horizon': label,
                       'cell': f'{band}:{direction}',
                       'hl': row,
                       'balance_score': co.get('balance_score')})
            if cand:
                cands.append(cand)
    for it in stock_items or []:
        sym = (it.get('asset') or '').upper()
        row = (finra_rows or {}).get(sym)
        direction, band = positioning_feed.finra_shadow_signal(row)
        if not direction:
            continue
        entry = ((it.get('thesis') or {}).get('entry')
                 or it.get('price'))
        try:
            entry = float(entry or 0)
        except (TypeError, ValueError):
            entry = 0
        if not entry or entry <= 0:
            continue
        for horizon_h in PSYCH_HORIZONS_H:
            label = '24h' if horizon_h == 24 else '7d'
            cand = _proof_candidate(
                'finra_squeeze', sym, it.get('name') or sym,
                direction, _proof_pattern_plan(entry, direction),
                now, horizon_h,
                tags={'band': band, 'regime': 'unknown'},
                gate_src={},
                extra={'horizon': label,
                       'cell': f'{band}:{direction}',
                       'finra': row})
            if cand:
                cands.append(cand)
    return cands


def proof_coil_charge_candidates(coils, name_by_sym, now, regime_tag):
    """Shadow candidates grading Coil Charge itself (display-only,
    sealed, psych ledger): each coil LONG at fixed levels, 24h+7d,
    band by charge tier. Grading answers days-to-break (won) vs
    fake-out (lost) vs still coiled (expired flag) per tier — the
    honest lane: coils predict timing, not size. Never a BUY input
    until >= 30 graded per tier prove calibration."""
    cands = []
    for co in coils or []:
        charge = co.get('coil_charge') or {}
        score = charge.get('score')
        if score is None:
            continue
        try:
            entry = float(co.get('price') or 0)
        except (TypeError, ValueError):
            entry = 0
        if not entry or entry <= 0:
            continue
        tier = ('charge75+' if score >= 75 else
                'charge50-74' if score >= 50 else 'charge<50')
        sym = (co.get('asset') or '').upper()
        for horizon_h in PSYCH_HORIZONS_H:
            label = '24h' if horizon_h == 24 else '7d'
            cand = _proof_candidate(
                'coil_charge', sym,
                (name_by_sym or {}).get(sym) or co.get('name') or sym,
                'LONG', _proof_pattern_plan(entry, 'LONG'),
                now, horizon_h,
                tags={'band': tier, 'regime': regime_tag},
                gate_src={'tradable': co.get('tradable')},
                extra={'horizon': label, 'cell': f'{tier}:LONG',
                       'coil_charge': charge,
                       'balance_score': co.get('balance_score')})
            if cand:
                cands.append(cand)
    return cands


def proof_coil_timing_candidates(coils, name_by_sym, now, regime_tag):
    """Paired sealed horizon variants (Dec 12 timing fix): same
    coil, same fixed +4.2/-2.1 levels, 24h vs 72h vs 7d rows in
    the psych ledger. Days-to-break stamps at grading. Best
    horizon picked by proof (>=30 decisive + positive paper),
    never by opinion. Shadow only — never a BUY input."""
    cands = []
    if coil_timing is None:
        return cands
    for co in coils or []:
        charge = co.get('coil_charge') or {}
        try:
            entry = float(co.get('price') or 0)
        except (TypeError, ValueError):
            entry = 0
        if not entry or entry <= 0:
            continue
        tier = coil_timing.charge_tier(charge.get('score'))
        sym = (co.get('asset') or '').upper()
        for horizon_h in coil_timing.VARIANTS_H:
            label = coil_timing.VARIANT_LABELS[horizon_h]
            cand = _proof_candidate(
                'coil_timing', sym,
                (name_by_sym or {}).get(sym) or co.get('name') or sym,
                'LONG', _proof_pattern_plan(entry, 'LONG'),
                now, horizon_h,
                tags={'band': tier, 'regime': regime_tag},
                gate_src={'tradable': co.get('tradable')},
                extra={'horizon': label, 'cell': f'{tier}:LONG',
                       'coil_charge': charge,
                       'balance_score': co.get('balance_score')})
            if cand:
                cands.append(cand)
    return cands


def proof_playbook_candidates(items, name_by_sym, now, regime_tag):
    """Shadow-grade the Crowd Cup playbook vs raw chasing (sealed,
    psych ledger, display-only, never a BUY input). Paired rows per
    setup: 'playbook_trap' enters at the trap trigger (coil edge,
    wait for price) with the plan's own levels; 'raw_chase' enters
    at spot now (middle of the range) with the same % target/stop.
    Same asset, same run, same horizon (24h) — the only difference
    is trap discipline vs chasing. Fixed-level grading applies;
    >= 30 graded pairs before any gate influence is proposed."""
    cands = []
    for it in items or []:
        plan = (it or {}).get('plan') or {}
        pb = plan.get('playbook') or {}
        sym = ((it or {}).get('asset') or '').upper()
        try:
            spot = float(it.get('price') or 0)
            trap = float(pb.get('trap_trigger') or plan.get('entry') or 0)
            tp = float(plan.get('take_profit') or 0)
            sl = float(plan.get('stop_loss') or 0)
        except (TypeError, ValueError):
            continue
        if not (sym and spot > 0 and trap > 0 and tp > trap > sl > 0):
            continue
        # Only grade where trap vs spot actually differ (>0.3%):
        # identical entries teach nothing.
        if abs(trap - spot) / spot < 0.003:
            continue
        tp_pct = (tp - trap) / trap
        sl_pct = (trap - sl) / trap
        rows = (
            ('playbook_trap', trap, tp, sl, 'trap'),
            ('raw_chase', spot, spot * (1 + tp_pct),
             spot * (1 - sl_pct), 'chase'),
        )
        for kind, entry, r_tp, r_sl, band in rows:
            cand = _proof_candidate(
                kind, sym,
                (name_by_sym or {}).get(sym) or it.get('name') or sym,
                'LONG',
                {'entry': entry, 'take_profit': r_tp,
                 'stop_loss': r_sl,
                 'runner_target': pb.get('runner_target'),
                 'trail_gap_pct': pb.get('trail_gap_pct'),
                 'take_profit_pct': 50},
                now, 24,
                tags={'band': band, 'regime': regime_tag},
                gate_src={'tradable': it.get('tradable')},
                extra={'horizon': '24h', 'cell': f'{band}:LONG',
                       'playbook': pb if kind == 'playbook_trap'
                       else None,
                       'spot_at_call': spot})
            if cand:
                cands.append(cand)
    return cands


def proof_mover_gate_candidates(movers, name_by_sym, now, regime_tag):
    """Sealed shadow for movers (Dec 12 fix-movers): movers NEVER
    alert BUY directly. Paired grading per mover in universe
    (plan+tradable+24h>=15, pullback 1h may be down):
      'mover_chase'  — enter at live/plan levels now (the old way,
                       29% wins); graded 24h on plan levels.
      'mover_retest' — ONLY when pullback retest holds coil
                       edge/support + fresh price + playbook trap
                       levels (mover_gate.retest_verdict); graded
                       24h on trap levels.
      'mover_fakeout'— fresh recheck failed / support broken; graded
                       lost at live drift (PONS case), no chase row.
    Same asset/run/horizon pairs teach retest vs chase honestly.
    Display/shadow only, never a BUY input; promotion needs 30+
    decisive retests beating chase + Nic approval."""
    cands = []
    for m in movers or []:
        gate = (m or {}).get('mover_gate') or {}
        if not (gate.get('in_universe') or gate.get('would_be_buy')):
            continue
        if gate.get('alert'):
            continue  # movers never alert; guard against regressions
        plan = m.get('plan') or {}
        sym = (m.get('asset') or '').upper()
        name = (name_by_sym or {}).get(sym) or m.get('name') or sym
        gate_src = {'tradable': m.get('tradable'),
                    'chg_1h': m.get('chg_1h'), 'chg_24h': m.get('chg_24h')}
        if gate.get('fake_out'):
            cand = _proof_candidate(
                'mover_fakeout', sym, name, 'LONG', plan, now, 24,
                tags={'band': 'fakeout', 'regime': regime_tag},
                gate_src=gate_src,
                extra={'horizon': '24h', 'cell': 'fakeout:LONG',
                       'mover_gate': gate,
                       'live_price': gate.get('live_price')})
            if not cand:
                continue
            live, entry = gate.get('live_price'), cand['entry']
            result = round((live - entry) / entry * 100, 2) if live else \
                -cand['max_loss_pct']
            cand.update(status='lost', result_pct=result,
                        paper_pnl=round(result * PAPER_USD / 100, 2),
                        ts_closed=now.isoformat(), last_price=live or entry,
                        fake_out=True)
            cands.append(cand)
            continue
        chase = _proof_candidate(
            'mover_chase', sym, name, 'LONG', plan, now, 24,
            tags={'band': 'chase', 'regime': regime_tag},
            gate_src=gate_src,
            extra={'horizon': '24h', 'cell': 'chase:LONG',
                   'mover_gate': gate,
                   'live_price': gate.get('live_price')})
        if chase:
            cands.append(chase)
        if gate.get('retest_candidate') and gate.get('retest_plan'):
            retest = _proof_candidate(
                'mover_retest', sym, name, 'LONG',
                gate['retest_plan'], now, 24,
                tags={'band': 'retest', 'regime': regime_tag},
                gate_src=gate_src,
                extra={'horizon': '24h', 'cell': 'retest:LONG',
                       'mover_gate': gate,
                       'live_price': gate.get('live_price'),
                       'support': gate.get('support')})
            if retest:
                cands.append(retest)
    return cands

def proof_signal_gate_candidates(signals, psych_snapshot, hl_map,
                                 calibration, name_by_sym, now,
                                 regime_tag):
    """Sealed shadow grading confirmed vs raw signals (Dec 12 fix):
    every top signal grades as 'signal_raw'; the coil +
    psychology/positioning-confirmed subset ALSO grades as
    'signal_confirmed' (same thesis levels, +2h horizon). A signal
    only COUNTS when calibration bucket actual >= 60% over >= 30
    decisive (signal_gate) — until then counts=False on every row.
    Stamps each signal's signal_gate verdict in place. Shadow only,
    never a BUY input, never an alert."""
    cands = []
    if signal_gate is None:
        return cands
    for s in signals or []:
        sym = ((s or {}).get('asset') or '').upper()
        if not sym:
            continue
        pos_dir = pos_band = None
        if positioning_feed is not None:
            pos_dir, pos_band = positioning_feed.hl_shadow_signal(
                (hl_map or {}).get(sym))
        verdict = signal_gate.evaluate(
            s, psych=psych_snapshot, pos_direction=pos_dir,
            pos_band=pos_band, calibration=calibration)
        s['signal_gate'] = verdict
        kinds = [('signal_raw', 'raw')]
        if verdict['confirmed']:
            kinds.append(('signal_confirmed', 'confirmed'))
        for kind, band in kinds:
            cand = _proof_candidate(
                kind, sym, (name_by_sym or {}).get(sym) or s.get('name'),
                s.get('direction'), s.get('thesis'), now, 2,
                tags={'band': band, 'regime': regime_tag},
                gate_src={'confidence': s.get('confidence'),
                          'tradable': s.get('tradable'),
                          'news_flag': s.get('news_flag')},
                extra={'horizon': '2h',
                       'cell': f"{band}:{s.get('direction') or 'LONG'}",
                       'signal_gate': verdict,
                       'counts': verdict['counts'],
                       'balance_score': s.get('balance_score'),
                       'coiled': s.get('coiled')})
            if cand:
                cands.append(cand)
    return cands


def psych_cell_key(e):
    """(kind, band, direction, horizon) for a psych ledger entry."""
    return (e.get('kind') or '?', e.get('band') or 'na',
            e.get('direction') or 'LONG', e.get('horizon') or '?')


def psych_scoreboard(record, cumulative=None):
    """Per-cell psych scoreboard (same reporting shape as the CMI
    scoreboard, minus CMI exits): graded, wins, losses, expired,
    win rate, Wilson 95% lower bound, expectancy $ per $1,000
    paper. Reported — never gated. The >= 30 graded calibration
    bar is shown as a fact (meets_calibration_n30)."""
    cells = {}

    def bucket(key):
        return cells.setdefault(key, {'graded': 0, 'wins': 0,
                                      'losses': 0, 'expired': 0,
                                      'paper_pnl_total': 0.0})
    for e in record or []:
        if e.get('kind') not in PSYCH_KINDS:
            continue
        if e.get('status') not in ('won', 'lost', 'expired'):
            continue
        b = bucket(psych_cell_key(e))
        b['graded'] += 1
        if e.get('status') == 'won':
            b['wins'] += 1
        elif e.get('status') == 'lost':
            b['losses'] += 1
        if e.get('psych_expired'):
            b['expired'] += 1
        b['paper_pnl_total'] += e.get('paper_pnl') or 0
    for key_str, c in (cumulative or {}).items():
        parts = key_str.split('|')
        if len(parts) != 4:
            continue
        b = bucket(tuple(parts))
        for f in ('graded', 'wins', 'losses', 'expired'):
            b[f] += c.get(f, 0)
        b['paper_pnl_total'] += c.get('paper_pnl_total', 0)
    rows = []
    for (kind, band, direction, horizon), b in sorted(cells.items()):
        wl = b['wins'] + b['losses']
        lo = wilson_lower(b['wins'], wl)
        rows.append({
            'kind': kind, 'band': band, 'direction': direction,
            'horizon': horizon,
            'graded': b['graded'], 'wins': b['wins'],
            'losses': b['losses'], 'expired': b['expired'],
            'win_rate': round(b['wins'] / wl * 100, 1) if wl else None,
            'wilson_lower_95': (round(lo * 100, 1)
                                if lo is not None else None),
            'expectancy_per_1000': (
                round(b['paper_pnl_total'] / b['graded'], 2)
                if b['graded'] else None),
            'paper_pnl_total': round(b['paper_pnl_total'], 2),
            'meets_calibration_n30': b['graded'] >= 30,
        })
    return rows


def proof_roll_psych_cumulative(cumulative, dropped):
    """Fold closed psych entries rolling off the capped ledger into
    persistent per-cell counters (same shape as
    proof_roll_cmi_cumulative). Open entries are never rolled."""
    out = {k: dict(v) for k, v in (cumulative or {}).items()}
    for e in dropped:
        if e.get('kind') not in PSYCH_KINDS:
            continue
        st = e.get('status')
        if st not in ('won', 'lost', 'expired'):
            continue
        key = '|'.join(psych_cell_key(e))
        c = out.setdefault(key, {'graded': 0, 'wins': 0, 'losses': 0,
                                 'expired': 0, 'paper_pnl_total': 0.0})
        c['graded'] += 1
        c['wins' if st == 'won' else 'losses' if st == 'lost'
          else 'expired'] += 1
        if e.get('psych_expired'):
            c['expired'] += 1
        c['paper_pnl_total'] = round(c['paper_pnl_total'] +
                                     (e.get('paper_pnl') or 0), 2)
    return out


def proof_grade(record, mkt_by_sym, charts_by_sym, now,
                cmi_by_sym=None):
    """Grade every open ledger entry against fresh market data.
    mkt_by_sym: {sym: {'price', 'high_24h', 'low_24h'}} from the markets
    payload; charts_by_sym: {sym: [[ts_ms, price], ...]} hourly points —
    main() tops this up so every open call's asset is covered.
    cmi_by_sym: {sym: [[ts_ms, cmi], ...]} — the CMI series the
    confluence exit-trigger grader walks (main() builds it from the
    shared pattern_candles store; None degrades confluence rows to
    plain fixed-level grading, trigger never fires)."""
    from datetime import timedelta
    for e in record:
        if e.get('status') != 'open':
            continue
        sym = e['asset']
        is_long = e.get('direction') != 'SHORT'
        tp, sl, entry = e['take_profit'], e['stop_loss'], e['entry']
        opened = _iso_parse(e.get('ts_open') or '')
        mkt = mkt_by_sym.get(sym) or {}
        cur = mkt.get('price')
        if cur:
            e['last_price'] = cur
        if e.get('kind') in PATTERN_KINDS:
            # Pattern entries grade on the spec §4 fixed levels, not the
            # plain since-entry path — see _proof_grade_pattern.
            p_status, p_result = _proof_grade_pattern(
                e, charts_by_sym, now, opened, cur)
            if p_status:
                e['status'] = p_status
                e['result_pct'] = round(p_result, 2)
                e['paper_pnl'] = round(p_result * PAPER_USD / 100, 2)
                e['ts_closed'] = now.isoformat()
            continue
        if e.get('kind') in CYCLE_KINDS:
            # Cycle entries grade on the spec §4 fixed levels, not the
            # plain since-entry path — see _proof_grade_cycle.
            c_status, c_result = _proof_grade_cycle(
                e, charts_by_sym, now, opened, cur)
            if c_status:
                e['status'] = c_status
                e['result_pct'] = round(c_result, 2)
                e['paper_pnl'] = round(c_result * PAPER_USD / 100, 2)
                e['ts_closed'] = now.isoformat()
            continue
        if e.get('kind') in CMI_KINDS:
            # CMI entries grade on the spec §4 fixed levels, not the
            # plain since-entry path. Confluence rows additionally
            # walk the CMI > 0.50 exit trigger — see
            # _proof_grade_cmi_confluence.
            if e.get('kind') == 'cmi_confluence':
                m_status, m_result = _proof_grade_cmi_confluence(
                    e, charts_by_sym, cmi_by_sym or {}, now, opened, cur)
            elif e.get('kind') == 'cmi_regime':
                m_status, m_result = _proof_grade_cmi_regime(
                    e, charts_by_sym, now, opened, cur)
            else:
                m_status, m_result = _proof_grade_cmi_trap(
                    e, charts_by_sym, now, opened, cur)
            if m_status:
                e['status'] = m_status
                e['result_pct'] = round(m_result, 2)
                e['paper_pnl'] = round(m_result * PAPER_USD / 100, 2)
                e['ts_closed'] = now.isoformat()
            continue
        if e.get('kind') in ('mover_retest', 'mover_chase') \
                and mover_gate is not None:
            # Retest vs chase grade on their OWN levels (trap vs
            # plan), first touch — not fixed psych levels.
            from datetime import timedelta as _td
            _pts = [pr for ts, pr in (charts_by_sym.get(sym) or [])
                    if opened and ts >= opened.timestamp() * 1000]
            if cur:
                _pts.append(cur)
            _exit = _iso_parse(e.get('exit_by') or '')
            _over = bool(_exit and now > _exit + _td(hours=2))
            m_status, m_result = mover_gate.grade_levels(
                e.get('entry'), e.get('take_profit'),
                e.get('stop_loss'), _pts, window_over=_over)
            if m_status:
                e['status'] = m_status
                e['result_pct'] = round(m_result, 2)
                e['paper_pnl'] = round(m_result * PAPER_USD / 100, 2)
                e['ts_closed'] = now.isoformat()
                if m_status == 'expired':
                    e['psych_expired'] = True
            continue
        if e.get('kind') in PSYCH_KINDS:
            # Psych entries grade on the fixed levels, not the plain
            # since-entry path — see _proof_grade_psych.
            y_status, y_result = _proof_grade_psych(
                e, charts_by_sym, now, opened, cur)
            if y_status and e.get('kind') in ('coil_charge',
                                              'coil_timing') \
                    and coil_gate is not None:
                _pts = [(ts, pr) for ts, pr in
                        (charts_by_sym.get(sym) or [])
                        if opened and ts >= opened.timestamp() * 1000]
                if cur:
                    _pts.append((int(now.timestamp() * 1000), cur))
                e['coil_timing'] = coil_gate.grade_coil_timing(
                    e.get('entry'), e.get('take_profit'),
                    e.get('stop_loss'), _pts,
                    horizon_days={'7d': 7, '72h': 3}.get(
                        e.get('horizon'), 1))
            if y_status:
                e['status'] = y_status
                e['result_pct'] = round(y_result, 2)
                e['paper_pnl'] = round(y_result * PAPER_USD / 100, 2)
                e['ts_closed'] = now.isoformat()
            continue
        if e.get('kind') == 'setup':
            # Setups grade on the trigger mechanic, not the plain
            # since-entry path — see _proof_grade_setup.
            s_status, s_result = _proof_grade_setup(e, mkt, charts_by_sym,
                                                    now, opened, cur)
            if s_status:
                e['status'] = s_status
                e['result_pct'] = round(s_result, 2)
                e['paper_pnl'] = round(s_result * PAPER_USD / 100, 2)
                e['ts_closed'] = now.isoformat()
            continue
        status = result = None
        if cur:
            pts = []
            chart = charts_by_sym.get(sym)
            if chart and opened:
                opened_ms = opened.timestamp() * 1000
                # A trailed stop only guards prices AFTER the trail —
                # pre-trail dips must not retro-trigger the new stop.
                trail_ms = e.get('trail_ts_ms') or 0
                pts = [pr for ts, pr in chart
                       if ts >= max(opened_ms, trail_ms)]
            if pts:
                # Walk in time order — first touch decides. Current price
                # is the final observation.
                for p in pts + [cur]:
                    if is_long:
                        if p >= tp:
                            status = 'won'
                            break
                        if p <= sl:
                            status = 'lost'
                            break
                    else:
                        if p <= tp:
                            status = 'won'
                            break
                        if p >= sl:
                            status = 'lost'
                            break
            else:
                # No hourly path: extremes actually observed since entry
                # (accumulated snapshots), plus the trailing-24h window
                # once it lies entirely after entry (age >= 24h).
                hi = max(e.get('obs_hi') or cur, cur)
                lo = min(e.get('obs_lo') or cur, cur)
                if opened and (now - opened).total_seconds() >= 24 * 3600:
                    if mkt.get('high_24h') is not None:
                        hi = max(hi, mkt['high_24h'])
                    if mkt.get('low_24h') is not None:
                        lo = min(lo, mkt['low_24h'])
                e['obs_hi'], e['obs_lo'] = hi, lo
                if is_long:
                    hit_tp, hit_sl = hi >= tp, lo <= sl
                else:
                    hit_tp, hit_sl = lo <= tp, hi >= sl
                if hit_tp and hit_sl:
                    status = 'lost'  # order unknowable — conservative
                elif hit_tp:
                    status = 'won'
                elif hit_sl:
                    status = 'lost'
            if status == 'won':
                result = e['expected_return_pct']
            elif status == 'lost':
                result = -e['max_loss_pct']
                if result >= 0:
                    # The stop was trailed to breakeven or better, so
                    # touching it locks a profit (or a scratch), not a
                    # loss — the W/L label follows the realized result
                    # (same rule as the fixed-level graders' expired
                    # branch: result >= 0 is a win). A7A5 2026-11-06
                    # exited +0.41% via a ratcheted stop and was
                    # recorded as a loss before this fix.
                    status = 'won'
        if status is None:
            exit_by = _iso_parse(e.get('exit_by') or '')
            age_days = (now - opened).total_seconds() / 86400 if opened else 99
            drift_from = None
            if exit_by and now > exit_by + timedelta(hours=2):
                drift_from = cur or e.get('last_price')
            elif age_days > 7:
                drift_from = e.get('last_price') or entry
            if drift_from:
                # Nic 2026-10-30: ride the win — a green position at exit
                # time is NOT force-sold. Trail the stop and extend the
                # window instead of closing at market. Flat/red still exits.
                px = cur or drift_from
                green = (px > entry * 1.002) if is_long else (px < entry * 0.998)
                if green:
                    trails = e.get('trail_count') or 0
                    if trails == 0:
                        new_stop = entry  # breakeven on the first trail
                    else:
                        # Ratchet: lock half the open profit.
                        new_stop = (entry + 0.5 * (px - entry)) if is_long \
                            else (entry - 0.5 * (entry - px))
                    e['stop_loss'] = new_stop
                    if is_long:
                        e['max_loss_pct'] = round((entry - new_stop) / entry * 100, 2)
                    else:
                        e['max_loss_pct'] = round((new_stop - entry) / entry * 100, 2)
                    if e.get('stretch_target'):
                        # Ride toward the stretch target now.
                        e['take_profit'] = e['stretch_target']
                        e['expected_return_pct'] = e.get(
                            'stretch_return_pct', e['expected_return_pct'])
                    e['exit_by'] = (now + timedelta(hours=24)).isoformat()
                    e['trail_count'] = trails + 1
                    e['trail_ts_ms'] = now.timestamp() * 1000
                    e['obs_hi'] = e['obs_lo'] = None  # re-observe post-trail
                    e['trail_note'] = (
                        f"green at exit ({px}) — stop trailed to {new_stop}, "
                        f"+24h window (trail #{trails + 1})")
                else:
                    status = 'expired'
                    result = ((drift_from - entry) / entry * 100) if is_long \
                        else ((entry - drift_from) / entry * 100)
        if status:
            e['status'] = status
            e['result_pct'] = round(result, 2)
            e['paper_pnl'] = round(result * PAPER_USD / 100, 2)
            e['ts_closed'] = now.isoformat()

# --- After-exit tracker (2026-10-22) --------------------------------------
# Nic's question — "too quick to sell?" — is answered with measurement,
# not opinion: for every call that actually EXITED (status 'won' =
# target exit, 'lost' = stop exit), keep watching the price for 24h
# AFTER the exit and record how far it ran without us. Expired calls
# are not tracked: a drift/timeout exit has no target or stop to judge
# the exit against, and never-triggered setups never held a position.
#
# Exit reference: grading credits a win at exactly the take-profit and
# a loss at exactly the stop, so the exit price is take_profit (won)
# or stop_loss (lost) and ts_closed is the exit time. The 24h window
# is sampled on subsequent hourly runs from the same hourly charts the
# grader uses (main() tops up chart fetches for tracked assets too):
# every chart point inside (exit, window_end] is folded into running
# extremes exactly once (`folded_through` guards re-folding), plus the
# run's current-price snapshot when the chart has no fresh point.
# Extremes never include points past the window end; the close is the
# first chart point at/after the end inside a 3h grace, else the
# current price inside the grace, else the last in-window observation.
# `samples` counts folded observations, so a window built from sparse
# runs reads as sparse — best-effort is labelled, never hidden.
#
# Seeding: a record whose window is still open when the tracker first
# sees it (exit < 24h ago) is seeded from the trailing-24h chart,
# which covers its whole post-exit window so far — real engine data,
# not reconstruction. A record whose window already fully elapsed
# before tracking existed is left untracked (forward-only; the 55
# records graded before this build carry no post-exit data).
#
# Derived flags (direction-aware; percentages are PRICE moves vs the
# exit price, signed):
#   target exit — captured gain is expected_return_pct, i.e.
#   |take_profit - entry| / entry x 100. The favorable post-exit run
#   is post_exit_high_pct for a LONG, -post_exit_low_pct for a SHORT.
#   left_on_table_pct is that favorable run; ran_further is True when
#   it reached at least +50% of the captured gain (the price kept
#   running at least half again what we took).
#   stop exit — recovered is True when price returned to the entry
#   price (or beyond) inside the window: whipsaw evidence.
POST_EXIT_WINDOW_H = 24
POST_EXIT_CLOSE_GRACE_H = 3

def _proof_post_exit_ref(e):
    """(exit_price, exit_kind) for a closed entry, or (None, None).
    Only target ('won') and stop ('lost') exits have a reference."""
    if e.get('status') == 'won':
        return e.get('take_profit'), 'target'
    if e.get('status') == 'lost':
        return e.get('stop_loss'), 'stop'
    return None, None

def _proof_post_exit_active(e, now):
    """True while an entry still needs hourly price samples: either it
    carries an incomplete post_exit block, or it exited (won/lost)
    recently enough that its window is still open and tracking can
    still start."""
    pe = e.get('post_exit')
    if pe is not None:
        return not pe.get('complete')
    exit_price, _kind = _proof_post_exit_ref(e)
    if not exit_price:
        return False
    closed = _iso_parse(e.get('ts_closed') or '')
    if not closed:
        return False
    from datetime import timedelta
    return closed <= now <= closed + timedelta(hours=POST_EXIT_WINDOW_H)

def _proof_post_exit_derive(e, pe):
    """Recompute the percentage fields and derived flags from the
    running extremes. Called after every fold, so a live window shows
    live values; completion freezes them."""
    exit_px = pe['exit_price']
    is_long = e.get('direction') != 'SHORT'
    hi, lo = pe.get('hi'), pe.get('lo')
    if hi is not None:
        pe['post_exit_high_pct'] = round((hi - exit_px) / exit_px * 100, 2)
    if lo is not None:
        pe['post_exit_low_pct'] = round((lo - exit_px) / exit_px * 100, 2)
    if pe.get('last') is not None:
        pe['post_exit_close_pct'] = round(
            (pe['last'] - exit_px) / exit_px * 100, 2)
    if pe['exit_kind'] == 'target':
        captured = e.get('expected_return_pct') or 0
        if is_long:
            favorable = pe.get('post_exit_high_pct')
        else:
            low_pct = pe.get('post_exit_low_pct')
            favorable = -low_pct if low_pct is not None else None
        if favorable is not None:
            pe['left_on_table_pct'] = favorable
            pe['ran_further'] = bool(captured and
                                     favorable >= 0.5 * captured)
    elif pe['exit_kind'] == 'stop':
        entry = e.get('entry')
        if entry:
            if is_long:
                pe['recovered'] = bool(hi is not None and hi >= entry)
            else:
                pe['recovered'] = bool(lo is not None and lo <= entry)

def proof_track_post_exit(record, mkt_by_sym, charts_by_sym, now):
    """Advance every after-exit window by one run. Initializes blocks
    for entries that exited inside their still-open window, folds new
    observations, and completes windows whose 24h have elapsed.
    Returns the number of windows completed by this call. Pure
    measurement — grading, statuses and results are never touched."""
    from datetime import timedelta
    window = timedelta(hours=POST_EXIT_WINDOW_H)
    grace_ms = POST_EXIT_CLOSE_GRACE_H * 3600 * 1000
    now_ms = now.timestamp() * 1000
    n_completed = 0
    for e in record:
        pe = e.get('post_exit')
        if pe is None:
            exit_price, kind = _proof_post_exit_ref(e)
            closed = _iso_parse(e.get('ts_closed') or '')
            if not exit_price or not closed:
                continue
            if not (closed <= now <= closed + window):
                continue  # window already gone before tracking existed
            pe = {
                'exit_price': exit_price,
                'exit_kind': kind,
                'ts_exit': e.get('ts_closed'),
                'window_end': (closed + window).isoformat(),
                'samples': 0,
                'hi': None, 'lo': None, 'last': None,
                'folded_through': None,
                'post_exit_high_pct': None, 'post_exit_low_pct': None,
                'post_exit_close_pct': None,
                'ran_further': None, 'left_on_table_pct': None,
                'recovered': None,
                'complete': False,
            }
            e['post_exit'] = pe
        if pe.get('complete'):
            continue
        closed = _iso_parse(pe.get('ts_exit') or '')
        if not closed:
            pe['complete'] = True
            continue
        end = closed + window
        end_ms = end.timestamp() * 1000
        closed_ms = closed.timestamp() * 1000
        chart = sorted(charts_by_sym.get(e['asset']) or [])
        folded_ms = None
        if pe.get('folded_through'):
            ft = _iso_parse(pe['folded_through'])
            folded_ms = ft.timestamp() * 1000 if ft else None
        newest_folded = folded_ms
        for ts, px in chart:
            if ts <= closed_ms or ts > now_ms:
                continue
            if folded_ms is not None and ts <= folded_ms:
                continue
            if ts <= end_ms:
                pe['hi'] = px if pe['hi'] is None else max(pe['hi'], px)
                pe['lo'] = px if pe['lo'] is None else min(pe['lo'], px)
                pe['last'] = px
                pe['samples'] += 1
            newest_folded = ts if newest_folded is None \
                else max(newest_folded, ts)
        if newest_folded is not None:
            pe['folded_through'] = datetime.fromtimestamp(
                newest_folded / 1000, timezone.utc).isoformat()
        # Snapshot fallback: the run's current price is an observation
        # when the chart offered nothing within the last 5 minutes.
        mkt = mkt_by_sym.get(e['asset']) or {}
        cur = mkt.get('price')
        if cur and now <= end:
            last_chart_ms = newest_folded
            if last_chart_ms is None or now_ms - last_chart_ms > 5 * 60 * 1000:
                pe['hi'] = cur if pe['hi'] is None else max(pe['hi'], cur)
                pe['lo'] = cur if pe['lo'] is None else min(pe['lo'], cur)
                pe['last'] = cur
                pe['samples'] += 1
        _proof_post_exit_derive(e, pe)
        if now >= end:
            # Close: first chart point at/after the window end inside
            # the grace, else the current price inside the grace, else
            # the last in-window observation (already in close_pct).
            close_px = None
            for ts, px in chart:
                if end_ms <= ts <= end_ms + grace_ms:
                    close_px = px
                    break
            if close_px is None and cur and \
                    (now - end).total_seconds() <= POST_EXIT_CLOSE_GRACE_H * 3600:
                close_px = cur
            if close_px is not None:
                pe['last'] = close_px
                pe['post_exit_close_pct'] = round(
                    (close_px - pe['exit_price']) / pe['exit_price'] * 100, 2)
            pe['complete'] = True
            n_completed += 1
    return n_completed

def _proof_post_exit_stats(record):
    """Aggregate after-exit readings over COMPLETED windows with at
    least one sample (same visible-ledger scope as proof_stats).
    avg_post_exit_high_pct is averaged over target exits — it is the
    'how much more did our winners run' number the review reads."""
    done = [e['post_exit'] for e in record
            if e.get('post_exit') and e['post_exit'].get('complete')
            and e['post_exit'].get('samples')]
    targets = [pe for pe in done if pe['exit_kind'] == 'target']
    stops = [pe for pe in done if pe['exit_kind'] == 'stop']
    highs = [pe['post_exit_high_pct'] for pe in targets
             if pe.get('post_exit_high_pct') is not None]
    return {
        'tracked': len(done),
        'target_exits': len(targets),
        'ran_further': sum(1 for pe in targets if pe.get('ran_further')),
        'avg_post_exit_high_pct': round(sum(highs) / len(highs), 2)
            if highs else None,
        'stop_exits': len(stops),
        'recovered_after_stop': sum(1 for pe in stops
                                    if pe.get('recovered')),
    }

def proof_stats(record, cumulative=None):
    """Top-level Proof Book aggregates. The visible ledger is capped
    at 100 entries, so ledger-only totals understate the book the
    moment anything rolls off: the scenario cells (proof_cells) are
    already all-time because they merge the ledger with `cumulative`,
    but these headline numbers were not — the page said "0 calls
    graded, $0 P&L" while the cell table below it showed 1,463
    graded. When `cumulative` is passed, the rolled-off counters are
    folded into the top-level and by-kind aggregates (open stays
    ledger-only: cumulative holds closed outcomes only, so no closed
    outcome is ever double-counted). post_exit and codeword_gate stay
    ledger-scoped by design — they need per-record fields the
    cumulative rows do not carry."""
    def agg(entries):
        closed = [e for e in entries if e.get('status') in ('won', 'lost', 'expired')]
        wins = sum(1 for e in closed if e['status'] == 'won')
        losses = sum(1 for e in closed if e['status'] == 'lost')
        expired = sum(1 for e in closed if e['status'] == 'expired')
        return {
            'graded': len(closed),
            'wins': wins,
            'losses': losses,
            'expired': expired,
            'open': sum(1 for e in entries if e.get('status') == 'open'),
            'win_rate': round(wins / (wins + losses) * 100, 1) if (wins + losses) else None,
            'paper_pnl_total': round(sum(e.get('paper_pnl') or 0 for e in closed), 2),
        }
    stats = agg(record)
    stats['by_kind'] = {k: agg([e for e in record if e.get('kind') == k])
                        for k in ('signal', 'mover', 'setup',
                                  'pattern', 'pattern_confluence')}
    if cumulative:
        def _fold(target, row):
            for f in ('graded', 'wins', 'losses', 'expired'):
                target[f] += row.get(f, 0)
            target['paper_pnl_total'] = round(
                target['paper_pnl_total'] + row.get('paper_pnl_total', 0), 2)
            wl = target['wins'] + target['losses']
            target['win_rate'] = round(
                target['wins'] / wl * 100, 1) if wl else None
        for key, row in cumulative.items():
            _fold(stats, row)
            parts = str(key).split('|')
            if len(parts) == 4 and parts[0] in stats['by_kind']:
                _fold(stats['by_kind'][parts[0]], row)
    stats['pattern_scoreboard'] = None  # filled by main() (needs cumulative)
    stats['cycle_scoreboard'] = None  # filled by main() (needs cumulative)
    stats['cmi_scoreboard'] = None  # filled by main() (needs cumulative)
    stats['calibration'] = proof_calibration(record, cumulative)
    stats['post_exit'] = _proof_post_exit_stats(record)
    stats['codeword_gate'] = _proof_gate_stats(record, agg)
    return stats

# --- Codeword gate (shadow evaluation, 2026-10-23) ------------------------
# Nic's framing, borrowed from error-correcting codes: a buy candidate
# is a "valid codeword" only if it passes EVERY independent parity
# check — a setup that fails one check is not "mostly a buy", it is
# not a codeword at all. This block MEASURES that gate against the
# Proof Book; it changes nothing live. No alert, verdict, WhatsApp
# rule, grading outcome, or exit reads `gate` — the gate is stamped
# on each new record at creation and aggregated in proof.stats as
# `codeword_gate`, so weeks of evidence can say whether the gate
# would have helped before anyone considers wiring it in.
#
# Six checks, each computed ONLY from fields the family genuinely
# carries (a check whose input does not exist reads None — unknown,
# never guessed — the same honesty rule as band 'na' / regime
# 'unknown'):
#   confidence   signals: stored confidence >= 70 (the proven band).
#                Where only the derived band survives (backfill),
#                band '70s'/'80+' stands in exactly: conf_band maps
#                >= 70 to those two labels and nothing else.
#                Movers/setups carry no confidence -> None.
#   alignment    movers: the 1h and 24h moves agree with the plan's
#                direction (chg_1h and chg_24h, both stored on the
#                mover at creation; LONG: both > 0). Signals store
#                no timeframe-alignment field (their score's sign IS
#                the direction) and setups carry none either -> None.
#                No swing-sourced records exist in this ledger, so
#                the swing tf_align string is never read here.
#   tradable     the source's tradable list (built by tradable_on at
#                creation) names coinbase and/or cryptocom. A value
#                that is not a list (stock signals stamp True —
#                equities trade via brokerage) reads None: the
#                crypto-venue check does not apply to stocks.
#   news_clean   news_flag false or ABSENT. The intraday engine has
#                no news_flag field at all (it exists only on swing
#                picks in nexintel.py), so every intraday record
#                reads True here — stated plainly, not hidden.
#   plan_complete entry / take_profit / stop_loss all present, > 0,
#                and sanely ordered (LONG: stop < entry < target;
#                SHORT mirrored).
#   regime_ok    the record's regime tag is not the caution regime
#                ('risk_off'). 'unknown' -> None: a regime that
#                could not be read cannot be certified benign.
# A family that never carries a check is a PUNCTURED position (the
# coding term): pass = every evaluable check is True AND at least
# GATE_MIN_EVALUABLE checks were evaluable, so a record cannot pass
# on two trivial checks alone. One check is REQUIRED, not punctured:
# regime_ok — every record carries a regime tag, and an 'unknown'
# regime cannot be certified non-caution, so it never passes.
GATE_VENUES = ('coinbase', 'cryptocom')
GATE_MIN_EVALUABLE = 4

def proof_gate_checks(kind, direction, entry, take_profit, stop_loss,
                      regime, confidence=None, band=None, tradable=None,
                      news_flag=None, chg_1h=None, chg_24h=None,
                      volume_24h_usd=None, market_cap=None,
                      data_age_min=None):
    """The six parity checks for one candidate. True/False where the
    family's own fields decide, None where the field does not exist.
    Pure function — unit-tested."""
    checks = {}
    if confidence is not None:
        checks['confidence'] = confidence >= 70
    elif band not in (None, 'na'):
        checks['confidence'] = band in ('70s', '80+')
    else:
        checks['confidence'] = None
    if kind == 'mover' and chg_1h is not None and chg_24h is not None:
        if direction == 'SHORT':
            checks['alignment'] = chg_1h < 0 and chg_24h < 0
        else:
            checks['alignment'] = chg_1h > 0 and chg_24h > 0
    else:
        checks['alignment'] = None
    if tradable is None:
        checks['tradable'] = None
    elif isinstance(tradable, (list, tuple, set)):
        checks['tradable'] = any(v in GATE_VENUES for v in tradable)
    else:
        # Not a venue list (a stock signal stamps `tradable: True` —
        # equities trade via brokerage, not on crypto venues): the
        # check is unknown, never guessed. Without this guard a bool
        # here crashes the whole run (2026-11-06 intraday failure:
        # TypeError 'bool' object is not iterable, on the first
        # market-hours run that produced stock candidates).
        checks['tradable'] = None
    checks['news_clean'] = not news_flag
    try:
        e = float(entry)
        t = float(take_profit)
        s = float(stop_loss)
        if direction == 'SHORT':
            checks['plan_complete'] = bool(e > 0 and t < e < s)
        else:
            checks['plan_complete'] = bool(e > 0 and s < e < t)
    except (TypeError, ValueError):
        checks['plan_complete'] = False
    # Institutional-style checks (only when the record carries the data):
    # liquidity must be real, costs must clear the true-net floor, and
    # the read must be fresh. Missing data stays None, never guessed.
    try:
        if volume_24h_usd is not None:
            v = float(volume_24h_usd)
            checks['liquidity_ok'] = v >= 1000000 or (market_cap and v / float(market_cap) >= 0.02)
        else:
            checks['liquidity_ok'] = None
    except (TypeError, ValueError, ZeroDivisionError):
        checks['liquidity_ok'] = None
    try:
        gate = evaluate_net_gate(entry, take_profit, stop_loss, direction=direction)
        checks['cost_ok'] = bool(gate.get('passed'))
    except Exception:
        checks['cost_ok'] = None
    try:
        checks['freshness_ok'] = (float(data_age_min) <= 60) if data_age_min is not None else None
    except (TypeError, ValueError):
        checks['freshness_ok'] = None
    if regime in ('risk_on', 'neutral'):
        checks['regime_ok'] = True
    elif regime == 'risk_off':
        checks['regime_ok'] = False
    else:
        checks['regime_ok'] = None
    return checks

def proof_gate(kind, direction, entry, take_profit, stop_loss, regime,
               **src):
    """{'pass': bool, 'checks': {...}} for one candidate. Extra inputs
    (confidence, band, tradable, news_flag, chg_1h, chg_24h) arrive via
    **src — see proof_gate_checks for what each family really has."""
    checks = proof_gate_checks(kind, direction, entry, take_profit,
                               stop_loss, regime, **src)
    evaluable = [v for v in checks.values() if v is not None]
    return {'pass': len(evaluable) >= GATE_MIN_EVALUABLE
            and all(evaluable)
            and checks.get('regime_ok') is True,
            'checks': checks}

def _proof_gate_stats(record, agg):
    """Pass/fail split of graded outcomes over records carrying a
    gate block (same visible-ledger scope as proof_stats itself;
    records predating the gate count as unevaluated, never assumed
    to have passed or failed)."""
    gated = [e for e in record if isinstance(e.get('gate'), dict)]
    passed = [e for e in gated if e['gate'].get('pass')]
    failed = [e for e in gated if not e['gate'].get('pass')]
    return {'evaluated': len(gated),
            'unevaluated': len(record) - len(gated),
            'pass': agg(passed),
            'fail': agg(failed)}

def proof_cells(record, cumulative=None):
    """Win/loss PER SCENARIO CELL, all-time: aggregates over the
    visible ledger MERGED with the cumulative counters of records that
    already rolled off the 100-entry cap. Cumulative only ever holds
    closed outcomes (an entry joins it at trim time, after closing),
    so open counts come from the ledger alone and no closed outcome
    is ever double-counted. Each row carries its n — a win rate
    without its sample size is not published anywhere in this book."""
    cells = {}
    def bucket(key):
        return cells.setdefault(key, {'graded': 0, 'wins': 0, 'losses': 0,
                                      'expired': 0, 'never_triggered': 0,
                                      'open': 0, 'paper_pnl_total': 0.0})
    for e in record:
        b = bucket(proof_cell_key(e))
        st = e.get('status')
        if st == 'open':
            b['open'] += 1
        elif st in ('won', 'lost', 'expired'):
            b['graded'] += 1
            b['wins' if st == 'won' else 'losses' if st == 'lost' else 'expired'] += 1
            if e.get('never_triggered'):
                b['never_triggered'] += 1
            b['paper_pnl_total'] += e.get('paper_pnl') or 0
    for key, c in (cumulative or {}).items():
        parts = key.split('|')
        if len(parts) != 4:
            continue
        b = bucket(tuple(parts))
        for f in ('graded', 'wins', 'losses', 'expired', 'never_triggered'):
            b[f] += c.get(f, 0)
        b['paper_pnl_total'] += c.get('paper_pnl_total', 0)
    rows = []
    for (kind, direction, band, regime), b in sorted(cells.items()):
        wl = b['wins'] + b['losses']
        rows.append({
            'type': kind, 'direction': direction, 'band': band,
            'regime': regime,
            'graded': b['graded'], 'wins': b['wins'], 'losses': b['losses'],
            'expired': b['expired'], 'never_triggered': b['never_triggered'],
            'open': b['open'],
            'win_rate': round(b['wins'] / wl * 100, 1) if wl else None,
            'paper_pnl_total': round(b['paper_pnl_total'], 2),
        })
    return rows

# Daily-review flag rule: a cell with real evidence (n >= 20 graded)
# at an extreme win rate is a CANDIDATE for alert inclusion/exclusion.
# Recommendation only — this build never changes a live threshold,
# alert rule, or verdict; the morning review logs the flag and a
# human decides.
CELL_FLAG_MIN_N = 20
CELL_FLAG_WIN_HI = 60
CELL_FLAG_WIN_LO = 35

def proof_flagged_cells(cells):
    flags = []
    for row in cells:
        wr = row.get('win_rate')
        if row.get('graded', 0) < CELL_FLAG_MIN_N or wr is None:
            continue
        if wr >= CELL_FLAG_WIN_HI:
            cand = 'include'
        elif wr <= CELL_FLAG_WIN_LO:
            cand = 'exclude'
        else:
            continue
        flags.append({'type': row['type'], 'direction': row['direction'],
                      'band': row['band'], 'regime': row['regime'],
                      'graded': row['graded'], 'win_rate': wr,
                      'paper_pnl_total': row.get('paper_pnl_total', 0.0),
                      'candidate': cand, 'recommendation_only': True})
    return flags

# Proof Book ALERT exclusions — scenario cells Nic has reviewed and
# decided must never trigger a WhatsApp alert. Declared HERE, next to
# the flag machinery that recommends them; honored ONLY at
# alert-eligibility time (scripts/intraday-sms.py reads this list).
# Nothing else consults it: scoring, gates, verdicts, the Picks page,
# the daily email, and the Proof Book recording itself are untouched —
# an excluded cell stays in the book and keeps grading, so a recovery
# would show up in the next review.
# Cell key format: (kind, direction, band, regime) — identical to
# proof_cell_key(). Movers are always recorded direction='LONG',
# band='na' (see the proof_cands loop), so the mover cell covers
# every mover recorded while that regime is in force.
PROOF_ALERT_EXCLUDED_CELLS = [
    # Nic 2026-11-01: mover·LONG·caution — 17.6% over 48 graded,
    # -$1,026 paper P&L. The mover·LONG·mixed cell (35.0%, +$44.73)
    # was deliberately NOT excluded.
    ('mover', 'LONG', 'na', 'risk_off'),
]

def proof_cell_excluded(kind, direction, band, regime):
    """True when the scenario cell (kind, direction, band, regime) is
    on Nic's alert-exclusion list. Exact match only — an uncertain or
    unrecorded tag never excludes (fail-open: alerts flow)."""
    try:
        key = (str(kind), str(direction), str(band), str(regime))
    except Exception:
        return False
    return key in PROOF_ALERT_EXCLUDED_CELLS

def proof_roll_cumulative(cumulative, dropped):
    """Fold closed entries that are about to roll off the capped
    ledger into the persistent per-cell counters (stored in the proof
    payload alongside the record), so all-time win/loss knowledge
    keeps growing even though the visible ledger stays at 100.
    Open entries are never rolled — they are still the ledger's job."""
    out = {k: dict(v) for k, v in (cumulative or {}).items()}
    for e in dropped:
        st = e.get('status')
        if st not in ('won', 'lost', 'expired'):
            continue
        key = '|'.join(proof_cell_key(e))
        c = out.setdefault(key, {'graded': 0, 'wins': 0, 'losses': 0,
                                 'expired': 0, 'never_triggered': 0,
                                 'paper_pnl_total': 0.0})
        c['graded'] += 1
        c['wins' if st == 'won' else 'losses' if st == 'lost' else 'expired'] += 1
        if e.get('never_triggered'):
            c['never_triggered'] += 1
        c['paper_pnl_total'] = round(c['paper_pnl_total'] +
                                     (e.get('paper_pnl') or 0), 2)
    return out

def proof_backfill_regimes(record, regime_runs):
    """Tag legacy entries (recorded before cell tags existed) with the
    swing regime in force at their ts_open, from history.json runs —
    (run_datetime, regime_token) pairs, any order. This is recorded
    fact, not reconstruction: the regime the engine itself published
    at that hour. Entries older than every run keep no tag (their
    cells read 'unknown'); confidence was never stored per record and
    is NOT backfilled — legacy bands stay 'na'. Idempotent: only
    entries missing a regime are touched. Returns the count tagged."""
    runs = sorted((ts, tok) for ts, tok in regime_runs if ts and tok)
    n = 0
    for e in record:
        if e.get('regime'):
            continue
        opened = _iso_parse(e.get('ts_open') or '')
        if not opened:
            continue
        tag = None
        for ts, tok in runs:
            if ts <= opened:
                tag = PROOF_REGIME_TAGS.get(tok)
            else:
                break
        if tag:
            e['regime'] = tag
            n += 1
    return n

def _proof_trim(record, cap=100):
    """Cap the published ledger at the newest 100 entries, dropping the
    oldest CLOSED entries first so open calls are never silently lost.
    Returns (trimmed, dropped): the caller folds `dropped` into the
    cumulative per-cell counters (proof_roll_cumulative) BEFORE the
    trimmed list is published, so a dropped entry's graded outcome is
    never lost to the all-time record."""
    if len(record) <= cap:
        return record, []
    drop = set()
    for i in range(len(record) - 1, -1, -1):  # newest-first: walk oldest back
        if len(record) - len(drop) <= cap:
            break
        if record[i].get('status') != 'open':
            drop.add(i)
    kept = [e for i, e in enumerate(record) if i not in drop]
    trimmed = kept[:cap]
    dropped = [e for i, e in enumerate(record) if i in drop] + kept[cap:]
    return trimmed, dropped


def sparkline_prices(spark, run_ts, hours=24):
    """Hourly [[ts_ms, price], ...] for the last `hours` of a CoinGecko
    7d sparkline (flat hourly closes, ~168 points, already inside the
    markets payload — zero extra API calls). The last point is stamped
    at run_ts (seconds); earlier points step back one hour each.
    Returns None when the sparkline is too short to cover `hours`.
    Used by the shadow scan so ranks 201-500 can be scored without a
    per-coin market_chart fetch (see _scan_coin prices=)."""
    pts = [p for p in (spark or []) if p is not None]
    if len(pts) < hours:
        return None
    last = pts[-hours:]
    end_ms = int(run_ts * 1000)
    return [[end_ms - (len(last) - 1 - i) * 3600000, p]
            for i, p in enumerate(last)]


def _scan_coin(c, charts_by_sym, fund_map, fund_hist, oi_hist, macro_snap,
               btc_chg24, econ_feed, run_ts, tradable_on, blocked,
               venues_on=None, min_mcap=100_000_000, prices=None):
    """One coin of the signal scan: hourly chart (24h) -> features ->
    balance/econ (display only) -> score -> thesis. Returns the signal
    dict or None (filtered, failed fetch, weak score, or fee floor).
    Shared by the live scan (top SIGNAL_UNIVERSE_N) and the shadow
    scan (ranks SHADOW_UNIVERSE_START..SHADOW_UNIVERSE_END) so the two
    universes are scored identically; the caller decides what a
    returned signal becomes (live pick vs shadow-graded candidate).
    min_mcap is the market-cap floor for THIS scan: $100M for live
    (Nic's live floor, unchanged), SHADOW_MCAP_FLOOR ($50M, Nic
    2026-11-05) for the shadow scan — the shadow universe is wider
    than the live one by design, and the floor is the only difference
    between the two scans.
    prices: optional pre-fetched hourly [[ts_ms, price], ...] (24h) —
    the shadow scan passes sparkline_prices() so no market_chart fetch
    is made; None (live scan) fetches the chart as before.
    charts_by_sym is mutated: the chart is retained for Proof Book
    grading (hourly points). Fail-open throughout: a failed fetch or
    econ pack just skips the coin, never the run."""
    cid = c['id']
    sym = (c['symbol'] or '').upper()
    if sym in blocked:
        return None
    # Pegged/wrapped guard for the LIVE scan too (2026-11-27 review):
    # the shadow tail already gated on is_pegged_or_wrapped, but the
    # live top-200 scan relied on the symbol blocklist alone, so a new
    # stablecoin (USDG) could signal until someone named it.
    if is_pegged_or_wrapped(c):
        return None
    mcap = c.get('market_cap') or 0
    if mcap < min_mcap:
        return None
    # Hourly chart (24h) — supplied (shadow: sparkline prices, zero
    # extra calls) or fetched per coin (live scan).
    if prices is not None:
        chart = {'prices': prices}
    else:
        chart = fetch_json(f'https://api.coingecko.com/api/v3/coins/{cid}/market_chart'
            '?vs_currency=usd&days=1&interval=hourly')
    if not chart or not chart.get('prices'):
        return None
    f = hourly_features(chart['prices'])
    if not f:
        return None
    charts_by_sym[sym] = chart['prices']
    # Auction-market balance: coiled-range read from the same 24h
    # hourly chart (prices + volumes ride free in one response) and
    # the 7d sparkline already in the markets payload. Display only —
    # never touches the score above.
    _closes = [p[1] for p in chart['prices'] if p and p[1] is not None]
    _vols = [v[1] for v in (chart.get('total_volumes') or [])
             if v and v[1] is not None]
    _spark7 = [p for p in ((c.get('sparkline_in_7d') or {}).get('price') or [])
               if p is not None]
    bs, bs_parts = balance_score(_closes, volumes=_vols, closes_7d=_spark7)
    # Milestone 2 econ pack (display only — never a buy input). Coil
    # delta = compression now vs prior 24h, from the 7d sparkline.
    econ_display = None
    if econ_feed is not None:
        try:
            _coil = None
            if _spark7 and len(_spark7) >= 48:
                _b_now, _ = balance_score(_spark7[-24:], closes_7d=_spark7)
                _b_prev, _ = balance_score(_spark7[-48:-24], closes_7d=_spark7)
                if _b_now is not None and _b_prev is not None:
                    _coil = round(_b_now - _b_prev, 3)
            _frow = (fund_map or {}).get(sym) or {}
            _, econ_display = econ_feed.compute_econ({
                'mode': 'full', 'asset': sym, 'price': _closes[-1],
                'closes': _closes, 'volumes': _vols,
                'funding_score': _frow.get('score'),
                'fund_hist': fund_hist, 'oi_hist': oi_hist,
                'chg_1h': f.get('chg_1h'), 'now_ts': run_ts,
                'coil_delta': _coil, 'macro_snap': macro_snap, 'volume_24h_usd': c.get('total_volume'), 'market_cap': c.get('market_cap'),
                'btc_chg24': btc_chg24, 'fg_now': None,
            })
        except Exception as e:
            print(f'  [warn] econ pack failed for {sym}: {e}')
            econ_display = None
    score = score_intraday(f)
    conf = min(95, max(40, 50 + abs(score) * 3))
    # Only signals with meaningful score
    if abs(score) < 3:
        return None
    thesis = build_intraday_thesis(sym, f, score)
    if thesis is None:
        return None  # fee floor: target can't clear round-trip costs
    return {
        'asset': sym, 'score': round(score, 2), 'confidence': round(conf),
        'direction': thesis['direction'], 'thesis': thesis,
        'name': c.get('name') or sym,
        'info_url': f'https://www.coingecko.com/en/coins/{cid}',
        'tradable': tradable_on(sym),
        'venues': venues_on(sym) if venues_on else [],
        # 24h move from the hourly closes (artifact guard: the sim
        # re-checks is_feed_artifact on this; QFI-class prints trip it).
        'chg_24h': round(f['chg_24h'], 2),
        'timestamp': datetime.now(timezone.utc).isoformat(),
        # Real 24h volume read (display only — never a buy input):
        # the markets payload's total_volume is a true CoinGecko 24h
        # USD total. Hourly volumes do NOT exist for the shadow scan
        # (sparkline-only since the Nov 9 throttle fix), so the
        # balance volume part and the dead-market veto stay closes-only
        # for shadow coins — these fields are the liquidity read, not
        # an hourly series. The movers "volume surge" is a separate
        # top-quartile volume/mcap proxy, never a true surge.
        'volume_24h_usd': (c.get('total_volume') or 0),
        'vol_mcap_ratio': (round((c.get('total_volume') or 0) / mcap, 4)
                           if mcap else None),
        # Auction-market balance (display only — never a buy input)
        'balance_score': bs, 'balance_parts': bs_parts,
        'coiled': bool(bs is not None and bs >= COILED_THRESHOLD),
        # Milestone 2 econ pack (display only — never a buy input)
        'econ': econ_display,
    }


def main():
    global DATA_DIR, _GATE_EVENTS
    if CHECK_MODE:
        # Redirect every data write to a throwaway dir — reads of
        # data/intraday.json fall back to their graceful empty defaults.
        DATA_DIR = tempfile.mkdtemp(prefix='intraday-check-')
        print(f'=== CHECK MODE: no writes to the repo data dir (using {DATA_DIR}) ===')
    print('INTRADAY: hourly signals...')
    # Fresh event list per run (main() may be called twice in-process in
    # tests).
    _GATE_EVENTS = []
    # Circuit-breaker cross-run memory (Gate v3.0): rejection events
    # ride inside the committed feed like accum/oi/funding history.
    prior_gate_events = []
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            prior_gate_events = (json.load(f) or {}).get('gate_events') or []
    except Exception:
        pass
    # Cross-run memory for the accumulation detector: the engine itself is
    # stateless, but data/intraday.json is committed every run, so the
    # observation history rides inside it (see accum_history below).
    prior_history = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            prior_history = (json.load(f) or {}).get('accum_history') or {}
    except Exception:
        pass
    # Feed #3 cross-run memory: OI history rides in the feed too.
    prior_oi_history = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            prior_oi_history = (json.load(f) or {}).get('oi_history') or {}
    except Exception:
        pass
    # OKX derivatives track, Phase 1: OI-USD history rides in the feed
    # the same way (last 30 hourly points per coin).
    prior_okx_oi_history = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            prior_okx_oi_history = \
                (json.load(f) or {}).get('okx_oi_history') or {}
    except Exception:
        pass
    # OKX unlisted-symbol skip store (2026-11-20): {ASSET: ts of the
    # last 51001 verification}. Coins in it are skipped for 7 days
    # (see okx_feed.unlisted_due) instead of re-probing 4 endpoints
    # that always come back "instrument doesn't exist".
    prior_okx_unlisted = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            prior_okx_unlisted = \
                (json.load(f) or {}).get('okx_unlisted') or {}
    except Exception:
        pass
    # DeFiLlama stablecoin/TVL track, Phase 1: the USDT+USDC supply
    # history (no per-asset history endpoint exists — the store warms
    # up over the first week) and the day-cache for the heavy history
    # endpoints (stablecoin charts + TVL history, once a day).
    prior_defillama_history = {}
    prior_defillama_cache = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            _prior = json.load(f) or {}
            prior_defillama_history = _prior.get('defillama_history') or {}
            prior_defillama_cache = _prior.get('defillama_cache') or {}
    except Exception:
        pass
    # FRED macro track, Phase 1: the day-cache for the seven series
    # (macro moves slowly — at most one fetch per series per day).
    prior_fred_cache = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            _prior = json.load(f) or {}
            prior_fred_cache = _prior.get('fred_cache') or {}
    except Exception:
        pass
    # Milestone 2 cross-run memory: funding-score history (for fund_mom) and
    # the day-cached macro snapshot (for real_yield / fed_stance).
    prior_fund_history = {}
    prior_macro_snap = None
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            _prior = json.load(f) or {}
            prior_fund_history = _prior.get('funding_history') or {}
            prior_macro_snap = _prior.get('macro_snapshot')
    except Exception:
        pass
    # Same persistence trick for the 📒 Proof Book ledger (see proof block).
    prior_proof = []
    prior_cumulative = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            _prior = (json.load(f) or {}).get('proof') or {}
            prior_proof = _prior.get('record') or []
            prior_cumulative = _prior.get('cumulative') or {}
    except Exception:
        pass
    # Pattern-flood fix (Nic 2026-12-08): pattern outcomes rode in
    # the main cumulative store as 4-part kind cells. They live on in
    # pattern_cumulative (3-part pattern cells), so drop them here —
    # from this run on, the main cumulative (and the headline stats
    # built on it) cover only the main-record kinds. No history is
    # lost: it stays in pattern_cumulative and the pattern ledger.
    prior_cumulative = proof_drop_pattern_cells(prior_cumulative)
    # Price-action pattern track, Phase 1: OHLC history + per-pattern
    # cumulative counters ride in the feed the same way.
    prior_pattern_candles = {}
    prior_pattern_cumulative = {}
    prior_pattern_record = []
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            _prior = json.load(f) or {}
            prior_pattern_candles = _prior.get('pattern_candles') or {}
            prior_pattern_cumulative = \
                (_prior.get('proof') or {}).get('pattern_cumulative') or {}
            prior_pattern_record = \
                (_prior.get('proof') or {}).get('pattern_record') or []
    except Exception:
        pass
    # Cycle research track, Phase 1/2: daily BTC closes, the
    # dominance/FNG day-cache, the dominance history (30d lookback),
    # and the separate cycle ledger + cumulative counters.
    prior_cycle_btc_daily = []
    prior_cycle_cache = {}
    prior_cycle_dom_history = {}
    prior_cycle_record = []
    prior_cycle_cumulative = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            _prior = json.load(f) or {}
            prior_cycle_btc_daily = _prior.get('cycle_btc_daily') or []
            prior_cycle_cache = _prior.get('cycle_cache') or {}
            prior_cycle_dom_history = _prior.get('cycle_dom_history') or {}
            prior_cycle_record = \
                (_prior.get('proof') or {}).get('cycle_record') or []
            prior_cycle_cumulative = \
                (_prior.get('proof') or {}).get('cycle_cumulative') or {}
    except Exception:
        pass
    # Manipulation research track, Phase 1/2: the separate CMI ledger
    # + cumulative counters. The CMI feed reads the shared
    # pattern_candles store — no prior state of its own to load.
    prior_cmi_record = []
    prior_cmi_cumulative = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            _prior = json.load(f) or {}
            prior_cmi_record = \
                (_prior.get('proof') or {}).get('cmi_record') or []
            prior_cmi_cumulative = \
                (_prior.get('proof') or {}).get('cmi_cumulative') or {}
    except Exception:
        pass
    # Shadow universe expansion, Phase 1: the separate shadow ledger
    # + cumulative counters (same pattern as cycle/CMI — the shadow
    # rows must not flood the 100-entry main ledger).
    prior_shadow_record = []
    prior_shadow_cumulative = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            _prior = json.load(f) or {}
            prior_shadow_record = \
                (_prior.get('proof') or {}).get('shadow_record') or []
            prior_shadow_cumulative = \
                (_prior.get('proof') or {}).get('shadow_cumulative') or {}
    except Exception:
        pass
    # Shadow tail, Phase 2: the rotating tail-page pointer rides in
    # the feed the same way (which CoinGecko markets pages to fetch
    # this run). A missing/corrupt pointer restarts at the first page.
    prior_tail_state = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            prior_tail_state = (json.load(f) or {}).get(
                'shadow_tail_state') or {}
    except Exception:
        pass
    # Stocks research track, Phase 2: the rotating tail-slice offset
    # rides in the feed the same way.
    prior_stock_tail_state = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            prior_stock_tail_state = (json.load(f) or {}).get(
                'stock_tail_state') or {}
    except Exception:
        pass
    # Stocks research track, Phase 1: the separate stock ledger +
    # cumulative counters (same pattern as the shadow ledger — stock
    # rows must not flood the 100-entry main ledger).
    prior_stock_record = []
    prior_stock_cumulative = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            _prior = json.load(f) or {}
            prior_stock_record = \
                (_prior.get('proof') or {}).get('stock_record') or []
            prior_stock_cumulative = \
                (_prior.get('proof') or {}).get('stock_cumulative') or {}
    except Exception:
        pass
    # Commodities research track, Phase 1 (Nic 2026-12-07): the
    # separate commodity ledger + cumulative counters (same pattern as
    # the stock ledger — commodity rows must not flood the 100-entry
    # main ledger).
    prior_commodity_record = []
    prior_commodity_cumulative = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            _prior = json.load(f) or {}
            prior_commodity_record = \
                (_prior.get('proof') or {}).get('commodity_record') or []
            prior_commodity_cumulative = \
                (_prior.get('proof') or {}).get('commodity_cumulative') or {}
    except Exception:
        pass
    # Psychology track, Phase 1: the separate psych ledger +
    # cumulative counters, the day-cache for the slow legs (F&G,
    # put/call, VIX, ETF flows), and the Scare Score history store.
    prior_psych_record = []
    prior_psych_cumulative = {}
    prior_psych_cache = {}
    prior_psych_history = []
    prior_grants_cache = {}
    prior_finra_cache = {}
    try:
        with open(os.path.join(DATA_DIR, 'intraday.json')) as f:
            _prior = json.load(f) or {}
            prior_psych_record = \
                (_prior.get('proof') or {}).get('psych_record') or []
            prior_psych_cumulative = \
                (_prior.get('proof') or {}).get('psych_cumulative') or {}
            prior_psych_cache = _prior.get('psych_cache') or {}
            prior_psych_history = _prior.get('psych_history') or []
            prior_grants_cache = _prior.get('grants_cache') or {}
            prior_finra_cache = _prior.get('finra_cache') or {}
    except Exception:
        pass
    # Coins not tradable on major US exchanges (delisted / regulatory)
    BLOCKED = {'XMR',  # Monero — delisted from Coinbase
               # Stablecoins are cash, not trades — never pick or alert them (USDT incident 2026-10-23)
               'USDT', 'USDC', 'DAI', 'TUSD', 'FDUSD', 'PYUSD', 'USDP', 'GUSD', 'FRAX', 'USDD', 'LUSD', 'SUSD', 'USDE', 'CRVUSD', 'EURC',
               # Pegged / money-market tokens that leaked into the 2026-10-25 longs (all ~$1, no upside)
               'RLUSD', 'U', 'EURSAFO', 'EUTBL', 'THBILL',
               # Second wave, same morning: SG-FORGE stables (EURCV/USDCV),
               # Origin Dollar (OUSD), Web 3 Dollar (USD3)
               'EURCV', 'USDCV', 'OUSD', 'USD3',
               # Ruble stablecoin (2026-11-24 review): sanctioned/delisted,
               # CoinGecko headline price unreliable — stepped $0.012 -> $0.0041
               # -> $0.012 -> $0.0018 on Nov 20-23 while the live Uniswap pool
               # held the peg; 6 fake grades excluded 2026-11-23/24.
               'A7A5',
               # 2026-11-27 review: USDG (Global Dollar, $1.00) reached
               # the accumulation list; APXUSD reached the daily longs.
               'USDG', 'USD1', 'USDS', 'USAT', 'APXUSD'}
    # Exchange listings — which coins Nic can actually trade (Coinbase +
    # Crypto.com) plus the widened sim-reporting venues (Kraken, OKX).
    # `tradable` stays Coinbase/Crypto.com only (live gate); `venues`
    # carries all four.
    import venues as _venues
    _listings = _venues.fetch_venue_listings(fetch_json)
    listings_cb = _listings['coinbase']
    listings_cdc = _listings['cryptocom']
    def tradable_on(sym):
        """Where Nic can trade this coin: subset of ['coinbase', 'cryptocom'].
        UNCHANGED — the live gate reads exactly this."""
        return _venues.tradable_on(sym, _listings)
    def venues_on(sym):
        """Widened verified venues (sim reporting): subset of VENUE_ORDER."""
        return _venues.venues_on(sym, _listings)
    # Broad universe for the movers scan: top 1,000 by market cap (4 pages).
    # Page 1 doubles as the top-50 universe for the signal scan below.
    universe = []
    for page in range(1, 5):
        mkts_page = fetch_json('https://api.coingecko.com/api/v3/coins/markets'
            f'?vs_currency=usd&order=market_cap_desc&per_page=250&page={page}'
            '&price_change_percentage=1h,24h&sparkline=true')
        if not mkts_page:
            break
        universe.extend(mkts_page)
    if not universe:
        print('  FAILED: no market data')
        return
    # Core market data for this run is in hand — stamp the pull time so the
    # frontend can show "Data pulled … ET" for cross-referencing.
    data_pulled_at = datetime.now(timezone.utc).isoformat()
    # Hourly volatility per coin from the sparklines embedded in the
    # markets payload — zero extra calls. Mover/watch plans read vol from
    # this map (median fallback included); per-coin chart fetches are NOT
    # used for plans (free-tier throttling killed them, 2026-10-20).
    vol_by_id, median_vol = sparkline_vol_map(universe)
    # Coinbase spot prices for plan levels (Nic 2026-12-06): the plans
    # are built on the price Nic can trade at (Coinbase), not the
    # CoinGecko aggregate — same source the ticker tape reads. One bulk
    # call; fail-open (an empty map falls back to CoinGecko per coin
    # and flags it on the plan, never silently).
    cb_prices, cb_ok = fetch_coinbase_prices()
    print(f"  Coinbase prices: {len(cb_prices)} symbols"
          f"{'' if cb_ok else ' (FAILED — plans fall back to CoinGecko)'}")
    # RSI per coin from the same sparkline series — feeds the runner/stretch
    # gate in build_mover_plan (missing/short series -> None -> gate fails
    # open on RSI, momentum gates still bind).
    rsi_by_id = {}
    for c in universe:
        r = sparkline_rsi((c.get('sparkline_in_7d') or {}).get('price'))
        if r is not None:
            rsi_by_id[c.get('id')] = r
    # Exchange-tradable, $100M+ universe used by the mover/watch scans below.
    # Defined here (before the feeds) so Feed #2/#3 can map against it —
    # it was previously defined after them, and Python scoping turned the
    # funding call into a silent no-op every run (fail-open swallowed it).
    scanned = [c for c in universe
               if (c.get('market_cap') or 0) >= 100_000_000
               and (c['symbol'] or '').upper() not in BLOCKED
               # Movers/watch/accumulation read `scanned` — keep pegged
               # tokens out behaviorally, not just by name (USDG sat in
               # the 2026-11-27 accumulation list at $1.00).
               and not is_pegged_or_wrapped(c)]
    # Feed #2: Binance funding rates — crowded-long detection. One bulk
    # public call; any failure yields {} and the engine runs unchanged.
    fund_map = {}
    if funding_feed is not None:
        try:
            fund_map = funding_feed.funding_by_asset(
                {(c['symbol'] or '').upper() for c in scanned}, fetch_json)
        except Exception as e:
            # Fail open, but SAY so — a silent swallow hid a dead feed
            # for days (scoping bug, fixed 2026-10-31).
            print(f'  [warn] funding feed failed: {e}')
            fund_map = {}
    # Feed #3: open-interest flow — what traders did in the last hour.
    # OI rides free inside the Feed #2 call; history persists in the feed.
    run_ts = datetime.now(timezone.utc).timestamp()
    oi_hist = prior_oi_history
    if oi_flow is not None:
        try:
            oi_hist = oi_flow.update_oi_history(prior_oi_history, fund_map,
                                                run_ts)
        except Exception:
            oi_hist = prior_oi_history
    # Milestone 2: funding-score history (for the fund_mom predecessor).
    # Same persistence trick: {ASSET: [[ts, score], ...]}, last 30.
    fund_hist = {a: list(pts) for a, pts in prior_fund_history.items()}
    for _a, _row in (fund_map or {}).items():
        try:
            _s = float((_row or {}).get('score'))
        except (TypeError, ValueError):
            continue
        _pts = fund_hist.get(_a, [])
        _pts.append([run_ts, round(_s, 3)])
        fund_hist[_a] = _pts[-30:]
    # Milestone 2: macro snapshot (FRED keyless CSVs, day-cached, fail-open).
    # The official FRED API needs a key Nic doesn't have; the keyless chart
    # CSV is the same endpoint the Economy page fetches in-browser.
    macro_snap = prior_macro_snap
    try:
        _today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
        if (econ_feed is not None and
                (not isinstance(macro_snap, dict) or macro_snap.get('asof') != _today)):
            _fresh = econ_feed.refresh_macro_snapshot(macro_snap)
            if _fresh is not None and _fresh is not macro_snap:
                macro_snap = _fresh
                print(f"  [econ] macro snapshot refreshed (asof {_fresh.get('asof')})")
    except Exception as e:
        print(f'  [warn] macro refresh failed: {e}')
    # BTC 24h trend for the liquidity-regime proxy (first BTC/XBT in universe).
    btc_chg24 = None
    for _c in universe:
        if (_c.get('symbol') or '').upper() in ('BTC', 'XBT'):
            btc_chg24 = (_c.get('price_change_percentage_24h_in_currency')
                         if _c.get('price_change_percentage_24h_in_currency') is not None
                         else _c.get('price_change_percentage_24h'))
            break
    mkts = universe[:SIGNAL_UNIVERSE_N]
    # Market lookup for Proof Book grading — universe is market-cap
    # ordered, so the first occurrence of a symbol is its biggest coin.
    mkt_by_sym = {}
    for c in universe:
        s = (c['symbol'] or '').upper()
        if s and s not in mkt_by_sym:
            mkt_by_sym[s] = {'price': c.get('current_price'),
                             'high_24h': c.get('high_24h'),
                             'low_24h': c.get('low_24h')}

    signals = []
    charts_by_sym = {}  # retained for Proof Book grading (hourly points)
    for c in mkts:
        sig = _scan_coin(c, charts_by_sym, fund_map, fund_hist, oi_hist,
                         macro_snap, btc_chg24, econ_feed, run_ts,
                         tradable_on, BLOCKED, venues_on=venues_on)
        if sig:
            signals.append(sig)

    signals.sort(key=lambda s: -abs(s['score']))
    longs = [s for s in signals if s['direction'] == 'LONG'][:5]
    shorts = [s for s in signals if s['direction'] == 'SHORT'][:5]

    # --- Shadow universe expansion (Phase 1): ranks 201-500 by market
    # cap, scanned with the same _scan_coin work AFTER the live scan,
    # so live results are in hand before any throttling risk. Shadow
    # signals NEVER join longs/shorts (no cards, no bar, no alerts, no
    # pattern symbols) — the top 5 each way are graded in the Proof
    # Book only, in a separate shadow ledger.
    # 2026-11-09 FIX: the shadow scan used to fetch one market_chart
    # per coin AFTER the live scan had already spent ~200 of them —
    # CoinGecko's free tier throttled the rest, so the shadow scan
    # scored 0 coins in EVERY production run since launch (Nov 6) and
    # the shadow ledger stayed empty. The shadow scan now scores from
    # the 7d sparkline already in the markets payload (last 24 hourly
    # closes, zero extra calls); a coin without a usable sparkline is
    # skipped, never fetched. Live scan unchanged.
    shadow_signals = []
    shadow_coins_scanned = 0
    near_diag = {'coins_seen': 0, 'skipped_no_sparkline': 0,
                 'skipped_pegged_wrapped': 0, 'skipped_no_volume': 0,
                 'skipped_blocked': 0, 'skipped_no_price': 0,
                 'skipped_dup': 0}
    for c in universe[SHADOW_UNIVERSE_START:SHADOW_UNIVERSE_END]:
        near_diag['coins_seen'] += 1
        _sym = (c.get('symbol') or '').upper()
        if _sym in charts_by_sym:
            # Same symbol already scanned live (bigger coin wins the
            # symbol) — the live chart already covers it for grading.
            near_diag['skipped_dup'] += 1
            continue
        _ok, _why = tail_coin_eligible(c, BLOCKED)
        if not _ok:
            # Stablecoins / wrapped / pegged stay out (hard rule, Nic
            # 2026-11-11) and dead coins (no price / no 24h volume)
            # carry no usable signal — skip before scoring.
            near_diag['skipped_' + _why] += 1
            continue
        _prices = sparkline_prices(
            (c.get('sparkline_in_7d') or {}).get('price'), run_ts)
        if _prices is None:
            # No usable sparkline — skip, never fetch (shadow is
            # display-only; a missing chart is not worth API budget).
            near_diag['skipped_no_sparkline'] += 1
            continue
        sig = _scan_coin(c, charts_by_sym, fund_map, fund_hist, oi_hist,
                         macro_snap, btc_chg24, econ_feed, run_ts,
                         tradable_on, BLOCKED, venues_on=venues_on,
                         min_mcap=SHADOW_MCAP_FLOOR, prices=_prices)
        if _sym in charts_by_sym:
            shadow_coins_scanned += 1
        if sig:
            shadow_signals.append(sig)
    # --- Shadow tail, Phase 2 (2026-11-11, Nic): ranks 501-10,000.
    # Rotating fresh pages (see shadow_tail_pages) — the tail is
    # scored AFTER the live scan, so live results are in hand before
    # any throttling risk, same as the near shadow. Tail signals join
    # the same shadow_signals list and the same top-5 shadow ledger;
    # the ledger, scoreboard and grading are unchanged.
    # 95% is a GOAL to read, not a gate (Nic 2026-11-11): the shadow
    # grading weights cells by how predictive they grade out (win rate
    # + n, flagged at n>=20 by the win-rate bands in
    # proof_flagged_cells) — no 95% cutoff anywhere in this path, and
    # the Wilson 95% lower bound is display-only where shown.
    tail_diag = {'pages': [], 'coins_seen': 0, 'coins_scanned': 0,
                 'skipped_no_sparkline': 0, 'skipped_pegged_wrapped': 0,
                 'skipped_no_volume': 0, 'skipped_blocked': 0,
                 'skipped_no_price': 0, 'skipped_dup': 0,
                 'min_mcap_admitted': None}
    tail_pages, tail_next = shadow_tail_pages(
        (prior_tail_state or {}).get('next_page', SHADOW_TAIL_FIRST_PAGE))
    for _page in tail_pages:
        _mkts_page = fetch_json('https://api.coingecko.com/api/v3/coins/markets'
            f'?vs_currency=usd&order=market_cap_desc&per_page=250&page={_page}'
            '&price_change_percentage=1h,24h&sparkline=true')
        if not _mkts_page:
            continue
        tail_diag['pages'].append(_page)
        for c in _mkts_page:
            tail_diag['coins_seen'] += 1
            _sym = (c.get('symbol') or '').upper()
            if _sym in charts_by_sym:
                # Same symbol already scanned (bigger coin wins the
                # symbol) — the live chart already covers it.
                tail_diag['skipped_dup'] += 1
                continue
            _ok, _why = tail_coin_eligible(c, BLOCKED)
            if not _ok:
                tail_diag['skipped_' + _why] += 1
                continue
            _prices = sparkline_prices(
                (c.get('sparkline_in_7d') or {}).get('price'), run_ts)
            if _prices is None:
                # No usable sparkline — skip, never fetch (shadow is
                # display-only; a missing chart is not worth API budget).
                tail_diag['skipped_no_sparkline'] += 1
                continue
            sig = _scan_coin(c, charts_by_sym, fund_map, fund_hist, oi_hist,
                             macro_snap, btc_chg24, econ_feed, run_ts,
                             tradable_on, BLOCKED, venues_on=venues_on,
                             min_mcap=SHADOW_TAIL_MIN_MCAP, prices=_prices)
            if _sym in charts_by_sym:
                tail_diag['coins_scanned'] += 1
                _mc = c.get('market_cap') or 0
                if _mc and (tail_diag['min_mcap_admitted'] is None
                            or _mc < tail_diag['min_mcap_admitted']):
                    tail_diag['min_mcap_admitted'] = _mc
            if sig:
                shadow_signals.append(sig)
    shadow_tail_state = {'next_page': tail_next}
    shadow_coins_scanned += tail_diag['coins_scanned']
    shadow_signals.sort(key=lambda s: -abs(s['score']))
    shadow_longs = [s for s in shadow_signals if s['direction'] == 'LONG'][:5]
    shadow_shorts = [s for s in shadow_signals if s['direction'] == 'SHORT'][:5]
    print(f'  Shadow scan: {shadow_coins_scanned} coins '
          f'({tail_diag["coins_scanned"]} tail), '
          f'{len(shadow_longs)} shadow longs, {len(shadow_shorts)} shadow shorts; '
          f'tail pages {tail_diag["pages"]}, '
          f'min mcap admitted '
          f'${tail_diag["min_mcap_admitted"] or 0:,.0f}')

    # --- Stocks research track, Phase 1 (display-only + shadow
    # grading): 30 liquid US large-caps, Yahoo Finance v8 chart API
    # (keyless, verified). Phase 2 (2026-11-11, Nic): the universe
    # widens to the top 1,000 US-listed by market cap (Finviz
    # screener, day-cached) — the core 30 are scanned every run and
    # the other 970 rotate through in slices (see stock_feed).
    # Runs ONLY during US market hours
    # (9:30-16:00 ET, Mon-Fri) — outside hours the scan is skipped
    # entirely, no signals from stale data. Stock signals NEVER join
    # longs/shorts (no cards, no bar, no alerts) — the top 5 each way
    # are graded in the Proof Book only, in a separate stock ledger.
    # The stock thesis uses the stock shadow fee tier (commission-free,
    # 0.5% net floor) — see stock_feed; the live crypto gates are
    # untouched. Fail-open: a throttled Yahoo fetch just means fewer
    # stock signals that run.
    stock_longs, stock_shorts = [], []
    stock_symbols_scanned = 0
    stock_diag = {'market_open': False, 'scanned': 0, 'signals': 0,
                  'skipped': None, 'universe_size': 0, 'universe_diag': None,
                  'tail_slice': [], 'tail_scanned': 0}
    stock_tail_state = {'next_offset':
                        (prior_stock_tail_state or {}).get('next_offset', 0)}
    if stock_feed is not None:
        try:
            _mkt_open = stock_feed.us_market_open_now()
        except Exception:
            _mkt_open = False
        stock_diag['market_open'] = _mkt_open
        if _mkt_open:
            # Phase 2 (2026-11-11, Nic): top-1,000 US-listed by market
            # cap (day-cached Finviz refresh) + the rotating tail
            # slice. The core 30 are scanned every run; the tail
            # rotates so the full 1,000 is covered ~1.3x per trading
            # day. The refresh runs here — after the live scan, so a
            # slow Finviz day never delays live results.
            _universe1000, _universe_diag = [], 'not_loaded'
            try:
                _universe1000, _universe_diag = \
                    stock_feed.load_stock_universe_1000(
                        os.path.join(DATA_DIR, 'stock_universe_1000.json'))
            except Exception as _e:
                _universe_diag = f'load_failed: {_e}'
            _tail = [t for t in _universe1000
                     if t not in stock_feed.STOCK_UNIVERSE]
            _slice, _tail_next = stock_feed.stock_tail_slice(
                _tail, (prior_stock_tail_state or {}).get('next_offset', 0))
            stock_tail_state = {'next_offset': _tail_next}
            _scan_syms = list(dict.fromkeys(list(stock_feed.STOCK_UNIVERSE) + list(getattr(stock_feed, 'ETF_UNIVERSE', [])) + _slice))
            stock_diag['universe_size'] = len(_universe1000)
            stock_diag['universe_diag'] = _universe_diag
            stock_diag['tail_slice'] = \
                ([_slice[0], _slice[-1]] if _slice else [])
            stock_diag['tail_scanned'] = len(_slice)
            _stock_charts = {}
            # Backstop first: if the first symbol's latest candle is
            # >2h old the market is not really open (holiday list
            # stale, half day) — skip the whole scan rather than
            # scoring stale data.
            _probe = stock_feed.fetch_stock_candles(_scan_syms[0])
            if _probe:
                _age_h = (datetime.now(timezone.utc).timestamp()
                          - _probe['closes'][-1][0] / 1000) / 3600
                if _age_h > 2:
                    stock_diag['skipped'] = 'stale_candles'
                    _probe = None
            if _probe:
                _stock_charts[_scan_syms[0]] = _probe
                stock_symbols_scanned += 1
                for _sym in _scan_syms[1:]:
                    _cd = stock_feed.fetch_stock_candles(_sym)
                    if not _cd:
                        continue
                    _stock_charts[_sym] = _cd
                    stock_symbols_scanned += 1
            if _stock_charts:
                _stock_signals = []
                for _sym, _cd in _stock_charts.items():
                    _closes = _cd['closes']
                    _vols = [v for _, v in _cd['volumes']]
                    _stock_sig = stock_feed.scan_stock_with(
                        _sym, _closes, hourly_features, score_intraday,
                        balance_score, volumes=_vols, closes_7d=_closes)
                    if _stock_sig:
                        _stock_signals.append(_stock_sig)
                    # Keep the chart for grading (open stock entries
                    # grade on this same trading-hours path).
                    charts_by_sym[_sym] = _closes
                    mkt_by_sym[_sym] = {'price': _cd['last']}
                _stock_signals.sort(key=lambda s: -abs(s['score']))
                stock_longs = [s for s in _stock_signals
                               if s['direction'] == 'LONG'][:stock_feed.STOCK_TOP_N]
                stock_shorts = [s for s in _stock_signals
                                if s['direction'] == 'SHORT'][:stock_feed.STOCK_TOP_N]
                stock_diag['scanned'] = stock_symbols_scanned
                stock_diag['signals'] = len(_stock_signals)
            print(f'  Stock scan: {stock_symbols_scanned} symbols '
                  f'(universe {stock_diag["universe_size"]}, '
                  f'tail slice {stock_diag["tail_slice"]}), '
                  f'{len(stock_longs)} stock longs, '
                  f'{len(stock_shorts)} stock shorts')
        else:
            stock_diag['skipped'] = 'market_closed'
            print('  Stock scan: skipped (market closed)')

    # --- Stock plans (Nic 2026-12-06; levels widened 2026-12-07): a
    # stock signal now carries a plan built from its thesis levels —
    # same shape as the crypto plans, so the notifier can alert on it
    # the same way. The thesis levels are hourly-scaled for the 2h
    # Proof Book grade, but the plan is a 7-day swing, so its
    # stop/target are sized from DAILY volatility (stop 2.0x / target
    # 4.0x daily vol) — hourly levels sat inside a single day's normal
    # move (CMG Dec 7: stop -0.51%, target +0.77% vs daily vol 2.63%).
    # The thesis itself is untouched, so the 2h stock ledger keeps
    # grading the intraday signal. Stock signals still NEVER join
    # longs/shorts — they stay stock_longs / stock_shorts, and only
    # LONG plans alert as trades. The stock shadow fee tier is unchanged.
    for _s in stock_longs + stock_shorts:
        _sp = _plan_from_thesis(
            _s, 'stock', floor_pct=None, horizon='7-day swing',
            exit_days=7, price_source='yahoo',
            basis_note=('Stock shadow fee tier (commission-free, 0.5% net'
                        ' floor); 7-day swing horizon — stocks move slower'
                        ' than intraday crypto, so the thesis target gets'
                        ' a week, not 2 hours; Yahoo data delayed ~15 min'))
        if _sp is not None:
            _s['plan'] = _sp

    # --- Commodities track (Nic 2026-12-06): gold, silver, oil, gas,
    # copper, platinum, wheat, corn via Yahoo Finance v8 chart futures
    # tickers (keyless, same verified pattern as stock_feed). Futures
    # trade nearly 24h, so there is no market-hours gate — but a symbol
    # whose latest candle is >6h old is skipped (daily halt / weekend),
    # so no signal is ever scored on stale data. Commodity signals
    # NEVER join longs/shorts — the top 5 each way publish as
    # commodity_longs / commodity_shorts, each carrying a plan sized
    # from daily volatility (stop 2.0x / target 4.0x daily vol, Nic
    # 2026-12-08) with the 10% minimum target floor and a 7-day swing
    # horizon. Fail-open throughout: a throttled Yahoo fetch just
    # means fewer commodity signals that run.
    commodity_longs, commodity_shorts = [], []
    commodity_diag = {'scanned': 0, 'signals': 0, 'skipped': []}
    if commodity_feed is not None:
        try:
            _cm_charts = {}
            for _sym in commodity_feed.COMMODITY_UNIVERSE:
                _cd = commodity_feed.fetch_commodity_candles(_sym)
                if not _cd:
                    commodity_diag['skipped'].append(_sym)
                    continue
                _age_h = (datetime.now(timezone.utc).timestamp()
                          - _cd['closes'][-1][0] / 1000) / 3600
                if _age_h > 6:
                    commodity_diag['skipped'].append(_sym)
                    continue
                _cm_charts[_sym] = _cd
            _cm_signals = []
            for _sym, _cd in _cm_charts.items():
                _closes = _cd['closes']
                _vols = [v for _, v in _cd['volumes']]
                # Keep the chart for grading (open commodity entries
                # grade on this same hourly path — same pattern as the
                # stock track above).
                charts_by_sym[_sym] = _closes
                mkt_by_sym[_sym] = {'price': _cd['last']}
                _cm_sig = commodity_feed.scan_commodity_with(
                    _sym, _closes, hourly_features, score_intraday,
                    balance_score, volumes=_vols, closes_7d=_closes)
                if _cm_sig:
                    _cm_signals.append(_cm_sig)
            _cm_signals.sort(key=lambda s: -abs(s['score']))
            commodity_longs = [s for s in _cm_signals
                               if s['direction'] == 'LONG'][:commodity_feed.COMMODITY_TOP_N]
            commodity_shorts = [s for s in _cm_signals
                                if s['direction'] == 'SHORT'][:commodity_feed.COMMODITY_TOP_N]
            for _s in commodity_longs + commodity_shorts:
                _cp = _plan_from_thesis(
                    _s, 'commodity', floor_pct=MIN_TARGET_PCT,
                    horizon='7-day swing', exit_days=7,
                    price_source='yahoo',
                    basis_note=('Commodity shadow fee tier (commission-free,'
                                ' 0.5% net floor, same as stocks); 7-day'
                                ' swing horizon — commodities move slower'
                                ' than intraday crypto; Yahoo futures data'
                                ' delayed ~15 min'))
                if _cp is not None:
                    _s['plan'] = _cp
            commodity_diag['scanned'] = len(_cm_charts)
            commodity_diag['signals'] = len(_cm_signals)
            print(f"  Commodity scan: {commodity_diag['scanned']} symbols, "
                  f"{len(commodity_longs)} commodity longs, "
                  f"{len(commodity_shorts)} commodity shorts")
        except Exception as _e:
            commodity_diag['skipped'] = f'error: {_e}'
            print(f'  Commodity scan: failed ({_e})')

    # --- Movers scan (two tiers) over the full top-1,000 universe ---
    # 🚀 MOVER: already moving — |1h| >= 5% or |24h| >= 10%, mcap >= $100M.
    # 👀 WATCH: early signs — |1h| >= 3% AND (volume surge OR fresh inflection).
    #   Volume-surge approximation: CoinGecko gives only current 24h volume
    #   (no per-coin baseline), so "surge" = the coin's volume/market-cap
    #   ratio sits in the TOP QUARTILE of the scanned universe — unusually
    #   heavy trading relative to the coin's own size.
    #   Fresh inflection: 1h move >= 3% while the 24h trend is still against
    #   it (24h <= 0 for an up-turn, >= 0 for a down-turn) — the turn is
    #   starting before the daily numbers confirm it.
    def mover_fields(c, direction):
        out = {
            'id': c['id'],
            'asset': (c['symbol'] or '').upper(),
            'name': c.get('name') or (c['symbol'] or '').upper(),
            'price': c.get('current_price') or 0,
            'chg_1h': round(c.get('price_change_percentage_1h_in_currency') or 0, 2),
            'chg_24h': round(c.get('price_change_percentage_24h_in_currency')
                             if c.get('price_change_percentage_24h_in_currency') is not None
                             else (c.get('price_change_percentage_24h') or 0), 2),
            'market_cap': c.get('market_cap') or 0,
            'high_24h': c.get('high_24h'),
            'low_24h': c.get('low_24h'),
            'direction': direction,
            'tradable': tradable_on((c['symbol'] or '').upper()),
            'venues': venues_on((c['symbol'] or '').upper()),
            'info_url': f"https://www.coingecko.com/en/coins/{c['id']}",
        }
        # Auction-market balance from the 7d sparkline (no hourly volumes on
        # the markets payload — 2-component read, weights renormalize).
        # Display only — never a buy input.
        _spark7 = [p for p in ((c.get('sparkline_in_7d') or {}).get('price') or [])
                   if p is not None]
        # 7d move from the sparkline (artifact guard: the sim re-checks
        # is_feed_artifact on chg_24h + chg_7d; QFI-class prints trip it).
        out['chg_7d'] = (round((_spark7[-1] - _spark7[0]) / _spark7[0] * 100, 2)
                         if len(_spark7) >= 2 and _spark7[0] else None)
        _bs, _bs_parts = balance_score(_spark7[-24:], closes_7d=_spark7)
        out['balance_score'] = _bs
        out['balance_parts'] = _bs_parts
        out['coiled'] = bool(_bs is not None and _bs >= COILED_THRESHOLD)
        # Milestone 2 econ pack, TPO mode (closes only, no hourly volumes —
        # time-at-price zones instead of volume-weighted). Display only.
        out['econ'] = None
        if econ_feed is not None:
            try:
                _coil_m = None
                if _spark7 and len(_spark7) >= 48:
                    _bn, _ = balance_score(_spark7[-24:], closes_7d=_spark7)
                    _bp, _ = balance_score(_spark7[-48:-24], closes_7d=_spark7)
                    if _bn is not None and _bp is not None:
                        _coil_m = round(_bn - _bp, 3)
                _frow_m = (fund_map or {}).get(out['asset']) or {}
                _, _econ_m = econ_feed.compute_econ({
                    'mode': 'tpo', 'asset': out['asset'], 'price': out['price'],
                    'closes': _spark7,
                    'funding_score': _frow_m.get('score'),
                    'fund_hist': fund_hist, 'oi_hist': oi_hist,
                    'chg_1h': out.get('chg_1h'), 'now_ts': run_ts,
                    'coil_delta': _coil_m, 'macro_snap': macro_snap, 'volume_24h_usd': c.get('total_volume'), 'market_cap': c.get('market_cap'),
                    'btc_chg24': btc_chg24, 'fg_now': None,
                })
                out['econ'] = _econ_m
            except Exception:
                out['econ'] = None
        return out
    # `scanned` is defined above (before the feeds) so the funding/OI
    # calls see it; it anchors the ratio quartile and the scan entries.
    ratios = sorted((c.get('total_volume') or 0) / c['market_cap']
                    for c in scanned if c.get('market_cap'))
    vol_q3 = ratios[int(len(ratios) * 0.75)] if ratios else float('inf')
    vol_q90 = ratios[int(len(ratios) * 0.90)] if ratios else float('inf')
    vol_med = ratios[len(ratios) // 2] if ratios else float('inf')
    # Accumulation history upkeep: append this run's observation for every
    # scanned coin, keep the last 6, prune coins not in the latest scan.
    now_iso = datetime.now(timezone.utc).isoformat()
    new_history = {}
    for c in scanned:
        sym = (c['symbol'] or '').upper()
        obs = {'t': now_iso,
               'price': _sig(c.get('current_price') or 0),
               'vol24h': _sig(c.get('total_volume') or 0),
               'vol_ratio': _sig((c.get('total_volume') or 0) / c['market_cap'])}
        new_history[sym] = ((prior_history.get(sym) or []) + [obs])[-6:]
    movers, watch = [], []
    for c in scanned:
        chg1 = c.get('price_change_percentage_1h_in_currency') or 0
        chg24 = c.get('price_change_percentage_24h_in_currency')
        if chg24 is None:
            chg24 = c.get('price_change_percentage_24h') or 0
        if abs(chg1) >= 5 or abs(chg24) >= 10:
            direction = ('UP' if chg24 > 0 else 'DOWN') if abs(chg24) >= abs(chg1) \
                        else ('UP' if chg1 > 0 else 'DOWN')
            movers.append(mover_fields(c, direction))
            continue  # a mover is never also a watch item
        vol_ratio = (c.get('total_volume') or 0) / c['market_cap'] if c.get('market_cap') else 0
        listed = False
        if abs(chg1) >= 3:
            surge = vol_ratio >= vol_q3
            inflection = (chg1 >= 3 and chg24 <= 0) or (chg1 <= -3 and chg24 >= 0)
            if surge or inflection:
                w = mover_fields(c, 'UP' if chg1 > 0 else 'DOWN')
                w['watch_reason'] = ('volume surge' if surge else '') + \
                    (' + ' if surge and inflection else '') + \
                    ('fresh inflection' if inflection else '')
                watch.append(w)
                listed = True
        # Strong day (additive): +8%+ over 24h in steps, still moving the
        # same way this hour, at least median volume — CVX case 2026-10-20:
        # +9.24% 24h with no +3% hour tripped neither movers nor watch.
        if not listed and strong_day(chg24, chg1, vol_ratio, vol_med):
            w = mover_fields(c, 'UP' if chg24 > 0 else 'DOWN')
            w['watch_reason'] = (f"Strong day building — {chg24:+.0f}% in 24h and still "
                                 f"{'rising' if chg24 > 0 else 'falling'} this hour")
            watch.append(w)
    movers.sort(key=lambda m: -abs(m['chg_24h']))
    watch.sort(key=lambda m: -abs(m['chg_1h']))
    movers, watch = movers[:10], watch[:10]
    print(f'  Movers scan: {len(movers)} movers, {len(watch)} watching (of {len(scanned)} scanned)')

    # --- Trade plans (Nic 2026-10-20: "Where is buy target, sell target and
    # stop loss target?") ---
    # UP movers get a LONG plan from build_mover_plan. DOWN movers get no buy
    # plan (Nic trades long-only) plus a note. Watch items: only the top 3 by
    # |chg_1h| (the list is already sorted that way) get plans the same way;
    # the rest carry plan: null with no note — the plan appears when they
    # graduate to movers.
    def attach_plan(m, with_note=True):
        if m['direction'] != 'UP':
            m['plan'] = None
            if with_note:
                m['plan_note'] = 'Falling mover — no buy plan (long-only). Watch for reversal.'
            return
        vol = vol_by_id.get(m.get('id')) or median_vol
        fentry = fund_map.get(m.get('asset')) or {}
        oflow = None
        if oi_flow is not None:
            try:
                oflow = oi_flow.flow_for(m.get('asset'), oi_hist,
                                         m.get('chg_1h'), run_ts)
            except Exception:
                oflow = None
        # Plan entry is the Coinbase spot (what Nic can trade at), not
        # the CoinGecko aggregate — resolve_plan_price falls back to
        # CoinGecko and flags it when Coinbase has no price.
        _pp, _ps = resolve_plan_price(m.get('asset'), m.get('price') or 0,
                                      cb_prices)
        m['plan'] = build_mover_plan(_pp, vol,
                                     chg_1h=m.get('chg_1h'),
                                     chg_24h=m.get('chg_24h'),
                                     rsi=rsi_by_id.get(m.get('id')),
                                     funding_score=fentry.get('score'),
                                     funding_ann_pct=fentry.get('ann_pct'),
                                     oi_score=(oflow or {}).get('score'),
                                     oi_chg_1h_pct=(oflow or {}).get('oi_chg_1h_pct'),
                                     asset=m.get('asset'))
        m['live_price'] = _pp
        if m['plan'] is not None:
            m['plan']['price_source'] = _ps
        if fentry:
            m['funding'] = {'ann_pct': fentry['ann_pct'],
                            'score': fentry['score']}
        if oflow:
            m['oi_flow'] = oflow
        if m['plan'] is None and with_note:
            if vol and not clears_fee_floor(vol):
                m['plan_note'] = ('Target below fee floor — '
                                  'no plan at this fee tier.')
            else:
                m['plan_note'] = 'Plan unavailable — price feed hiccup.'
    for m in movers:
        attach_plan(m)
    # Mover BUY gate (Dec 12 PONS): fresh-price recheck + coil/trap
    # context stamped on every mover; JS + notifier read mover_gate.
    # No coil = shadow-only, failed recheck = fake-out (sealed below).
    for m in movers:
        if mover_gate is not None:
            m['mover_gate'] = mover_gate.evaluate_mover(m)
    for w in watch[:3]:
        attach_plan(w)
    for w in watch[3:]:
        w['plan'] = None

    # --- Pre-move accumulation (🔭 Setting Up) ---
    # Fires BEFORE the jump: volume building while price is still quiet.
    # Coins already flagged as movers are excluded (they already moved).
    # History warms up over the first ~2-3 hourly runs after deploy —
    # until a coin has >= 3 observations spanning >= 2h it cannot flag.
    mover_syms = {m['asset'] for m in movers}
    now_dt = datetime.now(timezone.utc)
    accum = []
    for c in scanned:
        sym = (c['symbol'] or '').upper()
        if sym in mover_syms:
            continue
        chg1 = c.get('price_change_percentage_1h_in_currency') or 0
        vol_ratio = (c.get('total_volume') or 0) / c['market_cap'] if c.get('market_cap') else 0
        res = accum_reason(new_history.get(sym) or [], vol_ratio, vol_q90, chg1, now_dt)
        is_track = False
        if not res:
            res = track_reason(new_history.get(sym) or [], vol_ratio, vol_med, chg1, now_dt)
            is_track = bool(res)
        if not res:
            continue
        reason, growth, drift = res
        a = mover_fields(c, 'UP' if chg1 >= 0 else 'DOWN')
        a.pop('direction', None)  # accumulation has no direction call yet
        a.update({
            'chg_1h': round(chg1, 2),
            'vol_growth_pct': growth,
            'price_drift_pct': drift,
            'vol_ratio': _sig(vol_ratio),
            'watch_reason': reason,
            'track': is_track,
        })
        # Trigger plan from the same sparkline vol map as mover plans
        # (median fallback included); plan stays None when no
        # volatility exists anywhere or when the gross target can't
        # clear the fee floor (build_accum_plan gates both) — the
        # alert then shows WATCH.
        _pp, _ps = resolve_plan_price(a.get('asset'), a['price'], cb_prices)
        a['plan'] = build_accum_plan(_pp,
                                     vol_by_id.get(c.get('id')) or median_vol,
                                     c.get('high_24h'),
                                     asset=a.get('asset'))
        if a['plan'] is not None:
            a['plan']['price_source'] = _ps
        accum.append(a)
    accum.sort(key=lambda a: (not a['tradable'], not a.get('track'), -a['vol_growth_pct']))
    accum = accum[:8]
    print(f'  Accumulation scan: {len(accum)} setting up')

    # --- Coiled pre-move plans (🌀 Coil) ---
    # The coil is the earliest signal: a coin compressing before the
    # move, price still quiet (chg_24h < 5%). The balance read is
    # display-only for the score and the buy gates — but at Nic's Dec 6
    # direction ("notify me before it happens") it now feeds a plan:
    # entry is the CURRENT price, buy the squeeze now, not a breakout
    # trigger above it (the accum trigger sits above spot and mostly
    # never fires). A coiling coin need not be in watch/accum — FET
    # dropped out of both lists Dec 6 yet stayed coiled — so this scans
    # the full universe with the cheap sparkline balance read and only
    # builds a full entry for coins that qualify. Fee floor and net
    # gate apply (build_coil_plan); a coin that can't clear them ships
    # no plan, never invented numbers.
    coils = []
    for c in scanned:
        sym = (c['symbol'] or '').upper()
        chg24 = c.get('price_change_percentage_24h_in_currency')
        if chg24 is None:
            chg24 = c.get('price_change_percentage_24h') or 0
        if chg24 >= 5:
            continue  # already ran — not before the move
        _spark7 = [p for p in ((c.get('sparkline_in_7d') or {}).get('price') or [])
                   if p is not None]
        _bs, _ = balance_score(_spark7[-24:], closes_7d=_spark7)
        if _bs is None or _bs < COILED_THRESHOLD:
            continue
        if not tradable_on(sym):
            continue  # Nic can only act on Coinbase / Crypto.com
        co = mover_fields(c, 'UP')
        co.pop('direction', None)  # a coil has no direction call yet
        co['coil'] = True
        # Charge first: it sets the plan window (Dec 12 timing fix).
        co['coil_charge'] = coil_charge(_spark7)
        _pp, _ps = resolve_plan_price(co.get('asset'), co['price'], cb_prices)
        co['plan'] = build_coil_plan(
            _pp, vol_by_id.get(c.get('id')) or median_vol,
            asset=co.get('asset'),
            charge_score=(co['coil_charge'] or {}).get('score'))
        if co['plan'] is not None:
            co['plan']['price_source'] = _ps
        if co['plan'] is None:
            continue
        coils.append(co)
    # Cap first (top 5 by balance_score — headroom past the notifier's
    # top-3 cap, so a 4th coil still surfaces and gets graded), then
    # attach: every consumer (the `coils` list, the `coil_plan` on
    # watch/accum items, the Proof Book) reads the same capped list.
    coils.sort(key=lambda co: -(co.get('balance_score') or 0))
    coils = coils[:5]
    # Coil Charge (display-only): how loaded, computed only for the
    # capped list from each coin's 7d sparkline.
    _spark_by_sym = {}
    for c in scanned:
        _spark_by_sym[(c['symbol'] or '').upper()] = [
            p for p in ((c.get('sparkline_in_7d') or {}).get('price')
                        or []) if p is not None]
    for co in coils:
        if not co.get('coil_charge'):
            co['coil_charge'] = coil_charge(
                _spark_by_sym.get(co['asset']))
    # Attach the coil plan to the same asset wherever it already appears
    # in watch/accum (additive — the breakout trigger plan in `plan`
    # stays as-is; the coil plan rides in `coil_plan`).
    _coil_by_sym = {co['asset']: co['plan'] for co in coils}
    _charge_by_sym = {co['asset']: co.get('coil_charge')
                      for co in coils}
    for _coll in (watch, accum):
        for _it in _coll:
            _cp = _coil_by_sym.get((_it or {}).get('asset'))
            if _cp:
                _it['coil_plan'] = _cp
                _it['coil_charge'] = _charge_by_sym.get(
                    (_it or {}).get('asset'))
    print(f'  Coil scan: {len(coils)} coiling with a plan')

    # --- Price-action pattern track, Phase 1 (display-only research) ---
    # Kraken public OHLC (keyless, interval=60) for the bounded
    # universe: assets with active plans + movers + watch + setting-up,
    # capped at 30 symbols/run. One pull, two consumers: the candles
    # land in intraday.json['pattern_candles'] for the manipulation
    # track to read without a second fetch. Fail-open throughout: no
    # candles -> no patterns -> no card lines, no exceptions — and
    # this block NEVER records a gate event (diagnostic-only; it must
    # never trip the circuit breaker).
    pattern_candles = prior_pattern_candles
    patterns = {}
    pattern_diag = {'symbols_requested': 0, 'symbols_with_candles': 0,
                    'tags': 0, 'error': None}
    if pattern_feed is not None:
        try:
            _syms = []
            for _src in (longs, shorts, movers, watch, accum):
                for _it in _src:
                    _s = (_it or {}).get('asset')
                    if _s and _s not in _syms:
                        _syms.append(_s)
            _syms = _syms[:pattern_feed.MAX_SYMBOLS_PER_RUN]
            pattern_diag['symbols_requested'] = len(_syms)
            _fetched = pattern_feed.fetch_ohlc(fetch_json, _syms)
            pattern_candles = pattern_feed.update_pattern_candles(
                prior_pattern_candles, _fetched)
            patterns = pattern_feed.detect_for_universe(pattern_candles)
            pattern_diag['symbols_with_candles'] = len(pattern_candles)
            pattern_diag['tags'] = sum(len(v) for v in patterns.values())
            # Display-only tags ride on the cards that carry the asset.
            for _coll in (longs, shorts, movers, watch, accum):
                for _it in _coll:
                    _tg = patterns.get((_it or {}).get('asset'))
                    if _tg:
                        _it['patterns'] = _tg
            print(f"  Patterns: {pattern_diag['tags']} tags on "
                  f"{len(patterns)} assets "
                  f"({pattern_diag['symbols_with_candles']} candle sets)")
        except Exception as e:
            # Diagnostic only — a broken pattern feed degrades to
            # "no patterns", never a dead run, never a gate event.
            pattern_diag['error'] = str(e)[:200]
            patterns = {}
            pattern_candles = prior_pattern_candles
            print(f'  [warn] pattern feed failed (fail-open): {e}')

    # --- OKX derivatives track, Phase 1 (display-only research) ---
    # Second funding/OI venue (Binance 451s / Bybit 403s from here) +
    # the long/short account ratio the engine has never had. Per-coin
    # funding (+z vs its own 33d history), OI (+1h/24h changes from
    # the cross-run store), L/S ratio, and OKX-vs-Kraken funding
    # dispersion. Fail-open throughout: no data -> no OKX section,
    # no exceptions — and this block NEVER records a gate event
    # (diagnostic-only; it must never trip the circuit breaker).
    okx_map = {}
    okx_oi_hist = prior_okx_oi_history
    okx_unlisted = prior_okx_unlisted
    okx_diag = {'coins_requested': 0, 'coins_with_funding': 0,
                'coins_skipped_unlisted': 0,
                'dispersion': {}, 'error': None}
    if okx_feed is not None:
        try:
            _syms = []
            for _src in (longs, shorts, movers, watch, accum):
                for _it in _src:
                    _s = (_it or {}).get('asset')
                    if _s and _s not in _syms:
                        _syms.append(_s)
            _syms = _syms[:okx_feed.MAX_COINS_PER_RUN]
            okx_diag['coins_requested'] = len(_syms)
            # Confirmed-unlisted coins (51001 within the last 7d)
            # are skipped, not re-probed: same all-None row, zero
            # requests. Expired entries re-probe, so a later OKX
            # listing is picked up.
            _skip = okx_feed.unlisted_due(prior_okx_unlisted, run_ts)
            okx_diag['coins_skipped_unlisted'] = len(
                _skip.intersection(_syms))
            okx_map = okx_feed.fetch_all(fetch_json, _syms, skip=_skip)
            okx_unlisted = okx_feed.record_unlisted(
                prior_okx_unlisted, okx_map, run_ts, skipped=_skip)
            okx_oi_hist = okx_feed.update_oi_history(
                prior_okx_oi_history, okx_map, run_ts)
            _disp = okx_feed.dispersion_map(okx_map, fund_map)
            okx_diag['dispersion'] = _disp
            for _asset, _row in okx_map.items():
                _chg = okx_feed.oi_changes(_asset, okx_oi_hist, run_ts)
                if _chg:
                    _row.update(_chg)
                if _asset in _disp:
                    _row['funding_dispersion_pct'] = _disp[_asset]
            okx_diag['coins_with_funding'] = sum(
                1 for r in okx_map.values()
                if (r or {}).get('funding_rate') is not None)
            # Display-only OKX entries ride on the cards that carry
            # the asset (the Picks page reads intraday.json['okx']).
            for _coll in (longs, shorts, movers, watch, accum):
                for _it in _coll:
                    _ok = okx_map.get((_it or {}).get('asset'))
                    if _ok:
                        _it['okx'] = _ok
            print(f"  {okx_feed.pulse_line(okx_map)}")
        except Exception as e:
            # Diagnostic only — a broken OKX feed degrades to
            # "no OKX data", never a dead run, never a gate event.
            okx_diag['error'] = str(e)[:200]
            okx_map = {}
            okx_oi_hist = prior_okx_oi_history
            okx_unlisted = prior_okx_unlisted
            print(f'  [warn] OKX feed failed (fail-open): {e}')

    # --- Deribit options track, Phase 1 (display-only research) ---
    # The engine's only volatility data: BTC/ETH options from
    # Deribit's public book summary (keyless). 30-day ATM IV,
    # 25-delta put-call skew, put/call OI, and max-pain distance.
    # The DVOL index endpoints 400 from here, so ATM IV is computed
    # from the book (see deribit_feed). Fail-open throughout: no
    # data -> no Deribit section, no exceptions — and this block
    # NEVER records a gate event (diagnostic-only; it must never
    # trip the circuit breaker).
    deribit_map = {}
    deribit_diag = {'currencies_requested': 0, 'currencies_ok': 0,
                    'error': None}
    if deribit_feed is not None:
        try:
            deribit_map = deribit_feed.fetch_all(
                fetch_json, deribit_feed.CURRENCIES)
            deribit_diag['currencies_requested'] = len(
                deribit_feed.CURRENCIES)
            deribit_diag['currencies_ok'] = sum(
                1 for r in deribit_map.values()
                if (r or {}).get('atm_iv') is not None)
            # Display-only Deribit entries ride on the cards that
            # carry the currency (the Picks page reads
            # intraday.json['deribit']).
            for _coll in (longs, shorts, movers, watch, accum):
                for _it in _coll:
                    _db = deribit_map.get((_it or {}).get('asset'))
                    if _db:
                        _it['deribit'] = _db
            print(f"  {deribit_feed.pulse_line(deribit_map)}")
        except Exception as e:
            # Diagnostic only — a broken Deribit feed degrades to
            # "no Deribit data", never a dead run, never a gate event.
            deribit_diag['error'] = str(e)[:200]
            deribit_map = {}
            print(f'  [warn] Deribit feed failed (fail-open): {e}')

    # --- DeFiLlama stablecoin / TVL track, Phase 1 (display-only research) ---
    # The liquidity proxy the engine has never had: circulating
    # stablecoin supply ("dry powder") + DeFi TVL. Current values
    # come from two small calls every run; the 7d/24h changes come
    # from the heavy daily history endpoints, fetched at most once a
    # day and cached (same day-cache trick as the cycle track). The
    # USDT+USDC change rides the cross-run history store — no
    # per-asset history endpoint exists, so it warms up over the
    # first week and reads "no data" until then. Fail-open
    # throughout: no data -> no DeFiLlama section, no exceptions —
    # and this block NEVER records a gate event (diagnostic-only; it
    # must never trip the circuit breaker).
    defillama_snapshot = {'current': {}, 'daily': {}, 'usdt_usdc': {}}
    defillama_hist = prior_defillama_history
    defillama_cache = (prior_defillama_cache
                       if isinstance(prior_defillama_cache, dict) else {})
    defillama_diag = {'daily_cached': False, 'error': None}
    if defillama_feed is not None:
        try:
            _today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
            _cur = defillama_feed.fetch_current(fetch_json)
            if defillama_cache.get('date') != _today:
                _daily = defillama_feed.fetch_daily_changes(fetch_json)
                defillama_cache = {'date': _today, 'daily': _daily}
            else:
                defillama_diag['daily_cached'] = True
            defillama_hist = defillama_feed.update_supply_history(
                prior_defillama_history, _cur.get('usdt_usdc'), run_ts)
            _usdt_usdc = defillama_feed.usdt_usdc_changes(
                defillama_hist, run_ts)
            defillama_snapshot = {
                'current': _cur,
                'daily': defillama_cache.get('daily') or {},
                'usdt_usdc': _usdt_usdc}
            defillama_diag['error'] = _cur.get('error')
            print(f"  {defillama_feed.pulse_line(defillama_snapshot)}")
        except Exception as e:
            # Diagnostic only — a broken DeFiLlama feed degrades to
            # "no DeFiLlama data", never a dead run, never a gate event.
            defillama_diag['error'] = str(e)[:200]
            defillama_snapshot = {'current': {}, 'daily': {},
                                  'usdt_usdc': {}}
            defillama_hist = prior_defillama_history
            defillama_cache = (prior_defillama_cache if isinstance(
                prior_defillama_cache, dict) else {})
            print(f'  [warn] DeFiLlama feed failed (fail-open): {e}')

    # --- FRED macro track, Phase 1 (display-only research) ---
    # Yield curve + Fed liquidity + real rate + dollar + HY spread,
    # from FRED's keyless graph-CSV endpoint (one small date-bounded
    # CSV per series, day-cached — macro moves slowly). Fail-open
    # throughout: no state -> no pulse, no candidates, no exceptions
    # — and this block NEVER records a gate event (diagnostic-only;
    # it must never trip the circuit breaker).
    fred_snapshot = {}
    fred_cache = (prior_fred_cache
                  if isinstance(prior_fred_cache, dict) else {})
    fred_diag = {'cached': False, 'error': None}
    if fred_feed is not None:
        try:
            _today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
            if fred_cache.get('date') != _today:
                _series = fred_feed.fetch_all(fetch_text)
                fred_snapshot = fred_feed.compute_snapshot(_series)
                fred_cache = {'date': _today, 'snapshot': fred_snapshot}
                fred_diag['cached'] = True
            else:
                fred_snapshot = fred_cache.get('snapshot') or {}
            print(f"  {fred_feed.pulse_line(fred_snapshot)}")
        except Exception as e:
            # Diagnostic only — a broken FRED feed degrades to
            # "no FRED data", never a dead run, never a gate event.
            fred_diag['error'] = str(e)[:200]
            fred_snapshot = {}
            fred_cache = (prior_fred_cache if isinstance(
                prior_fred_cache, dict) else {})
            print(f'  [warn] FRED feed failed (fail-open): {e}')

    # --- Psychology track, Phase 1 (display-only research) ---
    # Scare Score: fear headline (GDELT tone/volume, hourly) ->
    # panic (F&G / Cboe put/call / VIX, day-cached) -> accumulation
    # (BTC ETF net flows $, day-cached) -> relief (tone recovering).
    # Fail-open throughout: no data -> stage unconfirmed, never a
    # guess, never an exception — and this block NEVER records a
    # gate event (diagnostic-only; it must never trip the breaker).
    psych_snapshot = {}
    psych_cache = (prior_psych_cache
                   if isinstance(prior_psych_cache, dict) else {})
    psych_history = prior_psych_history
    psych_diag = {'daily_cached': False, 'error': None}
    if psych_feed is not None:
        try:
            _today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
            if psych_cache.get('date') != _today:
                _daily = psych_feed.fetch_daily(fetch_json, fetch_text)
                psych_cache = {'date': _today, 'daily': _daily}
            else:
                psych_diag['daily_cached'] = True
            # GDELT 429s in Dec 2026 tests and fetch_json's bounded
            # retry would stall each of the 4 queries ~40s; a
            # single-attempt text fetch bounds the leg and fails
            # open to "stage unconfirmed" instead.
            def _gdelt_json(url):
                try:
                    return json.loads(fetch_text(url, timeout=12)
                                      or 'null')
                except Exception:
                    return None
            _headline = psych_feed.fetch_headlines(
                _gdelt_json, run_ts)
            psych_snapshot = psych_feed.build_snapshot(
                _headline, psych_cache.get('daily') or {},
                datetime.now(timezone.utc).isoformat())
            psych_history = psych_feed.update_history(
                prior_psych_history, psych_snapshot, run_ts)
            print(f"  {psych_feed.pulse_line(psych_snapshot)}")
        except Exception as e:
            psych_diag['error'] = str(e)[:200]
            psych_snapshot = {}
            psych_cache = (prior_psych_cache
                           if isinstance(prior_psych_cache, dict)
                           else {})
            psych_history = prior_psych_history
            print(f'  [warn] Psych feed failed (fail-open): {e}')

    # --- Grants radar (display-only, day-cached) ---
    # Official Grants.gov search2, keyless. Grants move on days:
    # one fetch set per UTC day, cached in grants_cache. Fail-open,
    # never a gate event, never files anything.
    grants_snapshot = {}
    grants_cache = (prior_grants_cache
                    if isinstance(prior_grants_cache, dict) else {})
    grants_diag = {'cached': False, 'error': None}
    if grants_feed is not None:
        try:
            _today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
            if grants_cache.get('date') != _today:
                grants_snapshot = grants_feed.fetch_radar()
                grants_cache = {'date': _today,
                                'snapshot': grants_snapshot}
            else:
                grants_diag['cached'] = True
                grants_snapshot = grants_cache.get('snapshot') or {}
            print(f"  {grants_feed.pulse_line(grants_snapshot.get('rows') or [], grants_snapshot.get('hit_counts'))}")
        except Exception as e:
            grants_diag['error'] = str(e)[:200]
            grants_snapshot = (grants_cache.get('snapshot') or {})
            print(f'  [warn] Grants feed failed (fail-open): {e}')

    # --- Positioning legs: Hyperliquid + FINRA (shadow only) ---
    # HL: one keyless POST per run for the whole perp universe;
    # annotates coils. FINRA: official daily short-volume file,
    # day-cached, only scanned stock symbols stored. Neither leg
    # gates, alerts, or moves confidence — sealed shadow grading
    # only (proof_positioning_candidates below).
    hl_map = {}
    finra_cache = (prior_finra_cache
                   if isinstance(prior_finra_cache, dict) else {})
    finra_snapshot = {'date': finra_cache.get('file_date'),
                      'rows': finra_cache.get('rows') or {}}
    positioning_diag = {'hl_coins': 0, 'finra_symbols': 0,
                        'finra_cached': False, 'error': None}
    if positioning_feed is not None:
        try:
            hl_map = positioning_feed.fetch_hyperliquid()
            positioning_diag['hl_coins'] = len(hl_map)
            for _co in coils:
                _row = hl_map.get((_co.get('asset') or '').upper())
                if _row:
                    _co['hyperliquid'] = _row
            _stock_syms = sorted({
                (it.get('asset') or '').upper()
                for it in (stock_longs + stock_shorts)
                if it.get('asset')})
            _today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
            if _stock_syms and finra_cache.get('date') != _today:
                finra_snapshot = positioning_feed.fetch_finra(
                    fetch_text, _stock_syms)
                finra_cache = {'date': _today,
                               'file_date': finra_snapshot.get('date'),
                               'rows': finra_snapshot.get('rows') or {}}
            else:
                positioning_diag['finra_cached'] = True
            positioning_diag['finra_symbols'] = len(
                finra_snapshot.get('rows') or {})
            for _it in (stock_longs + stock_shorts):
                _row = (finra_snapshot.get('rows') or {}).get(
                    (_it.get('asset') or '').upper())
                if _row:
                    _it['finra_short_volume'] = _row
            print(f"  {positioning_feed.pulse_line(hl_map, finra_snapshot)}")
        except Exception as e:
            positioning_diag['error'] = str(e)[:200]
            print(f'  [warn] Positioning feed failed (fail-open): {e}')

    # --- Cycle research track, Phase 1 (display-only research) ---
    # Today's cycle state: BTC daily closes via Kraken public OHLC
    # (interval=1440, forming day dropped), dominance via CoinGecko
    # /global and Fear & Greed via Alternative.me — both day-cached in
    # intraday.json['cycle_cache'] so the hourly runs make at most one
    # call each per day. The 30-day dominance change reads the cached
    # daily dominance history (warms up over the first month: until a
    # 30-day-old value exists, the DOM band is "no data"). Fail-open
    # throughout: no state -> no pulse, no candidates, no exceptions
    # — and this block NEVER records a gate event (diagnostic-only; it
    # must never trip the circuit breaker).
    cycle_state = None
    cycle_btc_daily = prior_cycle_btc_daily
    cycle_cache = prior_cycle_cache if isinstance(prior_cycle_cache,
                                                  dict) else {}
    cycle_dom_history = prior_cycle_dom_history
    cycle_diag = {'btc_closes': 0, 'dom': None, 'fng': None, 'error': None}
    if cycle_feed is not None:
        try:
            _today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
            _fetched_daily = cycle_feed.fetch_btc_daily(fetch_json)
            cycle_btc_daily = cycle_feed.update_btc_daily_store(
                prior_cycle_btc_daily, _fetched_daily)
            cycle_diag['btc_closes'] = len(cycle_btc_daily)
            # refresh_day_cache retries a same-day None (failed fetch)
            # instead of day-caching the failure until tomorrow.
            cycle_cache = cycle_feed.refresh_day_cache(
                cycle_cache, _today, fetch_json)
            _dom_now = cycle_cache.get('dominance')
            _fng_now = cycle_cache.get('fng')
            if _dom_now is not None:
                cycle_dom_history = cycle_feed.update_dom_history(
                    cycle_dom_history, _today, _dom_now)
            _dom_30 = cycle_feed.dom_30d_ago(cycle_dom_history, _today)
            cycle_state = cycle_feed.compute_state(
                _today, cycle_btc_daily, _dom_now, _dom_30, _fng_now)
            cycle_diag['dom'] = _dom_now
            cycle_diag['fng'] = _fng_now
            print(f"  Cycle pulse: {cycle_feed.pulse_line(cycle_state)}")
        except Exception as e:
            # Diagnostic only — a broken cycle feed degrades to
            # "no cycle data", never a dead run, never a gate event.
            cycle_diag['error'] = str(e)[:200]
            cycle_state = None
            cycle_btc_daily = prior_cycle_btc_daily
            print(f'  [warn] cycle feed failed (fail-open): {e}')

    # --- Manipulation research track, Phase 1 (display-only research) ---
    # CMI + SuperTrend per asset, computed from the SHARED
    # pattern_candles store (one Kraken OHLC pull, two consumers —
    # this module makes no fetch of its own). No candles -> no CMI
    # -> no pulse, no candidates, no exceptions — and this block
    # NEVER records a gate event (diagnostic-only; it must never
    # trip the circuit breaker). The CMI > 0.50 exit trigger is a
    # display-only suggestion here; it never auto-closes engine plans.
    cmi = {}
    cmi_pulse = None
    cmi_diag = {'assets': 0, 'confluence': 0, 'traps': 0, 'error': None}
    if cmi_feed is not None:
        try:
            cmi = cmi_feed.detect_for_universe(pattern_candles)
            cmi_pulse = cmi_feed.regime_pulse(cmi)
            cmi_diag['assets'] = len(cmi)
            cmi_diag['confluence'] = sum(
                1 for v in cmi.values() if v.get('confluence'))
            cmi_diag['traps'] = sum(
                1 for v in cmi.values() if v.get('trap'))
            # Display-only CMI entries ride on the cards that carry
            # the asset (the Picks page reads intraday.json['cmi']
            # for the pulse; the per-card copy serves detail pages).
            for _coll in (longs, shorts, movers, watch, accum):
                for _it in _coll:
                    _cm = cmi.get((_it or {}).get('asset'))
                    if _cm:
                        _it['cmi'] = _cm
            print(f"  Manipulation pulse: {cmi_feed.pulse_line(cmi)}")
        except Exception as e:
            # Diagnostic only — a broken CMI feed degrades to
            # "no CMI data", never a dead run, never a gate event.
            cmi_diag['error'] = str(e)[:200]
            cmi = {}
            cmi_pulse = None
            print(f'  [warn] CMI feed failed (fail-open): {e}')

    # --- 📒 Proof Book: grade yesterday's calls before recording today's
    # (a call is never graded in the same run that creates it, so the
    # trailing-24h windows can't credit a pre-entry move) ---
    proof = list(prior_proof)
    cycle_record = list(prior_cycle_record)
    cmi_record = list(prior_cmi_record)
    shadow_record = list(prior_shadow_record)
    stock_record = list(prior_stock_record)
    commodity_record = list(prior_commodity_record)
    psych_record = list(prior_psych_record)
    # Pattern-flood fix (Nic 2026-12-08): pattern entries that rode
    # in the main record before the split move to the pattern ledger
    # — history is preserved and grading continues there; the main
    # record holds only signal/mover/setup kinds from here on.
    proof, pattern_record, _n_migrated = proof_split_pattern_ledger(
        proof, prior_pattern_record)
    if _n_migrated:
        print(f'  Proof book: migrated {_n_migrated} pattern entries '
              f'to the separate pattern ledger')
    proof_now = datetime.now(timezone.utc)
    # Legacy entries predate the cell tags: backfill the regime from the
    # swing engine's own run history (data/history.json) — the regime in
    # force at each entry's ts_open. Confidence was never stored per
    # record, so legacy bands stay 'na' rather than being guessed.
    try:
        with open(os.path.join(DATA_DIR, 'history.json')) as f:
            hist_runs = (json.load(f) or {}).get('picks') or []
        regime_runs = [(_iso_parse(r.get('date') or ''), r.get('regime'))
                       for r in hist_runs]
        n_back = proof_backfill_regimes(proof, regime_runs)
        if n_back:
            print(f'  Proof book: backfilled regime on {n_back} legacy entries')
    except Exception:
        pass
    regime_tag = current_regime_tag(proof_now)
    # Grading wants an hourly path for every open call, not just the
    # top-50 signal universe: fetch charts for open entries' assets that
    # the signal scan didn't cover (one fetch per symbol, bounded by the
    # number of open calls). Pattern entries grade over 6h/24h horizons,
    # so theirs fetch days=2 (a 24h horizon needs a 48h lookback); the
    # days=1 chart the signal scan may already hold is refetched.
    id_by_sym = {}
    for c in universe:
        s = (c['symbol'] or '').upper()
        if s and s not in id_by_sym:
            id_by_sym[s] = c['id']
    name_by_sym = {}
    for c in universe:
        s = (c['symbol'] or '').upper()
        if s and s not in name_by_sym:
            name_by_sym[s] = c.get('name') or s
    # Cycle entries grade over 24h/7d horizons, so theirs fetch days=2
    # (24h) or days=8 (7d — a 7d horizon needs an 8-day lookback).
    # CMI entries grade over the same spans (regime 24h/7d, confluence
    # and trap 6h/24h), so their fetches join the same map — days=8
    # for a 7d CMI row, days=2 otherwise. Fetched BEFORE the main
    # loop so the span check below keeps the longer chart instead of
    # overwriting it with a days=1/2 refetch.
    cycle_days_by_sym = {}
    for e in cycle_record:
        if e.get('status') != 'open':
            continue
        _sym = e['asset']
        _need = 8 if e.get('horizon') == '7d' else 2
        cycle_days_by_sym[_sym] = max(cycle_days_by_sym.get(_sym, 0),
                                      _need)
    for e in list(cmi_record):
        if e.get('status') != 'open':
            continue
        _sym = e['asset']
        _need = 8 if e.get('horizon') == '7d' else 2
        cycle_days_by_sym[_sym] = max(cycle_days_by_sym.get(_sym, 0),
                                      _need)
    # Psych entries grade over 24h/7d — same chart spans as CMI.
    for e in list(psych_record):
        if e.get('status') != 'open':
            continue
        _sym = e['asset']
        _need = 8 if e.get('horizon') == '7d' else 2
        cycle_days_by_sym[_sym] = max(cycle_days_by_sym.get(_sym, 0),
                                      _need)
    for _sym, _days in sorted(cycle_days_by_sym.items()):
        if _sym not in id_by_sym:
            continue
        ch = fetch_json(f'https://api.coingecko.com/api/v3/coins/{id_by_sym[_sym]}/market_chart'
                        f'?vs_currency=usd&days={_days}&interval=hourly')
        if ch and ch.get('prices'):
            charts_by_sym[_sym] = ch['prices']
    for e in list(proof) + list(pattern_record) + list(shadow_record):
        # Open calls need a chart for grading; recently-exited calls
        # need one for the after-exit tracker (24h post-exit sampling).
        if e.get('status') != 'open' and \
                not _proof_post_exit_active(e, proof_now):
            continue
        sym = e['asset']
        want_2d = e.get('kind') in PATTERN_KINDS
        days = 2 if want_2d else 1
        if sym in charts_by_sym:
            # Keep a longer chart (e.g. the cycle days=8 fetch) — only
            # refetch when the stored chart is shorter than needed.
            _pts = charts_by_sym[sym]
            _span_h = ((_pts[-1][0] - _pts[0][0]) / 3600000
                       if len(_pts) >= 2 else 0)
            if _span_h >= days * 24 - 1:
                continue
        if sym not in id_by_sym:
            continue
        ch = fetch_json(f'https://api.coingecko.com/api/v3/coins/{id_by_sym[sym]}/market_chart'
                        f'?vs_currency=usd&days={days}&interval=hourly')
        if ch and ch.get('prices'):
            charts_by_sym[sym] = ch['prices']
    proof_grade(proof, mkt_by_sym, charts_by_sym, proof_now)
    # Pattern-flood fix: the pattern ledger grades on the same hourly
    # path as before — same grader, same 6h/24h windows, just a
    # separate ledger. Its chart fetches (days=2) joined the loop
    # above, same as when patterns rode in the main record.
    proof_grade(pattern_record, mkt_by_sym, charts_by_sym, proof_now)
    proof_grade(cycle_record, mkt_by_sym, charts_by_sym, proof_now)
    # CMI grading: the confluence exit trigger walks a CMI series
    # built from the shared pattern_candles store (fail-open: a
    # missing series degrades to plain fixed-level grading).
    cmi_series_by_sym = {}
    if cmi_feed is not None:
        try:
            _conf_syms = {e['asset'] for e in cmi_record
                          if e.get('status') == 'open'
                          and e.get('kind') == 'cmi_confluence'}
            for _sym in sorted(_conf_syms):
                _series = cmi_feed.cmi_series(
                    (pattern_candles or {}).get(_sym) or [])
                if _series:
                    cmi_series_by_sym[_sym] = _series
        except Exception:
            cmi_series_by_sym = {}
    proof_grade(cmi_record, mkt_by_sym, charts_by_sym, proof_now,
                cmi_by_sym=cmi_series_by_sym)
    # Psychology track: grade the psych ledger on the fixed levels.
    proof_grade(psych_record, mkt_by_sym, charts_by_sym, proof_now)
    # Shadow universe, Phase 1: grade the shadow ledger the same way
    # as live signals (default since-entry path — 'signal_shadow' is
    # not a pattern/cycle/CMI kind, so it grades exactly like 'signal').
    proof_grade(shadow_record, mkt_by_sym, charts_by_sym, proof_now)
    # Stocks research track, Phase 1: grade the stock ledger the same
    # way (default since-entry path — 'stock' is not a pattern/cycle/
    # CMI kind, so it grades exactly like 'signal'). Charts come from
    # Yahoo, not CoinGecko; the scan already stored this run's charts
    # above, this fetch covers open entries whose symbols were not
    # scanned (market closed, failed fetch).
    if stock_feed is not None:
        for e in list(stock_record) + [x for x in psych_record
                                       if x.get('kind') == 'finra_squeeze']:
            if e.get('status') != 'open' and \
                    not _proof_post_exit_active(e, proof_now):
                continue
            _sym = e['asset']
            if _sym in charts_by_sym:
                continue
            _cd = stock_feed.fetch_stock_candles(_sym, range_='2d')
            if _cd and _cd.get('closes'):
                charts_by_sym[_sym] = _cd['closes']
                mkt_by_sym[_sym] = {'price': _cd['last']}
    proof_grade(stock_record, mkt_by_sym, charts_by_sym, proof_now)
    # Commodities research track, Phase 1 (Nic 2026-12-07): grade the
    # commodity ledger the same way (default since-entry path —
    # 'commodity' is not a pattern/cycle/CMI kind, so it grades
    # exactly like 'signal' and 'stock'). Charts come from Yahoo, not
    # CoinGecko; the scan already stored this run's charts above, this
    # fetch covers open entries whose symbols were not scanned (stale
    # candle, failed fetch). The 7d range matches the 7-day swing
    # horizon: an entry opened up to a week ago still has a full price
    # path to grade against.
    if commodity_feed is not None:
        for e in list(commodity_record):
            if e.get('status') != 'open' and \
                    not _proof_post_exit_active(e, proof_now):
                continue
            _sym = e['asset']
            if _sym in charts_by_sym:
                continue
            _cd = commodity_feed.fetch_commodity_candles(_sym)
            if _cd and _cd.get('closes'):
                charts_by_sym[_sym] = _cd['closes']
                mkt_by_sym[_sym] = {'price': _cd['last']}
    proof_grade(commodity_record, mkt_by_sym, charts_by_sym, proof_now)
    n_pe_done = proof_track_post_exit(proof, mkt_by_sym, charts_by_sym,
                                      proof_now)
    # Pattern-flood fix: pattern entries keep their after-exit
    # tracking in their own ledger (same measurement, same windows).
    n_pe_done += proof_track_post_exit(pattern_record, mkt_by_sym,
                                       charts_by_sym, proof_now)
    if n_pe_done:
        print(f'  Proof book: {n_pe_done} after-exit window(s) completed')
    proof_cands = []
    for s in longs + shorts:
        proof_cands.append(_proof_candidate(
            'signal', s['asset'], s.get('name'), s.get('direction'),
            s.get('thesis'), proof_now, 2,
            tags={'band': conf_band(s.get('confidence')),
                  'regime': regime_tag},
            gate_src={'confidence': s.get('confidence'),
                      'tradable': s.get('tradable'),
                      'news_flag': s.get('news_flag')}))
    for m in movers:
        proof_cands.append(_proof_candidate(
            'mover', m['asset'], m.get('name'), 'LONG',
            m.get('plan'), proof_now, 3,
            tags={'band': 'na', 'regime': regime_tag},
            gate_src={'tradable': m.get('tradable'),
                      'news_flag': m.get('news_flag'),
                      'chg_1h': m.get('chg_1h'),
                      'chg_24h': m.get('chg_24h')}))
    for a in accum:
        # Setting-up scenarios join the book (2026-10-21): every accum
        # entry carrying a trigger plan becomes a graded paper
        # scenario. No plan -> no candidate (never invented numbers).
        proof_cands.append(_proof_candidate(
            'setup', a['asset'], a.get('name'), 'LONG',
            a.get('plan'), proof_now,
            (a.get('plan') or {}).get('horizon_h') or 72,
            tags={'band': 'na', 'regime': regime_tag},
            gate_src={'tradable': a.get('tradable'),
                      'news_flag': a.get('news_flag')}))
    for co in coils:
        # Coil plans join the book as setups (Nic 2026-12-06): entry is
        # the current price, so the trigger is already met — the grader
        # scores target/stop first-touch from entry, exactly like a
        # mover. variable='coil' keeps the coil row distinct from the
        # same asset's accum trigger setup (dedup is on
        # asset+kind+horizon+variable). No plan -> no candidate.
        # Horizon 6h (Dec 6 fine-tune — let it ride): the coil plan
        # exits at +6h, so the book window matches it.
        proof_cands.append(_proof_candidate(
            'setup', co['asset'], co.get('name'), 'LONG',
            co.get('plan'), proof_now,
            (co.get('plan') or {}).get('horizon_h') or 72,
            tags={'band': 'na', 'regime': regime_tag},
            gate_src={'tradable': co.get('tradable'),
                      'news_flag': co.get('news_flag'),
                      'chg_1h': co.get('chg_1h'),
                      'chg_24h': co.get('chg_24h')},
            extra={'variable': 'coil',
                   'coil_charge': co.get('coil_charge')}))
    # Pattern track, Phase 2 (shadow grading only): every firing
    # becomes 6h + 24h paper candidates. No gate, no alert, no
    # confidence input. Pattern-flood fix (Nic 2026-12-08): they
    # record into the separate pattern ledger, never the main record
    # — the main record holds only the kinds that produce alerts and
    # decisions, and the headline stats no longer carry the pattern
    # drag. The pattern ledger grades exactly as before, and its
    # cumulative rolls from its own trim (same as the commodity
    # ledger), so no pattern history is lost.
    n_pattern_cands = 0
    n_pattern_added = 0
    if patterns:
        _pcands = proof_pattern_candidates(
            patterns, mkt_by_sym, name_by_sym, proof_now, regime_tag)
        n_pattern_cands = len(_pcands)
        n_pattern_added = proof_record_new(pattern_record, _pcands,
                                           proof_now)
    pattern_record, pattern_dropped = _proof_trim(
        pattern_record, cap=PATTERN_RECORD_CAP)
    pattern_cumulative = proof_roll_pattern_cumulative(
        prior_pattern_cumulative, pattern_dropped)
    # Cycle track, Phase 2 (shadow grading only): one row per variable
    # per asset-day per horizon (24h + 7d). Bounded universe: BTC
    # first, then this run's card assets, capped at CYCLE_MAX_ASSETS
    # — the full scanned universe would flood even the separate cycle
    # ledger (14 rows/asset/day). No gate, no alert, no confidence
    # input — the book just gains rows.
    n_cycle_cands = 0
    if cycle_state:
        _csyms = []
        for _src in (longs, shorts, movers, watch, accum):
            for _it in _src:
                _s = (_it or {}).get('asset')
                if _s and _s not in _csyms:
                    _csyms.append(_s)
        if 'BTC' in _csyms:
            _csyms.remove('BTC')
        _csyms = (['BTC'] + _csyms)[:CYCLE_MAX_ASSETS]
        _ccands = proof_cycle_candidates(
            cycle_state, _csyms, mkt_by_sym, name_by_sym, proof_now,
            regime_tag)
        n_cycle_cands = len(_ccands)
        proof_record_cycle(cycle_record, _ccands, proof_now)
    cycle_record, cycle_dropped = _proof_trim(cycle_record,
                                             cap=CYCLE_RECORD_CAP)
    cycle_cumulative = proof_roll_cycle_cumulative(
        prior_cycle_cumulative, cycle_dropped)
    # Manipulation track, Phase 2 (shadow grading only): one regime
    # row per asset-day per horizon (24h + 7d; MANIP rows twice —
    # LONG and SHORT-bias), one confluence row per flip + CMI < 0.30
    # per horizon (6h + 24h), one trap row per flip + CMI >= 0.30 per
    # horizon (6h + 24h). Universe is the CMI map itself — already
    # bounded by the pattern track's 30-symbol OHLC cap. No gate, no
    # alert, no confidence input — the book just gains rows.
    n_cmi_cands = 0
    if cmi:
        _cmi_cands = (
            proof_cmi_regime_candidates(
                cmi, list(cmi.keys()), mkt_by_sym, name_by_sym,
                proof_now, regime_tag)
            + proof_cmi_confluence_candidates(
                cmi, mkt_by_sym, name_by_sym, proof_now, regime_tag)
            + proof_cmi_trap_candidates(
                cmi, mkt_by_sym, name_by_sym, proof_now, regime_tag))
        n_cmi_cands = len(_cmi_cands)
        proof_record_cmi(cmi_record, _cmi_cands, proof_now)
    cmi_record, cmi_dropped = _proof_trim(cmi_record,
                                         cap=CMI_RECORD_CAP)
    cmi_cumulative = proof_roll_cmi_cumulative(
        prior_cmi_cumulative, cmi_dropped)
    # Psychology track, Phase 1 (shadow grading only): Scare Score
    # >= 3 stages records one LONG BTC row per horizon (24h + 7d).
    # proof_record_cmi is the generic 24h-dedup recorder (same
    # asset+kind+cell+horizon never re-recorded within 24h; no
    # open-block, so overlapping 7d windows are intended). No gate,
    # no alert, no confidence input — the book just gains rows.
    n_psych_cands = 0
    if psych_snapshot:
        _ycands = proof_psych_candidates(
            psych_snapshot, mkt_by_sym, name_by_sym, proof_now,
            regime_tag)
        n_psych_cands = len(_ycands)
        proof_record_cmi(psych_record, _ycands, proof_now)
    # Positioning legs (shadow only): HL coil confirmation +
    # FINRA squeeze fuel, sealed, own cells, never a BUY input.
    _pcands = proof_positioning_candidates(
        coils, hl_map, stock_longs + stock_shorts,
        finra_snapshot.get('rows') or {}, name_by_sym, proof_now,
        regime_tag)
    n_psych_cands += len(_pcands)
    if _pcands:
        proof_record_cmi(psych_record, _pcands, proof_now)
    _ccands2 = proof_coil_charge_candidates(
        coils, name_by_sym, proof_now, regime_tag)
    n_psych_cands += len(_ccands2)
    if _ccands2:
        proof_record_cmi(psych_record, _ccands2, proof_now)
    # Coil timing horizon variants (Dec 12): paired 24h/72h/7d
    # sealed shadow rows; best horizon by proof.
    _tcands = proof_coil_timing_candidates(
        coils, name_by_sym, proof_now, regime_tag)
    if _tcands:
        proof_record_cmi(psych_record, _tcands, proof_now)
    # Crowd Cup playbook vs raw chase (shadow only, sealed pairs).
    _pbcands = proof_playbook_candidates(
        coils + accum, name_by_sym, proof_now, regime_tag)
    n_psych_cands += len(_pbcands)
    if _pbcands:
        proof_record_cmi(psych_record, _pbcands, proof_now)
    # Mover gate shadow (Dec 12 PONS): fake-outs graded lost + no-coil
    # chases graded on plan levels, sealed, never alerted.
    _mgcands = proof_mover_gate_candidates(
        movers, name_by_sym, proof_now, regime_tag)
    n_psych_cands += len(_mgcands)
    if _mgcands:
        proof_record_cmi(psych_record, _mgcands, proof_now)
    # Signal confirmation shadow (Dec 12 fix): raw vs coil+psych/
    # positioning-confirmed, sealed; counts only when calibration
    # bucket actual>=60 over 30+ decisive. Never alerts.
    _sgcands = proof_signal_gate_candidates(
        longs + shorts, psych_snapshot, hl_map,
        proof_calibration(proof, prior_cumulative),
        name_by_sym, proof_now, regime_tag)
    n_psych_cands += len(_sgcands)
    if _sgcands:
        proof_record_cmi(psych_record, _sgcands, proof_now)
    psych_record, psych_dropped = _proof_trim(
        psych_record, cap=PSYCH_RECORD_CAP)
    psych_cumulative = proof_roll_psych_cumulative(
        prior_psych_cumulative, psych_dropped)
    n_added = proof_record_new(proof, proof_cands, proof_now)
    proof, dropped = _proof_trim(proof)
    cumulative = proof_roll_cumulative(prior_cumulative, dropped)
    # Shadow universe, Phase 1: the top shadow longs/shorts join the
    # book as kind='signal_shadow' — same +2h horizon and levels as
    # live signals, same band/regime tags, but a separate ledger and
    # scoreboard, so the shadow cells never mix with the live ones.
    # proof_flagged_cells runs over the shadow scoreboard too: a shadow
    # cell at n>=20 with an extreme win rate is flagged for Nic's
    # review (promotion candidate) — recommendation only, never an
    # automatic promotion.
    shadow_cands = []
    for s in shadow_longs + shadow_shorts:
        shadow_cands.append(_proof_candidate(
            'signal_shadow', s['asset'], s.get('name'), s.get('direction'),
            s.get('thesis'), proof_now, 2,
            tags={'band': conf_band(s.get('confidence')),
                  'regime': regime_tag},
            gate_src={'confidence': s.get('confidence'),
                      'tradable': s.get('tradable'),
                      'news_flag': s.get('news_flag')}))
    n_shadow_added = proof_record_new(shadow_record, shadow_cands, proof_now)
    shadow_record, shadow_dropped = _proof_trim(
        shadow_record, cap=SHADOW_RECORD_CAP)
    shadow_cumulative = proof_roll_cumulative(
        prior_shadow_cumulative, shadow_dropped)
    # Stocks research track, Phase 1: the top stock longs/shorts join
    # the book as kind='stock' — same +2h horizon and levels as live
    # signals, same band tags, but a separate ledger and scoreboard,
    # so the stock cells never mix with the live ones. Regime is
    # 'unknown': the swing regime is crypto-based and is never guessed
    # onto stocks. proof_flagged_cells runs over the stock scoreboard
    # too: a stock cell at n>=20 with an extreme win rate is flagged
    # for Nic's review (promotion candidate) — recommendation only,
    # never an automatic promotion.
    stock_cands = []
    for s in stock_longs + stock_shorts:
        stock_cands.append(_proof_candidate(
            'stock', s['asset'], s.get('name'), s.get('direction'),
            s.get('thesis'), proof_now, 2,
            tags={'band': conf_band(s.get('confidence')),
                  'regime': 'unknown'},
            gate_src={'confidence': s.get('confidence'),
                      # Stocks are equities: the crypto-venue tradable
                      # check does not apply (same exemption as the
                      # swing engine's equity branch) — never hand the
                      # gate the stock signal's `tradable: True`.
                      'tradable': None}))
    n_stock_added = proof_record_new(stock_record, stock_cands, proof_now)
    stock_record, stock_dropped = _proof_trim(
        stock_record, cap=STOCK_RECORD_CAP)
    stock_cumulative = proof_roll_cumulative(
        prior_stock_cumulative, stock_dropped)
    # Commodities research track, Phase 1 (Nic 2026-12-07): the top
    # commodity longs/shorts join the book as kind='commodity' — the
    # published 7-day swing plan (entry/target/stop from the plan, not
    # the thesis: for commodities the plan IS the thesis levels plus
    # the 10% floor, so the graded call is the call Nic reads), same
    # band tags, but a separate ledger and scoreboard, so the commodity
    # cells never mix with the live ones. Horizon 168h matches the
    # plan's 7-day exit. Regime is 'unknown': the swing regime is
    # crypto-based and is never guessed onto commodities.
    # proof_flagged_cells runs over the commodity scoreboard too: a
    # commodity cell at n>=20 with an extreme win rate is flagged for
    # Nic's review (promotion candidate) — recommendation only, never
    # an automatic promotion.
    commodity_cands = []
    for s in commodity_longs + commodity_shorts:
        commodity_cands.append(_proof_candidate(
            'commodity', s['asset'], s.get('name'), s.get('direction'),
            s.get('plan'), proof_now, 168,
            tags={'band': conf_band(s.get('confidence')),
                  'regime': 'unknown'},
            gate_src={'confidence': s.get('confidence'),
                      # Commodities are futures: the crypto-venue
                      # tradable check does not apply (same exemption
                      # as the stock track) — never hand the gate a
                      # bool tradable.
                      'tradable': None}))
    n_commodity_added = proof_record_new(
        commodity_record, commodity_cands, proof_now)
    commodity_record, commodity_dropped = _proof_trim(
        commodity_record, cap=COMMODITY_RECORD_CAP)
    commodity_cumulative = proof_roll_cumulative(
        prior_commodity_cumulative, commodity_dropped)
    pstats = proof_stats(proof, cumulative)
    pstats['cells'] = proof_cells(proof, cumulative)
    pstats['flagged_cells'] = proof_flagged_cells(pstats['cells'])
    pstats['pattern_scoreboard'] = pattern_scoreboard(
        pattern_record, pattern_cumulative)
    pstats['cycle_scoreboard'] = cycle_scoreboard(
        cycle_record, cycle_cumulative)
    pstats['cmi_scoreboard'] = cmi_scoreboard(
        cmi_record, cmi_cumulative)
    pstats['psych_scoreboard'] = psych_scoreboard(
        psych_record, psych_cumulative)
    pstats['shadow_scoreboard'] = proof_cells(
        shadow_record, shadow_cumulative)
    pstats['shadow_flagged_cells'] = proof_flagged_cells(
        pstats['shadow_scoreboard'])
    pstats['stock_scoreboard'] = proof_cells(
        stock_record, stock_cumulative)
    pstats['stock_flagged_cells'] = proof_flagged_cells(
        pstats['stock_scoreboard'])
    pstats['commodity_scoreboard'] = proof_cells(
        commodity_record, commodity_cumulative)
    pstats['commodity_flagged_cells'] = proof_flagged_cells(
        pstats['commodity_scoreboard'])
    # Coil vs mover calibration (Dec 12 coil-first rebuild): the
    # numbers that justify movers/signals shadow-only.
    if coil_gate is not None:
        pstats['coil_calibration'] = coil_gate.calibration_report(
            proof, cumulative, psych_record)
    # Confirmed vs raw signals (Dec 12 fix): does coil+psych/
    # positioning confirmation lift the 40% signal lane?
    if signal_gate is not None:
        pstats['signal_lanes'] = signal_gate.lane_report(
            psych_record, psych_cumulative)
    # Mover retest vs chase calibration (Dec 12 fix-movers).
    if mover_gate is not None:
        pstats['mover_calibration'] = mover_gate.calibration_report(
            psych_record)
    # Coil timing (Dec 12 fix): expired diagnosis + horizon proof.
    if coil_timing is not None:
        pstats['coil_timing'] = {
            'expired_analysis': coil_timing.expired_analysis(
                proof, cumulative),
            'horizons': coil_timing.variant_report(
                psych_record, psych_cumulative)}
    # Tamper-evident seal: backfill legacy seals onto any pre-seal
    # entries still riding in the ledgers (one-time per entry, labeled
    # legacy), then publish the verify summary with the payload so
    # the page can show the counts without trusting this run.
    _all_ledgers = [proof, pattern_record, cycle_record, cmi_record,
                    shadow_record, stock_record, commodity_record,
                    psych_record]
    _n_legacy_sealed = proof_seal_legacy(_all_ledgers, proof_now)
    if _n_legacy_sealed:
        print(f'  Proof book: legacy-sealed {_n_legacy_sealed} '
              f'pre-seal entries')
    seal_summary = proof_seal_summary(_all_ledgers)
    if seal_summary['mismatch']:
        print(f"  [warn] Proof book: {seal_summary['mismatch']} "
              f"seal MISMATCHES — record altered after sealing")
    print(f"  Proof book: +{n_added} new calls "
          f"({n_cycle_cands} cycle, "
          f"{n_cmi_cands} CMI, {n_psych_cands} psych, "
          f"{n_shadow_added} shadow, "
          f"{n_stock_added} stock, {n_commodity_added} commodity), "
          f"+{n_pattern_added} pattern (separate ledger), "
          f"{pstats['open']} open, "
          f"{pstats['graded']} graded, paper P&L ${pstats['paper_pnl_total']:+.2f}")

    # --- Options view (Nic 2026-12-06): every plan-bearing signal,
    # ranked by dollar upside on a $250 max position, so Nic can SEE
    # his investment options and decide. VIEW ONLY — nothing here moves
    # money, and the $80,000 emergency fund (Ally money market, floor
    # $80,000) is untouched. The $1,000 column is a hypothetical larger
    # deployment for comparison only, NOT a suggestion to deploy $1,000.
    def _option_from(asset, asset_type, plan):
        if not plan:
            return None
        try:
            entry = float(plan.get('entry') or 0)
            tp = float(plan.get('take_profit') or 0)
        except (TypeError, ValueError):
            return None
        if not (entry > 0 and tp > entry):
            return None  # long-only view; shorts carry no upside here
        return {
            'asset': asset,
            'asset_type': asset_type,
            'entry': plan.get('entry'),
            'take_profit': plan.get('take_profit'),
            'stop_loss': plan.get('stop_loss'),
            'horizon': plan.get('horizon'),
            'expected_return_pct': plan.get('expected_return_pct'),
            'dollar_upside_250': round((tp - entry) / entry * 250, 2),
            'dollar_upside_1000': round((tp - entry) / entry * 1000, 2),
            'watch_for': plan.get('watch_for'),
        }
    _options = []
    for _co in coils:
        _o = _option_from(_co.get('asset'), 'crypto', _co.get('plan'))
        if _o:
            _options.append(_o)
    for _m in movers:
        if _m.get('direction') != 'UP':
            continue
        _o = _option_from(_m.get('asset'), 'crypto', _m.get('plan'))
        if _o:
            _options.append(_o)
    for _a in accum:
        _o = _option_from(_a.get('asset'), 'crypto', _a.get('plan'))
        if _o:
            _options.append(_o)
    for _s in stock_longs:
        _o = _option_from(_s.get('asset'), 'stock', _s.get('plan'))
        if _o:
            _options.append(_o)
    for _c in commodity_longs:
        _o = _option_from(_c.get('asset'), 'commodity', _c.get('plan'))
        if _o:
            _options.append(_o)
    # Swing options come from the swing engine's latest.json when it has
    # run (its longs carry a plan only when they clear the BUY bar).
    _swing_source = 'swing options come from the swing engine (data/latest.json)'
    try:
        with open(os.path.join(DATA_DIR, 'latest.json')) as _lf:
            _latest = json.load(_lf)
        for _p in (_latest.get('longs') or []):
            _o = _option_from(_p.get('asset'), 'swing', _p.get('plan'))
            if _o:
                _options.append(_o)
        _swing_source = 'swing longs read from data/latest.json'
    except Exception:
        pass
    _options.sort(key=lambda o: -o['dollar_upside_250'])
    options = _options[:10]
    print(f'  Options view: {len(options)} options '
          f'(top upside on $250: '
          f'${options[0]["dollar_upside_250"]:.2f})' if options
          else '  Options view: no plan-bearing signals this run')

    # Coil-first stamps (Dec 12): every candidate carries its
    # coil_gate verdict; JS/notifier alert BUY only on alert=True.
    # Movers/signals stamp shadow-only always.
    if coil_gate is not None:
        for _src, _lst in (('signal', longs), ('signal', shorts),
                           ('mover', movers), ('watch', watch),
                           ('accum', accum), ('coil', coils),
                           ('stock', stock_longs),
                           ('commodity', commodity_longs)):
            for _it in _lst:
                if isinstance(_it, dict):
                    _it['coil_gate'] = coil_gate.evaluate(_it, _src)
    pub_now = datetime.now(timezone.utc).isoformat()
    out = {
        'generated': pub_now,
        'data_pulled_at': data_pulled_at,
        'published_at': pub_now,
        'mode': 'intraday',
        'horizon': '1-4 hours',
        'longs': longs,
        'shorts': shorts,
        'movers': movers,
        'watch': watch,
        'accum': accum,
        'coils': coils,
        'accum_history': new_history,
        'oi_history': oi_hist,
        'funding_history': fund_hist,
        'macro_snapshot': macro_snap,
        # Price-action pattern track, Phase 1/2 (display-only research):
        # the shared OHLC store (also read by the manipulation track),
        # this run's tags, and a small run diagnostic.
        'pattern_candles': pattern_candles,
        'patterns': patterns,
        'pattern_diag': pattern_diag,
        # Cycle research track, Phase 1/2 (display-only research):
        # today's state, the daily BTC closes, the day-cache for
        # dominance/Fear & Greed, and the dominance history.
        'cycle_state': cycle_state,
        'cycle_diag': cycle_diag,
        'cycle_btc_daily': cycle_btc_daily,
        'cycle_cache': cycle_cache,
        'cycle_dom_history': cycle_dom_history,
        # OKX derivatives track, Phase 1 (display-only research):
        # per-coin funding (+z vs its own 33d history), OI (+1h/24h
        # changes), L/S ratio, funding dispersion vs Kraken, the OI
        # history store, and a small run diagnostic.
        'okx': okx_map,
        'okx_diag': okx_diag,
        'okx_oi_history': okx_oi_hist,
        'okx_unlisted': okx_unlisted,
        # DeFiLlama stablecoin/TVL track, Phase 1 (display-only
        # research): current supplies + TVL, the day-cached 7d/24h
        # changes, the USDT+USDC change from the cross-run store,
        # and a small run diagnostic.
        'defillama': defillama_snapshot,
        'defillama_diag': defillama_diag,
        'defillama_history': defillama_hist,
        'defillama_cache': defillama_cache,
        # FRED macro track, Phase 1 (display-only research):
        # yield curve, 10y, fed funds, CPI YoY, real-rate proxy,
        # dollar, Fed liquidity (WALCL WoW), HY spread, plus the
        # day-cache and a small run diagnostic.
        'fred': fred_snapshot,
        'fred_diag': fred_diag,
        'fred_cache': fred_cache,
        # Deribit options track, Phase 1 (display-only research):
        # per-currency 30d ATM IV, 25-delta skew, put/call OI,
        # max-pain distance, and a small run diagnostic.
        'deribit': deribit_map,
        'deribit_diag': deribit_diag,
        # Manipulation research track, Phase 1/2 (display-only
        # research): per-asset CMI + SuperTrend, the aggregate regime
        # pulse, and a small run diagnostic. The candles behind it
        # are the shared pattern_candles store above — no second
        # fetch, no second store.
        'cmi': cmi,
        'cmi_pulse': cmi_pulse,
        'cmi_diag': cmi_diag,
        # Psychology track, Phase 1 (display-only research): Scare
        # Score + stages + plain-English line, headline tone/volume
        # per theme, F&G / put/call / VIX, BTC ETF flows, the
        # day-cache, the score history store, and a diagnostic.
        'psych': psych_snapshot,
        'psych_diag': psych_diag,
        'psych_cache': psych_cache,
        'psych_history': psych_history,
        # Grants radar (display-only): ranked open grants in our
        # eligibility lanes + day-cache + diagnostic.
        'grants': grants_snapshot,
        'grants_diag': grants_diag,
        'grants_cache': grants_cache,
        # Positioning legs (shadow only): HL perp map for coil
        # assets + FINRA short-volume rows for scanned stocks.
        'hyperliquid': {(_co.get('asset') or '').upper():
                        hl_map[(_co.get('asset') or '').upper()]
                        for _co in coils
                        if (_co.get('asset') or '').upper() in hl_map},
        'finra_short_volume': finra_snapshot,
        'finra_cache': finra_cache,
        'positioning_diag': positioning_diag,
        'proof': {'record': proof, 'stats': pstats, 'cumulative': cumulative,
                  'pattern_record': pattern_record,
                  'pattern_cumulative': pattern_cumulative,
                  'cycle_record': cycle_record,
                  'cycle_cumulative': cycle_cumulative,
                  'cmi_record': cmi_record,
                  'cmi_cumulative': cmi_cumulative,
                  'shadow_record': shadow_record,
                  'shadow_cumulative': shadow_cumulative,
                  'stock_record': stock_record,
                  'stock_cumulative': stock_cumulative,
                  'commodity_record': commodity_record,
                  'commodity_cumulative': commodity_cumulative,
                  'psych_record': psych_record,
                  'psych_cumulative': psych_cumulative,
                  'seal_summary': seal_summary},
        'coins_scanned': len(mkts),
        # Shadow universe expansion, Phase 1 (display-only): top shadow
        # longs/shorts and how many shadow coins actually got charts.
        'shadow_longs': shadow_longs,
        'shadow_shorts': shadow_shorts,
        'shadow_coins_scanned': shadow_coins_scanned,
        # Shadow tail, Phase 2 (display-only): the rotating tail-page
        # diagnostic (pages fetched, coins seen/scored, skip reasons,
        # smallest admitted market cap) and the rotation pointer for
        # the next run.
        'shadow_diag': near_diag,
        'shadow_tail_diag': tail_diag,
        'shadow_tail_state': shadow_tail_state,
        # Stocks research track, Phase 1 (display-only): top stock
        # longs/shorts, how many tickers got charts, and the run
        # diagnostic (market_open / skipped reason).
        'stock_longs': stock_longs,
        'stock_shorts': stock_shorts,
        'stock_symbols_scanned': stock_symbols_scanned,
        'stock_diag': stock_diag,
        # Stocks research track, Phase 2: the rotating tail-slice
        # offset for the next run.
        'stock_tail_state': stock_tail_state,
        # Commodities track (Nic 2026-12-06, display-only): top
        # commodity longs/shorts (Yahoo futures) and the run diagnostic.
        'commodity_longs': commodity_longs,
        'commodity_shorts': commodity_shorts,
        'commodity_diag': commodity_diag,
        # Options view (Nic 2026-12-06): every plan-bearing signal
        # ranked by dollar upside on $250 — view only, Nic decides.
        # The $80,000 emergency fund is untouched (floor $80,000).
        'options': options,
        'options_view': {
            'note': ('Investment options only — the $80,000 emergency fund'
                     ' is untouched (floor $80,000). These are what the'
                     ' system would do IF Nic chose to deploy money;'
                     ' Nic decides.'),
            'as_of': pub_now,
            'swing_source': _swing_source,
        },
        # Circuit-breaker state (Trade Signal Gate v3.0): merge this
        # run's rejection events with the prior run's carried events,
        # prune, and stamp the computed breaker state — the alert
        # selector reads this, no separate fetch needed.
        'gate_events': gate_circuit.prune_events(
            prior_gate_events + _GATE_EVENTS),
        'gate_circuit': gate_circuit.status_from_events(
            prior_gate_events + _GATE_EVENTS),
    }
    if out['gate_circuit']['publishing_disabled']:
        gc = out['gate_circuit']
        print(f"  Gate circuit: PUBLISHING_DISABLED — "
              f"{gc['systemic_60min']} systemic failures in 60m "
              f"({', '.join(gc['reasons_60min']) or 'unknown'}). "
              f"Buy-card publishing suppressed until the gate recovers.")
    write_intraday_feed(out, os.path.join(DATA_DIR, 'intraday.json'))
    print(f'  Intraday complete: {len(longs)} longs, {len(shorts)} shorts from {len(mkts)} coins'
          f' (+{len(shadow_longs)} shadow longs, {len(shadow_shorts)} shadow shorts'
          f' from {shadow_coins_scanned} shadow coins'
          f' +{len(stock_longs)} stock longs, {len(stock_shorts)} stock shorts'
          f' from {stock_symbols_scanned} stock symbols'
          f' +{len(commodity_longs)} commodity longs, {len(commodity_shorts)} commodity shorts'
          f' +{len(options)} options)')

if __name__ == '__main__':
    main()
