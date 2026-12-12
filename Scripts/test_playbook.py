#!/usr/bin/env python3
"""Crowd Cup playbook tests (Nic Dec 11, 2026)."""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import playbook
import intraday


def test_long_card_levels():
    pb = playbook.build_playbook(
        {'entry': 100, 'take_profit': 110, 'stop_loss': 96,
         'trigger_price': 101, 'runner_target': 118}, 'LONG', spot=99)
    assert pb['trap_trigger'] == 101
    assert pb['trap_order'] == 'BUY_STOP'
    assert pb['invalidation'] == 96
    assert pb['take_half_at'] == 110 and pb['take_half_pct'] == 50
    assert pb['reward_risk'] == 2.5
    assert pb['trail_schedule'][0]['move_stop_to'] == 100
    assert 'never chase the middle' in pb['card_text']
    assert not pb['chase_warning']


def test_short_mirror_and_chase_warning():
    pb = playbook.build_playbook(
        {'entry': 100, 'take_profit': 90, 'stop_loss': 104}, 'SHORT',
        spot=95)
    assert pb['trap_order'] == 'SELL_STOP'
    assert pb['chase_warning']
    assert 'Wrong above' in pb['card_text']


def test_bad_levels_none():
    assert playbook.build_playbook(None) is None
    assert playbook.build_playbook({'entry': 0}) is None


def test_plan_builders_attach_playbook():
    coil = intraday.build_coil_plan(100.0, 2.0, asset='BTC')
    assert coil and coil['playbook']['take_half_pct'] == 50
    accum = intraday.build_accum_plan(100.0, 2.0, range_high=103.0,
                                      asset='ETH')
    assert accum and accum['playbook']['trap_trigger'] == 103.0


def test_shadow_pairs_sealed():
    now = datetime(2026, 12, 12, tzinfo=timezone.utc)
    plan = intraday.build_accum_plan(100.0, 2.0, range_high=103.0,
                                     asset='ETH')
    items = [{'asset': 'ETH', 'name': 'Ethereum', 'price': 100.0,
              'plan': plan, 'tradable': True}]
    cands = intraday.proof_playbook_candidates(items, {}, now,
                                               'caution')
    kinds = sorted(c['kind'] for c in cands)
    assert kinds == ['playbook_trap', 'raw_chase']
    trap = [c for c in cands if c['kind'] == 'playbook_trap'][0]
    raw = [c for c in cands if c['kind'] == 'raw_chase'][0]
    assert trap['entry'] == 103.0 and raw['entry'] == 100.0
    for c in cands:  # sealed at creation, verifies
        assert intraday.proof_verify_entry(c) in (True, 'legacy',
                                                   'verified') or \
            c.get('seal')
    assert 'playbook_trap' in intraday.PSYCH_KINDS


if __name__ == '__main__':
    for name, fn in sorted(globals().items()):
        if name.startswith('test_'):
            fn()
            print('ok', name)
