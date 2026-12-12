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


if __name__ == '__main__':
    test_balance_coiled_vs_trending()
    test_levels_long_short()
    test_summarize_and_shadow_seal_grade()
    print('futures_feed tests: 3/3 passed')
