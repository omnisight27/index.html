#!/usr/bin/env python3
"""Commodities track (Nic 2026-12-06) — display-only + shadow grading,
same posture as the stocks track in stock_feed.py.

Yahoo Finance v8 chart API (keyless, same verified pattern as
stock_feed.fetch_stock_candles), a fixed 9-ticker futures universe.
All 9 tickers verified resolving from the free Yahoo API 2026-12-06:
GC=F gold, SI=F silver, CL=F WTI crude, BZ=F Brent crude, NG=F natural
gas, HG=F copper, PL=F platinum, ZW=F wheat, ZC=F corn.

Fee tier: the stock SHADOW tier (commission-free, 0.5% net floor) —
NOT the crypto 2.8% floor (commodities do not pay Coinbase fees).
Horizon: 7-day swing — commodities move slower than intraday crypto,
so the thesis target gets a week, not 2 hours. Minimum target floor:
10% (same as intraday MIN_TARGET_PCT) — a "good trade" is >= $25 on
a $250 position.

Commodity signals NEVER join longs/shorts, never touch a buy gate,
never alert — the top 5 each way are published as commodity_longs /
commodity_shorts in intraday.json, each carrying a plan built from
its thesis levels. Promotion to any live universe is Nic's call.
Yahoo data is delayed ~15 min: one more reason commodities stay
shadow/paper on this feed.
"""
import json
import urllib.request
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------- universe
COMMODITY_UNIVERSE = {
    'GC=F': 'Gold',
    'SI=F': 'Silver',
    'CL=F': 'WTI Crude Oil',
    'BZ=F': 'Brent Crude Oil',
    'NG=F': 'Natural Gas',
    'HG=F': 'Copper',
    'PL=F': 'Platinum',
    'ZW=F': 'Wheat',
    'ZC=F': 'Corn',
}

COMMODITY_SCORE_MIN = 1.5     # |score| filter (same as stocks — see stock_feed)
COMMODITY_TOP_N = 5           # top 5 each way per run
COMMODITY_TARGET_FLOOR_PCT = 10.0  # minimum target % (same as intraday MIN_TARGET_PCT)
COMMODITY_DAILY_VOL_SCALE = 4.0   # hourly -> daily vol floor (measured
# long-run daily/hourly scaling 3.73-6.69 across the 9 tickers, Dec 8
# 2026 live Yahoo; futures trade ~23h/day so the ratio runs higher
# than stocks' 2.75 — 4.0 sits at the low end, so the floor only binds
# in a genuinely quiet week and the measured 7d daily vol usually wins)

YAHOO_HOSTS = ('query1.finance.yahoo.com', 'query2.finance.yahoo.com')

try:
    from stock_feed import clears_stock_fee_floor, stock_net_gate
except ImportError:  # feed must never die on an import — thesis just fails open
    clears_stock_fee_floor = None
    stock_net_gate = None

try:
    from stock_feed import daily_vol_from_closes as _daily_vol_from_closes
except ImportError:  # measurement only — scan falls back to the floor
    _daily_vol_from_closes = None


def fetch_commodity_candles(sym, range_='7d', interval='1h', timeout=30):
    """Yahoo v8 chart for one futures ticker. Returns {'closes':
    [[ts_ms, close]], 'volumes': [[ts_ms, vol]], 'last': price} or None
    (fail-open). The forming (current, incomplete) hour is dropped —
    same rule as stock_feed / pattern_feed. Tries query1, falls back
    to query2."""
    for host in YAHOO_HOSTS:
        url = (f'https://{host}/v8/finance/chart/{sym}'
               f'?range={range_}&interval={interval}')
        try:
            req = urllib.request.Request(
                url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode())
        except Exception:
            continue
        try:
            res = (d.get('chart') or {}).get('result') or []
            if not res:
                continue
            res = res[0]
            ts = res.get('timestamp') or []
            q = (res.get('indicators') or {}).get('quote') or [{}]
            closes = q[0].get('close') or []
            vols = q[0].get('volume') or []
            pts, vpts = [], []
            for i, t in enumerate(ts):
                c = closes[i] if i < len(closes) else None
                if c is None or t is None:
                    continue
                pts.append([int(t) * 1000, float(c)])
                v = vols[i] if i < len(vols) else None
                vpts.append([int(t) * 1000, float(v) if v is not None else 0.0])
            if len(pts) < 5:
                continue
            # Drop the forming hour: its volume is 0 / partial and its
            # close is still moving. (Same rule as stock_feed.)
            if vpts and vpts[-1][1] == 0:
                pts, vpts = pts[:-1], vpts[:-1]
            if len(pts) < 5:
                continue
            return {'closes': pts, 'volumes': vpts, 'last': pts[-1][1]}
        except Exception:
            continue
    return None


def _round_price(p):
    """Adaptive precision mirroring intraday.round_price() (kept local
    so this module never imports intraday — no circular import)."""
    if not p:
        return 0
    if p >= 100:
        return round(p, 2)
    if p >= 1:
        return round(p, 4)
    if p >= 0.01:
        return round(p, 6)
    return round(p, 8)


