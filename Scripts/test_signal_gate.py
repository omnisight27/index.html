#!/usr/bin/env python3
"""Signal gate tests (Dec 12 fix): coil + psych/positioning +
calibration bucket actual>=60/30 decisive, shadow-only always."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import signal_gate as sg

PSYCH_ACCUM = {'scare_score': 2, 'fear_greed_crypto': 7,
               'stages': {'panic': True, 'accumulation': True}}
PSYCH_FLAT = {'scare_score': 0, 'fear_greed_crypto': 50, 'stages': {}}
CALIB_BAD = {'buckets': [{'bucket': '60-69', 'stated_mid_pct': 65,
                          'actual_win_rate': 45.5, 'decisive': 11},
                         {'bucket': '70-79', 'stated_mid_pct': 75,
                          'actual_win_rate': 50.0, 'decisive': 2}]}
CALIB_GOOD = {'buckets': [{'bucket': '60-69', 'stated_mid_pct': 65,
                           'actual_win_rate': 63.3, 'decisive': 30}]}
SIG = {'asset': 'AAA', 'direction': 'LONG', 'confidence': 65,
       'coiled': True, 'balance_score': 0.8}


def test_raw_never_alerts():
    v = sg.evaluate(SIG, psych=PSYCH_ACCUM, calibration=CALIB_GOOD)
    assert v['alert'] is False and v['shadow_only'] is True


def test_no_coil_no_confirm():
    v = sg.evaluate({**SIG, 'coiled': False, 'balance_score': 0.4},
                    psych=PSYCH_ACCUM, calibration=CALIB_GOOD)
    assert not v['confirmed'] and not v['counts']


def test_coil_plus_psych_confirmed_but_calib_blocks_count():
    # Live Dec 12 numbers: 60-69 stated ~65 hit 45.5, 11 decisive.
    v = sg.evaluate(SIG, psych=PSYCH_ACCUM, calibration=CALIB_BAD)
    assert v['confirmed'] and not v['counts']
    assert not v['calibration_ok']


def test_counts_when_all_three():
    v = sg.evaluate(SIG, psych=PSYCH_ACCUM, calibration=CALIB_GOOD)
    assert v['confirmed'] and v['counts'] and v['alert'] is False


def test_positioning_alone_confirms():
    v = sg.evaluate(SIG, psych=PSYCH_FLAT, pos_direction='LONG',
                    pos_band='hl_squeeze', calibration=CALIB_GOOD)
    assert v['confirmed'] and v['positioning_ok'] and v['counts']


def test_positioning_opposing_no_confirm():
    v = sg.evaluate(SIG, psych=PSYCH_FLAT, pos_direction='SHORT',
                    pos_band='hl_crowded', calibration=CALIB_GOOD)
    assert not v['confirmed']


def test_missing_data_never_confirms():
    v = sg.evaluate(SIG, psych=None, calibration=None)
    assert not v['confirmed'] and not v['counts']


def test_calibration_actual_below_60_fails_even_with_n():
    cal = {'buckets': [{'bucket': '60-69', 'actual_win_rate': 59.9,
                        'decisive': 100}]}
    ok, d = sg.calibration_ok(65, cal)
    assert not ok and d['actual_win_rate'] == 59.9


def test_short_euphoria():
    v = sg.evaluate({**SIG, 'direction': 'SHORT'},
                    psych={'fear_greed_crypto': 80, 'stages': {}},
                    calibration=CALIB_GOOD)
    assert v['confirmed']


def test_lane_report_confirmed_vs_raw():
    rec = ([{'kind': 'signal_confirmed', 'status': 'won',
             'paper_pnl': 28.0}] * 7
           + [{'kind': 'signal_confirmed', 'status': 'lost',
               'paper_pnl': -35.0}] * 3
           + [{'kind': 'signal_raw', 'status': 'won',
               'paper_pnl': 28.0}] * 4
           + [{'kind': 'signal_raw', 'status': 'lost',
               'paper_pnl': -35.0}] * 6)
    r = sg.lane_report(rec)
    assert r['confirmed']['win_rate'] == 70.0
    assert r['raw']['win_rate'] == 40.0
    assert '70.0%' in r['line'] and '40.0%' in r['line']


if __name__ == '__main__':
    fns = [v for k, v in sorted(globals().items())
           if k.startswith('test_')]
    for fn in fns:
        fn()
        print('ok', fn.__name__)
    print(f'{len(fns)}/{len(fns)} signal-gate tests pass')
