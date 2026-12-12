"""Coil-first gate tests (Dec 12 2026 rebuild)."""
import coil_gate as cg

COIL = {'asset': 'STRK', 'price': 0.038, 'coiled': True,
        'balance_score': 0.817, 'tradable': ['coinbase'],
        'plan': {'entry': 0.038, 'take_profit': 0.0418,
                 'stop_loss': 0.036605, 'order_type': 'IMMEDIATE',
                 'playbook': {'trap_trigger': 0.038}}}


def test_coil_trap_alerts():
    v = cg.evaluate(COIL, 'coil')
    assert v['alert'] is True and v['shadow_only'] is False


def test_mover_and_signal_never_alert_even_coiled():
    for src in ('mover', 'signal', 'futures'):
        v = cg.evaluate(COIL, src)
        assert v['alert'] is False and v['shadow_only'] is True, src


def test_no_coil_shadow_only_all_classes():
    c = {**COIL, 'coiled': False, 'balance_score': 0.42}
    for src in ('coil', 'accum', 'swing', 'stock', 'commodity'):
        assert cg.evaluate(c, src)['alert'] is False, src


def test_balance_threshold_and_coil_plan_count():
    c = {**COIL, 'coiled': False, 'balance_score': 0.70}
    assert cg.evaluate(c, 'stock')['alert'] is True
    c = {**COIL, 'coiled': False, 'balance_score': 0.1,
         'coil_plan': COIL['plan']}
    assert cg.evaluate(c, 'commodity')['alert'] is True


def test_fresh_price_kills_fakeout_and_chase():
    assert cg.evaluate(COIL, 'coil', live=0.036)['alert'] is False
    assert cg.evaluate(COIL, 'coil', live=0.040)['alert'] is False  # chased
    assert cg.evaluate({**COIL, 'price': None}, 'coil')['alert'] is False


def test_trap_trigger_may_wait_below_entry():
    c = {**COIL, 'price': 0.037,
         'plan': {**COIL['plan'], 'entry': 0.039,
                  'order_type': 'STOP_BUY', 'trigger_price': 0.039}}
    assert cg.evaluate(c, 'accum')['alert'] is True


def test_bad_levels_and_news_never_alert():
    c = {**COIL, 'plan': {'entry': 1, 'take_profit': 0.9, 'stop_loss': 0.8}}
    assert cg.evaluate(c, 'coil')['alert'] is False
    assert cg.evaluate({**COIL, 'news_flag': True}, 'coil')['alert'] is False


def test_futures_plan_aliases_normalize():
    c = {'asset': 'ES', 'last': 7100, 'coiled': True,
         'plan': {'entry_trigger': 7116.75, 'target': 7144.33,
                  'stop': 7102.96}}
    # Levels parse, but futures source stays shadow until promoted.
    assert cg.levels_ok(cg.plan_of(c)) is True
    assert cg.evaluate(c, 'futures')['alert'] is False


def test_coil_timing_break_fakeout_still():
    day = 86400000
    br = cg.grade_coil_timing(100, 110, 95,
                              [(0, 100), (day, 102), (2 * day, 111)])
    assert br['outcome'] == 'break' and br['days_to_break'] == 2.0
    assert br['direction_hold'] is True
    fo = cg.grade_coil_timing(100, 110, 95, [(0, 100), (day, 94)])
    assert fo['outcome'] == 'fake_out' and fo['fake_out'] is True
    st = cg.grade_coil_timing(100, 110, 95,
                              [(0, 100), (7 * day, 101)])
    assert st['outcome'] == 'still_coiled' and st['direction_hold'] is True


def test_calibration_report_coil_vs_mover():
    rec = ([{'kind': 'setup', 'status': 'won', 'paper_pnl': 100}] * 40 +
           [{'kind': 'setup', 'status': 'lost', 'paper_pnl': -50}] * 20 +
           [{'kind': 'setup', 'status': 'expired', 'paper_pnl': 0}] * 10 +
           [{'kind': 'mover', 'status': 'won', 'paper_pnl': 100}] * 29 +
           [{'kind': 'mover', 'status': 'lost', 'paper_pnl': -50}] * 71 +
           [{'kind': 'signal', 'status': 'lost', 'paper_pnl': -50}] * 5)
    psych = [{'kind': 'coil_charge', 'status': 'won',
              'coil_timing': {'days_to_break': 2.0,
                              'direction_hold': True}}]
    r = cg.calibration_report(rec, {}, psych)
    assert r['coil_setup']['win_rate'] == 66.7
    assert r['mover']['win_rate'] == 29.0
    assert r['coil_timing']['avg_days_to_break'] == 2.0
    assert 'Coil/setup 66.7%' in r['line']


def test_js_mirror_present():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    for name in ('picks.js', 'ticker-tape.js'):
        src = (root / name).read_text()
        assert 'coilGateOk' in src, name
        assert "source === 'mover'" in src, name
    assert 'coil_gate' in (root / 'live-alerts.js').read_text()
