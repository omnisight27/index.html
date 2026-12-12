"""Mover gate tests — PONS Dec 12 2026 is the regression case:
entry .1564, stop .153707, live .1494 must NOT alert."""
import mover_gate as mg

PONS = {'asset': 'PONS', 'price': 0.156832, 'chg_1h': 7.29,
        'chg_24h': 33.05, 'coiled': False, 'balance_score': 0.425,
        'tradable': ['coinbase', 'cryptocom'],
        'plan': {'entry': 0.1564, 'take_profit': 0.17204,
                 'stop_loss': 0.153707}}


def test_pons_live_below_stop_never_alerts():
    v = mg.evaluate_mover(PONS, live_price=0.1494)
    assert v['alert'] is False
    assert v['fake_out'] is True and v['shadow_only'] is True
    assert v['would_be_buy'] is True  # old gate passed it — that's the bug


def test_pons_no_coil_is_shadow_only_even_at_entry():
    v = mg.evaluate_mover(PONS, live_price=0.1564)
    assert v['alert'] is False and v['shadow_only'] is True
    assert v['fake_out'] is False and v['coil_trap'] is False


def test_fresh_within_2pct_below_entry_passes_recheck():
    ok, _ = mg.fresh_price_ok(PONS['plan'], 0.1564 * 0.985)
    assert ok is True
    ok, _ = mg.fresh_price_ok(PONS['plan'], 0.1564 * 0.97)
    assert ok is False  # >2% below entry (and below stop here)


def test_missing_live_price_fails_closed():
    ok, _ = mg.fresh_price_ok(PONS['plan'], None)
    assert ok is False
    v = mg.evaluate_mover({**PONS, 'price': None, 'coiled': True})
    assert v['alert'] is False and v['fake_out'] is True


def test_coiled_fresh_mover_still_shadow_only():
    # Coil-first rebuild: movers never BUY, even coiled+fresh.
    m = {**PONS, 'coiled': True, 'balance_score': 0.8}
    v = mg.evaluate_mover(m, live_price=0.157)
    assert v['alert'] is False and v['shadow_only'] is True


def test_balance_threshold_and_coil_plan_count_as_context():
    assert mg.coil_trap_context({'balance_score': 0.70}) is True
    assert mg.coil_trap_context({'balance_score': 0.69}) is False
    assert mg.coil_trap_context({'coil_plan': {'entry': 1}}) is True
    assert mg.coil_trap_context({}) is False


def test_old_gate_still_required():
    m = {**PONS, 'coiled': True, 'chg_24h': 10}
    v = mg.evaluate_mover(m, live_price=0.157)
    assert v['alert'] is False and v['would_be_buy'] is False


def test_js_mirror_present_in_picks_and_tape():
    # The alert surfaces must carry the same gate, not just Python.
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    for name in ('picks.js', 'ticker-tape.js'):
        src = (root / name).read_text()
        assert 'moverGateOk' in src, name
        assert '0.98' in src and 'balance_score' in src, name


RETEST = {'asset': 'XYZ', 'price': 100.0, 'live_price': 100.0,
          'high_24h': 110.0, 'chg_1h': -2.0, 'chg_24h': 20.0,
          'coiled': False, 'balance_score': 0.4,
          'tradable': ['coinbase'],
          'plan': {'entry': 100.0, 'take_profit': 110.0,
                   'stop_loss': 98.0}}


def test_pullback_retest_holds_edge_is_shadow_candidate():
    v = mg.evaluate_mover(RETEST)
    assert v['alert'] is False and v['shadow_only'] is True
    assert v['retest_candidate'] is True and v['stage'] == 'retest_candidate'
    rp = v['retest_plan']
    assert rp['stop_loss'] < rp['entry'] < rp['take_profit']
    assert rp['support'] == 100.0 and rp['reward_risk'] >= 1.5
    # Pullback hour down: old would-be-buy false, universe true.
    assert v['would_be_buy'] is False and v['in_universe'] is True


def test_extended_mover_is_chase_not_retest():
    v = mg.evaluate_mover({**RETEST, 'live_price': 109.0, 'price': 109.0,
                           'chg_1h': 3.0})
    assert v['retest_candidate'] is False and v['stage'] == 'chase'
    assert v['alert'] is False


def test_broken_support_is_fakeout():
    v = mg.evaluate_mover({**RETEST, 'live_price': 97.0, 'price': 97.0})
    assert v['retest_candidate'] is False and v['fake_out'] is True
    assert v['alert'] is False


def test_no_fresh_price_no_retest():
    v = mg.evaluate_mover({**RETEST, 'live_price': None, 'price': None})
    assert v['retest_candidate'] is False and v['alert'] is False


def test_explicit_coil_edge_wins_as_support():
    m = {**RETEST, 'coil_edge': 99.0, 'live_price': 99.5, 'price': 99.5}
    v = mg.evaluate_mover(m)
    assert v['support'] == 99.0 and v['retest_candidate'] is True


def test_grade_levels_first_touch_and_expire():
    assert mg.grade_levels(100, 110, 98, [101, 110])[0] == 'won'
    assert mg.grade_levels(100, 110, 98, [99, 97.9])[0] == 'lost'
    assert mg.grade_levels(100, 110, 98, [101]) == (None, None)
    st, res = mg.grade_levels(100, 110, 98, [101], window_over=True)
    assert st == 'expired' and res < 0  # drift does not cover costs


def test_calibration_retest_vs_chase():
    rec = ([{'kind': 'mover_retest', 'status': 'won', 'paper_pnl': 50}] * 20
           + [{'kind': 'mover_retest', 'status': 'lost', 'paper_pnl': -30}] * 10
           + [{'kind': 'mover_chase', 'status': 'won', 'paper_pnl': 50}] * 9
           + [{'kind': 'mover_shadow', 'status': 'lost', 'paper_pnl': -30}] * 21
           + [{'kind': 'mover_fakeout', 'status': 'lost', 'paper_pnl': -44.8}])
    c = mg.calibration_report(rec)
    assert c['retest']['win_rate'] == 66.7
    assert c['chase']['win_rate'] == 30.0  # legacy shadow counts as chase
    assert c['fakeout']['graded'] == 1 and c['promotable'] is True
    assert 'Shadow-only' not in c['line']
