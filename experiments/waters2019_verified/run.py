#!/usr/bin/env python3
"""Check the WATERS task model or run its offline optimization."""
from __future__ import annotations
import argparse
import copy
from datetime import datetime
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import shutil
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
import yaml
import FgLET
import fixed_wcrt

INPUT = ROOT/'benchmarks/waters2019_time_triggered_dag_wcrt_verified.yaml'
INSTRUCTIONS = ROOT/'benchmarks/WATERS.md'
EXPECTED = [
    ('Lidar_Grabber',33,'10.868','10.868',5,8),
    ('Localization',400,'294.808','294.808',4,7),
    ('CANbus_polling',10,'0.632','2.590',1,1),
    ('EKF',15,'5.011','5.011',0,3),
    ('SFM',33,'31.055','31.055',3,4),
    ('Lane_detection',66,'42.238','63.974',5,6),
    ('Detection',200,'4.958','186.101',0,0),
    ('Planner',15,'13.939','13.939',2,2),
    ('DASM',5,'1.958','1.958',1,5),
]
EDGES = {(0,1),(0,7),(1,3),(2,1),(2,3),(2,7),(3,7),(4,7),(5,7),(6,7),(7,8)}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(value,indent=2,ensure_ascii=False,allow_nan=False)+'\n')
    tmp.replace(path)


def load_fg(path=INPUT):
    data=yaml.safe_load(Path(path).read_text())
    fg=fixed_wcrt.load_data(data,path)
    seen=set()
    for edge in data['links']:
        pair=(edge['source'],edge['target'])
        if pair in seen or pair[0]==pair[1]:raise ValueError('Duplicate edge or self-loop')
        seen.add(pair)
        p,i=(fg.get_task(f't_{j}') for j in pair)
        i.setPredR(p.name,0,optFlag=False)
    for chain in data['ECs']:
        if not chain or len(set(chain))!=len(chain) or any(e not in seen for e in zip(chain,chain[1:])):
            raise ValueError('Invalid effect chain')
        fg.add_chain(FgLET.EffectChain([fg.get_task(f't_{j}') for j in chain]))
    return fg,data


