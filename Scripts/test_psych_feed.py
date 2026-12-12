"""Psychology track, Phase 1 — feed + shadow grading tests.

Covers the parsers (GDELT timeline, F&G, Cboe put/call, VIX CSV,
Bitbo BTC ETF table), the Scare Score stages + plain-English lines,
fail-open fetches, the psych_scare candidates (score >= 3 only,
24h + 7d LONG BTC, sealed at creation), 24h dedup, fixed-level
grading (+4.2% / -2.1%, EXPIRED rule), the scoreboard, and the
cumulative roll.

Run: python3 -m pytest Scripts/test_psych_feed.py
"""
import sys
import os
from datetime import datetime, timezone, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intraday
import psych_feed

T0 = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
NOW_TS = T0.timestamp()


def _gdelt(points):
    """points: [(hours_ago, value)] -> GDELT timeline payload."""
    data = []
    for hours_ago, value in points:
        ts = T0 - timedelta(hours=hours_ago)
        data.append({'date': ts.strftime('%Y%m%dT%H%M%SZ'),
                     'value': value})
    return {'timeline': [{'series': 'Average Tone', 'data': data}]}


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------

def test_parse_gdelt_timeline():
    pts = psych_feed.parse_gdelt_timeline(
        _gdelt([(30, -0.5), (2, -2.0), (1, 'bad')]))
    assert len(pts) == 2
    assert pts[0][1] == -0.5 and pts[1][1] == -2.0
    assert psych_feed.parse_gdelt_timeline(None) == []
    assert psych_feed.parse_gdelt_timeline({'timeline': 'x'}) == []


def test_timeline_stats_windows():
    pts = psych_feed.parse_gdelt_timeline(_gdelt(
        [(40, 0.0), (36, 0.2), (30, -0.2), (4, -2.0), (2, -2.4)]))
    st = psych_feed.timeline_stats(pts, NOW_TS)
    assert st['now'] == pytest.approx(-2.2)
    assert st['prev'] == pytest.approx(0.0)
    assert st['delta_24h'] == pytest.approx(-2.2)
    assert st['z'] < -1
    empty = psych_feed.timeline_stats([], NOW_TS)
    assert empty['now'] is None and empty['z'] is None


def test_parse_fng():
    assert psych_feed.parse_fng(
        {'data': [{'value': '12'}]}) == 12
    assert psych_feed.parse_fng(None) is None
    assert psych_feed.parse_fng({'data': []}) is None


def test_parse_put_call():
    html = (r'{\"name\":\"EQUITY PUT/CALL RATIO\",\"value\":\"0.57\"},'
            r'{\"name\":\"TOTAL PUT/CALL RATIO\",\"value\":\"0.91\"}')
    pc = psych_feed.parse_put_call(html)
    assert pc == {'equity': 0.57, 'total': 0.91}
    assert psych_feed.parse_put_call('') == {'equity': None,
                                             'total': None}
    assert psych_feed.parse_put_call(None)['equity'] is None


def test_parse_vix_csv():
    text = ('DATE,OPEN,HIGH,LOW,CLOSE\n'
            '12/10/2026,15.0,16.0,14.0,15.5\n'
            '12/11/2026,17.0,19.0,16.0,18.25\n')
    assert psych_feed.parse_vix_csv(text) == ('12/11/2026', 18.25)
    assert psych_feed.parse_vix_csv('') == (None, None)
    assert psych_feed.parse_vix_csv(None) == (None, None)


def test_parse_btc_etf_flows():
    html = ('<table><tr><th>Date</th><th>IBIT</th><th>FBTC</th></tr>'
            '<tr><td>Dec 08, 2026</td><td>136.4</td><td>3.4</td></tr>'
            '<tr><td>Dec 07, 2026</td><td>0.0</td><td>641.5</td></tr>'
            '<tr><td>Total</td><td>136.4</td><td>644.9</td></tr>'
            '</table>')
    flows = psych_feed.parse_btc_etf_flows(html)
    assert flows == [{'date': 'Dec 08, 2026', 'net_usd_m': 139.8},
                     {'date': 'Dec 07, 2026', 'net_usd_m': 641.5}]
    assert psych_feed.parse_btc_etf_flows('') == []
    assert psych_feed.parse_btc_etf_flows(None) == []


# ---------------------------------------------------------------------------
# Fetches (fail-open, injected)
# ---------------------------------------------------------------------------

