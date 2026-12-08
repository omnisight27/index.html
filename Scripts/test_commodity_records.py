#!/usr/bin/env python3
"""Commodity Proof Book ledger (Nic 2026-12-07, NinjaTrader build
Phase 1).

Commodity plans (Brent, WTI, copper, wheat, silver, ...) ran on Yahoo
futures data and were NEVER graded — only crypto/stock plans were.
Phase 1 closes that gap: the top commodity longs/shorts join the book
as kind='commodity' in their own 2,000-entry ledger, graded the same
way as live signals (first touch of target/stop wins or loses, window
close expires, green at exit trails the stop and extends +24h).

What this file locks in:

1. The graded call is the published 7-day swing PLAN (entry/target/
   stop from the plan, horizon 168h) — not the thesis. For commodities
   the plan is the thesis entry with stop/target widened from daily
   vol (stop 2.0x / target 4.0x daily vol, Nic 2026-12-08) plus the
   10% target floor, so the call Nic reads is the call that grades.
   (Stocks differ: their plan levels are widened from daily vol while
   the ledger keeps grading the 2h thesis.)
2. Grading is the plain since-entry path — 'commodity' is not a
   pattern/cycle/CMI kind and is not a trigger 'setup', so it grades
   exactly like 'signal' and 'stock'. No trigger mechanic, no runner.
3. The ledger is separate with its own 2,000 cap and cumulative
   counters, so commodity rows never flood the 100-entry main ledger
   and never mix with the live cells. The scoreboard carries the
   ('commodity', direction, band, 'unknown') cells.
4. Dedup: the same asset+kind is never re-recorded while open, nor
   within 24h of a previous entry — the hourly scan re-fires the same
   signals and must not flood the book.

Run: python3 -m pytest Scripts/test_commodity_records.py
"""
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intraday


# ---------------------------------------------------------------- fixtures

def _plan(entry=81.28, take_profit=89.41, stop_loss=80.63,
          direction='LONG'):
    """CL JAN27 shape: entry $81.28, target +10%, stop -0.8%."""
    if direction == 'SHORT':
        take_profit, stop_loss = 73.15, 81.93
    return {'entry': entry, 'take_profit': take_profit,
            'stop_loss': stop_loss,
            'expected_return_pct': 10.0, 'max_loss_pct': 0.8,
            'order_type': 'LIMIT',
            'order_note': 'Commodity shadow — paper only, never a live order',
            'horizon': '7-day swing'}


def _candidate(asset='CL=F', name='WTI Crude Oil', direction='LONG',
               plan=None, now=None, confidence=60):
    now = now or datetime.now(timezone.utc)
    return intraday._proof_candidate(
        'commodity', asset, name, direction, plan or _plan(direction=direction),
        now, 168,
        tags={'band': intraday.conf_band(confidence),
              'regime': 'unknown'},
        gate_src={'confidence': confidence, 'tradable': None})


def _chart(opened, prices):
    """Hourly [[ts_ms, price]] starting 1h after `opened`."""
    t0 = int(opened.timestamp() * 1000)
    return [[t0 + (i + 1) * 3600 * 1000, p]
            for i, p in enumerate(prices)]


# ------------------------------------------------------- candidate shape

def test_commodity_candidate_grades_the_plan_over_7_days():
    now = datetime.now(timezone.utc)
    c = _candidate(now=now)
    assert c is not None
    assert c['kind'] == 'commodity'
    assert c['asset'] == 'CL=F'
    assert c['entry'] == 81.28
    assert c['take_profit'] == 89.41
    assert c['stop_loss'] == 80.63
    assert c['expected_return_pct'] == 10.0
    assert c['max_loss_pct'] == 0.8
    # 7-day swing: exit_by is 168h out, not the 2h of a crypto signal.
    assert intraday._iso_parse(c['exit_by']) == now + timedelta(hours=168)
    assert c['status'] == 'open'
    assert c['band'] == '60s'
    assert c['regime'] == 'unknown'
    assert isinstance(c.get('gate'), dict)


