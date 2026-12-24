#!/usr/bin/env python3
"""Regression tests for the intraday engine's mover/watch trade plans.

2026-10-20 defect: build_mover_plan made a separate CoinGecko
market_chart call per coin to get hourly volatility. Free-tier
throttling failed those calls across the board, so every UP mover
shipped with plan: null ("Plan unavailable — price feed hiccup."),
which also blocked Proof Book mover recording and the verdicts
BUY-via-mover rule.

Fix under test: volatility comes from the sparkline embedded in the
markets payload the engine already fetches (sparkline=true), with a
universe-median fallback, and plan: null only when no volatility
exists anywhere.

Run: python3 -m pytest Scripts/test_intraday.py
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intraday


# ---------------------------------------------------------------- fixtures

def sparkline_from_returns(start, rets_pct):
    """Price series built from a list of hourly % returns."""
    prices = [start]
    for r in rets_pct:
        prices.append(prices[-1] * (1 + r / 100))
    return prices


def rms(rets_pct):
    return (sum(r * r for r in rets_pct) / len(rets_pct)) ** 0.5


def coin(cid, sym, price, chg_1h, chg_24h, spark=None, mcap=500_000_000):
    c = {
        'id': cid,
        'symbol': sym,
        'name': sym.title(),
        'current_price': price,
        'market_cap': mcap,
        'total_volume': 50_000_000,
        'price_change_percentage_1h_in_currency': chg_1h,
        'price_change_percentage_24h_in_currency': chg_24h,
        'price_change_percentage_24h': chg_24h,
        'high_24h': price * 1.05,
        'low_24h': price * 0.95,
    }
    if spark is not None:
        c['sparkline_in_7d'] = {'price': spark}
    return c


# A moderate ~4%/h RMS series (clears the 2.8% NET floor — Gate v3.0)
# and a wild ~6%/h RMS series.
CALM_RETS = [4.0, -4.0] * 24
WILD_RETS = [6.0, -6.0] * 24


def fixture_universe(with_sparklines=True):
    calm = sparkline_from_returns(100.0, CALM_RETS)
    wild = sparkline_from_returns(2.0, WILD_RETS)
    return [
        coin('up-coin', 'UPC', 26.42, 0.97, 22.89,
             spark=calm if with_sparklines else None),
        coin('down-coin', 'DNC', 15.94, -7.11, -28.71,
             spark=wild if with_sparklines else None),
        coin('watch-coin', 'WTC', 0.48, 3.5, -2.0,
             spark=wild if with_sparklines else None),
        coin('flat-coin', 'FLC', 10.0, 0.4, 1.0,
             spark=calm if with_sparklines else None),
    ]


def run_main(monkeypatch, tmp_path, universe):
    """Run intraday.main() fully mocked: markets pages serve the fixture,
    every market_chart call 'fails' (throttled free tier), listings empty.
    Returns (published_dict, list_of_fetched_urls)."""
    calls = []

    def fake_fetch(url, timeout=30):
        calls.append(url)
        if 'coins/markets' in url:
            if 'page=1' in url:
                return universe
            return []
        if 'market_chart' in url:
            return None  # the 2026-10-20 throttle: every chart call fails
        return [] if 'coinbase' in url else {}

    monkeypatch.setattr(intraday, 'fetch_json', fake_fetch)
    monkeypatch.setattr(intraday, 'DATA_DIR', str(tmp_path))
    intraday.main()
    with open(os.path.join(str(tmp_path), 'intraday.json')) as f:
        return json.load(f), calls


# ------------------------------------------------------- unit: sparkline_vol

def test_sparkline_vol_matches_rms_math():
    rets = [2.0, -1.0, 0.5, -0.5] * 12  # 48 returns -> 49 prices
    prices = sparkline_from_returns(50.0, rets)
    # Default window is the last 48 prices = the last 47 returns.
    assert intraday.sparkline_vol(prices) == pytest.approx(max(rms(rets[-47:]), 0.3))
    # Widening the window to the whole series uses every return.
    assert intraday.sparkline_vol(prices, points=len(prices)) == \
        pytest.approx(max(rms(rets), 0.3))


def test_sparkline_vol_floor_and_short_series():
    flat = [100.0] * 60  # zero returns -> floored, like hourly_features
    assert intraday.sparkline_vol(flat) == 0.3
    assert intraday.sparkline_vol([1.0, 2.0]) is None
    assert intraday.sparkline_vol([]) is None
    assert intraday.sparkline_vol(None) is None


# ------------------------------------------- (a) plans with ZERO network use

def test_mover_plans_from_sparkline_no_network(monkeypatch):
    """Every UP mover gets a full plan from the sparkline map while
    fetch_json is rigged to explode on ANY call — proving the mover
    plan path makes no network calls at all (no market_chart)."""
    def boom(url, timeout=30):
        raise AssertionError(f'network call in mover plan path: {url}')
    monkeypatch.setattr(intraday, 'fetch_json', boom)

    universe = fixture_universe()
    vol_by_id, median_vol = intraday.sparkline_vol_map(universe)
    assert median_vol is not None

    for c in universe:
        vol = vol_by_id.get(c['id']) or median_vol
        plan = intraday.build_mover_plan(c['current_price'], vol)
        assert plan is not None, c['id']
        assert set(plan) >= {'entry', 'take_profit', 'stop_loss',
                             'exit_by', 'horizon'}
        assert plan['entry'] == c['current_price']
        assert plan['stop_loss'] < plan['entry'] < plan['take_profit']
        # stop = vol x 0.6; target = vol x adaptive mult (1.9 with no
        # momentum args — strength 0.35), floored at 10% minimum
        # (Nic 2026-12-06: a good trade is >= $25 on $250).
        assert plan['max_loss_pct'] == round(vol * 0.6, 2)
        assert plan['expected_return_pct'] == round(max(vol * 1.9, 10.0), 2)


def test_mover_plan_subcent_rounding():
    plan = intraday.build_mover_plan(0.00000456, 5.0)
    assert plan is not None
    assert plan['entry'] == 0.00000456  # 8-decimal rounding, not $0.00
    assert plan['stop_loss'] > 0


# --------------------------- runner / stretch target (Nic 2026-10-29:
# HYPE printed its +1.6% target then ran to +6% — "a little quick on the sell")

def test_stretch_target_appears_on_strong_momentum():
    """HYPE 2026-10-29 shape: +1.84% last hour, +13.6% 24h, RSI cool — the
    plan should carry a runner strictly above the base target."""
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=1.84,
                                     chg_24h=13.62, rsi=58)
    assert plan['stretch_target'] > plan['take_profit'] > plan['entry'] > plan['stop_loss']
    assert plan['stretch_return_pct'] == round(5.0 * 3.2, 2)
    assert 'momentum supports a runner' in plan['stretch_note']


def test_stretch_absent_on_weak_hour():
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=0.4,
                                     chg_24h=13.62, rsi=58)
    assert 'stretch_target' not in plan


def test_stretch_absent_when_overbought():
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=2.5,
                                     chg_24h=15.0, rsi=76)
    assert 'stretch_target' not in plan


def test_stretch_absent_on_small_day():
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=2.5,
                                     chg_24h=6.0, rsi=58)
    assert 'stretch_target' not in plan


def test_stretch_missing_rsi_fails_open():
    """No RSI (short sparkline) — the momentum gates still bind, so a
    runner is allowed; nothing is gated on data we don't have."""
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=1.84,
                                     chg_24h=13.62, rsi=None)
    assert plan['stretch_target'] > plan['take_profit']


def test_stretch_backward_compatible_without_momentum():
    """Old two-arg call (all existing callers/tests) never gains a runner;
    the base plan math is untouched."""
    plan = intraday.build_mover_plan(90.82, 5.0)
    assert 'stretch_target' not in plan
    assert plan['stop_loss'] < plan['entry'] < plan['take_profit']


def _series_from_rets(start, rets):
    p, out = start, [start]
    for r in rets:
        p = p * (1 + r / 100)
        out.append(p)
    return out


def test_sparkline_rsi_direction():
    up = _series_from_rets(100.0, [2.0] * 10 + [-1.0] * 4)
    down = _series_from_rets(100.0, [-2.0] * 10 + [1.0] * 4)
    assert intraday.sparkline_rsi(up) > 70
    assert intraday.sparkline_rsi(down) < 30


def test_sparkline_rsi_too_short_is_none():
    assert intraday.sparkline_rsi([100.0] * 5) is None
    assert intraday.sparkline_rsi([]) is None
    assert intraday.sparkline_rsi(None) is None


# --------------------------- Feed #3: OI-gated runner (2026-10-29)

def test_runner_suppressed_on_adverse_oi_flow():
    """Momentum + calm funding want a runner, but OI is piling in against
    the move — withheld, with the reason named."""
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=1.84,
                                     chg_24h=13.62, rsi=58,
                                     funding_score=0.0,
                                     oi_score=-0.8, oi_chg_1h_pct=22.0)
    assert 'stretch_target' not in plan
    assert plan['stretch_suppressed'] is True
    assert 'adverse OI flow' in plan['stretch_note']
    assert '+22%/1h' in plan['stretch_note']
    assert plan['stop_loss'] < plan['entry'] < plan['take_profit']


def test_runner_suppressed_names_both_blocks():
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=1.84,
                                     chg_24h=13.62, rsi=58,
                                     funding_score=-0.8,
                                     funding_ann_pct=85.0,
                                     oi_score=-0.8, oi_chg_1h_pct=22.0)
    assert plan['stretch_suppressed'] is True
    assert 'crowded longs' in plan['stretch_note']
    assert 'adverse OI flow' in plan['stretch_note']


def test_runner_healthy_oi_flow_allowed():
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=1.84,
                                     chg_24h=13.62, rsi=58,
                                     funding_score=0.0,
                                     oi_score=0.76, oi_chg_1h_pct=15.0)
    assert plan['stretch_target'] > plan['take_profit']
    assert 'stretch_suppressed' not in plan


def test_runner_missing_oi_fails_open():
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=1.84,
                                     chg_24h=13.62, rsi=58,
                                     funding_score=0.0,
                                     oi_score=None, oi_chg_1h_pct=None)
    assert plan['stretch_target'] > plan['take_profit']


# --------------------------- Feed #2: funding-gated runner (2026-10-29)

def test_runner_suppressed_on_crowded_longs():
    """Strong momentum wants a runner, but funding says the longs are
    crowded — the runner is withheld and the plan says why."""
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=1.84,
                                     chg_24h=13.62, rsi=58,
                                     funding_score=-0.8,
                                     funding_ann_pct=85.0)
    assert 'stretch_target' not in plan
    assert plan['stretch_suppressed'] is True
    assert 'crowded longs' in plan['stretch_note']
    assert '+85%/yr' in plan['stretch_note']
    # Base plan untouched — still a valid graded target.
    assert plan['stop_loss'] < plan['entry'] < plan['take_profit']


def test_runner_allowed_on_neutral_funding():
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=1.84,
                                     chg_24h=13.62, rsi=58,
                                     funding_score=0.0,
                                     funding_ann_pct=12.0)
    assert plan['stretch_target'] > plan['take_profit']
    assert 'stretch_suppressed' not in plan


def test_runner_missing_funding_fails_open():
    """Feed #2 down: momentum gates still bind, runner allowed."""
    plan = intraday.build_mover_plan(90.82, 5.0, chg_1h=1.84,
                                     chg_24h=13.62, rsi=58,
                                     funding_score=None,
                                     funding_ann_pct=None)
    assert plan['stretch_target'] > plan['take_profit']


# --------------------------- (b) missing sparkline -> universe median fallback