def test_fetch_headlines_scare_and_stagger():
    tone = _gdelt([(40, 0.0), (36, 0.1), (30, -0.1),
                   (4, -2.0), (2, -2.2)])
    vol = _gdelt([(40, 1.0), (36, 1.1), (30, 0.9),
                  (4, 2.5), (2, 2.7)])
    sleeps = []

    def fake_json(url):
        return tone if 'timelinetone' in url else vol

    out = psych_feed.fetch_headlines(
        fake_json, NOW_TS, sleep=sleeps.append)
    assert out['crypto']['scare'] is True
    assert out['crypto']['tone'] == pytest.approx(-2.1)
    assert sleeps  # staggered between GDELT calls


def test_fetch_headlines_fail_open():
    def boom(url):
        raise RuntimeError('429')
    out = psych_feed.fetch_headlines(boom, NOW_TS,
                                     sleep=lambda s: None)
    assert out['crypto']['tone'] is None
    assert out['crypto']['scare'] is False


def test_fetch_daily_fail_open_legs():
    def fake_json(url):
        return {'data': [{'value': '9'}]}

    def fake_text(url):
        if 'cboe.com/us/options' in url:
            return (r'{\"name\":\"EQUITY PUT/CALL RATIO\",'
                    r'\"value\":\"0.81\"}')
        if 'VIX_History' in url:
            return 'DATE,OPEN,HIGH,LOW,CLOSE\n12/11/2026,1,1,1,29.5\n'
        raise RuntimeError('down')

    daily = psych_feed.fetch_daily(fake_json, fake_text)
    assert daily['fear_greed_crypto'] == 9
    assert daily['put_call_equity'] == 0.81
    assert daily['vix'] == 29.5
    assert daily['etf_btc'] is None      # dead leg, no exception
    assert daily['etf_eth'] is None


# ---------------------------------------------------------------------------
# Scare Score
# ---------------------------------------------------------------------------

def _headline(scare=True, tone=-2.0, delta=-1.5):
    row = {'tone': tone, 'tone_delta_24h': delta, 'volume': 2.0,
           'volume_z': 1.5, 'scare': scare, 'points': 10}
    return {'crypto': row, 'stocks': dict(row, scare=False)}


def test_scare_score_full_pattern():
    daily = {'fear_greed_crypto': 10, 'put_call_equity': 0.9,
             'vix': 31.0,
             'etf_btc': {'latest_net_usd_m': 139.8,
                         'sum_5d_usd_m': 400.0}}
    score, stages, line = psych_feed.scare_score(_headline(), daily)
    assert score == 3
    assert stages == {'headline': True, 'panic': True,
                      'accumulation': True, 'relief': False}
    assert 'big money buying it' in line


def test_scare_score_no_accumulation_waits():
    daily = {'fear_greed_crypto': 10,
             'etf_btc': {'latest_net_usd_m': -500.0,
                         'sum_5d_usd_m': -900.0}}
    score, stages, line = psych_feed.scare_score(_headline(), daily)
    assert score == 2 and stages['accumulation'] is False
    assert 'wait' in line


def test_scare_score_relief_needs_prior_stage():
    # Tone recovering from nothing is not a scare ending.
    daily = {'fear_greed_crypto': 60}
    score, stages, _ = psych_feed.scare_score(
        _headline(scare=False, tone=0.5, delta=1.2), daily)
    assert stages['relief'] is False and score == 0
    # Panic on the board + tone recovering = relief confirmed.
    daily = {'fear_greed_crypto': 10}
    score, stages, _ = psych_feed.scare_score(
        _headline(scare=False, tone=-0.2, delta=1.2), daily)
    assert stages['relief'] is True and score == 2


def test_scare_score_missing_data_unconfirmed():
    score, stages, line = psych_feed.scare_score({}, {})
    assert score == 0
    assert not any(stages.values())
    assert line == 'No scare pattern'


def test_snapshot_and_history():
    daily = {'fear_greed_crypto': 10,
             'etf_btc': {'latest_date': 'Dec 08, 2026',
                         'latest_net_usd_m': 139.8,
                         'sum_5d_usd_m': 400.0, 'days': []}}
    snap = psych_feed.build_snapshot(_headline(), daily,
                                     T0.isoformat())
    assert snap['scare_score'] == 3
    assert snap['etf_flows']['btc']['latest_net_usd_m'] == 139.8
    assert snap['etf_flows']['eth'] is None
    hist = psych_feed.update_history([], snap, NOW_TS)
    assert len(hist) == 1 and hist[0]['score'] == 3
    assert 'scare 3/4' in psych_feed.pulse_line(snap)


# ---------------------------------------------------------------------------
# Shadow ledger: candidates, dedup, grading, scoreboard
# ---------------------------------------------------------------------------

def _snap(score=3):
    return {'scare_score': score,
            'stages': {'headline': True, 'panic': True,
                       'accumulation': True, 'relief': False}}


