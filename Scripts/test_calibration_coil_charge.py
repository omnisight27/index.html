"""Calibration buckets + Coil Charge (Nic 2026-12-12).

Run: python3 -m pytest Scripts/test_calibration_coil_charge.py
"""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intraday  # noqa: E402

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def _rec(conf=None, band='na', status='won'):
    e = {'kind': 'signal', 'band': band, 'status': status,
         'paper_pnl': 10.0}
    if conf is not None:
        e['confidence'] = conf
    return e


def test_calibration_exact_buckets_and_gap():
    rec = ([_rec(65, status='won')] * 13
           + [_rec(65, status='lost')] * 7
           + [_rec(95, status='won')] * 9
           + [_rec(95, status='lost')]
           + [_rec(85, status='expired')] * 5)
    cal = intraday.proof_calibration(rec)
    by = {b['bucket']: b for b in cal['buckets']}
    assert by['60-69']['actual_win_rate'] == 65.0
    assert by['60-69']['gap_pts'] == 0.0
    assert by['60-69']['too_few'] is True  # 20 decisive < 30
    assert by['90+']['actual_win_rate'] == 90.0
    assert by['80-89']['expired'] == 5
    assert by['80-89']['actual_win_rate'] is None
    assert 'too few' in cal['line']


def test_calibration_legacy_band_and_cumulative():
    rec = [_rec(band='70s', status='won')] * 15 \
        + [_rec(band='70s', status='lost')] * 15
    cum = {'signal|LONG|80+|risk_off': {
        'graded': 40, 'wins': 20, 'losses': 20, 'expired': 0,
        'paper_pnl_total': 0.0}}
    cal = intraday.proof_calibration(rec, cum)
    by = {b['bucket']: b for b in cal['buckets']}
    assert by['70-79']['actual_win_rate'] == 50.0
    assert by['70-79']['too_few'] is False
    # Legacy 80+ never split into 80-89 / 90+.
    assert by['80+ (legacy, unsplit)']['decisive'] == 40
    assert by['80-89']['decisive'] == 0
    assert 'Calibration:' in cal['line']


def test_calibration_in_proof_stats():
    st = intraday.proof_stats([_rec(72)])
    assert 'calibration' in st
    assert st['calibration']['buckets']


def _chop(n, base=100.0, amp=0.4):
    return [base + (amp if i % 2 else -amp) for i in range(n)]


def test_coil_charge_loaded_vs_insufficient():
    wide = [100.0 + (10 if i % 2 else -10) for i in range(96)]
    spark = wide + _chop(72)
    charge = intraday.coil_charge(spark)
    assert charge is not None
    assert 0 <= charge['score'] <= 100
    assert charge['duration_h'] >= 1
    assert charge['parts']['volume_dryup'] is None  # never guessed
    assert 'Coil charge' in charge['line']
    assert intraday.coil_charge([100.0] * 10) is None
    assert intraday.coil_charge(None) is None


def test_coil_charge_volume_dryup():
    spark = [100.0 + (10 if i % 2 else -10) for i in range(96)] \
        + _chop(72)
    vols = [100.0] * 24 + [50.0] * 24
    charge = intraday.coil_charge(spark, volumes=vols)
    assert charge['parts']['volume_dryup'] == 1.0


def test_candidate_stores_confidence_and_charge_sealed():
    plan = {'entry': 100.0, 'take_profit': 110.0, 'stop_loss': 96.0}
    cand = intraday._proof_candidate(
        'signal', 'BTC', 'Bitcoin', 'LONG', plan, NOW, 2,
        tags={'band': '70s', 'regime': 'risk_off'},
        gate_src={'confidence': 74})
    assert cand['confidence'] == 74
    assert cand['seal']['fields']['confidence'] == 74
    assert intraday.proof_verify_entry(cand) == 'verified'
    cand['seal']['fields']['confidence'] = 99
    assert intraday.proof_verify_entry(cand) == 'mismatch'


def test_coil_charge_shadow_candidates():
    coils = [{'asset': 'FET', 'name': 'Fetch', 'price': 0.08,
              'tradable': ['coinbase'], 'balance_score': 0.8,
              'coil_charge': {'score': 82, 'label': 'fully loaded'}}]
    cands = intraday.proof_coil_charge_candidates(
        coils, {}, NOW, 'risk_off')
    assert len(cands) == 2  # 24h + 7d
    assert {c['horizon'] for c in cands} == {'24h', '7d'}
    assert all(c['kind'] == 'coil_charge' for c in cands)
    assert all(c['band'] == 'charge75+' for c in cands)
    assert all(c['seal']['fields']['coil_charge'] == 82
               for c in cands)
    assert all(intraday.proof_verify_entry(c) == 'verified'
               for c in cands)
    # No charge -> no candidate, never invented.
    assert intraday.proof_coil_charge_candidates(
        [{'asset': 'X', 'price': 1.0}], {}, NOW, 'risk_off') == []