def test_missing_sparkline_falls_back_to_median():
    universe = fixture_universe()
    # A mover with NO sparkline of its own, among sparked peers.
    universe.append(coin('no-spark', 'NSP', 5.0, 1.0, 18.0, spark=None))
    vol_by_id, median_vol = intraday.sparkline_vol_map(universe)
    assert 'no-spark' not in vol_by_id
    assert median_vol is not None

    vol = vol_by_id.get('no-spark') or median_vol
    plan = intraday.build_mover_plan(5.0, vol)
    assert plan is not None
    assert plan['max_loss_pct'] == round(median_vol * 0.6, 2)
    # No-momentum adaptive mult is 1.9 (strength 0.35); the 10% floor
    # binds only when vol x 1.9 < 10 (median vol 6.0 -> 11.4, no floor).
    assert plan['expected_return_pct'] == round(max(median_vol * 1.9, 10.0), 2)


# --------------------- (c) no volatility anywhere -> null plan (honest null)

def test_no_vol_anywhere_returns_none():
    universe = fixture_universe(with_sparklines=False)
    vol_by_id, median_vol = intraday.sparkline_vol_map(universe)
    assert vol_by_id == {}
    assert median_vol is None
    assert intraday.build_mover_plan(26.42, median_vol) is None
    assert intraday.build_mover_plan(26.42, None) is None


# ----------------------- end-to-end: the 2026-10-20 production failure mode

def test_main_throttled_charts_still_plans_up_movers(monkeypatch, tmp_path):
    """Full main() with every market_chart call failing (what production
    hit on 2026-10-20): UP movers and the top watch item must STILL get
    plans from sparklines; DOWN movers keep the long-only note."""
    out, calls = run_main(monkeypatch, tmp_path, fixture_universe())
    chart_calls = [u for u in calls if 'market_chart' in u]
    assert chart_calls  # the signal path did try charts — and all failed

    movers = {m['asset']: m for m in out['movers']}
    up = movers['UPC']
    assert up['plan'] is not None
    assert up['plan']['entry'] == 26.42
    assert up['plan']['stop_loss'] < 26.42 < up['plan']['take_profit']
    assert 'plan_note' not in up

    down = movers['DNC']
    assert down['plan'] is None
    assert 'long-only' in down['plan_note']

    watch = {w['asset']: w for w in out['watch']}
    assert watch['WTC']['plan'] is not None

    # Proof Book can record the mover now that a plan exists.
    kinds = {(e['kind'], e['asset']) for e in out['proof']['record']}
    assert ('mover', 'UPC') in kinds


def test_main_no_sparklines_anywhere_keeps_honest_null(monkeypatch, tmp_path):
    out, _ = run_main(monkeypatch, tmp_path,
                      fixture_universe(with_sparklines=False))
    movers = {m['asset']: m for m in out['movers']}
    assert movers['UPC']['plan'] is None
    assert movers['UPC']['plan_note'] == 'Plan unavailable — price feed hiccup.'


# ----------------- sub-cent precision: rounding must never collapse a plan
# (2026-10-21: a $0.0024 mover's plan displayed as tgt $0.0024 / stop
# $0.0023 — target == entry — after 4-decimal rounding.)

def test_mover_plan_subcent_strict_order():
    plan = intraday.build_mover_plan(0.0024, 5.0)
    assert plan is not None
    assert plan['stop_loss'] < plan['entry'] < plan['take_profit']
    assert plan['take_profit'] != plan['entry']


def test_thesis_subcent_strict_order():
    f = {'vol': 5.0, 'price': 0.0062, 'chg_1h': 1.5,
         'rsi': 50.0, 'pos_in_range': 0.5}
    th = intraday.build_intraday_thesis('ATH', f, 5.0)
    assert th['direction'] == 'LONG'
    assert th['stop_loss'] < th['entry'] < th['take_profit']
    th = intraday.build_intraday_thesis('ATH', f, -5.0)
    assert th['direction'] == 'SHORT'
    assert th['take_profit'] < th['entry'] < th['stop_loss']


# ----------------- fee floor (2026-11-01: +1.02% gross winner netted -$1.90
# after $6.96 round-trip fees — no plan may target less than 2x costs)

def test_fee_floor_gates_low_vol_thesis():
    f = {'vol': 0.5, 'price': 100.0, 'chg_1h': 1.5,
         'rsi': 50.0, 'pos_in_range': 0.5}
    # 0.5 x 2.4 = 1.2% target < 2.8% floor -> no plan
    assert intraday.build_intraday_thesis('LOW', f, 5.0) is None


def test_fee_floor_gates_low_vol_mover():
    # Nic 2026-12-06 correction: vol 1.5 used to die in the net gate
    # (3.6% gross -> ~1.96% net < 2.8%). The 10% minimum target floor
    # lifts the target to 10% (net ~8.26%), so a plan IS now emitted —
    # a low-vol coin gets a real target instead of no plan at all.
    # The gross fee floor still binds below vol ~1.17%.
    plan = intraday.build_mover_plan(100.0, 1.5)
    assert plan is not None
    assert plan['expected_return_pct'] == 10.0
    assert plan['net_return_pct'] >= 2.8
    assert 'floored at 10% minimum' in plan['plan_basis']


def test_fee_floor_gates_low_vol_accum():
    # Setting-up plans are still buy cards — a sub-fee target is a
    # guaranteed net loser, so no plan is emitted (2026-11-03: the
    # 2026-11-01 gate missed the accum path; 7 sub-floor cards printed).
    # Nic 2026-12-06 correction: vol 1.5 used to die in the net gate
    # (3.6% gross -> ~1.96% net < 2.8%). The 10% minimum target floor
    # lifts the target to 10%, so a plan IS now emitted.
    plan = intraday.build_accum_plan(5.17, 1.5, range_high=5.30)
    assert plan is not None
    assert plan['expected_return_pct'] == 10.0
    assert plan['net_return_pct'] >= 2.8
    # boundary: 4.0 x 2.6 = 10.4% gross -> net >= 2.8% -> plan emitted
    plan = intraday.build_accum_plan(5.17, 4.0, range_high=5.30)
    assert plan is not None
    assert plan['expected_return_pct'] >= 2.8


def test_fee_floor_boundary_passes():
    # 4.0 x 2.4 = 9.6% gross -> 7.86% net >= 2.8% -> plan emitted
    plan = intraday.build_mover_plan(100.0, 4.0)
    assert plan is not None
    assert plan['take_profit'] > plan['entry'] > plan['stop_loss']
    f = {'vol': 4.0, 'price': 100.0, 'chg_1h': 1.5,
         'rsi': 50.0, 'pos_in_range': 0.5}
    th = intraday.build_intraday_thesis('OK', f, 5.0)
    assert th is not None


def test_clears_fee_floor_math():
    assert intraday.FEE_TARGET_FLOOR_PCT == 2.8
    assert intraday.clears_fee_floor(0.3) is False
    assert intraday.clears_fee_floor(1.16) is False  # 1.16 x 2.4 = 2.784
    assert intraday.clears_fee_floor(1.17) is True   # 1.17 x 2.4 = 2.808
    assert intraday.clears_fee_floor(None) is False


def test_round_price_mirrors_swing_engine():
    assert intraday.round_price(2507.96) == 2507.96
    assert intraday.round_price(5.17) == 5.17
    assert intraday.round_price(0.7101) == 0.7101
    assert intraday.round_price(0.00244704) == 0.00244704
    assert intraday.round_price(0) == 0


# ----------------------- accumulation (setting-up) trigger plans

def test_accum_plan_uses_range_high_within_5pct():
    plan = intraday.build_accum_plan(5.17, 5.0, range_high=5.30)
    assert plan is not None
    assert plan['trigger_price'] == 5.30  # the breakout level itself
    assert plan['entry'] == plan['trigger_price']
    assert plan['stop_loss'] < plan['trigger_price'] < plan['take_profit']
    # mover ratios off the trigger: adaptive mult 2.6 x 5.0% hourly vol
    # (strength 0.70) = 13.0% target, 0.6x = 3.0% stop.
    assert plan['expected_return_pct'] == round(5.0 * 2.6, 2)
    assert plan['max_loss_pct'] == round(5.0 * 0.6, 2)
    assert plan['exit_by'].endswith('UTC')


def test_accum_plan_vol_step_when_range_high_far_or_missing():
    # Range high 30% above spot is not a near-term level -> vol step.
    plan = intraday.build_accum_plan(5.17, 5.0, range_high=6.72)
    assert plan['trigger_price'] == intraday.round_price(5.17 * 1.025)
    plan = intraday.build_accum_plan(5.17, 5.0, range_high=None)
    assert plan['trigger_price'] == intraday.round_price(5.17 * 1.025)
    # Price already at/above the range high -> vol step too.
    plan = intraday.build_accum_plan(5.17, 5.0, range_high=5.10)
    assert plan['trigger_price'] == intraday.round_price(5.17 * 1.025)


def test_accum_plan_none_without_vol_and_subcent_order():
    assert intraday.build_accum_plan(5.17, None) is None
    assert intraday.build_accum_plan(5.17, 0) is None
    assert intraday.build_accum_plan(0, 2.5) is None
    plan = intraday.build_accum_plan(0.0041, 5.0, range_high=0.0043)
    assert plan['trigger_price'] == 0.0043
    assert plan['stop_loss'] < plan['trigger_price'] < plan['take_profit']


# ----------------------- coil (pre-move) plans — entry at spot

def test_coil_plan_entry_is_spot_not_a_breakout_trigger():
    # Nic 2026-12-06: the accum trigger sits above spot and mostly never
    # fires — a coiled coin gets an entry at the CURRENT price, buy the
    # squeeze now. The net gate therefore labels it IMMEDIATE, and the
    # form is 4.0x target / 2.0x stop of hourly vol — the stop gap is
    # TWO hourly stds, outside the p90 hourly range, so a normal dip
    # does not catch it immediately (Dec 6 fine-tune: the old 1.0x stop
    # sat inside routine noise — AR's 1.12% stop was tagged by a 1.7%
    # hourly swing, then the coin recovered). The plan also carries a
    # runner (sell half at the base target, let the rest run to the
    # runner behind a trailing stop) and exits at +6h (let it ride).
    plan = intraday.build_coil_plan(0.0965, 4.0)
    assert plan is not None
    assert plan['entry'] == intraday.round_price(0.0965)
    assert plan['trigger_price'] == plan['entry']
    assert plan['stop_loss'] < plan['entry'] < plan['take_profit']
    assert plan['order_type'] == 'IMMEDIATE'
    assert plan['horizon'] == 'pre-move coil'
    assert plan['expected_return_pct'] == round(4.0 * 4.0, 2)
    assert plan['max_loss_pct'] == round(4.0 * 2.0, 2)
    assert plan['exit_by'].endswith('UTC')
    # Runner: strictly above the base target, half banked at the target,
    # trail gap is the same 2.0x vol as the initial stop.
    assert plan['runner_target'] > plan['take_profit']
    assert plan['runner_return_pct'] == round(4.0 * 6.0, 2)
    assert plan['trail_gap_pct'] == round(4.0 * 2.0, 2)
    assert plan['take_profit_pct'] == 50
    assert 'Sell half at' in plan['watch_for']


def test_coil_plan_none_without_vol_or_below_fee_floor():
    assert intraday.build_coil_plan(0.0965, None) is None
    assert intraday.build_coil_plan(0.0965, 0) is None
    assert intraday.build_coil_plan(0, 4.0) is None
    # 1.0 x 2.4 = 2.4% gross below the 2.8% fee floor -> no plan.
    # (With the wider 4.0x target, any vol clearing the fee floor also
    # clears the 2.8% net gate, so the low-vol rejection now comes from
    # the fee floor, not the net gate.)
    assert intraday.build_coil_plan(5.17, 1.0) is None


