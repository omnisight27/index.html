#!/usr/bin/env python3
"""Tamper-evident Proof Book seal (Nic 2026-12-12).

Every new call is SHA-256 sealed at creation, before its outcome is
known; pre-seal entries are backfilled once as legacy. What this
locks in:

1. _proof_candidate seals every new entry (all ledgers flow through
   it) with legacy=False and sealed_at == ts_open.
2. proof_verify_entry recomputes from the sealed snapshot: intact
   entries verify, a one-digit edit to the snapshot mismatches, a
   missing seal reads 'unsealed'.
3. Grading may trail stop_loss/take_profit on the live entry — the
   seal snapshot still verifies (the call AS MADE is what is sealed).
4. Legacy backfill seals unsealed entries once, labeled legacy, and
   never re-seals an existing seal.
5. Canonical form is stable and price-scale exact (tiny BONK-scale
   prices and BTC-scale prices both round-trip), matching the
   proof-book.js builder byte for byte.

Run: python3 -m pytest Scripts/test_proof_seal.py
"""
import copy
import hashlib
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intraday as ix

NOW = datetime(2026, 12, 12, 13, 30, tzinfo=timezone.utc)


def _candidate(entry=100.0, tp=110.0, sl=95.0, asset='BTC'):
    plan = {'entry': entry, 'take_profit': tp, 'stop_loss': sl}
    return ix._proof_candidate('signal', asset, asset, 'LONG', plan,
                               NOW, 2)


def test_new_candidate_is_sealed_before_outcome():
    e = _candidate()
    seal = e['seal']
    assert seal['algo'] == 'sha256'
    assert seal['legacy'] is False
    assert seal['sealed_at'] == e['ts_open']
    assert len(seal['hash']) == 64
    assert e['status'] == 'open' and e['result_pct'] is None
    assert ix.proof_verify_entry(e) == 'verified'


def test_tampered_snapshot_mismatches():
    e = _candidate()
    for field, bad in [('entry', 99.0), ('take_profit', 120.0),
                       ('stop_loss', 90.0), ('direction', 'SHORT'),
                       ('asset', 'ETH')]:
        t = copy.deepcopy(e)
        t['seal']['fields'][field] = bad
        assert ix.proof_verify_entry(t) == 'mismatch', field
    t = copy.deepcopy(e)
    t['seal']['hash'] = '0' * 64
    assert ix.proof_verify_entry(t) == 'mismatch'


def test_trailed_live_levels_still_verify():
    # Grading trails stop/target on the live entry; the sealed
    # snapshot is the call as made and must keep verifying.
    e = _candidate()
    e['stop_loss'] = 101.0
    e['take_profit'] = 125.0
    e['status'] = 'won'
    assert ix.proof_verify_entry(e) == 'verified'
    assert e['seal']['fields']['stop_loss'] == 95.0


def test_unsealed_and_legacy_backfill():
    legacy = {'id': 'signal:ETH:1', 'kind': 'signal', 'asset': 'ETH',
              'direction': 'LONG', 'entry': 3000.0,
              'take_profit': 3300.0, 'stop_loss': 2850.0,
              'ts_open': '2026-11-01T00:00:00+00:00',
              'status': 'won', 'result_pct': 10.0}
    assert ix.proof_verify_entry(legacy) == 'unsealed'
    sealed_new = _candidate()
    n = ix.proof_seal_legacy([[legacy, sealed_new]], NOW)
    assert n == 1  # only the unsealed entry; never re-seal
    assert legacy['seal']['legacy'] is True
    assert legacy['seal']['sealed_at'] == NOW.isoformat()
    assert ix.proof_verify_entry(legacy) == 'legacy_verified'
    # Second backfill is a no-op.
    assert ix.proof_seal_legacy([[legacy]], NOW) == 0


def test_canonical_exact_for_tiny_and_large_prices():
    tiny = _candidate(entry=0.0000019, tp=0.0000021, sl=0.0000018,
                      asset='BONK')
    assert ix.proof_verify_entry(tiny) == 'verified'
    canon = ix.proof_seal_canonical(tiny['seal']['fields'])
    assert canon == ('proof-v1|signal:BONK:%d|signal|BONK|LONG|'
                     '1900000|2100000|1800000|%s'
                     % (int(NOW.timestamp()), NOW.isoformat()))
    digest = hashlib.sha256(canon.encode('utf-8')).hexdigest()
    assert digest == tiny['seal']['hash']
    big = _candidate(entry=47700.97, tp=52000.0, sl=42600.0)
    assert ix.proof_verify_entry(big) == 'verified'


def test_seal_summary_counts():
    good = _candidate()
    bad = _candidate(asset='SOL')
    bad['seal']['fields']['entry'] = 1.0
    legacy = {'id': 'x', 'kind': 'signal', 'asset': 'ETH',
              'direction': 'LONG', 'entry': 1.0, 'take_profit': 2.0,
              'stop_loss': 0.5, 'ts_open': NOW.isoformat()}
    ix.proof_seal_entry(legacy, NOW, legacy=True)
    unsealed = {'id': 'y'}
    s = ix.proof_seal_summary([[good, bad], [legacy, unsealed]])
    assert s == {'verified': 1, 'legacy_verified': 1, 'mismatch': 1,
                 'unsealed': 1, 'total': 4}
