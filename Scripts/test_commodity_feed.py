#!/usr/bin/env python3
"""Regression tests for the commodities research track daily-vol
measurement (Nic 2026-12-08).

The commodity 7-day swing plan was sized from HOURLY volatility, so
its stop sat inside a single day's normal move — the ledger's first
three graded outcomes (GC=F -0.24%, HG=F -0.25%, ZW=F -0.24%) all
lost on noise stops. The fix (same construction as the Dec 7 stock
fix, commit 0ff9e26): the plan's stop/target are sized from DAILY
volatility (stop 2.0x / target 4.0x daily vol). scan_commodity_with
attaches the effective daily vol to the signal — max(measured 7d
daily vol, hourly vol x COMMODITY_DAILY_VOL_SCALE) — and
intraday._plan_from_thesis resizes the plan from it.

Run: python3 -m pytest Scripts/test_commodity_feed.py
"""
import math
import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import commodity_feed
import intraday


# ---------------------------------------------------------------- fixtures

def closes_for(rets, start=100.0):
    """Hourly closes from hourly % returns."""
    out = [start]
    for r in rets:
        out.append(out[-1] * (1 + r / 100))
    return out


def hourly_rms(closes):
    rets = [(closes[i] - closes[i - 1]) / closes[i - 1] * 100
            for i in range(1, len(closes)) if closes[i - 1]]
    return (sum(r * r for r in rets) / len(rets)) ** 0.5


def _scan(sym, closes, t0=1_793_367_000):
    pts = [[t0 * 1000 + i * 3600000, c]
           for i, c in enumerate(closes)]
    return commodity_feed.scan_commodity_with(
        sym, pts, intraday.hourly_features, intraday.score_intraday,
        intraday.balance_score, volumes=[1_000_000] * len(pts),
        closes_7d=pts)


# ---------------------------------------------------------------- universe

def test_universe_is_9_futures_tickers():
    u = commodity_feed.COMMODITY_UNIVERSE
    assert len(u) == 9
    assert len(set(u)) == 9
    for must in ('GC=F', 'SI=F', 'CL=F', 'BZ=F', 'NG=F', 'HG=F',
                 'PL=F', 'ZW=F', 'ZC=F'):
        assert must in u


def test_daily_vol_scale_is_4():
    # Measured long-run daily/hourly scaling 3.73-6.69 across the 9
    # tickers (Dec 8, 2026 live Yahoo); 4.0 sits at the low end so the
    # floor only binds in a genuinely quiet week.
    assert commodity_feed.COMMODITY_DAILY_VOL_SCALE == 4.0


# ---------------------------------------------------------------- daily vol

def test_scan_commodity_with_attaches_daily_vol_floor():
    # The rising series (24 hourly bars) spans < 3 ET days, so the
    # measured daily vol is None and the daily vol is the hourly-vol
    # floor (hourly x 4.0) — but the field is present and positive,
    # and the thesis is unchanged (hourly levels, target floored at
    # 10% — only the plan rescales from daily vol).
    rets = ([0.6, -0.5, 0.7, -0.4] * 5) + [1.2, 0.9, 1.1, 1.0]
    closes = closes_for(rets, start=340.0)
    sig = _scan('GC=F', closes)
    assert sig is not None
    assert 'daily_vol' in sig and sig['daily_vol'] > 0
    assert abs(sig['daily_vol']
               - round(hourly_rms(closes) * 4.0, 2)) < 0.05
    assert sig['thesis']['take_profit'] == \
        commodity_feed._round_price(closes[-1] * 1.10)
    assert sig['thesis']['max_loss_pct'] < 1.0


def test_scan_commodity_with_measured_daily_vol_wins():
    # Four ET days with distinct daily closes; the last day
    # concentrates its move in the final hours so the score clears
    # the 1.5 bar. The attached daily vol is the measured RMS of
    # daily close-to-close returns — bigger than the hourly-vol floor
    # — so the measured value wins over the floor.
    t0 = int(datetime(2026, 11, 2, 5, 0,
                      tzinfo=timezone.utc).timestamp())
    day_closes = [100.0, 102.0, 101.0, 103.0]
    closes = [100.0]
    for d in range(4):
        prev = closes[-1]
        target = day_closes[d]
        for h in range(24):
            if d == 3 and h < 20:
                closes.append(prev)  # flat, then the move lands late
            elif d == 3:
                closes.append(closes[-1] * (1 + (target / 101.0 - 1) / 4))
            else:
                # Accumulate the step each hour (prev is fixed, so the
                # running close must advance from closes[-1]).
                closes.append(closes[-1] + (target - prev) / 24)
    closes = closes[:97]  # start + 96 hourly bars = 4 ET days
    pts = [[t0 * 1000 + i * 3600000, c]
           for i, c in enumerate(closes)]
    sig = commodity_feed.scan_commodity_with(
        'GC=F', pts, intraday.hourly_features, intraday.score_intraday,
        intraday.balance_score, volumes=[1_000_000] * len(pts),
        closes_7d=pts)
    assert sig is not None
    import stock_feed
    measured = stock_feed.daily_vol_from_closes(pts)
    assert measured is not None
    floor = hourly_rms(closes) * commodity_feed.COMMODITY_DAILY_VOL_SCALE
    assert measured > floor  # the measured value genuinely wins here
    assert abs(sig['daily_vol'] - round(max(measured, floor), 2)) < 0.05
    assert 1.0 < sig['daily_vol'] < 2.0


def test_scan_commodity_with_too_few_bars_returns_none():
    assert _scan('GC=F', [100.0, 101.0, 102.0]) is None