def test_coinbase_prices_parsed_from_exchange_stats():
    # Nic 2026-12-06: plans are built on the Coinbase spot (the price
    # Nic can trade at), same source as the ticker tape. The stats
    # payload is keyed by product id; `last` sits under stats_24hour.
    payload = {
        'BTC-USD': {'stats_24hour': {'last': '46434.36', 'open': '46000', 'volume': '123.4'}},
        'RITUAL-USD': {'stats_24hour': {'last': '0.0536', 'open': '0.055', 'volume': '999'}},
        'ETH-EUR': {'stats_24hour': {'last': '3000', 'open': '2900', 'volume': '1'}},
        'BAD-USD': {'stats_24hour': {'last': 'nonsense', 'open': '1', 'volume': '1'}},
    }
    prices, ok = intraday.fetch_coinbase_prices(lambda url: payload)
    assert ok is True
    assert prices['BTC'] == 46434.36
    assert prices['RITUAL'] == 0.0536
    assert 'ETH' not in prices  # EUR product, not -USD
    assert 'BAD' not in prices  # unparsable last


def test_coinbase_prices_fail_open():
    prices, ok = intraday.fetch_coinbase_prices(lambda url: None)
    assert prices == {} and ok is False
    prices, ok = intraday.fetch_coinbase_prices(lambda url: 1 / 0)
    assert prices == {} and ok is False
    prices, ok = intraday.fetch_coinbase_prices(lambda url: ['not', 'a', 'dict'])
    assert prices == {} and ok is False


def test_resolve_plan_price_prefers_coinbase():
    cb = {'RITUAL': 0.0536, 'WLFI': 0.00724}
    price, src = intraday.resolve_plan_price('RITUAL', 0.0559, cb)
    assert price == 0.0536 and src == 'coinbase'
    # No Coinbase price -> CoinGecko, flagged.
    price, src = intraday.resolve_plan_price('AR', 1.88, cb)
    assert price == 1.88 and src == 'coingecko'
    # Empty map -> CoinGecko, flagged.
    price, src = intraday.resolve_plan_price('RITUAL', 0.0559, {})
    assert price == 0.0559 and src == 'coingecko'


# ----------------------- Proof Book: scenario cells + setups (2026-10-21)
#
# Nic: "running as many scenarios as possible to bring the win/loss
# ratio higher." The book now records setting-up scenarios alongside
# signals and movers, tags every record into a scenario cell (type x
# direction x confidence band x regime), reports win/loss per cell,
# and keeps all-time per-cell counters in `cumulative` so the record
# survives the 100-entry ledger cap.

import datetime as _dt

BASE = _dt.datetime(2026, 10, 21, 12, 0, tzinfo=_dt.timezone.utc)

SETUP_PLAN = {'trigger_price': 105.0, 'entry': 105.0,
              'take_profit': 115.5, 'stop_loss': 99.75,
              'expected_return_pct': 10.0, 'max_loss_pct': 5.0}


def setup_entry(tags=None):
    e = intraday._proof_candidate('setup', 'SET', 'Setup Coin', 'LONG',
                                  dict(SETUP_PLAN), BASE, 3,
                                  tags=tags or {'band': 'na',
                                                'regime': 'risk_on'})
    assert e is not None
    return e


def chart_from(base, points):
    """points: [(hours_after_base, price)] -> CoinGecko-style [[ms, px]]."""
    return [[(base + _dt.timedelta(hours=h)).timestamp() * 1000, p]
            for h, p in points]


def test_conf_band_mapping():
    assert intraday.conf_band(None) == 'na'
    assert intraday.conf_band(40) == '40s'
    assert intraday.conf_band(55) == '50s'
    assert intraday.conf_band(65) == '60s'
    assert intraday.conf_band(75) == '70s'
    assert intraday.conf_band(80) == '80+'
    assert intraday.conf_band(95) == '80+'


def test_setup_never_triggered_expires_never_a_loss():
    e = setup_entry()
    rec = [e]
    # Price hovers at 100 (below the 105 trigger) past exit_by + grace.
    charts = {'SET': chart_from(BASE, [(1, 100.0), (3, 101.0), (5, 100.5)])}
    mkt = {'SET': {'price': 100.5, 'high_24h': 102.0, 'low_24h': 98.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=6))
    assert e['status'] == 'expired'
    assert e['never_triggered'] is True
    assert e['result_pct'] == 0
    assert e['paper_pnl'] == 0
    # Expired is its own bucket: the win rate ignores it entirely.
    st = intraday.proof_stats(rec)
    assert st['expired'] == 1 and st['losses'] == 0 and st['win_rate'] is None


def test_setup_untriggered_inside_window_stays_open():
    e = setup_entry()
    rec = [e]
    charts = {'SET': chart_from(BASE, [(0.5, 100.0)])}
    mkt = {'SET': {'price': 100.0, 'high_24h': 101.0, 'low_24h': 99.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=1))
    assert e['status'] == 'open'
    assert e['triggered'] is False


def test_setup_trigger_then_target_wins():
    e = setup_entry()
    rec = [e]
    charts = {'SET': chart_from(BASE, [(0.5, 101.0), (1, 106.0), (2, 116.0)])}
    mkt = {'SET': {'price': 116.0, 'high_24h': 116.0, 'low_24h': 100.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=2))
    assert e['triggered'] is True
    assert e['status'] == 'won'
    assert e['result_pct'] == 10.0
    assert e['paper_pnl'] == 100.0


def test_setup_trigger_then_stop_loses():
    e = setup_entry()
    rec = [e]
    charts = {'SET': chart_from(BASE, [(0.5, 106.0), (1, 99.0)])}
    mkt = {'SET': {'price': 99.0, 'high_24h': 106.0, 'low_24h': 99.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=2))
    assert e['triggered'] is True
    assert e['status'] == 'lost'
    assert e['result_pct'] == -5.0


def test_coil_setup_recorded_distinct_from_accum_setup():
    # Nic 2026-12-06: the coil plan joins the book as a setup, graded
    # like every other setup. It must not dedup against the same
    # asset's accum trigger setup (dedup is asset+kind+horizon+
    # variable), and its trigger is already met at entry (price is
    # there), so the grader scores target/stop first-touch from entry.
    # Dec 6 fine-tune: the coil grades the partial exit — the base
    # target touch banks half and the rest rides to the runner; the
    # entry only closes as a win when the runner (or the trailing
    # stop) completes the ride. Horizon 6h (let it ride).
    coil_plan = intraday.build_coil_plan(100.0, 4.0)
    accum_plan = intraday.build_accum_plan(100.0, 4.0, range_high=102.0)
    assert coil_plan is not None and accum_plan is not None
    tags = {'band': 'na', 'regime': 'risk_on'}
    accum_cand = intraday._proof_candidate(
        'setup', 'COIL', 'Coil Coin', 'LONG', dict(accum_plan), BASE, 3,
        tags=tags)
    coil_cand = intraday._proof_candidate(
        'setup', 'COIL', 'Coil Coin', 'LONG', dict(coil_plan), BASE, 6,
        tags=tags, extra={'variable': 'coil'})
    assert accum_cand is not None and coil_cand is not None
    assert coil_cand['kind'] == 'setup'
    assert coil_cand['variable'] == 'coil'
    assert coil_cand['trigger_price'] == coil_cand['entry']
    assert coil_cand['status'] == 'open'
    assert coil_cand['runner_target'] == 124.0
    assert coil_cand['trail_gap_pct'] == 8.0
    rec = []
    n = intraday.proof_record_new(rec, [accum_cand, coil_cand], BASE)
    assert n == 2  # both recorded — the coil row is distinct
    assert len(rec) == 2
    # The base target touch (117 >= 116) banks half and starts the
    # ride — the entry stays open, it does not close as a win yet.
    coil_e = [e for e in rec if e.get('variable') == 'coil'][0]
    charts = {'COIL': chart_from(BASE, [(0.5, 100.0), (1, 105.0), (2, 117.0)])}
    mkt = {'COIL': {'price': 117.0, 'high_24h': 117.0, 'low_24h': 100.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=2))
    assert coil_e['triggered'] is True
    assert coil_e['riding'] is True
    assert coil_e['banked_pct'] == 16.0
    assert coil_e['status'] == 'open'
    # The runner touch (125 >= 124) completes the ride: half banked
    # at +16%, half at the +24% runner — blended +20%.
    charts2 = {'COIL': chart_from(BASE, [(3, 125.0)])}
    mkt2 = {'COIL': {'price': 125.0, 'high_24h': 125.0, 'low_24h': 100.0}}
    intraday.proof_grade(rec, mkt2, charts2, BASE + _dt.timedelta(hours=3))
    assert coil_e['status'] == 'won'
    assert coil_e['result_pct'] == 20.0


# ----------------- Dec 6 2026 fine-tune: stops are the biggest problem
# (Nic: "stop losses are the biggest") + take profit and let it run +
# let it ride. The 10 PM paper test showed: AR's 1.12% stop was tagged
# by a 1.7% hourly swing (noise, then the coin recovered); RITUAL hit
# its +20.7% target and ran to +55% but the plan banked everything at
# the target; 4 of 6 coils never moved in 3h (the clock is too short).

def _coil_entry(price, vol, asset='COIL', horizon_h=6):
    plan = intraday.build_coil_plan(price, vol, asset=asset)
    assert plan is not None
    e = intraday._proof_candidate(
        'setup', asset, asset, 'LONG', dict(plan), BASE, horizon_h,
        tags={'band': 'na', 'regime': 'risk_off'},
        extra={'variable': 'coil'})
    assert e is not None
    return e


def test_coil_stop_gap_survives_a_normal_dip():
    # AR, Dec 6 2026: the old 1.0x stop (1.12% below entry) was tagged
    # by a 1.7% hourly swing, then AR recovered to ~$1.89 — a noise
    # stop, not a breakdown. The new 2.0x stop sits below the dip, so
    # the entry stays open and expires at the drift, never a loss.
    e = _coil_entry(1.88, 1.2, asset='AR')
    assert e['stop_loss'] == intraday.round_price(1.88 * 0.976)
    rec = [e]
    # Dip to 1.85813 (the Dec 6 low that tagged the old stop), recover.
    charts = {'AR': chart_from(BASE, [(0.5, 1.88), (1, 1.85813), (2, 1.89)])}
    mkt = {'AR': {'price': 1.89, 'high_24h': 1.8942, 'low_24h': 1.85813}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=3))
    assert e['status'] == 'open'
    # Window closes (6h exit + 2h grace) with AR near flat — expired
    # at the drift, not a loss.
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=9))
    assert e['status'] == 'expired'
    assert e['result_pct'] == pytest.approx((1.89 - 1.88) / 1.88 * 100, abs=0.1)


def test_coil_runner_blends_target_and_runner():
    # RITUAL, Dec 6 2026: target hit at +20.7%, then ran to +55%.
    # The old plan banked everything at the target. The new plan
    # sells half at the target and lets half run to the +31.1% runner.
    e = _coil_entry(0.05358, 5.18, asset='RITUAL')
    rec = [e]
    charts = {'RITUAL': chart_from(
        BASE, [(1, 0.055), (2, 0.06479), (3, 0.071), (4, 0.08315)])}
    mkt = {'RITUAL': {'price': 0.08315, 'high_24h': 0.08315,
                      'low_24h': 0.05358}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=4))
    assert e['status'] == 'won'
    # Half at +20.72%, half at the +31.08% runner = +25.90%.
    assert e['result_pct'] == pytest.approx(25.90, abs=0.05)
    assert e['paper_pnl'] == pytest.approx(259.0, abs=0.5)


