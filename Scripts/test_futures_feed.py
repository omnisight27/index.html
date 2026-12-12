"""Tests for futures_feed — no network (synthetic bars)."""
import hashlib
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
import futures_feed as ff


def bars(closes, vol=100):
    return [{'ts': 1700000000 + i * 300, 'o': c, 'h': c + 1, 'l': c - 1,
             'c': c, 'v': vol} for i, c in enumerate(closes)]


def test_balance_coiled_vs_trending():
    flat = [100 + (i % 3) * 0.1 for i in range(300)]
    # wide early range then tight coil
    closes = [100 + (i % 40) for i in range(252)] + flat[-48:]
    score, _ = ff.balance_read(closes)
    assert score is not None and score >= 0.7
    trend = [100 + i * 0.5 for i in range(300)]
    score2, _ = ff.balance_read(trend)
    assert score2 is not None and score2 < score
    assert ff.balance_read([1, 2, 3])[0] is None


def test_levels_long_short():
    b = bars([100 + (i % 5) for i in range(100)])
    p = ff.levels(102, b, 'LONG')
    assert p['stop'] < p['entry_trigger'] < p['target']
    assert 'Paper only' in p['watch_for']
    p2 = ff.levels(102, b, 'SHORT')
    assert p2['target'] < p2['entry_trigger'] < p2['stop']


def test_summarize_and_shadow_seal_grade():
    closes = [100 + (i % 40) for i in range(252)] + [120 + (i % 3) * 0.1 for i in range(48)]
    chart = {'meta': {'regularMarketPrice': closes[-1]}, 'bars': bars(closes)}
    s = ff.summarize('NQ', 'test', chart, None, datetime.fromtimestamp(chart['bars'][-1]['ts']+60, timezone.utc))
    assert s['last'] == round(closes[-1], 2) and s['coiled']
    now = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)
    rec = ff.shadow_update([], [s], now)
    assert len(rec) == 1 and rec[0]['status'] == 'open'
    e = rec[0]
    canon = '|'.join(str(e[k]) for k in
                     ('id', 'asset', 'direction', 'entry', 'target', 'stop', 'ts_open'))
    assert e['seal'] == hashlib.sha256(f'futures-v1|{canon}'.encode()).hexdigest()
    # dedup same day
    assert len(ff.shadow_update(rec, [s], now)) == 1
    # grade win: price through target
    s2 = dict(s, last=e['target'] + 10)
    rec2 = ff.shadow_update(rec, [s2], now + timedelta(hours=2))
    assert rec2[0]['status'] == 'won'
    # expiry
    rec3 = ff.shadow_update([dict(e, status='open')], [s], now + timedelta(hours=25))
    assert rec3[0]['status'] == 'expired'


def _entry(score, status, r, days=0.5, close_days_ago=1):
    now = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)
    return {'asset': 'NQ', 'direction': 'LONG', 'entry': 100, 'target': 110,
            'stop': 95, 'balance_score': score, 'status': status,
            'outcome': {'won': 'tp', 'lost': 'sl', 'expired': 'expire'}[status],
            'r_multiple': r, 'days_held': days,
            'ts_open': (now - timedelta(days=close_days_ago + days)).isoformat(),
            'ts_close': (now - timedelta(days=close_days_ago)).isoformat()}


def test_grade_r_and_days():
    now = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)
    e = {'asset': 'ES', 'direction': 'LONG', 'entry': 100, 'target': 110,
         'stop': 95, 'status': 'open',
         'ts_open': (now - timedelta(hours=12)).isoformat()}
    assert ff.grade_entry(e, 110, now)
    assert e['outcome'] == 'tp' and e['status'] == 'won'
    assert e['r_multiple'] == 2.0 and e['days_held'] == 0.5
    e2 = dict(e, status='open', ts_open=(now - timedelta(hours=1)).isoformat())
    del e2['outcome']
    assert ff.grade_entry(e2, 94, now)
    assert e2['outcome'] == 'sl' and e2['r_multiple'] == -1.2
    e3 = {'asset': 'GC', 'direction': 'SHORT', 'entry': 100, 'target': 90,
          'stop': 105, 'status': 'open',
          'ts_open': (now - timedelta(hours=30)).isoformat()}
    assert ff.grade_entry(e3, 102, now)
    assert e3['outcome'] == 'expire' and e3['r_multiple'] == -0.4
    assert e3['days_held'] == 1.25
    # not yet: inside range, under 24h
    e4 = dict(e3, ts_open=(now - timedelta(hours=2)).isoformat(), status='open')
    assert not ff.grade_entry(e4, 102, now)


def test_calibration_and_learn_adjustments():
    now = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)
    # weak low bucket: 2/10 wins -> threshold raised, stop widened (avg R<0)
    rec = ([_entry(0.75, 'won', 2.0)] * 2 + [_entry(0.75, 'lost', -1.0)] * 8
           + [_entry(0.85, 'won', 2.0)] * 6 + [_entry(0.85, 'lost', -1.0)] * 4
           + [_entry(0.95, 'expired', 0.1)] * 3)
    calib = ff.calibration(rec)
    assert calib['0.70-0.79']['win_rate_pct'] == 20.0
    assert calib['0.80-0.89']['win_rate_pct'] == 60.0
    assert calib['0.90+']['too_few'] and calib['0.90+']['expired'] == 3
    rep = ff.learn_report(rec, now)
    assert rep['all_time']['graded'] == 23
    assert rep['last_7_days']['graded'] == 23
    assert rep['shadow_params']['coiled_threshold'] == 0.75
    assert rep['promotion']['buy_gate'] is False
    assert rep['promotion']['ready_for_nic_review'] is False  # 23 < 30
    assert any('0.80-0.89' in w for w in rep['what_worked'])
    assert any('0.70-0.79' in f for f in rep['what_failed'])
    # weekly guard: no second adjustment within 7 days
    rep2 = ff.learn_report(rec, now + timedelta(days=1), rep['shadow_params'])
    assert rep2['adjustments_applied_shadow_only'] == []
    assert rep2['shadow_params']['coiled_threshold'] == 0.75
    # bounds: threshold never exceeds 0.90 even after repeated weak weeks
    p = dict(rep['shadow_params'], coiled_threshold=0.89,
             last_adjusted=(now - timedelta(days=30)).isoformat())
    rep3 = ff.learn_report(rec, now, p)
    assert rep3['shadow_params']['coiled_threshold'] <= 0.90
    # strong low bucket lowers threshold toward floor, never below 0.65
    strong = [_entry(0.75, 'won', 2.0)] * 8 + [_entry(0.75, 'lost', -1.0)] * 2
    rep4 = ff.learn_report(strong, now)
    assert rep4['shadow_params']['coiled_threshold'] == 0.68
    # empty record: honest too-few, no changes
    rep5 = ff.learn_report([], now)
    assert rep5['adjustments_applied_shadow_only'] == []
    assert rep5['shadow_params']['coiled_threshold'] == 0.70


if __name__ == '__main__':
    test_balance_coiled_vs_trending()
    test_levels_long_short()
    test_summarize_and_shadow_seal_grade()
    test_grade_r_and_days()
    test_calibration_and_learn_adjustments()
    print('futures_feed tests: 5/5 passed')
