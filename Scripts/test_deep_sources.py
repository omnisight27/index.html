#!/usr/bin/env python3
"""Deep sources tests — pure parsers + scoring, no network."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import brain
import deep_sources as ds


def test_cot_parse_net_pct():
    rows = [{'contract_market_name': 'NASDAQ MINI',
             'report_date_as_yyyy_mm_dd': '2026-12-08T00:00:00.000',
             'open_interest_all': '293296',
             'noncomm_positions_long_all': '72744',
             'noncomm_positions_short_all': '44817'},
            {'contract_market_name': 'NASDAQ MINI',  # older, ignored
             'report_date_as_yyyy_mm_dd': '2026-12-01T00:00:00.000',
             'open_interest_all': '1',
             'noncomm_positions_long_all': '1',
             'noncomm_positions_short_all': '0'}]
    out = ds.parse_cot(rows)
    assert out['NQ']['net'] == 27927
    assert out['NQ']['net_pct_oi'] == 9.52
    assert out['MNQ']['net_pct_oi'] == 9.52
    assert out['NQ']['report_date'] == '2026-12-08'


def test_deep_component_crowded():
    deep = {'cot': {'NQ': {'market': 'NASDAQ MINI', 'net_pct_oi': 32.0,
                           'report_date': '2026-12-08'}}}
    pts, note = ds.deep_component('NQ', deep, 1)
    assert pts == -8.0 and 'COT' in note  # crowded long hurts longs
    pts_s, _ = ds.deep_component('NQ', deep, -1)
    assert pts_s == 8.0  # short fuel
    deep2 = {'cot': {'GC': {'market': 'GOLD', 'net_pct_oi': -20.0,
                            'report_date': '2026-12-08'}}}
    pts2, _ = ds.deep_component('GC', deep2, 1)
    assert pts2 == 5.0  # crowded short = squeeze fuel
    pts3, note3 = ds.deep_component('WLFI', deep, 1)
    assert pts3 == 0.0 and 'scores 0' in note3  # missing never confirms


def test_macro_weather_quake_parsers():
    bls = ds.parse_bls({'Results': {'series': [
        {'seriesID': 'CUSR0000SA0', 'data': [
            {'year': '2026', 'periodName': 'November', 'value': '337.196'}]}]}})
    assert bls['cpi']['value'] == 337.196
    tr = ds.parse_treasury({'data': [
        {'security_desc': 'Treasury Bills', 'avg_interest_rate_amt': '4.101',
         'record_date': '2026-11-30'},
        {'security_desc': 'Treasury Notes', 'avg_interest_rate_amt': '3.451'}]})
    assert tr['bills_avg_rate'] == 4.101 and tr['notes_avg_rate'] == 3.451
    wx = ds.parse_weather({'properties': {'periods': [
        {'temperature': 30, 'shortForecast': 'Cold'},
        {'temperature': 55, 'shortForecast': 'Mild'}]}})
    assert wx['temp_min_f'] == 30
    q = ds.parse_quakes({'features': [
        {'properties': {'mag': 5.1}}, {'properties': {'mag': 6.0}}]})
    assert q == {'count_m5_7d': 2, 'max_mag': 6.0}


def test_build_fail_open_and_seal():
    def boom():
        raise RuntimeError('down')
    rep = ds.build(fetchers={'cot': boom, 'bls': lambda: {'cpi': {}},
                             'treasury': lambda: {}, 'weather': lambda: {},
                             'quakes': lambda: {}})
    assert rep['cot'] == {} and 'cot' in rep['errors']
    assert len(rep['seal']['hash']) == 64


def test_calibration_evidence_weighting():
    # Bucket with many decisive pulls harder than lane with few.
    strong = brain.calibrate(80, 67.8, 45.5, bucket_n=100, lane_decisive=3)
    weak = brain.calibrate(80, 67.8, 45.5, bucket_n=3, lane_decisive=100)
    assert strong < weak
    assert strong <= 45.5 + 25  # still shrunk toward reality
    plain = brain.calibrate(80, None, None)
    assert plain == 80.0


if __name__ == '__main__':
    for name, fn in sorted(list(globals().items())):
        if name.startswith('test_'):
            fn()
            print('PASS', name)
    print('deep sources tests OK')