def test_coil_trailing_stop_protects_the_ride():
    # Target hit, price peaks, then falls back: the trailing stop
    # (2.0x vol below the peak, only moves up — you can see it on the
    # rise) catches the fall and locks most of the gain. The second
    # half exits at the trailing stop, not at the entry.
    e = _coil_entry(100.0, 4.0, asset='TRAIL')
    rec = [e]
    # 116 = target (bank half), 120 = peak (trail stop 110.4),
    # 110 = trailing-stop touch.
    charts = {'TRAIL': chart_from(
        BASE, [(0.5, 100.0), (1, 116.0), (2, 120.0), (3, 110.0)])}
    mkt = {'TRAIL': {'price': 110.0, 'high_24h': 120.0, 'low_24h': 100.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=3))
    assert e['status'] == 'won'
    # Half at +16%, half at the trailing stop (+10.4%) = +13.2%.
    assert e['result_pct'] == pytest.approx(13.2, abs=0.05)


def test_coil_initial_stop_first_is_a_full_loss():
    # The stop is hit BEFORE the target — nothing was banked yet, so
    # the full position loses the (wider) stop distance.
    e = _coil_entry(100.0, 4.0, asset='STOP')
    rec = [e]
    charts = {'STOP': chart_from(
        BASE, [(0.5, 100.0), (1, 93.0), (2, 91.0)])}
    mkt = {'STOP': {'price': 91.0, 'high_24h': 100.0, 'low_24h': 91.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=2))
    assert e['status'] == 'lost'
    assert e['result_pct'] == -8.0


def test_coil_green_riding_position_extends_at_window():
    # Let it ride (Nic 2026-12-06): a riding position that is green
    # at the window is NOT force-sold — the window extends +24h and
    # the trailing stop guards it, like the plain path's ride-the-win.
    e = _coil_entry(100.0, 4.0, asset='RIDE')
    rec = [e]
    charts = {'RIDE': chart_from(
        BASE, [(0.5, 100.0), (1, 116.0), (3, 118.0), (5, 118.0)])}
    mkt = {'RIDE': {'price': 118.0, 'high_24h': 118.0, 'low_24h': 100.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=9))
    assert e['status'] == 'open'
    assert e['riding'] is True
    assert e['banked_pct'] == 16.0
    # Exit extended a full day past the grading time.
    assert _dt.datetime.fromisoformat(e['exit_by']) > BASE + _dt.timedelta(hours=9)


def test_setup_pretrigger_dip_below_stop_is_not_a_loss():
    # The stop (99.75) sits between spot (~100) and the trigger (105)
    # by construction; a dip to 98 BEFORE the trigger fills must not
    # grade — only post-trigger observations count.
    e = setup_entry()
    rec = [e]
    charts = {'SET': chart_from(BASE, [(0.5, 98.0), (1, 106.0), (2, 116.0)])}
    mkt = {'SET': {'price': 116.0, 'high_24h': 116.0, 'low_24h': 98.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=2))
    assert e['status'] == 'won'


def test_setup_triggered_then_window_end_grades_at_drift():
    e = setup_entry()
    rec = [e]
    # Triggers at 106, then drifts to 108 (above trigger, below
    # target) by the time the window closes -> expired at drift.
    charts = {'SET': chart_from(BASE, [(1, 106.0), (3, 108.0), (5, 108.0)])}
    mkt = {'SET': {'price': 108.0, 'high_24h': 109.0, 'low_24h': 100.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=6))
    assert e['status'] == 'expired'
    assert e['never_triggered'] is False
    assert e['result_pct'] == pytest.approx((108.0 - 105.0) / 105.0 * 100, abs=0.01)


def test_proof_cells_grouping_bands_and_regimes():
    def entry(kind, direction, band, regime, status, pnl=0.0):
        return {'kind': kind, 'direction': direction, 'band': band,
                'regime': regime, 'status': status,
                'result_pct': pnl, 'paper_pnl': pnl * 10,
                'never_triggered': False}
    rec = [
        entry('signal', 'LONG', '70s', 'risk_on', 'won', 2.0),
        entry('signal', 'LONG', '70s', 'risk_on', 'lost', -1.0),
        entry('signal', 'LONG', '70s', 'risk_on', 'open'),
        entry('mover', 'LONG', 'na', 'risk_off', 'won', 1.0),
        # Legacy entry: no tags at all -> band 'na', regime 'unknown'.
        {'kind': 'mover', 'direction': 'LONG', 'status': 'lost',
         'result_pct': -1.0, 'paper_pnl': -10.0},
    ]
    rows = {(r['type'], r['direction'], r['band'], r['regime']): r
            for r in intraday.proof_cells(rec)}
    sig = rows[('signal', 'LONG', '70s', 'risk_on')]
    assert sig['graded'] == 2 and sig['wins'] == 1 and sig['losses'] == 1
    assert sig['open'] == 1 and sig['win_rate'] == 50.0
    assert rows[('mover', 'LONG', 'na', 'risk_off')]['win_rate'] == 100.0
    legacy = rows[('mover', 'LONG', 'na', 'unknown')]
    assert legacy['losses'] == 1 and legacy['win_rate'] == 0.0


def test_cumulative_counters_survive_ledger_roll():
    # 105 closed entries in one cell; the cap trims the oldest 5.
    rec = []
    for i in range(105):
        rec.append({'kind': 'mover', 'direction': 'LONG', 'band': 'na',
                    'regime': 'neutral',
                    'status': 'won' if i % 2 == 0 else 'lost',
                    'result_pct': 1.0, 'paper_pnl': 10.0,
                    'never_triggered': False})
    before = intraday.proof_cells(rec)
    trimmed, dropped = intraday._proof_trim(rec, cap=100)
    assert len(trimmed) == 100 and len(dropped) == 5
    cumulative = intraday.proof_roll_cumulative({}, dropped)
    after = intraday.proof_cells(trimmed, cumulative)
    assert after == before  # nothing was lost to the cap


def test_flagged_cells_need_n20_and_extreme_rate():
    def row(graded, wins, losses):
        wl = wins + losses
        return {'type': 'mover', 'direction': 'LONG', 'band': 'na',
                'regime': 'neutral', 'graded': graded, 'wins': wins,
                'losses': losses, 'expired': graded - wl,
                'never_triggered': 0, 'open': 0,
                'win_rate': round(wins / wl * 100, 1) if wl else None,
                'paper_pnl_total': 0.0}
    cells = [row(20, 13, 7),    # 65% at n=20 -> include candidate
             row(19, 19, 0),    # 100% but n<20 -> no flag
             row(30, 9, 21),    # 30% at n=30 -> exclude candidate
             row(40, 20, 20)]   # 50% -> mid, no flag
    flags = intraday.proof_flagged_cells(cells)
    assert len(flags) == 2
    assert flags[0]['candidate'] == 'include' and flags[0]['win_rate'] == 65.0
    assert flags[1]['candidate'] == 'exclude' and flags[1]['win_rate'] == 30.0
    assert all(f['recommendation_only'] for f in flags)


def test_proof_cell_excluded_exact_match_only():
    # Nic 2026-11-01: mover·LONG·caution is excluded from alerts.
    assert intraday.proof_cell_excluded('mover', 'LONG', 'na', 'risk_off') is True
    # Everything else flows: the mixed mover cell was deliberately NOT
    # excluded, nor were signals, setups, or other regimes/bands.
    assert intraday.proof_cell_excluded('mover', 'LONG', 'na', 'neutral') is False
    assert intraday.proof_cell_excluded('mover', 'LONG', 'na', 'risk_on') is False
    assert intraday.proof_cell_excluded('mover', 'LONG', 'na', 'unknown') is False
    assert intraday.proof_cell_excluded('signal', 'LONG', '70s', 'risk_off') is False
    assert intraday.proof_cell_excluded('setup', 'LONG', 'na', 'risk_off') is False
    assert intraday.proof_cell_excluded('mover', 'SHORT', 'na', 'risk_off') is False
    # Fail-open: unparseable/uncertain tags never exclude.
    assert intraday.proof_cell_excluded('mover', 'LONG', 'na', None) is False
    assert intraday.proof_cell_excluded(None, None, None, None) is False


def test_backfill_regimes_from_swing_runs():
    runs = [(BASE - _dt.timedelta(days=2), 'RISK_OFF'),
            (BASE - _dt.timedelta(hours=1), 'RISK_ON')]
    old = {'kind': 'mover', 'direction': 'LONG', 'status': 'lost',
           'ts_open': (BASE - _dt.timedelta(days=1)).isoformat()}
    mid = {'kind': 'signal', 'direction': 'SHORT', 'status': 'won',
           'ts_open': BASE.isoformat()}
    ancient = {'kind': 'signal', 'direction': 'LONG', 'status': 'won',
               'ts_open': (BASE - _dt.timedelta(days=30)).isoformat()}
    tagged = {'kind': 'signal', 'direction': 'LONG', 'status': 'open',
              'regime': 'neutral', 'ts_open': BASE.isoformat()}
    rec = [old, mid, ancient, tagged]
    n = intraday.proof_backfill_regimes(rec, runs)
    assert n == 2
    assert old['regime'] == 'risk_off'      # run in force a day ago
    assert mid['regime'] == 'risk_on'       # latest run at/before open
    assert 'regime' not in ancient          # predates every run
    assert tagged['regime'] == 'neutral'    # never overwritten


def test_main_records_setup_scenarios_and_publishes_cells(monkeypatch, tmp_path):
    """End-to-end (same seeded-accum fixture as the trigger-plan test):
    the published payload must carry the setup in the Proof Book, the
    per-cell table, and the cumulative block."""
    now = _dt.datetime.now(_dt.timezone.utc)
    prior = {'accum_history': {'FLC': [
        {'t': (now - _dt.timedelta(hours=3)).isoformat(),
         'price': 10.0, 'vol24h': 40_000_000, 'vol_ratio': 0.08},
        {'t': (now - _dt.timedelta(hours=1)).isoformat(),
         'price': 10.0, 'vol24h': 45_000_000, 'vol_ratio': 0.09},
    ]}, 'proof': {'record': []}}
    with open(os.path.join(str(tmp_path), 'intraday.json'), 'w') as f:
        json.dump(prior, f)
    out, _ = run_main(monkeypatch, tmp_path, fixture_universe())
    kinds = {(e['kind'], e['asset']) for e in out['proof']['record']}
    assert ('setup', 'FLC') in kinds
    setup = next(e for e in out['proof']['record'] if e['kind'] == 'setup')
    assert setup['trigger_price'] == 10.5
    assert setup['triggered'] is False
    assert setup['band'] == 'na'
    assert 'cumulative' in out['proof']
    cells = out['proof']['stats']['cells']
    setup_cells = [c for c in cells if c['type'] == 'setup']
    assert setup_cells and setup_cells[0]['open'] == 1
    assert 'flagged_cells' in out['proof']['stats']


def test_main_accum_entry_gets_trigger_plan(monkeypatch, tmp_path):
    """End-to-end: seed 2 prior observations for the flat coin so the
    current run's 3rd observation (volume +25% vs ~3h ago, price flat)
    trips pattern A — the published accum entry must carry a plan built
    from its sparkline vol, with the 24h high as the trigger."""
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc)
    prior = {'accum_history': {'FLC': [
        {'t': (now - _dt.timedelta(hours=3)).isoformat(),
         'price': 10.0, 'vol24h': 40_000_000, 'vol_ratio': 0.08},
        {'t': (now - _dt.timedelta(hours=1)).isoformat(),
         'price': 10.0, 'vol24h': 45_000_000, 'vol_ratio': 0.09},
    ]}, 'proof': {'record': []}}
    with open(os.path.join(str(tmp_path), 'intraday.json'), 'w') as f:
        json.dump(prior, f)
    out, _ = run_main(monkeypatch, tmp_path, fixture_universe())
    accum = {a['asset']: a for a in out['accum']}
    assert 'FLC' in accum, f"accum assets: {sorted(accum)}"
    plan = accum['FLC']['plan']
    assert plan is not None
    # fixture high_24h = price x 1.05 — right at the 5% boundary.
    assert plan['trigger_price'] == 10.5
    assert plan['stop_loss'] < plan['trigger_price'] < plan['take_profit']