def test_commodity_candidate_from_real_plan_builder():
    # The real path: _plan_from_thesis on a commodity signal, then the
    # candidate built from that plan — the graded call is the published
    # plan, levels and all.
    sig = {'asset': 'GC=F', 'direction': 'LONG',
           'thesis': {'direction': 'LONG', 'entry': 665.0,
                      'take_profit': 669.0, 'stop_loss': 662.0,
                      'expected_return_pct': 0.6, 'max_loss_pct': 0.45,
                      'order_type': 'LIMIT',
                      'order_note': 'Commodity shadow — paper only',
                      'net_return_pct': 0.5}}
    plan = intraday._plan_from_thesis(
        sig, 'commodity', floor_pct=intraday.MIN_TARGET_PCT)
    assert plan is not None
    assert plan['take_profit'] == intraday.round_price(665.0 * 1.10)
    now = datetime.now(timezone.utc)
    c = intraday._proof_candidate(
        'commodity', 'GC=F', 'Gold', 'LONG', plan, now, 168,
        tags={'band': '60s', 'regime': 'unknown'},
        gate_src={'confidence': 60, 'tradable': None})
    assert c is not None
    assert c['take_profit'] == plan['take_profit']
    assert c['stop_loss'] == plan['stop_loss']
    assert c['expected_return_pct'] == 10.0


def test_commodity_candidate_short_mirrors_levels():
    c = _candidate(direction='SHORT')
    assert c is not None
    assert c['direction'] == 'SHORT'
    assert c['take_profit'] < c['entry'] < c['stop_loss']


def test_commodity_candidate_none_without_plan():
    now = datetime.now(timezone.utc)
    assert intraday._proof_candidate(
        'commodity', 'CL=F', 'WTI Crude Oil', 'LONG', None, now, 168) \
        is None
    assert intraday._proof_candidate(
        'commodity', 'CL=F', 'WTI Crude Oil', 'LONG', {}, now, 168) \
        is None


def test_commodity_record_cap_is_2000():
    assert intraday.COMMODITY_RECORD_CAP == 2000


# ------------------------------------------------------------- grading

def test_commodity_long_wins_on_target_touch():
    now = datetime.now(timezone.utc)
    c = _candidate(now=now)
    record = [c]
    chart = _chart(now, [82.0, 85.0, 89.50])
    intraday.proof_grade(record, {'CL=F': {'price': 89.50}},
                         {'CL=F': chart}, now + timedelta(hours=3))
    assert c['status'] == 'won'
    assert c['result_pct'] == 10.0
    assert c['paper_pnl'] == 100.0
    assert c['ts_closed'] is not None


def test_commodity_long_loses_on_stop_touch_first():
    now = datetime.now(timezone.utc)
    c = _candidate(now=now)
    record = [c]
    chart = _chart(now, [81.0, 80.50])
    intraday.proof_grade(record, {'CL=F': {'price': 80.50}},
                         {'CL=F': chart}, now + timedelta(hours=2))
    assert c['status'] == 'lost'
    assert c['result_pct'] == -0.8
    assert c['paper_pnl'] == -8.0


def test_commodity_short_wins_when_price_falls_to_target():
    now = datetime.now(timezone.utc)
    c = _candidate(direction='SHORT', now=now)
    record = [c]
    chart = _chart(now, [80.0, 74.0, 73.0])
    intraday.proof_grade(record, {'CL=F': {'price': 73.0}},
                         {'CL=F': chart}, now + timedelta(hours=3))
    assert c['status'] == 'won'
    assert c['result_pct'] == 10.0


def test_commodity_short_loses_when_price_rises_to_stop():
    now = datetime.now(timezone.utc)
    c = _candidate(direction='SHORT', now=now)
    record = [c]
    chart = _chart(now, [81.50, 82.0])
    intraday.proof_grade(record, {'CL=F': {'price': 82.0}},
                         {'CL=F': chart}, now + timedelta(hours=2))
    assert c['status'] == 'lost'
    assert c['result_pct'] == -0.8


def test_commodity_expires_flat_after_window():
    # Opened 8 days ago, price never touched target or stop, window
    # long over — expires at the drift (flat here, 0.0%).
    opened = datetime.now(timezone.utc) - timedelta(days=8)
    c = _candidate(now=opened)
    record = [c]
    chart = _chart(opened, [81.28] * 24)
    now = datetime.now(timezone.utc)
    intraday.proof_grade(record, {'CL=F': {'price': 81.28}},
                         {'CL=F': chart}, now)
    assert c['status'] == 'expired'
    assert c['result_pct'] == 0.0


