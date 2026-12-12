"""Platform layers — Grants.gov radar + Hyperliquid/FINRA legs.

Covers search2 parsing/fit/dedupe/fail-open, HL parsing/reads/
shadow signals, FINRA parsing/lookback/fuel signal, and the
sealed shadow candidates (hl_coil / finra_squeeze) grading in
the psych ledger cells. Display/shadow only — nothing here may
gate a BUY.

Run: python3 -m pytest Scripts/test_platform_layers.py
"""
import sys
import os
from datetime import datetime, timezone, timedelta, date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intraday
import grants_feed
import positioning_feed

T0 = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


def _search2(hits, hit_count=100):
    return {'errorcode': 0,
            'data': {'hitCount': hit_count, 'oppHits': hits}}


def _hit(id_, title, close='02/01/2027', agency='HHS'):
    return {'id': id_, 'number': f'N-{id_}', 'title': title,
            'agency': agency, 'openDate': '12/01/2026',
            'closeDate': close, 'oppStatus': 'posted',
            'cfdaList': ['93.000']}


# ---------------------------------------------------------------------------
# Grants radar
# ---------------------------------------------------------------------------

def test_grants_parse_and_fit():
    rows = grants_feed.parse_search2(
        _search2([_hit('1', 'Community Housing and Food Program'),
                  _hit('2', 'Genomic Variation Modeling'),
                  _hit('3', 'Closed Already', close='12/01/2026')]),
        'nonprofit', T0)
    assert [r['id'] for r in rows] == ['1', '2']  # closed dropped
    assert rows[0]['fit_score'] > rows[1]['fit_score']
    assert 'community' in rows[0]['relevance']
    assert rows[0]['days_left'] == 50
    assert 'full notice decides' in rows[0]['can_we_apply']


def test_grants_fit_runway_bands():
    assert grants_feed.fit_score([], 30) == 40
    assert grants_feed.fit_score([], 3) == 5
    assert grants_feed.fit_score(['a', 'b', 'c', 'd', 'e'], 30) == 100
    assert grants_feed.fit_score([], -1) == 0
    assert grants_feed.fit_score([], None) == 0


def test_grants_radar_dedupe_and_rank():
    def fake_post(url, payload):
        if payload['eligibilities'] == '12':
            return _search2([_hit('1', 'Community Workforce Grant')],
                            hit_count=436)
        return _search2([_hit('1', 'Community Workforce Grant'),
                         _hit('9', 'Small Business Technology Fund')],
                        hit_count=210)
    radar = grants_feed.fetch_radar(fake_post, now=T0)
    assert radar['hit_counts'] == {'nonprofit': 436,
                                   'small_business': 210}
    assert len(radar['rows']) == 2
    both = [r for r in radar['rows'] if r['id'] == '1'][0]
    assert both['lanes'] == ['nonprofit', 'small_business']
    assert radar['errors'] == []


def test_grants_fail_open():
    radar = grants_feed.fetch_radar(lambda u, p: None, now=T0)
    assert radar['rows'] == [] and len(radar['errors']) == 2
    assert grants_feed.parse_search2(None, 'nonprofit', T0) == []
    assert grants_feed.parse_search2({'data': {}}, 'x', T0) == []


# ---------------------------------------------------------------------------
# Hyperliquid leg
# ---------------------------------------------------------------------------

def _hl_payload():
    universe = [
        {'name': 'BTC', 'szDecimals': 5},
        {'name': 'ETH', 'szDecimals': 4},
        {'name': 'kPEPE', 'szDecimals': 0},
        {'name': 'OLD', 'szDecimals': 1, 'isDelisted': True},
    ]
    ctxs = [
        {'funding': '-0.0001', 'openInterest': '1000',
         'markPx': '47000', 'premium': '-0.0004',
         'dayNtlVlm': '20000000'},
        {'funding': '0.0002', 'openInterest': '5000',
         'markPx': '3000', 'premium': '0.0001',
         'dayNtlVlm': '5000000'},
        {'funding': '0.0000125', 'openInterest': '1000000',
         'markPx': '0.01', 'premium': '0', 'dayNtlVlm': '100000'},
        {'funding': '0.001', 'openInterest': '1', 'markPx': '1',
         'premium': '0', 'dayNtlVlm': '1'},
    ]
    return [{'universe': universe}, ctxs]


def test_hl_parse_and_reads():
    m = positioning_feed.parse_hyperliquid(_hl_payload())
    assert set(m) == {'BTC', 'ETH', 'PEPE'}  # delisted out, k- normalized
    assert m['BTC']['funding_ann_pct'] == -87.6
    assert m['BTC']['oi_usd'] == 47000000
    assert 'squeeze fuel' in m['BTC']['read']
    assert 'positions built' in m['BTC']['read']
    assert m['ETH']['funding_ann_pct'] == 175.2
    assert 'fade risk' in m['ETH']['read']
    assert 'neutral' in m['PEPE']['read']


