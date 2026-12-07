#!/usr/bin/env python3
"""Tests for the swing plan (Nic 2026-12-06): swing longs that clear
the BUY bar carry a plan in the intraday plan shape, with the 10%
minimum target floor and a plain-English watch_for. Weak longs ship
plan: null.

Run: python3 -m pytest Scripts/test_swing_plan.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nexintel


def _thesis(exp_ret=25.13, max_loss=12.5, stop=0.057082, target=0.081628):
    return {'expected_return_pct': exp_ret, 'max_loss_pct': max_loss,
            'stop_loss': stop, 'take_profit': target}


def test_swing_plan_attached_when_buy_bar_clears():
    plan = nexintel.build_swing_plan('FF', 0.065237, -19.2, 70,
                                     '4/5 timeframes agree', ['coinbase'],
                                     _thesis())
    assert plan is not None
    assert plan['entry'] == 0.065237
    assert plan['take_profit'] == nexintel.round_price(0.065237 * 1.2513)
    assert plan['stop_loss'] == 0.057082
    assert plan['horizon'] == '7-day swing'
    assert plan['exit_by']  # 7 days out, ISO date
    assert plan['expected_return_pct'] == 25.13
    assert plan['max_loss_pct'] == 12.5
    assert plan['order_type'] == 'IMMEDIATE'
    assert plan['price_source'] == 'coingecko'
    assert plan['asset_type'] == 'swing'
    assert plan['net_return_pct'] == round(25.13 - 1.4, 2)
    assert 'FF is a 7-day swing' in plan['watch_for']
    assert 'Buy at $0.065237' in plan['watch_for']


def test_swing_plan_null_for_current_ff():
    # The live FF long: confidence 44, tf_align 0/5, tradable [] —
    # fails every BUY gate, so no plan is invented for it.
    assert nexintel.build_swing_plan('FF', 0.065237, -19.2, 44,
                                     '0/5 timeframes agree', [],
                                     _thesis()) is None


def test_swing_plan_null_below_confidence_bar():
    assert nexintel.build_swing_plan('XYZ', 10.0, 5.0, 59,
                                     '5/5 timeframes agree', ['coinbase'],
                                     _thesis()) is None


def test_swing_plan_null_below_tf_bar():
    assert nexintel.build_swing_plan('XYZ', 10.0, 5.0, 80,
                                     '3/5 timeframes agree', ['coinbase'],
                                     _thesis()) is None


def test_swing_plan_null_when_not_tradable():
    assert nexintel.build_swing_plan('XYZ', 10.0, 5.0, 80,
                                     '5/5 timeframes agree', [],
                                     _thesis()) is None


def test_swing_plan_floors_weak_thesis_target_at_10pct():
    # Thesis target 2.4% is floored to 10% ($25 on $250); the thesis
    # stop is kept (a full daily-vol step — 7-day-appropriate).
    plan = nexintel.build_swing_plan(
        'XYZ', 10.0, 2.0, 65, '5/5 timeframes agree', ['coinbase'],
        _thesis(exp_ret=2.4, max_loss=2.0, stop=9.8, target=10.24))
    assert plan is not None
    assert plan['expected_return_pct'] == 10.0
    assert plan['take_profit'] == 11.0
    assert plan['stop_loss'] == 9.8
    assert plan['net_return_pct'] == 8.6
    assert 'floored at 10% minimum' in plan['plan_basis']