def test_commodity_green_at_exit_trails_and_extends():
    # Ride the win (Nic 2026-10-30): green at window close is NOT
    # force-sold — the stop trails to breakeven and the window extends
    # +24h instead of expiring.
    opened = datetime.now(timezone.utc) - timedelta(days=8)
    c = _candidate(now=opened)
    record = [c]
    chart = _chart(opened, [85.0] * 24)
    now = datetime.now(timezone.utc)
    intraday.proof_grade(record, {'CL=F': {'price': 85.0}},
                         {'CL=F': chart}, now)
    assert c['status'] == 'open'
    assert c['stop_loss'] == c['entry']
    assert c['trail_count'] == 1
    assert intraday._iso_parse(c['exit_by']) > now


def test_commodity_stays_open_inside_window_without_touch():
    now = datetime.now(timezone.utc)
    c = _candidate(now=now)
    record = [c]
    chart = _chart(now, [82.0, 83.0])
    intraday.proof_grade(record, {'CL=F': {'price': 83.0}},
                         {'CL=F': chart}, now + timedelta(hours=2))
    assert c['status'] == 'open'
    assert c['result_pct'] is None


# ------------------------------------------------------- dedup and trim

def test_commodity_dedup_open_and_24h():
    now = datetime.now(timezone.utc)
    record = []
    c1 = _candidate(now=now)
    assert intraday.proof_record_new(record, [c1], now) == 1
    # Same asset+kind still open an hour later: not re-recorded.
    c2 = _candidate(now=now + timedelta(hours=1))
    assert intraday.proof_record_new(record, [c2], now + timedelta(hours=1)) == 0
    assert len(record) == 1
    # Closed, but within 24h of the first entry: still not re-recorded.
    record[0]['status'] = 'won'
    c3 = _candidate(now=now + timedelta(hours=2))
    assert intraday.proof_record_new(record, [c3], now + timedelta(hours=2)) == 0
    # More than 24h after the first entry: a fresh call records.
    c4 = _candidate(now=now + timedelta(days=2))
    assert intraday.proof_record_new(record, [c4], now + timedelta(days=2)) == 1
    assert len(record) == 2


def test_commodity_trim_keeps_2000_and_rolls_cumulative():
    now = datetime.now(timezone.utc)
    record = []
    for i in range(2005):
        e = _candidate(asset=f'CL=F', now=now - timedelta(days=30 + i))
        e['status'] = 'won' if i % 2 == 0 else 'lost'
        e['result_pct'] = 10.0 if i % 2 == 0 else -0.8
        e['paper_pnl'] = 100.0 if i % 2 == 0 else -8.0
        record.append(e)
    trimmed, dropped = intraday._proof_trim(
        record, cap=intraday.COMMODITY_RECORD_CAP)
    assert len(trimmed) == 2000
    assert len(dropped) == 5
    cumulative = intraday.proof_roll_cumulative({}, dropped)
    key = 'commodity|LONG|60s|unknown'
    assert key in cumulative
    assert cumulative[key]['graded'] == 5


# ------------------------------------------------------------ scoreboard

def test_commodity_scoreboard_cells_and_flags():
    now = datetime.now(timezone.utc)
    record = []
    won = _candidate(now=now - timedelta(days=9))
    won['status'], won['result_pct'], won['paper_pnl'] = 'won', 10.0, 100.0
    lost = _candidate(asset='BZ=F', name='Brent Crude Oil',
                      now=now - timedelta(days=9))
    lost['status'], lost['result_pct'], lost['paper_pnl'] = 'lost', -0.8, -8.0
    record.extend([won, lost])
    cells = intraday.proof_cells(record)
    by_key = {(r['type'], r['direction'], r['band'], r['regime']): r
              for r in cells}
    cl = by_key[('commodity', 'LONG', '60s', 'unknown')]
    assert cl['graded'] == 2
    assert cl['wins'] == 1
    assert cl['losses'] == 1
    assert cl['win_rate'] == 50.0
    # Flag machinery runs over commodity cells without error; n=2 is
    # below the flag threshold, so nothing is flagged yet.
    assert intraday.proof_flagged_cells(cells) == []
