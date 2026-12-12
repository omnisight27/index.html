#!/usr/bin/env python3
"""Brain layer tests: coil-first buy, mover never buy, calibration
shrinkage, sealing/grading, shadow-only, futures stale watch."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import brain

NOW = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)

COIL = {'asset': 'STRK', 'name': 'Starknet', 'price': 0.038,
        'chg_1h': 0.25, 'chg_24h': -4.5, 'balance_score': 0.817,
        'coiled': True, 'tradable': ['coinbase'],
        'plan': {'entry': 0.038, 'trigger_price': 0.038,
                 'take_profit': 0.0418, 'stop_loss': 0.0366,
                 'runner_target': 0.0437, 'exit_by': '23:48 UTC',
                 'order_type': 'IMMEDIATE'}}
MOVER = {'asset': 'PONS', 'price': 0.1494, 'chg_1h': 7.3,
         'chg_24h': 33.0, 'balance_score': 0.425, 'coiled': False,
         'tradable': ['coinbase'],
         'plan': {'entry': 0.1564, 'take_profit': 0.172,
                  'stop_loss': 0.1537, 'order_type': 'IMMEDIATE'}}

INTRA = {'coils': [COIL], 'movers': [MOVER], 'accum': [], 'watch': [],
         'longs': [], 'shorts': [], 'stock_longs': [], 'stock_shorts': [],
         'commodity_longs': [], 'commodity_shorts': [],
         'psych': {'fear_greed_crypto': 7, 'scare_score': 2,
                   'stages': {'panic': True, 'accumulation': True},
                   'vix': 23.25, 'put_call_equity': 0.58},
         'hyperliquid': {'STRK': {'funding_ann_pct': -72.9,
                                  'oi_vs_day_volume': 1.65}},
         'finra_short_volume': {'rows': {}},
         'proof': {'record': [
             {'asset': 'STRK', 'status': 'won', 'paper_pnl': 100.0},
             {'asset': 'STRK', 'status': 'won', 'paper_pnl': 80.0},
             {'asset': 'STRK', 'status': 'lost', 'paper_pnl': -35.0}],
             'stats': {'calibration': {'buckets': [
                 {'bucket': '60-69', 'actual_win_rate': 45.5,
                  'decisive': 11}]}}}}
LATEST = {'longs': [], 'shorts': [], 'fear_greed': 7,
          'regime_label': 'Conditions favor caution',
          'protect_call': 'PROTECT 86%', 'calibration': []}
DAILY = {'date': '2026-12-12', 'lanes': [
    {'lane': 'crypto_coils', 'decision': 'buy_lane', 'win_pct': 67.8,
     'decisive': 59, 'paper_usd': 1141.73},
    {'lane': 'crypto_movers', 'decision': 'kill', 'win_pct': 29.0,
     'decisive': 238, 'paper_usd': -792.97},
    {'lane': 'futures', 'decision': 'shadow', 'win_pct': None,
     'decisive': 0, 'paper_usd': 0.0}]}
FUTURES = {'futures': [
    {'asset': 'NQ', 'name': 'Nasdaq', 'last': 26322.5, 'bias': 'LONG',
     'balance_score': 0.76, 'coiled': False, 'stale_market_closed': True,
     'chg_24h_pct': 1.08,
     'plan': {'entry_trigger': 26483.0, 'target': 26609.64,
              'stop': 26419.68}}]}


def build(prev=None, intra=None):
    return brain.build(intra or INTRA, LATEST, FUTURES, DAILY,
                       {'AAPL': {'data': {'score': -0.25, 'tags': ['selling']}}},
                       prev or {}, now=NOW)


def test_coil_buy_shadow_only():
    r = build()
    strk = next(c for c in r['calls'] if c['asset'] == 'STRK')
    assert strk['call'] == 'buy', strk
    assert strk['shadow_only'] is True and strk['alert'] is False
    assert strk['components']['coil'] > 14
    assert strk['components']['psychology'] == 10.0
    assert strk['components']['positioning'] == 8.0
    assert 'accumulation' in strk['reason_plain']


def test_mover_never_buy_pons():
    r = build()
    pons = next(c for c in r['calls'] if c['asset'] == 'PONS')
    assert pons['call'] == 'watch', pons
    assert pons['components']['momentum_chase'] < 0
    assert pons['components']['daily_learn_lane'] == -10.0


def test_calibration_shrinks_toward_reality():
    # raw 65, lane 29, bucket 45.5 -> well under raw
    assert brain.calibrate(65, 29.0, 45.5) < 55
    # raw 65, lane 67.8, no bucket -> stays near raw, never inflates much
    assert 60 < brain.calibrate(65, 67.8, None) < 68
    r = build()
    for c in r['calls']:
        assert c['confidence_calibrated'] <= 90


def test_futures_stale_watch():
    r = build()
    nq = next(c for c in r['calls'] if c['asset'] == 'NQ')
    assert nq['call'] == 'watch'
    assert 'closed' in nq['reason_plain']


def test_seal_and_grade():
    r = build()
    assert r['shadow_record']
    for e in r['shadow_record']:
        assert brain.verify_entry(e) == 'verified'
    # tamper detection
    bad = dict(r['shadow_record'][0])
    bad['entry'] = 999
    # seal fields unchanged -> still verifies snapshot; alter fields:
    bad2 = {'seal': {'hash': r['shadow_record'][0]['seal']['hash'],
                     'fields': dict(r['shadow_record'][0]['seal']['fields'],
                                    entry=999)}}
    assert brain.verify_entry(bad2) == 'mismatch'
    # grade STRK buy at target -> won; PONS watch expires after 24h
    later = NOW + timedelta(hours=25)
    intra2 = dict(INTRA)
    intra2['coils'] = [dict(COIL, price=0.042)]
    intra2['movers'] = [dict(MOVER, price=0.14)]
    r2 = brain.build(intra2, LATEST, FUTURES, DAILY, {}, r, now=later)
    strk = [e for e in r2['shadow_record']
            if e['asset'] == 'STRK' and e['status'] != 'open']
    assert strk and strk[0]['status'] == 'won', r2['shadow_record']
    assert r2['shadow_stats']['seal_mismatch'] == 0
    assert r2['shadow_stats']['promotable'] is False


def test_sell_needs_levels_and_score():
    short = {'asset': 'KITE', 'price': 0.076, 'chg_24h': -35.0,
             'balance_score': 0.8, 'coiled': True, 'confidence': 59,
             'thesis': {'direction': 'SHORT', 'entry': 0.076,
                        'take_profit': 0.054, 'stop_loss': 0.086}}
    latest = dict(LATEST, shorts=[short])
    r = brain.build(INTRA, latest, {'futures': []}, DAILY, {}, {}, now=NOW)
    kite = next(c for c in r['calls'] if c['asset'] == 'KITE')
    assert kite['call'] in ('sell', 'watch')
    assert kite['alert'] is False and kite['shadow_only'] is True
    if kite['call'] == 'sell':
        assert kite['score'] <= brain.SELL_SCORE_MAX


def test_missing_data_never_confirms():
    pts, note = brain.psych_component({}, {}, 1)
    assert pts == 0.0 and 'missing' in note
    pts, note = brain.insider_component('ZZZ', {}, 1)
    assert pts == 0.0



def test_buy_card_exact_playbook_labels():
    r = build()
    strk = next(c for c in r['calls'] if c['asset'] == 'STRK')
    card = strk['card_plain']
    for label in ('Buy at $0.038', 'Stop $0.0366', 'Bank half at $0.0418',
                  'Runner to $0.0437', 'Trail stop:', 'Out by ',
                  'Amount:'):
        assert label in card, (label, card)
    assert 'move stop to $0.038 (breakeven)' in card
    assert 'capped $250' in card  # caution/PROTECT
    assert '6:48 PM ET' in card  # 23:48 UTC in December
    assert strk['levels']['runner_target'] == 0.0437
    assert strk['levels']['trail_schedule']
    assert card in r['summary_plain']
    # watch calls carry no buy/sell card
    pons = next(c for c in r['calls'] if c['asset'] == 'PONS')
    assert pons['card_plain'] is None


def test_sell_card_mirror_and_derived_runner():
    card, lv = brain.build_card(
        'KITE', 'sell', -1, {}, {'entry': 0.076, 'target': 0.054,
                                 'stop': 0.086}, 'swing_short',
        LATEST, NOW)
    for label in ('Sell at $0.076', 'Stop $0.086',
                  'Bank half at $0.054', 'Runner to $0.043',
                  'Trail stop:', 'Out by ', 'Amount:'):
        assert label in card, (label, card)
    assert lv['runner_derived'] is True
    assert '24h brain horizon' in card

if __name__ == '__main__':
    for name, fn in sorted(globals().items()):
        if name.startswith('test_'):
            fn()
            print('ok', name)
    print('all brain tests passed')