# ---------------------------------------------------------------------------
# After-exit tracker (2026-10-22): for every won/lost call, watch the
# price for 24h AFTER the exit. Winners that keep running answer
# "too quick to sell?"; stops that recover are whipsaw evidence.
# Measurement only — grading is untouched by these tests' subject.
# ---------------------------------------------------------------------------

def closed_entry(status, direction='LONG', entry=100.0, tp=110.0, sl=95.0,
                 exit_h=0.0, exp=10.0, maxl=5.0, asset='TST'):
    """A ledger entry closed at BASE + exit_h with grading's own
    conventions: won credits expected_return_pct, lost debits
    max_loss_pct; ts_closed is the exit time."""
    closed = BASE + _dt.timedelta(hours=exit_h)
    return {
        'id': f'signal:{asset}:x', 'kind': 'signal', 'asset': asset,
        'name': 'Test Coin', 'direction': direction, 'entry': entry,
        'take_profit': tp, 'stop_loss': sl, 'status': status,
        'result_pct': exp if status == 'won' else -maxl,
        'paper_pnl': (exp if status == 'won' else -maxl) * 10,
        'expected_return_pct': exp, 'max_loss_pct': maxl,
        'ts_open': (closed - _dt.timedelta(hours=3)).isoformat(),
        'ts_closed': closed.isoformat(),
        'band': '70s', 'regime': 'risk_on',
    }


def test_post_exit_target_exit_runs_further():
    e = closed_entry('won')  # LONG 100 -> target 110, captured 10%
    rec = [e]
    chart = {'TST': chart_from(BASE, [(-1, 500.0),   # pre-exit: ignored
                                      (1, 114.0), (2, 116.0),
                                      (10, 118.0), (24, 112.0),
                                      (25, 120.0)])}  # post-end: not an extreme
    intraday.proof_track_post_exit(rec, {}, chart,
                                   BASE + _dt.timedelta(hours=2))
    pe = e['post_exit']
    assert pe['exit_price'] == 110.0 and pe['exit_kind'] == 'target'
    assert pe['samples'] == 2 and pe['complete'] is False
    assert pe['post_exit_high_pct'] == pytest.approx(5.45, abs=0.01)
    # Re-running the same window must not double-fold chart points.
    intraday.proof_track_post_exit(rec, {}, chart,
                                   BASE + _dt.timedelta(hours=2))
    assert e['post_exit']['samples'] == 2
    n = intraday.proof_track_post_exit(rec, {}, chart,
                                       BASE + _dt.timedelta(hours=25))
    assert n == 1
    pe = e['post_exit']
    assert pe['complete'] is True and pe['samples'] == 4
    # High is the +10h print (118): (118-110)/110 = 7.27%.
    assert pe['post_exit_high_pct'] == pytest.approx(7.27, abs=0.01)
    # Close is the price AT +24h (112), not the +25h print.
    assert pe['post_exit_close_pct'] == pytest.approx(1.82, abs=0.01)
    assert pe['ran_further'] is True       # 7.27 >= 50% of captured 10%
    assert pe['left_on_table_pct'] == pytest.approx(7.27, abs=0.01)
    # Grading untouched.
    assert e['status'] == 'won' and e['result_pct'] == 10.0


def test_post_exit_stop_exit_recovers_is_whipsaw():
    e = closed_entry('lost')  # LONG 100 -> stop 95
    rec = [e]
    chart = {'TST': chart_from(BASE, [(1, 93.0), (3, 97.0), (5, 101.0),
                                      (24, 99.0)])}
    intraday.proof_track_post_exit(rec, {}, chart,
                                   BASE + _dt.timedelta(hours=6))
    pe = e['post_exit']
    assert pe['exit_price'] == 95.0 and pe['exit_kind'] == 'stop'
    assert pe['recovered'] is True         # 101 >= entry 100 in-window
    assert pe['post_exit_low_pct'] == pytest.approx(-2.11, abs=0.01)
    intraday.proof_track_post_exit(rec, {}, chart,
                                   BASE + _dt.timedelta(hours=25))
    assert e['post_exit']['complete'] is True
    assert e['post_exit']['samples'] == 4
    st = intraday.proof_stats(rec)['post_exit']
    assert st['stop_exits'] == 1 and st['recovered_after_stop'] == 1


def test_post_exit_stop_exit_keeps_falling_no_recovery():
    e = closed_entry('lost')
    rec = [e]
    chart = {'TST': chart_from(BASE, [(1, 94.0), (6, 90.0),
                                      (23, 88.0), (24, 88.0)])}
    intraday.proof_track_post_exit(rec, {}, chart,
                                   BASE + _dt.timedelta(hours=12))
    intraday.proof_track_post_exit(rec, {}, chart,
                                   BASE + _dt.timedelta(hours=25))
    pe = e['post_exit']
    assert pe['complete'] is True
    assert pe['recovered'] is False        # never got back to entry 100
    assert pe['post_exit_high_pct'] == pytest.approx(-1.05, abs=0.01)
    assert pe['post_exit_low_pct'] == pytest.approx(-7.37, abs=0.01)
    assert pe['post_exit_close_pct'] == pytest.approx(-7.37, abs=0.01)


def test_post_exit_short_direction_flags():
    # SHORT target exit: entry 100, target 90 (exit 90, captured 10%).
    w = closed_entry('won', direction='SHORT', tp=90.0, sl=105.0,
                     asset='SHW')
    chart_w = {'SHW': chart_from(BASE, [(3, 84.0), (24, 86.0)])}
    intraday.proof_track_post_exit([w], {}, chart_w,
                                   BASE + _dt.timedelta(hours=4))
    intraday.proof_track_post_exit([w], {}, chart_w,
                                   BASE + _dt.timedelta(hours=25))
    pe = w['post_exit']
    # Price fell a further (84-90)/90 = -6.67% past the exit: for a
    # short that is a +6.67% favorable run, >= 50% of the captured 10%.
    assert pe['ran_further'] is True
    assert pe['left_on_table_pct'] == pytest.approx(6.67, abs=0.01)
    # SHORT stop exit: entry 100, stop 105 (exit 105). Recovery = the
    # price falling back to/below entry inside the window.
    s = closed_entry('lost', direction='SHORT', tp=90.0, sl=105.0,
                     exp=10.0, maxl=5.0, asset='SHL')
    chart_s = {'SHL': chart_from(BASE, [(2, 108.0), (8, 99.0),
                                        (24, 102.0)])}
    intraday.proof_track_post_exit([s], {}, chart_s,
                                   BASE + _dt.timedelta(hours=9))
    intraday.proof_track_post_exit([s], {}, chart_s,
                                   BASE + _dt.timedelta(hours=25))
    assert s['post_exit']['recovered'] is True


def test_post_exit_incomplete_window_and_untracked_records():
    e = closed_entry('won')
    rec = [e]
    chart = {'TST': chart_from(BASE, [(1, 112.0)])}
    intraday.proof_track_post_exit(rec, {}, chart,
                                   BASE + _dt.timedelta(hours=3))
    assert e['post_exit']['complete'] is False
    # An open window is not yet a tracked reading.
    assert intraday.proof_stats(rec)['post_exit']['tracked'] == 0
    # Expired calls are never tracked (no target/stop exit to judge).
    x = closed_entry('expired')
    x['result_pct'] = 1.5
    intraday.proof_track_post_exit([x], {}, chart, BASE)
    assert 'post_exit' not in x
    # A record whose window fully elapsed before tracking existed is
    # left alone — forward-only, never backfilled from thin air.
    old = closed_entry('won', exit_h=-30.0)
    intraday.proof_track_post_exit([old], {}, chart, BASE)
    assert 'post_exit' not in old


def test_post_exit_snapshot_only_window_still_completes():
    e = closed_entry('won')
    rec = [e]
    # No chart at all: one current-price snapshot inside the window,
    # then silence. Completion falls back to the last observation.
    mkt = {'TST': {'price': 111.0, 'high_24h': None, 'low_24h': None}}
    intraday.proof_track_post_exit(rec, mkt, {},
                                   BASE + _dt.timedelta(hours=1))
    assert e['post_exit']['samples'] == 1
    n = intraday.proof_track_post_exit(rec, {}, {},
                                       BASE + _dt.timedelta(hours=26))
    assert n == 1
    pe = e['post_exit']
    assert pe['complete'] is True and pe['samples'] == 1
    assert pe['post_exit_close_pct'] == pytest.approx(0.91, abs=0.01)


def test_post_exit_stats_block_aggregation():
    a = closed_entry('won', asset='AAA')            # runs further
    b = closed_entry('won', asset='BBB')            # barely runs
    c = closed_entry('lost', asset='CCC')           # recovers
    charts = {
        'AAA': chart_from(BASE, [(1, 114.0), (10, 118.0), (24, 112.0)]),
        'BBB': chart_from(BASE, [(2, 111.0), (24, 110.5)]),
        'CCC': chart_from(BASE, [(1, 93.0), (5, 101.0), (24, 99.0)]),
    }
    rec = [a, b, c]
    intraday.proof_track_post_exit(rec, {}, charts,
                                   BASE + _dt.timedelta(hours=12))
    intraday.proof_track_post_exit(rec, {}, charts,
                                   BASE + _dt.timedelta(hours=25))
    st = intraday.proof_stats(rec)
    # Existing stats shape is intact alongside the new block.
    assert st['wins'] == 2 and st['losses'] == 1
    pe = st['post_exit']
    assert pe['tracked'] == 3
    assert pe['target_exits'] == 2 and pe['ran_further'] == 1
    # (7.27 for AAA + 0.91 for BBB) / 2 = 4.09 over target exits.
    assert pe['avg_post_exit_high_pct'] == pytest.approx(4.09, abs=0.01)
    assert pe['stop_exits'] == 1 and pe['recovered_after_stop'] == 1


# ------------------------------------------------- codeword gate (shadow)
# 2026-10-23: the gate stamps each new Proof Book record with six
# parity checks computed ONLY from fields its family really carries
# (missing input -> None, never guessed) and aggregates a pass/fail
# split in proof.stats['codeword_gate']. Measurement only: no alert,
# verdict or grading path reads it. These tests pin the check math,
# the punctured-pass rule (>= 4 evaluable checks, all True), and the
# aggregation — the live-behavior guarantee is that nothing else in
# the suite moved.

def gate_signal(**over):
    """All-pass signal gate kwargs; `over` breaks one thing at a time."""
    kw = dict(kind='signal', direction='LONG', entry=100.0,
              take_profit=110.0, stop_loss=95.0, regime='risk_on',
              confidence=75, tradable=['coinbase'])
    kw.update(over)
    return kw


def test_gate_all_checks_pass_signal():
    g = intraday.proof_gate(**gate_signal())
    assert g['pass'] is True
    assert g['checks'] == {'confidence': True, 'alignment': None,
                           'tradable': True, 'news_clean': True,
                           'plan_complete': True, 'liquidity_ok': None,
                           'cost_ok': True, 'freshness_ok': None,
                           'regime_ok': True}


def test_gate_each_check_failing_flips_pass():
    # confidence below the proven band
    g = intraday.proof_gate(**gate_signal(confidence=65))
    assert g['checks']['confidence'] is False and g['pass'] is False
    # not tradable on Nic's venues
    g = intraday.proof_gate(**gate_signal(tradable=[]))
    assert g['checks']['tradable'] is False and g['pass'] is False
    g = intraday.proof_gate(**gate_signal(tradable=['kraken']))
    assert g['checks']['tradable'] is False and g['pass'] is False
    # news-flagged
    g = intraday.proof_gate(**gate_signal(news_flag='SEC headline'))
    assert g['checks']['news_clean'] is False and g['pass'] is False
    # plan inverted: target below entry on a LONG
    g = intraday.proof_gate(**gate_signal(take_profit=90.0))
    assert g['checks']['plan_complete'] is False and g['pass'] is False
    # caution regime at record time
    g = intraday.proof_gate(**gate_signal(regime='risk_off'))
    assert g['checks']['regime_ok'] is False and g['pass'] is False


