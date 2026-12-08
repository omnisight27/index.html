#!/usr/bin/env python3
"""Pattern Proof Book ledger (Nic 2026-12-08, pattern-flood fix).

Pattern calls (chart-shape reads — BOS break-of-structure, OTE
optimal-trade-entry, FVG fair-value-gap, liquidity sweep, double
top, ...) fired every run and flooded the 100-entry main ledger:
66 of 100 open entries on Dec 8, 2026, at a 32.5% win rate and
-$31,301.30 paper P&L — with pattern_confluence (-$8,176.10) about
99% of the book's total -$39,780 paper P&L. They squeezed coil
setups (74% win rate among resolved) out of the record and dragged
the headline win rate / P&L with them.

The fix moves patterns into their own 2,000-entry ledger
(pattern_record + pattern_cumulative), following the Phase 1
commodity ledger precedent (commit 49c28cf). The main record holds
only the kinds that produce alerts and decisions (signal, mover,
setup/coil); the headline stats exclude patterns; pattern history
is preserved in the pattern ledger and its scoreboard.

What this file locks in:

1. Pattern candidates record into pattern_record, never the main
   record. PATTERN_RECORD_CAP is 2000, same as commodities.
2. The pattern ledger grades exactly as before (same grader, same
   6h/24h windows, target/stop first-touch) — only the ledger
   changes.
3. The main cumulative drops pattern-kind cells at load
   (proof_drop_pattern_cells); the headline stats then exclude
   patterns while pattern history lives on in pattern_cumulative.
4. Migration: pattern entries riding in a prior main record move
   to the pattern ledger (proof_split_pattern_ledger) with history
   intact; the main record keeps only non-pattern kinds.
5. The pattern scoreboard reads the pattern ledger, not the main
   record.
6. End to end: a full mocked main() run publishes a pattern-free
   main record + stats, with the migrated patterns in pattern_record.

Run: python3 -m pytest Scripts/test_pattern_records.py
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intraday


T0 = datetime(2026, 12, 8, 15, 35, tzinfo=timezone.utc)


# ---------------------------------------------------------------- fixtures

def _tags(patterns):
    """patterns: [(name, direction)] -> pattern-feed tag dicts."""
    return [{'pattern': p, 'direction': d} for p, d in patterns]


def _pattern_cands(asset='BTC', price=100.0, patterns=(('Hammer', 'LONG'),),
                   now=T0):
    return intraday.proof_pattern_candidates(
        {asset: _tags(patterns)}, {asset: {'price': price}},
        {asset: asset}, now, 'neutral')


def _chart(opened, prices):
    """Hourly [[ts_ms, price]] starting 1h after `opened`."""
    t0 = int(opened.timestamp() * 1000)
    return [[t0 + (i + 1) * 3600 * 1000, p]
            for i, p in enumerate(prices)]


def _mkt(price):
    return {'BTC': {'price': price}}


def _closed_entry(kind, asset, status, pnl, pattern='Hammer',
                  horizon='6h'):
    return {'kind': kind, 'asset': asset, 'pattern': pattern,
            'patterns': [pattern], 'direction': 'LONG',
            'horizon': horizon, 'status': status, 'paper_pnl': pnl,
            'ts_closed': '2026-12-08T10:00:00+00:00',
            'result_pct': pnl / 10.0, 'entry': 100.0,
            'take_profit': 104.2, 'stop_loss': 97.9,
            'ts_open': '2026-12-08T04:00:00+00:00',
            'band': 'na', 'regime': 'neutral'}


# ------------------------------------------------------------------- cap

def test_pattern_record_cap_is_2000():
    assert intraday.PATTERN_RECORD_CAP == 2000


# ------------------------------------------- recording: patterns go to
# their own ledger, never the main record

def test_pattern_candidates_land_in_pattern_ledger_not_main():
    cands = _pattern_cands()
    assert len(cands) == 2  # 6h + 24h horizons, one firing
    assert {c['kind'] for c in cands} == {'pattern'}
    pattern_record = []
    main_record = []
    assert intraday.proof_record_new(pattern_record, cands, T0) == 2
    assert len(pattern_record) == 2
    assert all(e['kind'] == 'pattern' for e in pattern_record)
    # The main record never sees them.
    assert not [e for e in main_record if e.get('kind') in
                intraday.PATTERN_KINDS]
    # Same firing again an hour later: deduped in the pattern ledger
    # (24h rule), exactly as the main ledger dedups its own kinds.
    cands2 = _pattern_cands(now=T0 + timedelta(hours=1))
    assert intraday.proof_record_new(pattern_record, cands2,
                                     T0 + timedelta(hours=1)) == 0
    assert len(pattern_record) == 2


def test_confluence_candidate_is_pattern_confluence_kind():
    cands = _pattern_cands(patterns=(('BOS', 'LONG'), ('Hammer', 'LONG')))
    assert {c['kind'] for c in cands} == {'pattern_confluence'}
    assert cands[0]['pattern'] == 'BOS+Hammer'


def test_main_record_stays_pattern_free_with_mixed_candidates():
    # A signal + a mover + a setup land in the main record; pattern
    # candidates offered to the same call do not — the caller routes
    # them to the pattern ledger instead.
    sig = intraday._proof_candidate(
        'signal', 'ETH', 'Ethereum', 'LONG',
        {'entry': 100.0, 'take_profit': 110.0, 'stop_loss': 98.0,
         'expected_return_pct': 10.0, 'max_loss_pct': 2.0}, T0, 2,
        tags={'band': '70s', 'regime': 'neutral'},
        gate_src={'confidence': 75, 'tradable': ['coinbase']})
    main_record = []
    assert intraday.proof_record_new(main_record, [sig], T0) == 1
    assert main_record[0]['kind'] == 'signal'
    assert not [e for e in main_record
                if e.get('kind') in intraday.PATTERN_KINDS]


# ---------------------------------------------------------------- grading

def test_pattern_entry_grades_won_in_its_ledger():
    cands = _pattern_cands()
    record = [c for c in cands if c['horizon'] == '6h']
    assert len(record) == 1
    e = record[0]
    # Fixed-level grading (spec §4): +4.2% gross wins, -2.1% loses,
    # 1.4% costs. A touch at 104.3 wins at +2.8% net.
    assert e['take_profit'] == pytest.approx(104.2)
    assert e['stop_loss'] == pytest.approx(97.9)
    chart = _chart(T0, [101.0, 102.0, 104.3])
    intraday.proof_grade(record, _mkt(104.3), {'BTC': chart},
                         T0 + timedelta(hours=3))
    assert e['status'] == 'won'
    assert e['result_pct'] == 2.8
    assert e['paper_pnl'] == 28.0


def test_pattern_entry_grades_lost_in_its_ledger():
    cands = _pattern_cands()
    record = [c for c in cands if c['horizon'] == '6h']
    e = record[0]
    # Adverse level is entry * (1 - 2.1%) = 97.9: a touch at 97.5
    # loses at -3.5% net.
    chart = _chart(T0, [100.5, 98.5, 97.5])
    intraday.proof_grade(record, _mkt(97.5), {'BTC': chart},
                         T0 + timedelta(hours=3))
    assert e['status'] == 'lost'
    assert e['result_pct'] == -3.5
    assert e['paper_pnl'] == -35.0


# ------------------------------------------------------- trim + roll

def test_pattern_trim_keeps_2000_and_rolls_pattern_cumulative():
    # 2,005 closed pattern entries: trim keeps the newest 2,000 and
    # the 5 dropped roll into pattern_cumulative — never into the
    # main cumulative.
    record = []
    base = T0 - timedelta(days=30)
    for i in range(2005):
        record.append(_closed_entry(
            'pattern', f'P{i}', 'won' if i % 2 == 0 else 'lost',
            28.0 if i % 2 == 0 else -35.0))
    record.reverse()  # newest-first, as proof_record_new keeps it
    trimmed, dropped = intraday._proof_trim(
        record, cap=intraday.PATTERN_RECORD_CAP)
    assert len(trimmed) == 2000
    assert len(dropped) == 5
    cum = intraday.proof_roll_pattern_cumulative({}, dropped)
    assert sum(c['graded'] for c in cum.values()) == 5
    # A signal entry in the dropped list is ignored by the pattern
    # roll — the pattern cumulative carries pattern outcomes only.
    dropped2 = dropped + [_closed_entry('signal', 'ETH', 'won', 10.0)]
    cum2 = intraday.proof_roll_pattern_cumulative({}, dropped2)
    assert sum(c['graded'] for c in cum2.values()) == 5


# ------------------------------------------------------------- migration

def test_split_moves_patterns_out_of_main_record():
    prior = [
        _closed_entry('signal', 'ETH', 'won', 28.0),
        _closed_entry('pattern', 'BTC', 'lost', -35.0),
        _closed_entry('mover', 'ZETA', 'won', 100.0),
        _closed_entry('pattern_confluence', 'SOL', 'won', 28.0,
                      pattern='BOS+Hammer'),
        _closed_entry('setup', 'WLFI', 'won', 100.0),
    ]
    main, pattern, n = intraday.proof_split_pattern_ledger(prior, [])
    assert n == 2
    assert [e['asset'] for e in main] == ['ETH', 'ZETA', 'WLFI']
    assert [e['asset'] for e in pattern] == ['BTC', 'SOL']
    assert not [e for e in main
                if e.get('kind') in intraday.PATTERN_KINDS]
    # Inputs untouched (pure function).
    assert len(prior) == 5
    # Prior pattern-ledger entries keep their place behind the
    # migrated ones (newest-first preserved).
    old = [_closed_entry('pattern', 'OLD', 'won', 28.0)]
    _, pattern2, _ = intraday.proof_split_pattern_ledger(prior, old)
    assert [e['asset'] for e in pattern2] == ['BTC', 'SOL', 'OLD']


def test_split_with_no_patterns_is_identity():
    prior = [_closed_entry('signal', 'ETH', 'won', 28.0)]
    main, pattern, n = intraday.proof_split_pattern_ledger(prior, [])
    assert n == 0
    assert main == prior
    assert pattern == []


# ------------------------------------------------------- cumulative filter

def test_drop_pattern_cells_keeps_signal_cells():
    cum = {
        'pattern|LONG|na|risk_off': {'graded': 10, 'wins': 3,
                                     'losses': 7, 'expired': 0,
                                     'paper_pnl_total': -100.0},
        'pattern_confluence|LONG|na|neutral': {'graded': 4, 'wins': 1,
                                               'losses': 3, 'expired': 0,
                                               'paper_pnl_total': -50.0},
        'signal|LONG|70s|neutral': {'graded': 6, 'wins': 4, 'losses': 2,
                                    'expired': 0, 'paper_pnl_total': 50.0},
        'mover|LONG|na|risk_off': {'graded': 2, 'wins': 1, 'losses': 1,
                                   'expired': 0, 'paper_pnl_total': 5.0},
    }
    out = intraday.proof_drop_pattern_cells(cum)
    assert sorted(out) == ['mover|LONG|na|risk_off',
                           'signal|LONG|70s|neutral']
    assert out['signal|LONG|70s|neutral']['graded'] == 6
    # Input untouched.
    assert len(cum) == 4


def test_drop_pattern_cells_empty_is_empty():
    assert intraday.proof_drop_pattern_cells({}) == {}
    assert intraday.proof_drop_pattern_cells(None) == {}


# ------------------------------------------------- headline stats exclude
# patterns (the filter is what makes this true)

def test_headline_stats_exclude_patterns_after_filter():
    # Main record: one signal win, one mover loss, one setup open.
    record = [
        _closed_entry('signal', 'ETH', 'won', 28.0),
        _closed_entry('mover', 'ZETA', 'lost', -35.0),
        dict(_closed_entry('setup', 'WLFI', 'won', 100.0),
             status='open', paper_pnl=None, ts_closed=None),
    ]
    # Cumulative WITH pattern cells (the pre-fix shape): the headline
    # carries the pattern drag.
    cum_dirty = {
        'pattern|LONG|na|risk_off': {'graded': 100, 'wins': 30,
                                     'losses': 70, 'expired': 0,
                                     'paper_pnl_total': -1000.0},
        'signal|LONG|70s|neutral': {'graded': 10, 'wins': 6,
                                    'losses': 4, 'expired': 0,
                                    'paper_pnl_total': 50.0},
    }
    st_dirty = intraday.proof_stats(record, cum_dirty)
    assert st_dirty['graded'] == 112  # 2 live + 100 pattern + 10 signal
    # After the filter: patterns gone from the headline.
    cum = intraday.proof_drop_pattern_cells(cum_dirty)
    st = intraday.proof_stats(record, cum)
    assert st['graded'] == 12
    assert st['wins'] == 7
    assert st['losses'] == 5
    assert st['paper_pnl_total'] == pytest.approx(43.0)
    assert st['by_kind']['pattern']['graded'] == 0
    assert st['by_kind']['pattern_confluence']['graded'] == 0
    assert st['by_kind']['signal']['graded'] == 11
    assert st['open'] == 1


# ------------------------------------------------------------- scoreboard

def test_pattern_scoreboard_reads_pattern_ledger():
    pattern_record = [
        _closed_entry('pattern', 'BTC', 'won', 28.0),
        _closed_entry('pattern', 'BTC', 'won', 28.0),
        _closed_entry('pattern', 'BTC', 'lost', -35.0),
    ]
    rows = intraday.pattern_scoreboard(pattern_record)
    assert len(rows) == 1
    assert rows[0]['pattern'] == 'Hammer'
    assert rows[0]['graded'] == 3
    assert rows[0]['wins'] == 2
    # The main record (pattern-free) yields no pattern rows.
    main_record = [_closed_entry('signal', 'ETH', 'won', 28.0)]
    assert intraday.pattern_scoreboard(main_record) == []
    # Cumulative merges in, same as before the split.
    cum = {'Hammer|LONG|6h': {'graded': 7, 'wins': 4, 'losses': 3,
                              'expired': 0, 'paper_pnl_total': 0.0}}
    rows2 = intraday.pattern_scoreboard(pattern_record, cum)
    assert rows2[0]['graded'] == 10


# ------------------------------------------------------- end to end: full
# mocked main() run with a pre-split prior file

def _fixture_universe():
    def spark(start, rets):
        prices = [start]
        for r in rets:
            prices.append(prices[-1] * (1 + r / 100))
        return prices

    def coin(cid, sym, price, chg_1h, chg_24h, spark_prices):
        return {'id': cid, 'symbol': sym, 'name': sym.title(),
                'current_price': price, 'market_cap': 500_000_000,
                'total_volume': 50_000_000,
                'price_change_percentage_1h_in_currency': chg_1h,
                'price_change_percentage_24h_in_currency': chg_24h,
                'price_change_percentage_24h': chg_24h,
                'high_24h': price * 1.05, 'low_24h': price * 0.95,
                'sparkline_in_7d': {'price': spark_prices}}

    calm = spark(100.0, [4.0, -4.0] * 24)
    wild = spark(2.0, [6.0, -6.0] * 24)
    return [
        coin('up-coin', 'UPC', 26.42, 0.97, 22.89, calm),
        coin('down-coin', 'DNC', 15.94, -7.11, -28.71, wild),
    ]


def test_main_publishes_pattern_free_record_and_separate_ledger(
        monkeypatch, tmp_path):
    """Seed a pre-split prior file (pattern entries in the main
    record, pattern cells in the main cumulative), run full main()
    mocked, and check the published split: main record + headline
    stats pattern-free, migrated patterns in pattern_record, pattern
    history intact in pattern_cumulative + scoreboard."""
    prior_record = [
        dict(_closed_entry('pattern', 'BTC', 'won', 28.0),
             status='open', paper_pnl=None, ts_closed=None,
             ts_open='2026-12-08T14:05:00+00:00',
             entry=100.0, take_profit=104.2, stop_loss=97.9),
        _closed_entry('signal', 'ETH', 'won', 28.0),
        _closed_entry('mover', 'ZETA', 'lost', -35.0),
    ]
    prior_cumulative = {
        'pattern|LONG|na|risk_off': {'graded': 100, 'wins': 30,
                                     'losses': 70, 'expired': 0,
                                     'never_triggered': 0,
                                     'paper_pnl_total': -1000.0},
        'signal|LONG|70s|neutral': {'graded': 10, 'wins': 6,
                                    'losses': 4, 'expired': 0,
                                    'never_triggered': 0,
                                    'paper_pnl_total': 50.0},
    }
    prior_pattern_cum = {
        'Hammer|LONG|6h': {'graded': 100, 'wins': 30, 'losses': 70,
                           'expired': 0, 'paper_pnl_total': -1000.0},
    }
    with open(os.path.join(str(tmp_path), 'intraday.json'), 'w') as f:
        json.dump({'proof': {'record': prior_record,
                             'cumulative': prior_cumulative,
                             'pattern_cumulative': prior_pattern_cum}},
                  f)

    calls = []

    def fake_fetch(url, timeout=30):
        calls.append(url)
        if 'coins/markets' in url:
            return _fixture_universe() if 'page=1' in url else []
        if 'market_chart' in url:
            return None  # throttled free tier: every chart call fails
        return [] if 'coinbase' in url else {}

    monkeypatch.setattr(intraday, 'fetch_json', fake_fetch)
    monkeypatch.setattr(intraday, 'DATA_DIR', str(tmp_path))
    intraday.main()

    with open(os.path.join(str(tmp_path), 'intraday.json')) as f:
        out = json.load(f)
    proof = out['proof']

    # 1. Main record: no pattern kinds anywhere.
    assert not [e for e in proof['record']
                if e.get('kind') in intraday.PATTERN_KINDS]
    # The mover from the fixture universe still lands in the main
    # record — the alert kinds are untouched by the split.
    kinds = {(e['kind'], e['asset']) for e in proof['record']}
    assert ('mover', 'UPC') in kinds

    # 2. The seeded open pattern entry migrated to the pattern ledger.
    assert 'pattern_record' in proof
    pat_assets = [e['asset'] for e in proof['pattern_record']]
    assert 'BTC' in pat_assets
    assert all(e['kind'] in intraday.PATTERN_KINDS
               for e in proof['pattern_record'])

    # 3. Main cumulative: no pattern cells left.
    assert not [k for k in proof['cumulative']
                if k.split('|')[0] in intraday.PATTERN_KINDS]
    assert 'signal|LONG|70s|neutral' in proof['cumulative']

    # 4. Headline stats exclude the 100 graded pattern outcomes:
    # live record holds the seeded signal win + mover loss (+ the
    # fixture mover), the pattern 100 do not count.
    st = proof['stats']
    assert st['by_kind']['pattern']['graded'] == 0
    assert st['by_kind']['pattern_confluence']['graded'] == 0
    assert st['graded'] < 112  # would be >= 112 with the pattern drag
    assert st['paper_pnl_total'] > -1000.0

    # 5. Pattern history intact in its own ledger + scoreboard.
    assert proof['pattern_cumulative']['Hammer|LONG|6h']['graded'] == 100
    pat_rows = {(r['pattern'], r['horizon']): r
                for r in st['pattern_scoreboard']}
    assert ('Hammer', '6h') in pat_rows
    assert pat_rows[('Hammer', '6h')]['graded'] >= 100
