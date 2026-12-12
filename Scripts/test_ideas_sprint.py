"""Competitor-ideas sprint: proof marks, coil board, route room,
benchmark grading, onboarding model. Display/shadow only."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
import ideas_sprint as ix

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def row(i, status='won', pnl=30.0, pct=3.0, direction='LONG'):
    return {'id': f'c{i}', 'asset': 'AAA', 'kind': 'setup',
            'direction': direction, 'status': status,
            'result_pct': pct, 'paper_pnl': pnl,
            'ts_open': (T0 + timedelta(days=i)).isoformat(),
            'ts_closed': (T0 + timedelta(days=i, hours=6)).isoformat()}


def test_proof_marks_from_graded_only():
    rows = [row(i) for i in range(12)] + [row(99, 'lost', -20, -2)]
    pm = ix.proof_marks(rows)
    ids = [m['mark_id'] for m in pm['earned']]
    assert 'first_graded_win' in ids and '10_graded_wins' in ids
    assert pm['counts'] == {'graded': 13, 'wins': 12, 'losses': 1,
                            'expired': 0}
    cert = pm['earned'][0]
    assert cert['fingerprint'] and 'losses included' in cert['share_text']
    assert pm['next'][0]['progress'] == '12/25 wins'
    assert ix.proof_marks([])['earned'] == []


def test_coil_charge_board_sorted_display_only():
    intra = {'coils': [
        {'asset': 'LOW', 'price': 1, 'balance_score': 0.8,
         'coil_charge': {'score': 20, 'label': 'early coil', 'line': 'x'}},
        {'asset': 'HI', 'price': 2, 'balance_score': 0.9,
         'coil_charge': {'score': 80, 'label': 'fully loaded', 'line': 'y'}},
        {'asset': 'NONE', 'price': 3, 'coil_charge': None}]}
    board = ix.coil_charge_board(intra)
    assert [c['asset'] for c in board['coils']] == ['HI', 'LOW']
    assert board['display_only'] is True
    assert 'volume' in board['coils'][0]['what_moves_it_next']


def test_route_room_math_and_shortfall():
    r = ix.route_room(3200, [{'label': 'Mortgage', 'amount': 1707.77},
                             {'label': 'Minimums', 'amount': 145}],
                      {'floor': 500})
    assert r['clear_today'] == 847.23 and r['shortfall'] == 0
    bad = ix.route_room(100, [{'label': 'Rent', 'amount': 900}], {})
    assert bad['clear_today'] == 0 and bad['shortfall'] == 800
    assert ix.SAMPLE_HOUSEHOLD['sample_only'] is True


def test_benchmark_grading_excess_and_too_few():
    # BTC flat at 100 then 110: +10% over window; call +3% -> excess -7.
    series = [(int(T0.timestamp()), 100.0),
              (int((T0 + timedelta(days=2)).timestamp()), 110.0)]
    rows = [row(1, pct=3.0), row(1, pct=3.0, direction='SHORT')]
    rows[1]['id'] = 'c2'
    g = ix.benchmark_grading(rows, {'BTC': series})['benchmarks']['BTC']
    assert g['decisive_graded'] == 2 and g['beat_benchmark'] == 1
    assert 'too few' in g['verdict']
    empty = ix.benchmark_grading(rows, {'SPY': []})['benchmarks']['SPY']
    assert empty['decisive_graded'] == 0 and empty['beat_pct'] is None


def test_onboarding_progressive_never_blocks():
    s0 = ix.onboarding_state({})
    assert s0['stage'] == 'sample' and s0['accuracy_pct'] == 0
    assert s0['never_blocks'] is True and s0['next_field'] == 'income_monthly'
    s1 = ix.onboarding_state({'income_monthly': 6000,
                              'bills_due_dates': {'mortgage': 15},
                              'card_balances': [1000], 'floors': {'ef': 80000}})
    assert s1['stage'] == 'manual' and s1['accuracy_pct'] == 75
    s2 = ix.onboarding_state({'bank_connected': True})
    assert s2['stage'] == 'connected'


def test_build_shape_no_alert_surface():
    intra = {'proof': {'record': [row(1)], 'psych_record': [],
                       'stock_record': [], 'commodity_record': []},
             'coils': []}
    out = ix.build(intra, series_by_symbol={'BTC': [], 'SPY': []})
    assert set(out) >= {'proof_marks', 'coil_charge_board',
                        'route_room_sample', 'benchmark_grading',
                        'onboarding_model', 'guardrail'}
    assert 'Display/shadow only' in out['guardrail']