def test_gate_short_plan_mirror_and_alignment_mover():
    # SHORT: target < entry < stop is the sane order.
    g = intraday.proof_gate(**gate_signal(direction='SHORT',
                                          take_profit=90.0,
                                          stop_loss=105.0))
    assert g['checks']['plan_complete'] is True and g['pass'] is True
    g = intraday.proof_gate(**gate_signal(direction='SHORT'))
    assert g['checks']['plan_complete'] is False and g['pass'] is False
    # Movers carry no confidence (punctured check) but DO carry the
    # 1h/24h agreement check from their own stored fields.
    kw = dict(kind='mover', direction='LONG', entry=100.0,
              take_profit=110.0, stop_loss=95.0, regime='neutral',
              tradable=['cryptocom'], chg_1h=6.0, chg_24h=18.0)
    g = intraday.proof_gate(**kw)
    assert g['checks']['confidence'] is None
    assert g['checks']['alignment'] is True and g['pass'] is True
    # 1h turned against the 24h move -> alignment fails, pass flips.
    g = intraday.proof_gate(**dict(kw, chg_1h=-1.5))
    assert g['checks']['alignment'] is False and g['pass'] is False


def test_gate_unknowns_and_min_evaluable():
    # Band stands in for confidence exactly (backfill path): >= 70
    # bands pass, below fails, 'na'/missing stays unknown.
    assert intraday.proof_gate(**gate_signal(confidence=None,
                                             band='70s')
                               )['checks']['confidence'] is True
    assert intraday.proof_gate(**gate_signal(confidence=None,
                                             band='60s')
                               )['checks']['confidence'] is False
    assert intraday.proof_gate(**gate_signal(confidence=None,
                                             band='na')
                               )['checks']['confidence'] is None
    # An unreadable regime is unknown, not benign.
    g = intraday.proof_gate(**gate_signal(regime='unknown'))
    assert g['checks']['regime_ok'] is None and g['pass'] is False
    # Too few evaluable checks can never pass, even with no failure:
    # a bare setup source (tradable only) evaluates tradable +
    # news_clean + plan_complete + regime_ok = 4 -> can pass...
    g = intraday.proof_gate('setup', 'LONG', 100.0, 110.0, 95.0,
                            'risk_on', tradable=['coinbase'])
    assert g['pass'] is True
    # ...but strip the regime too and only 3 checks remain evaluable.
    g = intraday.proof_gate('setup', 'LONG', 100.0, 110.0, 95.0,
                            'unknown', tradable=['coinbase'])
    assert g['pass'] is False


def test_gate_stamped_on_candidate():
    plan = {'entry': 100.0, 'take_profit': 110.0, 'stop_loss': 95.0,
            'expected_return_pct': 10.0, 'max_loss_pct': 5.0}
    e = intraday._proof_candidate(
        'signal', 'GST', 'Gate Coin', 'LONG', dict(plan), BASE, 2,
        tags={'band': '70s', 'regime': 'risk_on'},
        gate_src={'confidence': 75, 'tradable': ['coinbase']})
    assert e['gate']['pass'] is True
    assert e['gate']['checks']['confidence'] is True
    # No gate_src: the record still carries a gate, computed from its
    # own fields alone — source-only checks read unknown.
    e2 = setup_entry()
    assert e2['gate']['checks']['tradable'] is None
    assert e2['gate']['checks']['plan_complete'] is True
    # 4 evaluable now (news_clean + plan_complete + cost_ok +
    # regime_ok) — cost_ok joined the gate, so a bare setup passes.
    assert e2['gate']['pass'] is True


def test_gate_non_list_tradable_is_unknown():
    # 2026-11-06 intraday crash: a stock signal's `tradable: True`
    # reached proof_gate_checks and `any(... for v in True)` raised
    # TypeError, killing the whole run on the first market-hours run
    # that produced stock candidates. A non-list tradable is unknown,
    # never a crash — and a bare string is not a venue list either
    # (iterating it would test single characters).
    g = intraday.proof_gate(**gate_signal(tradable=True))
    assert g['checks']['tradable'] is None
    g = intraday.proof_gate(**gate_signal(tradable='coinbase'))
    assert g['checks']['tradable'] is None
    # Real venue lists still decide the check.
    g = intraday.proof_gate(**gate_signal(tradable=['coinbase']))
    assert g['checks']['tradable'] is True


def test_gate_stock_candidate_bool_tradable_no_crash():
    # Replay of the 2026-11-06 failure path: a market-hours stock
    # candidate whose gate_src carries the stock feed's bool.
    plan = {'entry': 250.0, 'take_profit': 260.0, 'stop_loss': 240.0,
            'expected_return_pct': 4.0, 'max_loss_pct': 4.0}
    e = intraday._proof_candidate(
        'stock', 'AAPL', 'AAPL', 'LONG', dict(plan), BASE, 2,
        tags={'band': '70s', 'regime': 'unknown'},
        gate_src={'confidence': 80, 'tradable': True})
    assert e is not None
    assert e['gate']['checks']['tradable'] is None


def test_gate_stats_aggregation():
    def rec(gate, status, pnl):
        e = {'kind': 'signal', 'direction': 'LONG', 'status': status,
             'result_pct': pnl, 'paper_pnl': pnl}
        if gate is not None:
            e['gate'] = {'pass': gate, 'checks': {}}
        return e
    recs = [rec(True, 'won', 50.0), rec(True, 'lost', -20.0),
            rec(True, 'open', None), rec(False, 'won', 10.0),
            rec(False, 'expired', 0.0), rec(None, 'lost', -5.0)]
    cg = intraday.proof_stats(recs)['codeword_gate']
    assert cg['evaluated'] == 5 and cg['unevaluated'] == 1
    assert cg['pass']['graded'] == 2 and cg['pass']['wins'] == 1
    assert cg['pass']['losses'] == 1 and cg['pass']['open'] == 1
    assert cg['pass']['win_rate'] == 50.0
    assert cg['pass']['paper_pnl_total'] == 30.0
    assert cg['fail']['graded'] == 2 and cg['fail']['expired'] == 1
    assert cg['fail']['paper_pnl_total'] == 10.0
    # Pre-existing stats are untouched by the new block.
    st = intraday.proof_stats(recs)
    assert st['graded'] == 5 and st['wins'] == 2 and st['losses'] == 2


# --- Proof Book headline is all-time (2026-11-17) --------------------------
# The visible ledger caps at 100 entries, but the scenario cells are
# already all-time (ledger + cumulative). The headline aggregates were
# ledger-only, so the page said "0 calls graded, $0 P&L" while the
# cell table showed 1,463 graded. Passing cumulative folds the
# rolled-off counters into the top-level and by-kind aggregates.

def _closed_rec(kind, status, pnl):
    return {'kind': kind, 'status': status, 'paper_pnl': pnl}


def test_proof_stats_without_cumulative_is_ledger_only():
    rec = [_closed_rec('pattern', 'won', 10.0),
           _closed_rec('pattern', 'lost', -20.0),
           {'kind': 'signal', 'status': 'open', 'paper_pnl': None}]
    st = intraday.proof_stats(rec)
    assert st['graded'] == 2 and st['wins'] == 1 and st['losses'] == 1
    assert st['open'] == 1 and st['paper_pnl_total'] == -10.0
    assert st['win_rate'] == 50.0


def test_proof_stats_with_cumulative_is_all_time():
    rec = [_closed_rec('pattern', 'won', 10.0),
           {'kind': 'signal', 'status': 'open', 'paper_pnl': None}]
    cum = {'pattern|LONG|na|risk_off': {'graded': 100, 'wins': 20,
                                        'losses': 70, 'expired': 10,
                                        'never_triggered': 0,
                                        'paper_pnl_total': -500.0},
           'signal|SHORT|80+|risk_off': {'graded': 5, 'wins': 4,
                                          'losses': 1, 'expired': 0,
                                          'never_triggered': 0,
                                          'paper_pnl_total': 25.0}}
    st = intraday.proof_stats(rec, cum)
    # Ledger 1 graded + cumulative 105 = 106 all-time.
    assert st['graded'] == 106 and st['wins'] == 25 and st['losses'] == 71
    assert st['expired'] == 10
    assert st['paper_pnl_total'] == -465.0
    assert st['win_rate'] == pytest.approx(25 / 96 * 100, abs=0.05)
    # Open stays ledger-only: cumulative holds closed outcomes only.
    assert st['open'] == 1
    # By-kind folds the matching cumulative rows too.
    assert st['by_kind']['pattern']['graded'] == 101
    assert st['by_kind']['pattern']['paper_pnl_total'] == -490.0
    assert st['by_kind']['signal']['graded'] == 5
    assert st['by_kind']['signal']['wins'] == 4
    # Ledger-scoped blocks are untouched by cumulative.
    assert st['codeword_gate']['evaluated'] == 0


def test_proof_stats_headline_matches_cells():
    # Invariant the page depends on: top-level aggregates equal the
    # sum of the merged scenario cells (proof-cells.py's "Book" line).
    rec = [_closed_rec('mover', 'won', 30.0),
           _closed_rec('mover', 'lost', -15.0),
           {'kind': 'mover', 'status': 'open', 'paper_pnl': None,
            'direction': 'LONG', 'band': 'na', 'regime': 'risk_off'}]
    cum = {'mover|LONG|na|risk_off': {'graded': 10, 'wins': 3,
                                       'losses': 6, 'expired': 1,
                                       'never_triggered': 0,
                                       'paper_pnl_total': -40.0}}
    st = intraday.proof_stats(rec, cum)
    cells = intraday.proof_cells(rec, cum)
    assert st['graded'] == sum(c['graded'] for c in cells)
    assert st['wins'] == sum(c['wins'] for c in cells)
    assert st['losses'] == sum(c['losses'] for c in cells)
    assert st['expired'] == sum(c['expired'] for c in cells)
    assert st['open'] == sum(c['open'] for c in cells)
    assert st['paper_pnl_total'] == pytest.approx(
        sum(c['paper_pnl_total'] for c in cells))


# --- Ride the win (Nic 2026-10-30) ------------------------------------------

def _open_plain(entry=100.0, tp=103.0, sl=98.0, exit_h=3.0, asset='RIDE'):
    return {
        'id': f'signal:{asset}:x', 'kind': 'signal', 'asset': asset,
        'name': 'Ride Coin', 'direction': 'LONG', 'entry': entry,
        'take_profit': tp, 'stop_loss': sl, 'status': 'open',
        'expected_return_pct': 3.0, 'max_loss_pct': 2.0,
        'ts_open': BASE.isoformat(),
        'exit_by': (BASE + _dt.timedelta(hours=exit_h)).isoformat(),
    }


def test_green_at_exit_trails_instead_of_closing():
    e = _open_plain()
    rec = [e]
    # Price green (+1.2%) past exit_by + grace — no touch of tp/sl.
    charts = {'RIDE': chart_from(BASE, [(1, 100.5), (4, 101.0), (6, 101.2)])}
    mkt = {'RIDE': {'price': 101.2, 'high_24h': 102.0, 'low_24h': 99.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=6))
    assert e['status'] == 'open'
    assert e['stop_loss'] == 100.0  # breakeven trail
    assert e['max_loss_pct'] == 0.0
    assert e['trail_count'] == 1


def test_red_at_exit_still_closes():
    e = _open_plain()
    rec = [e]
    charts = {'RIDE': chart_from(BASE, [(1, 99.5), (4, 99.0), (6, 98.8)])}
    mkt = {'RIDE': {'price': 98.8, 'high_24h': 100.0, 'low_24h': 98.5}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=6))
    assert e['status'] == 'expired'
    assert e.get('trail_count') is None