def validate_input(path=INPUT):
    fg,data=load_fg(path)
    nodes={n['id']:n for n in data['nodes']}
    if set(nodes)!=set(range(9)) or len(data['links'])!=11 or {(e['source'],e['target']) for e in data['links']}!=EDGES:
        raise ValueError('Expected the verified 9-task/11-edge WATERS graph')
    if data['graph'].get('hyperperiod')!=13200 or fg.time_scale!=1000 or fg.time_unit!='ms':
        raise ValueError('Unexpected hyperperiod or timing precision/unit')
    if data['graph'].get('cpu_scheduling')!='partitioned preemptive fixed-priority' or data['graph'].get('let_instantiation')!='defLET':
        raise ValueError('Unexpected scheduling/LET model')
    for idx,(name,T,C,L,core,prio) in enumerate(EXPECTED):
        n=nodes[idx]
        actual=(n['name'],n['period'],Fraction(str(n['execution_time'])),Fraction(str(n['wcrt_bound'])),n['core'],n['priority'])
        if actual!=(name,T,Fraction(C),Fraction(L),core,prio) or n['deadline']!=T or n.get('phase',0)!=0:
            raise ValueError(f'Unexpected verified task parameters: {name}')
        if n['accelerated']!=(idx==6) or n.get('schedulable') is not True:
            raise ValueError('Unexpected acceleration/schedulability declaration')
        if n.get('processor_type')!=('A57' if core<4 else 'Denver'):
            raise ValueError('Unexpected processor type')
        if idx==6:
            if n.get('accelerator')!='GPU' or n.get('accelerator_execution_time')!=116 or n.get('suspension_time')!=116:
                raise ValueError('Detection must be the sole GPU user with 116 ms suspension')
        elif n.get('suspension_time',0)!=0 or n.get('accelerator_execution_time',0)!=0:
            raise ValueError('Unexpected suspension/accelerator demand')
    pred={i:[] for i in nodes};succ={i:[] for i in nodes}
    for p,i in EDGES:pred[i].append(p);succ[p].append(i)
    chains=[]
    def walk(path):
        if path[-1]==8:chains.append(path);return
        for i in succ[path[-1]]:walk(path+[i])
    for i in nodes:
        if not pred[i]:walk([i])
    if len(chains)!=8 or sorted(chains)!=sorted(data['ECs']):raise ValueError('Incorrect source-to-DASM effect chains')
    H=math.lcm(*(t.T for t in fg.tasks.values()))
    if H!=13200*fg.time_scale:raise ValueError('Incorrect derived hyperperiod')
    non_source_forks=[i for i in nodes if pred[i] and len(succ[i])>1]
    if non_source_forks:raise ValueError('Unexpected non-source fork')
    # Independent fixed point, not the optimizer's fixed-WCRT lookup.
    rows=[];cpu_u={}
    for core in sorted({n['core'] for n in nodes.values()}):
        group=sorted([n for n in nodes.values() if n['core']==core],key=lambda n:-n['priority'])
        cpu_u[core]=float(sum((Fraction(str(n['execution_time']))/n['period'] for n in group),Fraction()))
        for index,n in enumerate(group):
            hp=group[:index]
            if any(h.get('suspension_time',0) for h in hp):raise ValueError('This validation recurrence requires non-suspending interferers')
            base=Fraction(str(n['execution_time']))+Fraction(str(n.get('suspension_time',0)))
            r=base;steps=[r]
            while True:
                nxt=base+sum(math.ceil(r/h['period'])*Fraction(str(h['execution_time'])) for h in hp)
                if nxt==r:break
                if nxt>n['deadline']:raise ValueError('Input RTA exceeds deadline')
                r=nxt;steps.append(r)
            if r!=Fraction(str(n['wcrt_bound'])):raise ValueError('Supplied WCRT differs from independent recurrence')
            rows.append({'id':n['id'],'name':n['name'],'core':core,'processor_id':core+1,'priority':n['priority'],
                         'cpu_c_ms':n['execution_time'],'wcrt_ms':float(r),'deadline_ms':n['deadline'],
                         'slack_ms':float(n['deadline']-r),'fixed_point_ms':[float(v) for v in steps]})
    check_configuration(fg)
    report={'status':'validated','optimization_executed':False,'input_sha256':sha(path),'wcrt_mode':'fixed',
            'ticks_per_ms':fg.time_scale,'nodes':9,'edges':11,'effect_chains':8,'sink_id':8,'hyperperiod_ms':13200,
            'non_source_forks':non_source_forks,'candidate_edges':sorted([list(e) for e in EDGES if not pred[e[0]]]),
            'jobs_per_hyperperiod':sum(H//t.T for t in fg.tasks.values()),
            'priority_order':fg.fixed_priority_order,'core_to_processor_id':{k:k+1 for k in cpu_u},
            'cpu_utilization_by_core':cpu_u,'gpu_utilization':0.58,'tasks':sorted(rows,key=lambda r:r['id']),
            'source':fg.fixed_wcrt_source}
    return fg,data,report


def check_configuration(fg):
    bounds=FgLET._compute_rm_wcrt_by_task(fg)
    H=math.lcm(*(t.T for t in fg.tasks.values()))
    for name,t in fg.tasks.items():
        if any(type(getattr(t,k)) is not int for k in ('T','C','D','phi')) or not 0<=t.phi<t.T or not t.C<=t.D<=t.T:
            raise ValueError(f'Invalid task timing: {name}')
        delay=0
        for p,(_,meta) in t.R.items():
            if p not in fg.tasks:raise ValueError('Unknown predecessor')
            n=meta.get('job_mod_n',H//t.T)
            if type(n) is not int or n<1 or (H//t.T)%n:raise ValueError('Invalid read-offset repetition period')
            if any(type(j) is not int or not 0<=j<n for j in meta.get('job_mod_R',{})):
                raise ValueError('Read-offset job key is outside its repetition period')
            offsets=[t.getR(p,j) for j in range(n)]
            if any(type(r) is not int for r in offsets):raise ValueError('Read offset must retain integer tick precision')
            if any(t.T+offsets[(j+1)%n]-r<0 for j,r in enumerate(offsets)):raise ValueError('Read order violated')
            delay=max(delay,max(offsets))
        if delay+bounds[name]>t.D:raise ValueError(f'Physical release + fixed WCRT exceeds deadline: {name}')
    return True


def configuration(fg):
    check_configuration(fg)
    return {'schema_version':1,'wcrt_mode':'fixed','time_scale':fg.time_scale,'time_unit':fg.time_unit,
            'fixed_wcrt_by_task':dict(fg.fixed_wcrt_by_task),'fixed_wcrt_assumptions':copy.deepcopy(fg.fixed_wcrt_assumptions),
            'fixed_wcrt_source':copy.deepcopy(fg.fixed_wcrt_source),'priority_order':list(fg.fixed_priority_order),
            'tasks':{name:{'D':t.D,'phi':t.phi,'R':copy.deepcopy(t.R),'singleR':t.singleR} for name,t in fg.tasks.items()}}


def restore(path,snapshot):
    fg,_=load_fg(path)
    initial=configuration(fg)
    for key in ('schema_version','wcrt_mode','time_scale','time_unit','fixed_wcrt_by_task','fixed_wcrt_assumptions','fixed_wcrt_source','priority_order'):
        if snapshot.get(key)!=initial[key]:raise ValueError(f'Snapshot changed fixed input: {key}')
    if set(snapshot['tasks'])!=set(fg.tasks):raise ValueError('Snapshot task set changed')
    for name,params in snapshot['tasks'].items():
        t=fg.tasks[name]
        if set(params['R'])!=set(t.R):raise ValueError('Snapshot communication edges changed')
        t.D=params['D'];t.phi=params['phi']
        if type(params.get('singleR')) is not bool:raise ValueError('Invalid read granularity state')
        t.singleR=params['singleR']
        t.R=copy.deepcopy(params['R'])
        for p,(value,meta) in t.R.items():
            if 'job_mod_R' in meta:
                restored={}
                for k,v in meta['job_mod_R'].items():
                    j=int(k)
                    if str(j)!=str(k) or j in restored:raise ValueError('Invalid job key')
                    restored[j]=v
                meta['job_mod_R']=restored
            t.R[p]=(value,meta)
    check_configuration(fg)
    return fg


def prepare(path,out):
    fg,_,report=validate_input(path)
    out=Path(out).resolve()
    if out.exists():raise ValueError('Use a fresh directory; previous results are preserved')
    out.mkdir(parents=True)
    shutil.copy2(path,out/'benchmark_input.yaml')
    shutil.copy2(INSTRUCTIONS,out/INSTRUCTIONS.name)
    files=[ROOT/'FgLET.py',ROOT/'libfglet.so',INSTRUCTIONS,*sorted(HERE.glob('*.py')),*sorted(HERE.glob('*.md'))]
    hashes={str(p.relative_to(ROOT)):sha(p) for p in files}
    for p in files:
        dest=out/'code_snapshot'/p.relative_to(ROOT);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,dest)
    write_json(out/'validation.json',report)
    lines=['W-A INPUT VALIDATION: PASS (no optimization executed)',f'9 tasks / 11 edges / 8 chains; H=13200 ms; 1000 ticks/ms',
           'CPU WCET and fixed WCRT remain separate; original core -> processor_id = core + 1.']
    for r in report['tasks']:lines.append(f"{r['name']}: C={r['cpu_c_ms']:.3f}, L={r['wcrt_ms']:.3f}, D={r['deadline_ms']}, slack={r['slack_ms']:.3f} ms")
    (out/'validation.txt').write_text('\n'.join(lines)+'\n')
    write_json(out/'initial_configuration.json',configuration(fg))
    write_json(out/'deployment_map.json',{'core_to_processor_id':report['core_to_processor_id'],'priority_order':report['priority_order'],'tasks':report['tasks']})
    write_json(out/'run_config.json',{'stage':'W-A','optimization_executed':False,'input_sha256':report['input_sha256'],
        'created_at':datetime.now().astimezone().isoformat(),'sources':hashes,'next_stage':'W-B; this is not a frozen formal optimization run'})
    write_json(out/'completion.json',{'status':'input-validated','stage':'W-A','optimization_executed':False})
    print(out)
    return out


def main():
    if len(sys.argv)>1 and sys.argv[1] in ('prepare-run','start','status','stop','retry','finalize'):
        import workflow
        try:
            workflow.main()
        except (ValueError, RuntimeError) as exc:
            raise SystemExit(f'WATERS error: {exc}') from None
        return
    parser=argparse.ArgumentParser(description=__doc__,
        epilog='Optimization commands: prepare-run, start, status, stop, retry, finalize. '
               'Use COMMAND --help for options. See benchmarks/WATERS.md for the full sequence.')
    sub=parser.add_subparsers(dest='command',required=True)
    for command in ('validate','prepare'):
        p=sub.add_parser(command);p.add_argument('--input',type=Path,default=INPUT)
        if command=='prepare':p.add_argument('--run-dir',type=Path)
    args=parser.parse_args()
    if args.command=='validate':
        _,_,report=validate_input(args.input);print(json.dumps(report,indent=2,ensure_ascii=False))
    else:
        out=args.run_dir or ROOT/'experiments/runs'/('run_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'-waters2019-verified-prepare')
        prepare(args.input,out)

if __name__=='__main__':main()
