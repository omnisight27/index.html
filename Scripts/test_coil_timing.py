import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coil_timing, intraday
from datetime import datetime, timezone, timedelta

def test_charge_map():
    assert coil_timing.horizon_for_charge(90)==24
    assert coil_timing.horizon_for_charge(75)==24
    assert coil_timing.horizon_for_charge(60)==72
    assert coil_timing.horizon_for_charge(30)==168
    assert coil_timing.horizon_for_charge(None)==72

def test_expired_analysis():
    rec=[{'kind':'setup','status':'expired','never_triggered':True},
         {'kind':'setup','status':'expired','never_triggered':False},
         {'kind':'setup','status':'won'}]
    cum={'setup|LONG|na|neutral':{'graded':10,'wins':2,'losses':1,'expired':7,'never_triggered':6}}
    a=coil_timing.expired_analysis(rec,cum)
    assert a['graded']==13 and a['expired']==9 and a['never_triggered']==7
    assert a['triggered_expired']==2

def test_variant_best_by_proof():
    rows=[]
    for i in range(35):
        rows.append({'kind':'coil_timing','horizon':'72h','status':'won' if i<25 else 'lost','paper_pnl':28 if i<25 else -35,'coil_timing':{'outcome':'break','days_to_break':2.0}})
    for i in range(35):
        rows.append({'kind':'coil_timing','horizon':'24h','status':'won' if i<10 else 'lost','paper_pnl':28 if i<10 else -35})
    r=coil_timing.variant_report(rows)
    assert r['best_by_proof']=='72h'
    assert r['variants']['72h']['avg_days_to_break']==2.0
    assert r['variants']['7d']['graded']==0

def test_no_promotion_under_30():
    rows=[{'kind':'coil_timing','horizon':'7d','status':'won','paper_pnl':28} for _ in range(10)]
    r=coil_timing.variant_report(rows)
    assert r['best_by_proof'] is None and r['provisional_leader']=='7d'

def test_plan_windows():
    assert intraday.build_coil_plan(100,4.0,charge_score=90)['horizon_h']==24
    assert intraday.build_coil_plan(100,4.0,charge_score=60)['horizon_h']==72
    assert intraday.build_coil_plan(100,4.0,charge_score=20)['horizon_h']==168
    assert intraday.build_accum_plan(100,4.0,range_high=103)['horizon_h']==72
    plan=intraday.build_coil_plan(100,4.0,charge_score=20)
    assert intraday._iso_parse(plan['exit_at']) > datetime.now(timezone.utc)+timedelta(days=6)

def test_candidates_sealed_paired():
    now=datetime(2026,12,12,tzinfo=timezone.utc)
    coils=[{'asset':'STRK','name':'Starknet','price':0.038,'tradable':['coinbase'],'balance_score':0.817,'coil_charge':{'score':21}}]
    c=intraday.proof_coil_timing_candidates(coils,{},now,'risk_off')
    assert [x['horizon'] for x in c]==['24h','72h','7d']
    assert all(x['seal']['hash'] for x in c)
    assert len({x['id'] for x in c})==3

def test_grading_days_to_break():
    now=datetime(2026,12,12,tzinfo=timezone.utc)
    coils=[{'asset':'STRK','price':100,'tradable':['coinbase'],'coil_charge':{'score':80}}]
    rec=intraday.proof_coil_timing_candidates(coils,{},now,'neutral')
    charts={'STRK':[[int((now+timedelta(hours=h)).timestamp()*1000),100+h*0.2] for h in range(0,50)]}
    intraday.proof_grade(rec,{'STRK':{'price':105}},charts,now+timedelta(hours=49))
    by={e['horizon']:e for e in rec}
    assert by['72h']['status']=='won'
    assert by['72h']['coil_timing']['outcome']=='break'
    assert by['72h']['coil_timing']['days_to_break']>0