def test_trailed_stop_grades_breakeven():
    e = _open_plain()
    rec = [e]
    charts = {'RIDE': chart_from(BASE, [(1, 100.5), (4, 101.0), (6, 101.2)])}
    mkt = {'RIDE': {'price': 101.2, 'high_24h': 102.0, 'low_24h': 99.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=6))
    assert e['status'] == 'open' and e['trail_count'] == 1
    # Falls back to the breakeven stop -> a scratch, not a loss: the
    # W/L label follows the realized result (2026-11-07 fix — A7A5
    # exited +0.41% via a ratcheted stop and was recorded 'lost').
    charts2 = {'RIDE': chart_from(BASE, [(7, 100.8), (8, 100.0)])}
    mkt2 = {'RIDE': {'price': 100.0, 'high_24h': 101.0, 'low_24h': 99.8}}
    intraday.proof_grade(rec, mkt2, charts2, BASE + _dt.timedelta(hours=9))
    assert e['status'] == 'won'
    assert e['result_pct'] == 0.0


def test_ratcheted_stop_locks_profit_as_win():
    # A7A5 2026-11-06: green at exit twice, stop ratcheted above entry,
    # then touched — a profitable exit, graded 'won' at the locked-in
    # profit, not 'lost'.
    e = _open_plain()
    rec = [e]
    charts = {'RIDE': chart_from(BASE, [(1, 100.5), (4, 101.0), (6, 101.2)])}
    mkt = {'RIDE': {'price': 101.2, 'high_24h': 102.0, 'low_24h': 99.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=6))
    assert e['status'] == 'open' and e['trail_count'] == 1
    assert e['stop_loss'] == 100.0
    # Still green past the extended exit -> trail #2 ratchets the stop
    # to entry + half the open profit (100.60).
    charts2 = {'RIDE': chart_from(BASE, [(7, 101.0), (33, 101.2)])}
    mkt2 = {'RIDE': {'price': 101.2, 'high_24h': 102.0, 'low_24h': 99.0}}
    intraday.proof_grade(rec, mkt2, charts2, BASE + _dt.timedelta(hours=33))
    assert e['status'] == 'open' and e['trail_count'] == 2
    assert e['stop_loss'] == 100.6
    assert e['max_loss_pct'] == -0.6
    # Falls back to the ratcheted stop -> won at +0.6%, not lost.
    charts3 = {'RIDE': chart_from(BASE, [(34, 101.0), (40, 100.6)])}
    mkt3 = {'RIDE': {'price': 100.6, 'high_24h': 101.0, 'low_24h': 100.6}}
    intraday.proof_grade(rec, mkt3, charts3, BASE + _dt.timedelta(hours=40))
    assert e['status'] == 'won'
    assert e['result_pct'] == 0.6
    assert e['paper_pnl'] == 6.0


def test_trail_promotes_stretch_target():
    e = _open_plain()
    e['stretch_target'] = 106.0
    e['stretch_return_pct'] = 6.0
    rec = [e]
    charts = {'RIDE': chart_from(BASE, [(1, 100.5), (4, 101.0), (6, 101.2)])}
    mkt = {'RIDE': {'price': 101.2, 'high_24h': 102.0, 'low_24h': 99.0}}
    intraday.proof_grade(rec, mkt, charts, BASE + _dt.timedelta(hours=6))
    assert e['status'] == 'open'
    assert e['take_profit'] == 106.0
    assert e['expected_return_pct'] == 6.0


# ----------------- Trade Signal Gate v3.0: binding net-return gate
# (Nic 2026-11-04). The gross 2.8% floor stays as a cheap pre-check; the
# net gate (2.8% AFTER fees+slippage) is binding — so the effective vol
# bar moves from ~1.17 to ~1.86 for the thesis (which has no target
# floor). For mover/accum/coil plans the Dec 6 10% minimum target floor
# changes this: any vol clearing the gross floor now clears the net gate
# too, because the target is floored at 10%.

def test_net_gate_rejects_gross_passing_mover():
    # Nic 2026-12-06 correction: vol 1.5 used to give a 3.6% gross
    # target -> ~1.96% net < 2.8% -> no plan. The 10% floor lifts the
    # target to 10% (net ~8.26%), so the net gate now PASSES and a
    # floored plan is emitted.
    plan = intraday.build_mover_plan(100.0, 1.5)
    assert plan is not None
    assert plan['expected_return_pct'] == 10.0
    assert plan['net_return_pct'] >= 2.8


def test_net_gate_rejects_gross_passing_thesis():
    f = {'vol': 3.0, 'price': 100.0, 'chg_1h': 1.5,
         'rsi': 50.0, 'pos_in_range': 0.5}
    assert intraday.build_intraday_thesis('MID', f, 5.0) is None
    # SHORT mirrors: -3.6% gross cover, sub-floor net.
    assert intraday.build_intraday_thesis('MID', f, -5.0) is None


def test_net_gate_rejects_gross_passing_accum():
    # Nic 2026-12-06 correction: vol 1.5 used to give a 3.6% gross
    # target -> ~1.96% net < 2.8% -> no plan. The 10% floor lifts the
    # target to 10%, so the net gate now PASSES and a floored plan is
    # emitted.
    plan = intraday.build_accum_plan(5.17, 1.5, range_high=5.30)
    assert plan is not None
    assert plan['expected_return_pct'] == 10.0
    assert plan['net_return_pct'] >= 2.8


def test_net_gate_passing_plan_carries_labels():
    plan = intraday.build_mover_plan(100.0, 5.0)
    assert plan is not None
    # Immediate entry (trigger == spot): no breakout order needed.
    assert plan['order_type'] == 'IMMEDIATE'
    assert 'limit or market' in plan['order_note']
    assert plan['net_return_pct'] >= 2.8


def test_accum_plan_labels_stop_buy():
    # The accum trigger always sits above spot -> breakout entry ->
    # the card must label stop-buy, never an ordinary limit buy.
    plan = intraday.build_accum_plan(5.17, 5.0, range_high=5.30)
    assert plan is not None
    assert plan['order_type'] == 'STOP_BUY'
    assert 'never an ordinary limit buy' in plan['order_note']
    assert plan['net_return_pct'] >= 2.8


def test_thesis_short_passes_with_high_vol():
    f = {'vol': 6.0, 'price': 100.0, 'chg_1h': -1.5,
         'rsi': 50.0, 'pos_in_range': 0.5}
    th = intraday.build_intraday_thesis('SH', f, -5.0)
    assert th is not None
    assert th['direction'] == 'SHORT'
    assert th['take_profit'] < th['entry'] < th['stop_loss']
    assert th['net_return_pct'] >= 2.8


def test_main_carries_breaker_state_end_to_end(monkeypatch, tmp_path):
    """Gate v3.0 integration: seed prior gate_events with 3 systemic
    failures inside the window -> the published payload stamps
    publishing_disabled; seed them old -> auto-restored."""
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc)
    recent = [{'t': (now - _dt.timedelta(minutes=m)).isoformat(),
               'reason': 'STALE_QUOTE', 'systemic': True}
              for m in (50, 30, 5)]
    with open(os.path.join(str(tmp_path), 'intraday.json'), 'w') as f:
        json.dump({'gate_events': recent, 'proof': {'record': []}}, f)
    out, _ = run_main(monkeypatch, tmp_path, fixture_universe())
    assert out['gate_circuit']['publishing_disabled'] is True
    assert out['gate_circuit']['systemic_60min'] == 3
    # Prior events are carried forward (bounded), not dropped.
    assert len(out['gate_events']) >= 3

    old = [{'t': (now - _dt.timedelta(minutes=m)).isoformat(),
            'reason': 'STALE_QUOTE', 'systemic': True}
           for m in (61, 70, 120)]
    with open(os.path.join(str(tmp_path), 'intraday.json'), 'w') as f:
        json.dump({'gate_events': old, 'proof': {'record': []}}, f)
    out, _ = run_main(monkeypatch, tmp_path, fixture_universe())
    assert out['gate_circuit']['publishing_disabled'] is False
    # 25h-old events are pruned from the carried list.
    assert len(out['gate_events']) < len(old) + 10


# ----------------- Dec 6 2026 correction: 10% minimum target floor +
# plain-English watch_for on every plan (Nic: "correct the math")

def test_min_target_floor_binds_on_low_vol_coil():
    # RITUAL shape: $0.05 coin, hourly vol 2% — old coil target was
    # 2% x 4.0 = 8% ($0.004/coin); new target is max(8%, 10%) = 10%
    # ($0.005/coin, $25 on $250). Stop is 2.0x vol (4%) — widened by
    # the Dec 6 fine-tune so a normal dip does not catch it (the old
    # 1.0x stop sat inside routine noise). Runner is floored at 15%.
    plan = intraday.build_coil_plan(0.05358, 2.0, asset='RITUAL')
    assert plan is not None
    assert plan['expected_return_pct'] == 10.0
    assert plan['max_loss_pct'] == 4.0
    assert plan['take_profit'] == intraday.round_price(0.05358 * 1.10)
    assert plan['stop_loss'] == intraday.round_price(0.05358 * 0.96)
    assert plan['runner_return_pct'] == 15.0
    assert plan['runner_target'] == intraday.round_price(0.05358 * 1.15)
    assert plan['trail_gap_pct'] == 4.0
    assert 'floored at 10% minimum' in plan['plan_basis']


def test_min_target_floor_does_not_bind_above_10pct():
    # COMP shape: $11 coin, hourly vol 5%, strong tape — computed target
    # is above the floor, so the floor changes nothing.
    plan = intraday.build_mover_plan(11.0, 5.0, chg_1h=3.0, chg_24h=20.0,
                                     rsi=55, asset='COMP')
    assert plan is not None
    assert plan['expected_return_pct'] > 10.0
    assert 'floored at 10% minimum' not in plan['plan_basis']


def test_min_target_floor_does_not_fix_below_fee_floor():
    # VOO shape: hourly vol 0.3% — the gross fee floor (vol x 2.4 >= 2.8%)
    # still blocks the plan. The 10% floor does not rescue a coin that
    # cannot clear fees; stocks use a different tier (see stock plans).
    assert intraday.build_mover_plan(665.0, 0.3, asset='VOO') is None
    assert intraday.build_coil_plan(665.0, 0.3, asset='VOO') is None


def test_watch_for_on_all_three_builders():
    coil = intraday.build_coil_plan(0.05358, 2.0, asset='RITUAL')
    mover = intraday.build_mover_plan(11.0, 5.0, chg_1h=3.0, chg_24h=20.0,
                                      rsi=55, asset='COMP')
    accum = intraday.build_accum_plan(5.17, 5.0, range_high=5.30, asset='ACC')
    for plan, asset in ((coil, 'RITUAL'), (mover, 'COMP'), (accum, 'ACC')):
        assert plan is not None
        wf = plan['watch_for']
        assert asset in wf
        # Names the three levels and says what confirms / kills it.
        assert '$' in wf and 'Buy at' in wf and 'sell at' in wf \
            and 'stop at' in wf
        assert 'still strong' in wf and 'is dead' in wf


def test_watch_for_ritual_example_verbatim_shape():
    # Dec 6 fine-tune: the stop is now 2.0x vol ($0.051437, not
    # $0.052508) and the watch_for names the runner — sell half at
    # the target, let the rest run, stop trails up behind it.
    plan = intraday.build_coil_plan(0.05358, 2.0, asset='RITUAL')
    assert plan['watch_for'] == (
        'RITUAL is coiling at $0.05358 — squeezed tight, barely moving, '
        'before it breaks up. Buy at $0.05358, sell at $0.058938, stop at '
        '$0.051437. If it holds above $0.058938 it is still strong; if it '
        'drops below $0.051437 the coil is dead. Sell half at $0.058938, '
        'let the rest run to $0.061617 — the stop trails up behind it, so '
        'a dip doesn\'t catch it on the way up.')


