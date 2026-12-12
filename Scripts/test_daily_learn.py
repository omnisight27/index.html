"""Tests for daily_learn — synthetic ledgers, no network."""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
import daily_learn as dl

NOW = datetime(2026, 12, 12, 19, 15, tzinfo=timezone.utc)


def fixture():
    intraday = {
        'coils': [{'asset': 'STRK'}],
        'psych': {'scare_score': 2, 'fear_greed_crypto': 7,
                  'stages': {'panic': True, 'accumulation': True},
                  'plain': 'Fear building'},
        'grants': {'hit_counts': {'nonprofit': 426, 'small_business': 383},
                   'plain': '809 open',
                   'rows': [{'fit_score': 70, 'title': 'HUD ROSS',
                             'close_date': '01/05/2027'}]},
        'hyperliquid': {'STRK': {}},
        'finra_short_volume': {'date': '2026-12-11'},
        'deribit': {'BTC': {'atm_iv': 62.98, 'skew_25d': 15.04}},
        'proof': {'stats': {
            'by_kind': {
                'setup': {'wins': 40, 'losses': 19, 'expired': 366,
                          'open': 6, 'paper_pnl_total': 1141.73},
                'mover': {'wins': 69, 'losses': 169, 'expired': 39,
                          'open': 3, 'paper_pnl_total': -792.97},
                'signal': {'wins': 10, 'losses': 15, 'expired': 10,
                           'open': 0, 'paper_pnl_total': -190.33},
            },
            'calibration': {'line': 'too few decisive calls yet'},
            'stock_scoreboard': [{'wins': 113, 'losses': 117, 'expired': 120,
                                  'open': 10, 'paper_pnl_total': -292.0}],
            'commodity_scoreboard': [{'wins': 0, 'losses': 10, 'expired': 0,
                                      'open': 9, 'paper_pnl_total': -83.6}],
            'psych_scoreboard': [
                {'kind': 'coil_charge', 'wins': 1, 'losses': 1,
                 'expired': 0, 'paper_pnl_total': -7.0},
                {'kind': 'hl_coil', 'wins': 0, 'losses': 0,
                 'expired': 0, 'paper_pnl_total': 0}],
        }},
    }
    futures = {'all_time': {'graded': 0, 'decisive': 0, 'wins': 0,
                            'losses': 0, 'expired': 0,
                            'win_rate_pct': None, 'avg_r': None},
               'what_failed': [], 'shadow_params': {'coiled_threshold': 0.7},
               'promotion': {'ready_for_nic_review': False}}
    return intraday, futures


def test_all_lanes_decisions():
    r = dl.build(*fixture(), now=NOW)
    lanes = {ln['lane']: ln for ln in r['lanes']}
    assert list(lanes) == ['crypto_coils', 'crypto_movers', 'crypto_signals',
                           'stocks', 'commodities', 'futures',
                           'derivatives_positioning', 'psychology', 'grants']
    assert lanes['crypto_coils']['decision'] == 'buy_lane'
    assert lanes['crypto_coils']['win_pct'] == 67.8
    assert lanes['crypto_movers']['decision'] == 'kill'
    # signals: 25 decisive <30 -> shadow, not kill (sample, not record)
    assert lanes['crypto_signals']['decision'] == 'shadow'
    assert lanes['stocks']['decision'] == 'shadow'
    assert lanes['commodities']['decision'] == 'shadow'
    assert lanes['futures']['decision'] == 'shadow'
    assert lanes['grants']['context']['top_fit'] == 70
    for ln in r['lanes']:
        assert ln['what_failed'] and ln['correction_shadow_only']
        assert 'shadow' in ln['correction_shadow_only'].lower() or \
            ln['lane'] == 'crypto_coils'


def test_decide_guardrails():
    weak = {'decisive': 100, 'win_pct': 90.0, 'paper_usd': 500.0}
    assert dl.decide(weak, buy_eligible=False) == 'shadow'  # never auto-buy
    assert dl.decide(weak, buy_eligible=True) == 'buy_lane'
    small = {'decisive': 5, 'win_pct': 0.0, 'paper_usd': -100.0}
    assert dl.decide(small) == 'shadow'  # too few to kill
    dead = {'decisive': 50, 'win_pct': 30.0, 'paper_usd': -100.0}
    assert dl.decide(dead) == 'kill'


def test_summary_and_fail_open():
    r = dl.build(*fixture(), now=NOW)
    assert 'crypto_coils: 67.8% wins' in r['summary_plain']
    assert 'SHADOW thresholds only' in r['summary_plain']
    empty = dl.build({}, {}, now=NOW)  # fail-open, all lanes collecting
    assert len(empty['lanes']) == 9
    assert all(ln['decision'] == 'shadow' for ln in empty['lanes'])