def _mkt(price=100.0):
    return {'BTC': {'price': price, 'high_24h': price * 1.05,
                    'low_24h': price * 0.95}}


def test_candidates_only_at_score_3_plus():
    assert intraday.proof_psych_candidates(
        _snap(2), _mkt(), {}, T0, 'test') == []
    cands = intraday.proof_psych_candidates(
        _snap(3), _mkt(), {'BTC': 'Bitcoin'}, T0, 'test')
    assert len(cands) == 2
    assert {c['horizon'] for c in cands} == {'24h', '7d'}
    for c in cands:
        assert c['kind'] == 'psych_scare'
        assert c['asset'] == 'BTC' and c['direction'] == 'LONG'
        assert c['band'] == 'scare3' and c['scare_score'] == 3
        assert c['seal']  # sealed at creation, before outcome
    # No BTC price -> no call, never a guessed entry.
    assert intraday.proof_psych_candidates(
        _snap(4), {}, {}, T0, 'test') == []


def test_record_dedup_24h():
    record = []
    cands = intraday.proof_psych_candidates(
        _snap(3), _mkt(), {}, T0, 'test')
    assert intraday.proof_record_cmi(record, cands, T0) == 2
    again = intraday.proof_psych_candidates(
        _snap(3), _mkt(), {}, T0 + timedelta(hours=1), 'test')
    assert intraday.proof_record_cmi(
        record, again, T0 + timedelta(hours=1)) == 0
    tomorrow = intraday.proof_psych_candidates(
        _snap(3), _mkt(), {}, T0 + timedelta(hours=25), 'test')
    assert intraday.proof_record_cmi(
        record, tomorrow, T0 + timedelta(hours=25)) == 2


def _chart(points):
    """points: [(hours_after_T0, price)] -> charts_by_sym."""
    return {'BTC': [[int((T0 + timedelta(hours=h)).timestamp() * 1000),
                     p] for h, p in points]}


def test_grading_win_loss_expired():
    # Win: +4.2% touched inside 24h -> +2.8% net (+$28 paper).
    record = intraday.proof_psych_candidates(
        _snap(3), _mkt(), {}, T0, 'test')
    intraday.proof_grade(record, _mkt(105.0),
                         _chart([(2, 101.0), (5, 104.5)]),
                         T0 + timedelta(hours=6))
    row24 = [e for e in record if e['horizon'] == '24h'][0]
    assert row24['status'] == 'won'
    assert row24['paper_pnl'] == pytest.approx(28.0)

    # Loss: -2.1% adverse first -> -3.5% net (-$35 paper).
    record = intraday.proof_psych_candidates(
        _snap(3), _mkt(), {}, T0, 'test')
    intraday.proof_grade(record, _mkt(97.0),
                         _chart([(2, 99.0), (5, 97.8)]),
                         T0 + timedelta(hours=6))
    row24 = [e for e in record if e['horizon'] == '24h'][0]
    assert row24['status'] == 'lost'
    assert row24['paper_pnl'] == pytest.approx(-35.0)

    # Expired: neither level by exit_by + grace; drift covers costs.
    record = intraday.proof_psych_candidates(
        _snap(3), _mkt(), {}, T0, 'test')
    intraday.proof_grade(record, _mkt(102.0),
                         _chart([(12, 101.0), (24, 102.0)]),
                         T0 + timedelta(hours=27))
    row24 = [e for e in record if e['horizon'] == '24h'][0]
    assert row24['status'] in ('won', 'expired')
    assert row24.get('psych_expired') is True


def test_scoreboard_and_cumulative_roll():
    record = intraday.proof_psych_candidates(
        _snap(3), _mkt(), {}, T0, 'test')
    intraday.proof_grade(record, _mkt(105.0),
                         _chart([(5, 104.5)]),
                         T0 + timedelta(hours=6))
    rows = intraday.psych_scoreboard(record)
    row24 = [r for r in rows if r['horizon'] == '24h'][0]
    assert row24['graded'] == 1 and row24['wins'] == 1
    assert row24['win_rate'] == 100.0
    assert row24['meets_calibration_n30'] is False
    # Rolled-off closed rows fold into cumulative (both horizons
    # won on the same +4.2% touch), open rows never roll.
    cum = intraday.proof_roll_psych_cumulative({}, record)
    assert cum['psych_scare|scare3|LONG|24h']['wins'] == 1
    assert cum['psych_scare|scare3|LONG|7d']['wins'] == 1
    open_cands = intraday.proof_psych_candidates(
        _snap(4), _mkt(), {}, T0, 'test')
    assert intraday.proof_roll_psych_cumulative({}, open_cands) == {}
    rows2 = intraday.psych_scoreboard([], cum)
    assert sum(r['graded'] for r in rows2) == 2