def test_hl_shadow_signals_and_fail_open():
    m = positioning_feed.parse_hyperliquid(_hl_payload())
    assert positioning_feed.hl_shadow_signal(m['BTC']) == \
        ('LONG', 'hl_squeeze')
    assert positioning_feed.hl_shadow_signal(m['ETH']) == \
        ('SHORT', 'hl_crowded')
    assert positioning_feed.hl_shadow_signal(m['PEPE']) == (None, None)
    assert positioning_feed.hl_shadow_signal(None) == (None, None)
    assert positioning_feed.parse_hyperliquid(None) == {}
    assert positioning_feed.fetch_hyperliquid(lambda u, p: None) == {}


# ---------------------------------------------------------------------------
# FINRA leg
# ---------------------------------------------------------------------------

FINRA_TEXT = (
    'Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n'
    '20261211|AAPL|600000|100|1000000|B,Q,N\n'
    '20261211|MSFT|300000|50|1000000|B,Q,N\n'
    '20261211|BAD|xx|0|0|B\n')


def test_finra_parse_and_fuel():
    rows = positioning_feed.parse_finra(FINRA_TEXT, ['AAPL', 'MSFT'])
    assert rows['AAPL']['ratio'] == 0.6
    assert rows['MSFT']['ratio'] == 0.3
    assert positioning_feed.finra_shadow_signal(rows['AAPL']) == \
        ('LONG', 'finra_fuel')
    assert positioning_feed.finra_shadow_signal(rows['MSFT']) == \
        (None, None)
    assert positioning_feed.parse_finra(None) == {}
    assert positioning_feed.parse_finra('garbage') == {}


def test_finra_lookback_over_weekend():
    # Sat 2026-12-12: walks back to Fri 2026-12-11 file.
    def fake_text(url, timeout=30):
        return FINRA_TEXT if '20261211' in url else None
    out = positioning_feed.fetch_finra(
        fake_text, ['AAPL'], today=date(2026, 12, 12))
    assert out['date'] == '20261211'
    assert out['rows']['AAPL']['ratio'] == 0.6
    out2 = positioning_feed.fetch_finra(
        lambda u, timeout=30: None, ['AAPL'], today=date(2026, 12, 12))
    assert out2 == {'date': None, 'rows': {}}


# ---------------------------------------------------------------------------
# Shadow candidates: sealed, own cells, graded fixed-level
# ---------------------------------------------------------------------------

def test_positioning_candidates_sealed():
    hl = positioning_feed.parse_hyperliquid(_hl_payload())
    coils = [{'asset': 'BTC', 'name': 'Bitcoin', 'price': 47000.0,
              'balance_score': 0.8},
             {'asset': 'PEPE', 'name': 'Pepe', 'price': 0.01,
              'balance_score': 0.75}]
    stocks = [{'asset': 'AAPL', 'name': 'AAPL',
               'thesis': {'entry': 250.0}},
              {'asset': 'MSFT', 'name': 'MSFT',
               'thesis': {'entry': 500.0}}]
    finra = positioning_feed.parse_finra(FINRA_TEXT)
    cands = intraday.proof_positioning_candidates(
        coils, hl, stocks, finra, {'BTC': 'Bitcoin'}, T0, 'caution')
    kinds = sorted((c['kind'], c['asset'], c['direction'],
                    c['horizon']) for c in cands)
    assert kinds == [('finra_squeeze', 'AAPL', 'LONG', '24h'),
                     ('finra_squeeze', 'AAPL', 'LONG', '7d'),
                     ('hl_coil', 'BTC', 'LONG', '24h'),
                     ('hl_coil', 'BTC', 'LONG', '7d')]
    for c in cands:
        assert c['kind'] in intraday.PSYCH_KINDS
        assert c.get('seal') or c.get('seal_hash') or \
            c.get('proof_seal') or 'sealed' in str(c.keys())
    # dedup: recording twice in 24h adds nothing the second time
    record = []
    intraday.proof_record_cmi(record, cands, T0)
    n1 = len(record)
    intraday.proof_record_cmi(record, cands, T0 + timedelta(hours=1))
    assert len(record) == n1 == 4


def test_positioning_candidates_empty_inputs():
    assert intraday.proof_positioning_candidates(
        [], {}, [], {}, {}, T0, 'caution') == []
    assert intraday.proof_positioning_candidates(
        None, None, None, None, None, T0, 'caution') == []
