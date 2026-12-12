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