def _thesis_sig(asset, direction='LONG'):
    return {'asset': asset, 'direction': direction,
            'thesis': {'direction': direction, 'entry': 665.0,
                       'take_profit': 669.0, 'stop_loss': 662.0,
                       'expected_return_pct': 0.6, 'max_loss_pct': 0.45,
                       'order_type': 'LIMIT',
                       'order_note': 'Stock shadow — paper only, never a live order',
                       'net_return_pct': 0.5}}


def test_stock_plan_from_thesis_keeps_thesis_target_7day():
    # VOO shape: the stock plan uses the thesis target as computed
    # (0.6% — the 10% floor does NOT apply to stocks) but extends the
    # horizon to a 7-day swing.
    plan = intraday._plan_from_thesis(_thesis_sig('VOO'), 'stock')
    assert plan is not None
    assert plan['take_profit'] == 669.0
    assert plan['expected_return_pct'] == 0.6
    assert plan['horizon'] == '7-day swing'
    assert plan['price_source'] == 'yahoo'
    assert plan['asset_type'] == 'stock'
    assert 'VOO is a stock swing' in plan['watch_for']


def test_stock_plan_from_thesis_rescales_to_daily_vol():
    # CMG Dec 7 shape (Nic 2026-12-07): the thesis levels are
    # hourly-scaled (target +0.77%, stop -0.51%) but the plan is a
    # 7-day swing, so its stop/target are sized from daily vol
    # (2.63%): stop 2.0x daily vol (-5.26%), target 4.0x daily vol
    # (+10.52%). The thesis itself is untouched; only the plan levels
    # widen. The stop now sits below a normal day's move, not inside
    # hourly noise.
    sig = _thesis_sig('CMG')
    sig['thesis'].update({'entry': 39.275, 'take_profit': 39.5759,
                          'stop_loss': 39.0744,
                          'expected_return_pct': 0.77,
                          'max_loss_pct': 0.51})
    sig['daily_vol'] = 2.63
    plan = intraday._plan_from_thesis(sig, 'stock')
    assert plan is not None
    assert abs(plan['take_profit'] - 43.4067) < 0.001
    assert abs(plan['stop_loss'] - 37.2091) < 0.001
    assert plan['expected_return_pct'] == 10.52
    assert plan['max_loss_pct'] == 5.26
    assert plan['daily_vol_pct'] == 2.63
    assert plan['horizon'] == '7-day swing'
    assert 'daily volatility' in plan['plan_basis']
    assert 'Buy at $39.275, sell at $43.4067, stop at $37.2091' \
        in plan['watch_for']


def test_stock_plan_from_thesis_rescales_short_from_daily_vol():
    # SHORT mirrors: stop 2.0x daily vol above, target 4.0x below.
    sig = _thesis_sig('CMG', direction='SHORT')
    sig['thesis'].update({'entry': 39.275, 'take_profit': 38.9741,
                          'stop_loss': 39.4759,
                          'expected_return_pct': 0.77,
                          'max_loss_pct': 0.51})
    sig['daily_vol'] = 2.63
    plan = intraday._plan_from_thesis(sig, 'stock')
    assert plan is not None
    assert abs(plan['take_profit'] - 35.1433) < 0.001
    assert abs(plan['stop_loss'] - 41.3409) < 0.001
    assert plan['expected_return_pct'] == 10.52
    assert plan['max_loss_pct'] == 5.26
    assert 'daily volatility' in plan['plan_basis']


def test_commodity_plan_from_thesis_rescales_to_daily_vol():
    # GC=F Dec 8 shape (Nic 2026-12-08): the thesis levels are
    # hourly-scaled (target +0.6%, stop -0.45%) but the plan is a
    # 7-day swing, so its stop/target are sized from daily vol
    # (2.63%): stop 2.0x daily vol (-5.26%), target 4.0x daily vol
    # (+10.52%). The 10% floor does not bind (10.52% > 10%). The
    # thesis itself is untouched; only the plan levels widen. The stop
    # now sits below a normal day's move, not inside hourly noise —
    # the Dec 7 stock fix, extended to commodities after their first
    # three ledger outcomes all lost on ~0.25% stops.
    sig = _thesis_sig('GC=F')
    sig['daily_vol'] = 2.63
    plan = intraday._plan_from_thesis(sig, 'commodity',
                                      floor_pct=intraday.MIN_TARGET_PCT)
    assert plan is not None
    assert abs(plan['take_profit'] - 734.96) < 0.001
    assert abs(plan['stop_loss'] - 630.02) < 0.001
    assert plan['expected_return_pct'] == 10.52
    assert plan['max_loss_pct'] == 5.26
    assert plan['daily_vol_pct'] == 2.63
    assert plan['horizon'] == '7-day swing'
    assert 'daily volatility' in plan['plan_basis']
    assert 'Buy at $665.00, sell at $734.96, stop at $630.02' \
        in plan['watch_for']


def test_commodity_plan_from_thesis_rescales_short_from_daily_vol():
    # SHORT mirrors: stop 2.0x daily vol above, target 4.0x below.
    sig = _thesis_sig('GC=F', direction='SHORT')
    sig['thesis'].update({'entry': 665.0, 'take_profit': 661.0,
                          'stop_loss': 668.0,
                          'expected_return_pct': 0.6,
                          'max_loss_pct': 0.45})
    sig['daily_vol'] = 2.63
    plan = intraday._plan_from_thesis(sig, 'commodity',
                                      floor_pct=intraday.MIN_TARGET_PCT)
    assert plan is not None
    assert abs(plan['take_profit'] - 595.04) < 0.001
    assert abs(plan['stop_loss'] - 699.98) < 0.001
    assert plan['expected_return_pct'] == 10.52
    assert plan['max_loss_pct'] == 5.26
    assert 'daily volatility' in plan['plan_basis']


def test_commodity_plan_from_thesis_keeps_thesis_levels_without_daily_vol():
    # Backward compatible: a commodity signal without a daily vol
    # keeps its thesis levels plus the 10% floor (the pre-Dec-8
    # behavior) — the rescale only applies when a daily vol is
    # carried. Covered by the floor test below; this pins the
    # no-daily-vol path explicitly.
    plan = intraday._plan_from_thesis(_thesis_sig('GC=F'), 'commodity',
                                      floor_pct=intraday.MIN_TARGET_PCT)
    assert plan is not None
    assert 'daily_vol_pct' not in plan
    assert 'daily volatility' not in plan['plan_basis']


def test_commodity_plan_from_thesis_floors_at_10pct():
    # Gold shape: thesis target 0.6% is floored to 10% for commodities.
    plan = intraday._plan_from_thesis(_thesis_sig('GC=F'), 'commodity',
                                      floor_pct=intraday.MIN_TARGET_PCT)
    assert plan is not None
    assert plan['take_profit'] == intraday.round_price(665.0 * 1.10)
    assert plan['expected_return_pct'] == 10.0
    assert plan['horizon'] == '7-day swing'
    assert plan['asset_type'] == 'commodity'
    assert 'GC=F is a commodity swing' in plan['watch_for']


def test_commodity_feed_universe_and_thesis():
    import commodity_feed
    assert set(commodity_feed.COMMODITY_UNIVERSE) == {
        'GC=F', 'SI=F', 'CL=F', 'BZ=F', 'NG=F', 'HG=F', 'PL=F', 'ZW=F', 'ZC=F'}
    f = {'vol': 0.5, 'price': 3780.5, 'chg_1h': 0.8, 'rsi': 55.0,
         'pos_in_range': 0.6}
    t = commodity_feed.build_commodity_thesis('GC=F', f, 3.0)
    assert t is not None
    assert t['expected_return_pct'] == 10.0  # floored from 0.6%
    assert t['horizon'] == '7-day swing'
    assert t['target_floored'] is True


# ------------------------------------------------------- fetch_json retry
# 2026-12-11 review: a first-429 returned None with no retry, silently
# emptying the shadow tail (Dec 10) under CoinGecko free-tier throttling.

class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return json.dumps(self._payload).encode()


def _http_error(code, headers=None):
    import email.message
    import urllib.error
    hdrs = email.message.Message()
    for k, v in (headers or {}).items():
        hdrs[k] = v
    return urllib.error.HTTPError('https://example.test/x', code,
                                  'err', hdrs, None)


def test_fetch_json_retries_429_then_succeeds():
    calls, sleeps = [], []

    def opener(req, timeout=None):
        calls.append(1)
        if len(calls) < 3:
            raise _http_error(429)
        return _FakeResponse({'ok': True})

    out = intraday.fetch_json('https://example.test/x', _opener=opener,
                              _sleep=sleeps.append)
    assert out == {'ok': True}
    assert len(calls) == 3
    assert sleeps == [2.0, 6.0]


def test_fetch_json_honors_retry_after_capped():
    calls, sleeps = [], []

    def opener(req, timeout=None):
        calls.append(1)
        if len(calls) == 1:
            raise _http_error(503, {'Retry-After': '5'})
        return _FakeResponse([1, 2])

    out = intraday.fetch_json('https://example.test/x', _opener=opener,
                              _sleep=sleeps.append)
    assert out == [1, 2]
    assert sleeps == [5.0]
    # Absurd Retry-After falls back to the bounded backoff.
    assert intraday._retry_delay(429, {'Retry-After': '3600'}, 0) == 2.0


def test_fetch_json_no_retry_on_404_or_persistent_429():
    calls = []

    def opener_404(req, timeout=None):
        calls.append(1)
        raise _http_error(404)

    assert intraday.fetch_json('https://example.test/x',
                               _opener=opener_404,
                               _sleep=lambda s: None) is None
    assert len(calls) == 1

    calls.clear()

    def opener_429(req, timeout=None):
        calls.append(1)
        raise _http_error(429)

    assert intraday.fetch_json('https://example.test/x',
                               _opener=opener_429,
                               _sleep=lambda s: None) is None
    assert len(calls) == 3  # initial + 2 retries, then fail-open None


def test_stage_timer_records_stage_split():
    # 2026-12-19: remote intraday runs take ~47 min against an hourly
    # cron; run_diag must show where the time goes (diagnostic only).
    ticks = iter([100.0, 130.04, 190.0, 195.55])
    timer = intraday._StageTimer(_clock=lambda: next(ticks))
    timer.mark('markets_pull')
    timer.mark('proof_book')
    summary = timer.summary()
    assert summary['stage_seconds'] == {'markets_pull': 30.0,
                                        'proof_book': 60.0}
    assert summary['total_seconds'] == 95.6


def test_fetch_stats_count_throttles_and_failures():
    # 2026-12-24: run_diag fetch telemetry must prove (or refute) that
    # 429 retry sleep is the Actions runtime bottleneck — counts only,
    # fetch behavior unchanged.
    intraday._fetch_stats_reset()
    calls = []

    def opener(req, timeout=None):
        calls.append(1)
        if len(calls) < 3:
            raise _http_error(429)
        return _FakeResponse({'ok': True})

    assert intraday.fetch_json('https://api.coingecko.com/x',
                               _opener=opener,
                               _sleep=lambda s: None) == {'ok': True}

    def opener_404(req, timeout=None):
        raise _http_error(404)

    assert intraday.fetch_json('https://api.coingecko.com/y',
                               _opener=opener_404,
                               _sleep=lambda s: None) is None
    snap = intraday._fetch_stats_snapshot()
    assert snap == {'api.coingecko.com': {
        'calls': 2, 'attempts': 4, 'throttled': 2,
        'retry_sleep_s': 8.0, 'failed': 1}}
    intraday._fetch_stats_reset()
    assert intraday._fetch_stats_snapshot() == {}