def build_commodity_thesis(sym, f, score):
    """Vol-based thesis for a commodity signal, same construction as
    stock_feed.build_stock_thesis (target = vol x 1.2, stop = vol x 0.8)
    but with the 10% minimum target floor and a 7-day swing exit —
    commodities move slower than intraday crypto, so the target gets a
    week to be reached. Stock shadow fee tier (commission-free, 0.5%
    net floor). NEVER touches a gate or the circuit breaker — a
    rejection just returns None."""
    if clears_stock_fee_floor is None or stock_net_gate is None:
        return None
    direction = 'LONG' if score > 0 else 'SHORT'
    vol = f['vol']
    price = f['price']
    if not clears_stock_fee_floor(vol):
        return None
    # Minimum target floor (Nic 2026-12-06): at least 10% — $25 on $250.
    target_pct = max(vol * 1.2, COMMODITY_TARGET_FLOOR_PCT)
    floored = target_pct > vol * 1.2
    if direction == 'LONG':
        stop = price * (1 - vol / 100 * 0.8)
        target = price * (1 + target_pct / 100)
    else:
        stop = price * (1 + vol / 100 * 0.8)
        target = price * (1 - target_pct / 100)
    passed, net_pct, _reason = stock_net_gate(price, target, stop, direction)
    if not passed:
        return None
    entry_r, target_r, stop_r = _round_price(price), _round_price(target), \
        _round_price(stop)
    if len({entry_r, target_r, stop_r}) < 3:
        entry_r, target_r, stop_r = (round(price, 10), round(target, 10),
                                     round(stop, 10))
    now = datetime.now(timezone.utc)
    exit_time = now + timedelta(days=7)
    exp_ret = abs(target - price) / price * 100
    max_loss = abs(price - stop) / price * 100
    bull, bear = [], []
    if f['chg_1h'] > 1:
        bull.append(f"+{f['chg_1h']:.1f}% last hour momentum")
    if f['chg_1h'] < -1:
        bear.append(f"{f['chg_1h']:.1f}% last hour drop")
    if f['rsi'] < 30:
        bull.append(f"RSI {f['rsi']:.0f} — oversold bounce setup")
    if f['rsi'] > 70:
        bear.append(f"RSI {f['rsi']:.0f} — overbought, fade setup")
    if f['pos_in_range'] > 0.9:
        bull.append("breaking 24-bar highs")
    if f['pos_in_range'] < 0.1:
        bear.append("breaking 24-bar lows")
    return {
        'direction': direction,
        'entry': entry_r,
        'stop_loss': stop_r,
        'take_profit': target_r,
        'entry_time': now.strftime('%H:%M UTC'),
        'exit_by': exit_time.strftime('%Y-%m-%d'),
        'horizon': '7-day swing',
        'expected_return_pct': round(exp_ret, 2),
        'max_loss_pct': round(max_loss, 2),
        'order_type': 'LIMIT',
        'order_note': 'Commodity shadow — paper only, never a live order',
        'net_return_pct': net_pct,
        'target_floored': floored,
        'rsi': round(f['rsi'], 0),
        'chg_1h': round(f['chg_1h'], 2),
        'bull_case': bull or ['intraday momentum alignment'],
        'bear_case': bear or ['intraday momentum divergence'],
    }


def scan_commodity_with(sym, closes, hourly_features, score_intraday,
                        balance_score, volumes=None, closes_7d=None):
    """One ticker of the commodity scan: features -> score -> thesis.
    `closes` is the [[ts_ms, close]] list (forming hour already
    dropped); the last 24 bars feed the features. Returns the signal
    dict or None (too few bars, weak score, or fee floor)."""
    if not closes or len(closes) < 5:
        return None
    prices = [[t, c] for t, c in closes[-24:]]
    f = hourly_features(prices)
    if not f:
        return None
    score = score_intraday(f)
    if abs(score) < COMMODITY_SCORE_MIN:
        return None
    thesis = build_commodity_thesis(sym, f, score)
    if thesis is None:
        return None
    conf = min(95, max(40, 50 + abs(score) * 3))
    bs, _ = (None, {})
    try:
        _closes = [c for _, c in closes]
        _c7 = [c for _, c in (closes_7d or closes)]
        bs, _ = balance_score(_closes, volumes=volumes, closes_7d=_c7)
    except Exception:
        bs = None
    # Daily vol for the 7-day swing plan (Nic 2026-12-08): the thesis
    # is hourly-scaled, but the plan is a 7-day swing, so
    # intraday._plan_from_thesis sizes its stop/target from daily
    # volatility. Measured from the daily closes implied by these
    # hourly bars; floored at hourly vol x COMMODITY_DAILY_VOL_SCALE
    # so a quiet week can never shrink the stop below the theoretical
    # daily minimum. When too few daily closes, the floor IS the
    # estimate. Fail-open: any measurement problem falls back to the
    # floor rather than breaking the scan.
    try:
        _dvol = _daily_vol_from_closes(closes) \
            if _daily_vol_from_closes is not None else None
    except Exception:
        _dvol = None
    _hvol = f['vol']
    if _dvol is None:
        _dvol = _hvol * COMMODITY_DAILY_VOL_SCALE
    else:
        _dvol = max(_dvol, _hvol * COMMODITY_DAILY_VOL_SCALE)
    return {
        'asset': sym, 'score': round(score, 2),
        'confidence': round(conf),
        'direction': thesis['direction'], 'thesis': thesis,
        'name': COMMODITY_UNIVERSE.get(sym, sym),
        'info_url': f'https://finance.yahoo.com/quote/{sym}/',
        'tradable': True,
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'balance_score': bs,
        'daily_vol': round(_dvol, 2),
    }
