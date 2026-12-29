#!/usr/bin/env python3
"""Bounded W-B smoke only. Not the 35-record W-C experiment."""
import argparse
import copy
from datetime import datetime
import json
from pathlib import Path
import subprocess
import time
import bridge as b
w=b.w


def tiny_input():
    return {'graph':{'priority_convention':'larger numeric value = higher priority','timing_unit':'ms'},
        'nodes':[{'id':i,'period':T,'deadline':T,'execution_time':C,'wcrt_bound':L,'core':i,'priority':i}
            for i,T,C,L in [(0,10,1.001,3.001),(1,20,1,4),(2,20,1,7)]],
        'links':[{'source':0,'target':2},{'source':1,'target':2}],'ECs':[[0,2],[1,2]]}


def run(out,timeout=5,resume=False):
    out=Path(out).resolve();manifest=json.loads((out/'build_manifest.json').read_text());bins=manifest['paths']
    for name,path in bins.items():
        if w.sha(path)!=manifest['binary_sha256'][name]:raise ValueError('Built binary changed')
    smoke=out/'smoke'
    config=dict(input_sha256=w.sha(w.INPUT),timeout=timeout,binary_sha256=manifest['binary_sha256'])
    if smoke.exists() and not resume:raise ValueError('Smoke exists; use --resume for incomplete verification')
    smoke.mkdir(exist_ok=True);records={};start=time.perf_counter()
    if resume:
        if json.loads((smoke/'config.json').read_text())!=config:raise ValueError('Smoke configuration changed')
        records=json.loads((smoke/'summary.json').read_text())
    else:w.write_json(smoke/'config.json',config)
    def done(name):return name in records and (records[name].get('valid') or records[name].get('status')=='passed')
    def output(name):
        path=smoke/name
        if path.exists():
            attempt=1
            while path.with_name(path.name+f'.attempt{attempt}').exists():attempt+=1
            path.rename(path.with_name(path.name+f'.attempt{attempt}'))
        return path
    def save(name,record):
        records[name]=record;w.write_json(smoke/'summary.json',records)
        print(name,record.get('status','checked'),record.get('metrics',{}),flush=True)
    fg,data,validation=w.validate_input();w.write_json(smoke/'input_validation.json',validation)
    csv,side=b.export_flet(fg,data,smoke/'input')
    for name,cmd in [('fixed_wcrt_probe',[bins['fixed_wcrt_probe'],str(csv),str(side)]),
                     ('ordinary_example',[bins['RunPaperExampleRTDA.run']])]:
        if done(name):continue
        with (smoke/f'{name}.log').open('w') as stream:
            result=subprocess.run(cmd,stdout=stream,stderr=subprocess.STDOUT,timeout=60)
        if result.returncode:raise RuntimeError(name+' failed')
        save(name,dict(status='passed'))
    if not done('defLET'):save('defLET',dict(valid=True,metrics=b.evaluate(fg),memory=b.memory_of(fg,data),configuration=w.configuration(fg)))
    for method in ('LocalTD','GlobalTD','DART'):
        if done('waters_flet_'+method):continue
        current=copy.deepcopy(fg);record=b.run_flet(current,data,output('waters_flet_'+method),bins,method,timeout=2,threads=2)
        if not record['valid']:raise RuntimeError('WATERS fLET smoke failed: '+method)
        record['memory']=b.memory_of(current,data);save('waters_flet_'+method,record)
    for layered in (False,True):
        current=copy.deepcopy(fg);name='waters_'+('Lyr' if layered else '1L')+'_Edge'
        if done(name):continue
        record=b.run_fglet(current,w.INPUT,output(name),bins['cp_milp_cplex_solver'],layered=layered,timeout=timeout)
        if not record['valid']:raise RuntimeError(name+' invalid')
        record['memory']=b.memory_of(current,data);save(name,record)
    # Full WATERS Joint graph is deliberately not constructed in this smoke;
    # candidate bounds are checked directly, then the complete path on a tiny DAG.
    save('waters_joint_wcrt',b.joint_preflight(fg,w.INPUT))
    if not done('waters_two_stage_Edge'):
        dart=records['waters_flet_DART'];current=w.restore(w.INPUT,json.loads(json.dumps(dart['configuration'])))
        guard=b.evaluate(current)['mda_ticks']
        if guard>b.evaluate(fg)['mda_ticks']:raise RuntimeError('DART worsened WATERS MDA')
        record=b.run_fglet(current,w.INPUT,output('waters_two_stage_Edge'),bins['cp_milp_cplex_solver'],
                           guard_ticks=guard,timeout=timeout)
        if not record['valid']:raise RuntimeError('WATERS two-stage invalid')
        record['memory']=b.memory_of(current,data);save('waters_two_stage_Edge',record)
    small=smoke/'small.yaml';small.write_text(w.yaml.safe_dump(tiny_input(),sort_keys=False));base,d=w.load_fg(small)
    for method in ('LocalTD','GlobalTD','DART'):
        if done('small_flet_'+method):continue
        current=copy.deepcopy(base);record=b.run_flet(current,d,output('small_flet_'+method),bins,method,timeout=timeout)
        if not record['valid']:raise RuntimeError('Small fLET smoke failed')
        save('small_flet_'+method,record)
    graph=b.joint.build_graph(base,str(small))
    if graph['q_lower_by_task']['t_2']!=-13000:raise RuntimeError('Joint ignored fixed L')
    for granularity in ('Edge','EdgeJob'):
        current=copy.deepcopy(base);name='small_'+granularity
        if done(name):continue
        record=b.run_fglet(current,small,output(name),bins['cp_milp_cplex_solver'],granularity=granularity,timeout=timeout)
        if not record['valid']:raise RuntimeError(name+' invalid')
        record['memory']=b.memory_of(current,d);save(name,record)
    if not done('small_joint'):
        current=copy.deepcopy(base);record=b.run_joint(current,small,output('small_joint'),bins['cp_milp_cplex_solver'],timeout=timeout)
        if not record['valid']:raise RuntimeError('Joint smoke invalid')
        record['memory']=b.memory_of(current,d);save('small_joint',record)
    dart=records['small_flet_DART'];snapshot=json.loads(json.dumps(dart['configuration']))
    dart_metrics=b.evaluate(w.restore(small,snapshot));default=b.evaluate(base)
    if dart_metrics['mda_ticks']>default['mda_ticks']:raise RuntimeError('DART worsened MDA')
    for lam in (0,1):
        current=w.restore(small,snapshot);name=f'small_two_stage_lambda_{lam}'
        guard=dart_metrics['mda_ticks']+lam*(default['mda_ticks']-dart_metrics['mda_ticks'])
        if done(name):continue
        record=b.run_fglet(current,small,output(name),bins['cp_milp_cplex_solver'],granularity='EdgeJob',guard_ticks=guard,timeout=timeout)
        if not record['valid']:raise RuntimeError(name+' invalid')
        record['memory']=b.memory_of(current,d);save(name,record)
    wa=records['waters_1L_Edge'];wb=records['waters_Lyr_Edge']
    if wa['solver_summary']['td_certified_per_model'] and wb['solver_summary']['td_certified_per_model']:
        if wa['metrics']['td_ticks']!=wb['metrics']['td_ticks']:raise RuntimeError('No-fork 1L/Lyr optimum mismatch')
    w.write_json(out/'completion.json',dict(status='W-B-smoke-passed',formal_experiment_started=False,
        verification_resume_wall_time_sec=time.perf_counter()-start,records=len(records),finished_at=datetime.now().isoformat()))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--run-dir',type=Path,required=True)
    p.add_argument('--timeout',type=int,default=5);p.add_argument('--resume',action='store_true');a=p.parse_args();run(a.run_dir,a.timeout,a.resume)
