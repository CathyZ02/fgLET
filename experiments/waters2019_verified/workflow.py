#!/usr/bin/env python3
"""Build and run the WATERS 2019 optimization from a frozen source snapshot."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime
from fractions import Fraction
import argparse
import copy
import csv
import fcntl
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from unittest.mock import patch
import run as w

LAMBDA=['0','0.05','0.10','0.15','0.20','0.25','0.30','0.35','0.40','0.45','0.50','0.75','1']


def now():return datetime.now().astimezone().isoformat()
def read(p):return json.loads(Path(p).read_text())
def digest(obj):return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def frozen_entry(out):return Path(out)/'code_snapshot/experiments/waters2019_verified/workflow.py'
def record_path(out,key):return Path(out)/'records'/f'{key}.json'


def matrix(paper_grid=False):
    grid = [f"{k/20:.2f}".rstrip("0").rstrip(".") for k in range(21)] if paper_grid else LAMBDA
    rows=[dict(id='defLET',kind='reference',method='defLET',group='A')]
    rows += [dict(id='fLET-'+m,kind='flet',method='fLET-'+m,objective=m,group='A') for m in ('DART','LocalTD','GlobalTD')]
    rows += [dict(id=f'fgLET-{scope}-{g}',method=f'fgLET-{scope}-{g}',kind='fglet',scope=scope,granularity=g,group='A')
             for scope in ('1L','Lyr') for g in ('Edge','EdgeJob')]
    rows += [dict(id=f'two-stage-{g}_lambda_{float(lam):.2f}'.replace('.','p'),method=f'fLET-DART → fgLET-Lyr-{g}',
                  kind='two-stage',scope='Lyr',granularity=g,lambda_value=lam,group='B',dependency='fLET-DART')
             for lam in grid for g in ('Edge','EdgeJob')]
    rows += [dict(id='fgLET-Joint-EdgeJob',method='fgLET-Joint-EdgeJob',kind='joint',group='C')]
    return rows


def load_config(out,verify=True):
    out=Path(out)
    if not (out/'run_config.json').is_file():
        raise ValueError(f'No prepared optimization in {out}. Run prepare-run first.')
    config=read(out/'run_config.json')
    if 'matrix' not in config:
        raise ValueError(f'{out} contains only the checked input. Use prepare-run with a new directory.')
    content={k:v for k,v in config.items() if k!='config_hash'}
    if digest(content)!=config['config_hash']:raise ValueError('Frozen run_config changed')
    if verify:
        for rel,expected in config['files'].items():
            if w.sha(out/rel)!=expected:raise ValueError('Frozen file changed: '+rel)
    return config


def read_record(out,config,spec):
    path=record_path(out,spec['id'])
    if not path.exists():return None
    record=read(path)
    if record.get('config_hash')!=config['config_hash'] or record.get('id')!=spec['id'] or not record.get('complete'):
        raise ValueError('Incompatible/incomplete record: '+str(path))
    if spec.get('dependency'):
        dep=record_path(out,spec['dependency'])
        if record.get('first_stage_sha256')!=(w.sha(dep) if dep.exists() else None):
            raise ValueError('Stale first-stage dependency: '+str(path))
    return record


def process_token(pid):
    try:return Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()[19]
    except (FileNotFoundError,ProcessLookupError):return None


def running(out):
    path=Path(out)/'controller.json'
    if not path.exists():return False
    info=read(path);token=process_token(info['pid'])
    if not token or token!=info.get('start_token'):return False
    try:return Path(f'/proc/{info["pid"]}/stat').read_text().rsplit(')',1)[1].split()[0]!='Z'
    except FileNotFoundError:return False


def check_build_inputs():
    """Report missing native prerequisites before creating a run directory."""
    base = w.ROOT / 'LET_OPT'
    sources = ('CMakeLists.txt', 'RunSingleFile/FixedWCRTInput.h',
               'RunSingleFile/RunFLETDART.cpp', 'RunSingleFile/RunFLETGlobalTD.cpp',
               'RunSingleFile/RunPaperExampleRTDA.cpp', 'TaskData/test_PaperExample2Chain_v2.csv')
    if any(not (base / name).is_file() for name in sources):
        raise ValueError('WATERS needs the prepared LET_OPT sources. From the project root, run '
                         'python3 baselines/prepare.py "$LET_SOURCE" "$FGLET_CPLEX_HOME" '
                         '(see baselines/README.md).')
    sdk = base / 'CPLEX'
    required = ('cplex/include/ilcplex/ilocplex.h', 'concert/include/ilconcert/iloenv.h',
                'cplex/lib/x86-64_linux/static_pic/libcplex.a',
                'cplex/lib/x86-64_linux/static_pic/libilocplex.a',
                'concert/lib/x86-64_linux/static_pic/libconcert.a')
    missing = [name for name in required if not (sdk / name).is_file()]
    if not os.access(sdk / 'cplex/bin/x86-64_linux/cplex', os.X_OK):
        missing.append('cplex/bin/x86-64_linux/cplex (executable)')
    if missing:
        raise ValueError(f'Check the LET_OPT/CPLEX link to {sdk.resolve()}. Missing ' + ', '.join(missing))
    for tool in ('cmake', 'g++'):
        if not shutil.which(tool):
            raise ValueError(f'Install {tool} and make it available on PATH before prepare-run.')


def prepare(out,timeout=1000,threads=64,workers=2,jobs=6,paper_grid=False):
    out=Path(out).resolve()
    if out.exists():raise ValueError(f'{out} already exists. Use a fresh --run-dir or resume with start.')
    check_build_inputs()
    fg,data,validation=w.validate_input();out.mkdir(parents=True)
    snapshot=out/'code_snapshot';snapshot.mkdir()
    files=[w.ROOT/'FgLET.py',w.ROOT/'libfglet.so',w.ROOT/'cp_milp_cplex_solver.cpp',w.INPUT,w.INSTRUCTIONS,
        *[p for p in w.HERE.iterdir() if p.suffix in ('.py','.cpp','.md')],
        w.ROOT/'experiments/industrial_utilization/numeric_repair.py',
        *[w.ROOT/'scripts'/p for p in ('jsa_candidate_global_model.so','plot_fglet_memory_overhead.py','plot_fglet_sbp_memory_overhead.py')]]
    for src in files:
        dest=snapshot/src.relative_to(w.ROOT);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,dest)
    for name in ('sources','RunSingleFile','cmake','tests'):
        shutil.copytree(w.ROOT/'LET_OPT'/name,snapshot/'LET_OPT'/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    shutil.copy2(w.ROOT/'LET_OPT/CMakeLists.txt',snapshot/'LET_OPT/CMakeLists.txt')
    (snapshot/'LET_OPT/CPLEX').symlink_to((w.ROOT/'LET_OPT/CPLEX').resolve(),target_is_directory=True)
    (snapshot/'LET_OPT/TaskData').mkdir()
    shutil.copy2(w.ROOT/'LET_OPT/TaskData/test_PaperExample2Chain_v2.csv',snapshot/'LET_OPT/TaskData/test_PaperExample2Chain_v2.csv')
    shutil.copy2(w.INPUT,out/'benchmark_input.yaml');shutil.copy2(w.INSTRUCTIONS,out/w.INSTRUCTIONS.name)
    # Prepared input deliberately keeps the original physical units/values.
    shutil.copy2(w.INPUT,out/'prepared_input.yaml')
    w.write_json(out/'validation.json',validation);w.write_json(out/'initial_configuration.json',w.configuration(fg))
    w.write_json(out/'deployment_map.json',{k:validation[k] for k in ('core_to_processor_id','priority_order','tasks')})
    env=os.environ.copy();env.update(PYTHONDONTWRITEBYTECODE='1',MPLCONFIGDIR=str(out/'mplcache'),OPENBLAS_NUM_THREADS='1')
    build=subprocess.run([sys.executable,'-B',str(snapshot/'experiments/waters2019_verified/build.py'),'--run-dir',str(out),'--jobs',str(jobs)],env=env)
    if build.returncode:
        raise RuntimeError('Build failed. After correcting the problem, prepare a fresh --run-dir.')
    binaries=read(out/'build_manifest.json')['paths']
    # Check the newly built, frozen baseline and fixed-WCRT interface once.
    import bridge as b
    csv_path,side=b.export_flet(fg,data,out/'build_check')
    for name,cmd in [('fixed_wcrt_probe',[binaries['fixed_wcrt_probe'],str(csv_path),str(side)]),
                     ('ordinary_example',[binaries['RunPaperExampleRTDA.run']])]:
        with (out/'build_check'/f'{name}.log').open('w') as stream:
            subprocess.run(cmd,stdout=stream,stderr=subprocess.STDOUT,timeout=60,check=True,env=env)
    files=[p for p in snapshot.rglob('*') if p.is_file() and 'mplcache' not in p.parts and '__pycache__' not in p.parts and '.mplconfig' not in p.parts]
    files += [out/'benchmark_input.yaml',out/'prepared_input.yaml',out/'build_manifest.json',out/'build/libLET_OPT.so',
              *[Path(p) for p in binaries.values()]]
    config=dict(schema_version=1,stage='W-C',created_at=now(),input_sha256=w.sha(w.INPUT),
        timeout_sec=timeout,threads=threads,workers=workers,mip_relative_gap=1e-4,
        objective='lex(min TD, min sum(abs(read adjustment)))',warm_start='none',wcrt_mode='fixed',
        memory_limit_gib=64,build_limit_sec=600,postprocess_limit_sec=600,
        solver_hard_limit_sec=timeout+60,record_hard_limit_sec=timeout+1400,
        joint_max_variables=500000,joint_max_constraints=1000000,
        binaries=binaries,matrix=matrix(paper_grid),files={str(p.relative_to(out)):w.sha(p) for p in files},
        environment={'python':sys.version,'executable':sys.executable,'cpu_count':os.cpu_count(),
                     'packages':{n:importlib.metadata.version(n) for n in ('numpy','scipy','pandas','matplotlib','PyYAML')},
                     'cplex_version':subprocess.check_output([str(w.ROOT/'LET_OPT/CPLEX/cplex/bin/x86-64_linux/cplex'),'-c','quit'],text=True).strip()},
        source_repository=str(w.ROOT), source_git_head=None, let_opt_git_head=None)
    config['config_hash']=digest(config);w.write_json(out/'run_config.json',config)
    (out/'records').mkdir();(out/'attempts').mkdir()
    w.write_json(out/'completion.json',dict(status='prepared',complete=False,expected=len(config["matrix"]),terminal=0,valid=0,formal_experiment_started=False))
    print(out,flush=True);return out


def stage(attempt,name):w.write_json(Path(attempt)/'stage.json',dict(stage=name,started_epoch=time.time(),updated_at=now()))


def envelope(config,spec):
    return dict(id=spec['id'],method=spec['method'],kind=spec['kind'],lambda_value=spec.get('lambda_value'),
        config_hash=config['config_hash'],input_sha256=config['input_sha256'],complete=True,valid=False,
        recorded_at=now(),timed_out=False,td_certified_optimal=False,memory_status='not-evaluated')


def guard_for(default,dart,lam):
    if dart['mda_ticks']>default['mda_ticks']:raise ValueError('DART MDA exceeds default; cannot interpolate')
    exact=Fraction(dart['mda_ticks'])+Fraction(lam)*(default['mda_ticks']-dart['mda_ticks'])
    # MDA is an integer number of original input ticks. This floor is exactly
    # equivalent to comparing integer MDA <= the rational budget, not coarsening.
    return exact.numerator//exact.denominator,str(exact)


def worker(out,key,attempt):
    out=Path(out).resolve();attempt=Path(attempt).resolve();config=load_config(out);spec=next(r for r in config['matrix'] if r['id']==key)
    resource.setrlimit(resource.RLIMIT_AS,(config['memory_limit_gib']*1024**3,)*2)
    import bridge as b
    record=envelope(config,spec);started=time.perf_counter();record['attempt']=str(attempt.relative_to(out))
    stage(attempt,'loading');input_path=out/'benchmark_input.yaml';fg,data=w.load_fg(input_path);default=b.evaluate(fg)
    record.update(default_metrics=default)
    try:
        guard=default['mda_ticks'];first=None
        if spec.get('dependency'):
            dep=record_path(out,spec['dependency']);record['first_stage_sha256']=w.sha(dep) if dep.exists() else None
            first=read_record(out,config,next(r for r in config['matrix'] if r['id']==spec['dependency']))
            if not first or not first.get('valid'):
                record.update(status='blocked-no-valid-DART');w.write_json(attempt/'record.json',record);return
            fg=w.restore(input_path,first['configuration'])
            guard,requested=guard_for(default,b.evaluate(fg),spec['lambda_value'])
            record.update(requested_guard_ticks=requested,first_stage_metrics=b.evaluate(fg))
        record.update(guard_ticks=guard,guard_ms=guard/fg.time_scale)
        stage(attempt,'building');optimization_started=time.perf_counter()
        original_invoke=b.SolverAdapter.invoke
        def invoke(adapter,*args,**kwargs):
            stage(attempt,'solver')
            try:return original_invoke(adapter,*args,**kwargs)
            finally:stage(attempt,'postprocessing')
        with patch.object(b.SolverAdapter,'invoke',invoke):
            if spec['kind']=='reference':raw=dict(valid=True,status='reference')
            elif spec['kind']=='flet':
                stage(attempt,'solver')
                raw=b.run_flet(fg,data,attempt/'solve',config['binaries'],spec['objective'],config['timeout_sec'],config['threads'])
            elif spec['kind']=='joint':
                raw=b.run_joint(fg,input_path,attempt/'solve',config['binaries']['cp_milp_cplex_solver'],
                    timeout=config['timeout_sec'],threads=config['threads'],max_variables=config['joint_max_variables'],max_constraints=config['joint_max_constraints'])
            else:
                raw=b.run_fglet(fg,input_path,attempt/'solve',config['binaries']['cp_milp_cplex_solver'],
                    granularity=spec['granularity'],layered=spec['scope']=='Lyr',guard_ticks=guard,
                    timeout=config['timeout_sec'],threads=config['threads'])
        stage(attempt,'postprocessing');metrics=b.evaluate(fg)
        valid=raw.get('valid',False)
        if spec['kind'] in ('fglet','two-stage','joint') and metrics['mda_ticks']>guard:raise ValueError('Independent MDA guard violation')
        summary=raw.get('solver_summary',{})
        record.update(status=raw['status'],valid=valid,raw=raw,
            optimization_time_sec=time.perf_counter()-optimization_started,
            timed_out=bool(raw.get('budget_limited') or summary.get('timed_out') or 'timeout' in raw['status']),
            td_certified_optimal=bool(summary.get('td_certified_per_model') and raw['status']!='guarded-reverted'),
            secondary_timed_out=bool(summary.get('secondary_timed_out')),
            td_certificate_scope='joint-candidate-domain' if spec['kind']=='joint' else 'layer-subproblem' if spec['kind'] in ('fglet','two-stage') else 'not-certified')
        if first:
            record['first_stage_optimization_time_sec']=first['optimization_time_sec']
            record['first_stage_timed_out']=first.get('timed_out',False)
            record['total_pipeline_time_sec']=first['optimization_time_sec']+record['optimization_time_sec']
        if valid:
            record.update(metrics=metrics,configuration=w.configuration(fg))
            # Persist the validated assignment before an expensive memory analysis.
            w.write_json(attempt/'optimization_checkpoint.json',record)
            stage(attempt,'memory');mem_start=time.perf_counter();record['memory']=b.memory_of(fg,data)
            record.update(memory_status='valid',memory_time_sec=time.perf_counter()-mem_start)
        record['record_wall_time_sec']=time.perf_counter()-started
    except Exception as exc:
        checkpoint=attempt/'optimization_checkpoint.json'
        if checkpoint.exists():
            record=read(checkpoint);record.update(memory_status='error',memory_error=repr(exc))
        else:record.update(status='resource-limit' if isinstance(exc,MemoryError) else 'error',error=repr(exc),valid=False)
        record['traceback']=traceback.format_exc();record['record_wall_time_sec']=time.perf_counter()-started
    w.write_json(attempt/'record.json',record);stage(attempt,'done')


def kill_group(process):
    try:os.killpg(process.pid,signal.SIGTERM)
    except ProcessLookupError:return
    try:process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:os.killpg(process.pid,signal.SIGKILL)
        except ProcessLookupError:pass
        process.wait()


def failure_record(config,spec,attempt,reason,returncode=None):
    checkpoint=Path(attempt)/'optimization_checkpoint.json'
    if checkpoint.exists():
        record=read(checkpoint);record.update(memory_status=reason,memory_error=reason)
    else:record=envelope(config,spec);record.update(status=reason,timed_out='timeout' in reason)
    record.update(returncode=returncode,attempt=str(attempt));return record


def supervise(out):
    out=Path(out).resolve();lock=(out/'controller.lock').open('a+')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    config=load_config(out);stop=threading.Event();children={};mutex=threading.Lock()
    signal.signal(signal.SIGTERM,lambda *_:stop.set());signal.signal(signal.SIGINT,lambda *_:stop.set())
    w.write_json(out/'controller.json',dict(pid=os.getpid(),start_token=process_token(os.getpid()),started_at=now(),ready=True))
    w.write_json(out/'completion.json',dict(status='running',complete=False,expected=len(config['matrix']),formal_experiment_started=True))
    def execute(spec):
        if stop.is_set():return
        if read_record(out,config,spec):print('SKIP',spec['id'],flush=True);return
        root=out/'attempts'/spec['id'];root.mkdir(exist_ok=True)
        attempt=root/f'{len(list(root.iterdir()))+1:03d}';attempt.mkdir();stage(attempt,'starting')
        env=os.environ.copy();env.update(PYTHONDONTWRITEBYTECODE='1',MPLCONFIGDIR=str(out/'mplcache'),OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1')
        cmd=[sys.executable,'-B',str(frozen_entry(out)),'worker','--run-dir',str(out),'--id',spec['id'],'--attempt',str(attempt)]
        with (attempt/'worker.log').open('w') as log:
            process=subprocess.Popen(cmd,stdout=log,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,start_new_session=True,env=env)
            with mutex:children[spec['id']]=process
            w.write_json(attempt/'process.json',dict(pid=process.pid,start_token=process_token(process.pid),command=cmd,started_at=now()))
            print('START',spec['id'],flush=True);started=time.monotonic();reason=None
            while process.poll() is None:
                if stop.wait(1):reason='interrupted';break
                progress=read(attempt/'stage.json');name=progress['stage']
                limit=config['solver_hard_limit_sec'] if name=='solver' else config['postprocess_limit_sec'] if name in ('memory','postprocessing') else config['build_limit_sec']
                if time.time()-progress['started_epoch']>limit:reason=name+'-hard-timeout';break
                if time.monotonic()-started>config['record_hard_limit_sec']:reason='record-hard-timeout';break
            if reason:kill_group(process)
            # A killed worker may have spawned a solver; reap its entire session.
            elif process.returncode:
                try:os.killpg(process.pid,signal.SIGKILL)
                except ProcessLookupError:pass
            with mutex:children.pop(spec['id'],None)
        if reason=='interrupted':print('INTERRUPTED',spec['id'],flush=True);return
        result=attempt/'record.json'
        record=read(result) if result.exists() else failure_record(config,spec,attempt,reason or 'worker-error',process.returncode)
        if spec.get('dependency'):
            dep=record_path(out,spec['dependency']);record['first_stage_sha256']=w.sha(dep) if dep.exists() else None
        record['supervisor_wall_time_sec']=time.monotonic()-started
        w.write_json(record_path(out,spec['id']),record)
        print('DONE',spec['id'],record['status'],'valid='+str(record['valid']),flush=True)
    def safe_execute(spec):
        try:execute(spec)
        except BaseException:
            stop.set()
            raise
    try:
        for group in ('A','B','C'):
            specs=[s for s in config['matrix'] if s['group']==group]
            with ThreadPoolExecutor(max_workers=config['workers'] if group!='C' else 1) as pool:
                list(pool.map(safe_execute,specs))
            if stop.is_set():break
        if stop.is_set():w.write_json(out/'completion.json',dict(status='interrupted',complete=False,formal_experiment_started=True))
        else:finalize(out)
    except Exception:
        stop.set()
        with mutex:
            for process in children.values():kill_group(process)
        w.write_json(out/'completion.json',dict(status='controller-error',complete=False,error=traceback.format_exc(),formal_experiment_started=True))
        raise
    finally:lock.close()


def start(out,wait=False):
    out=Path(out).resolve();load_config(out)
    if running(out):raise ValueError('This run is already running')
    env=os.environ.copy();env.update(PYTHONDONTWRITEBYTECODE='1',OPENBLAS_NUM_THREADS='1',MPLCONFIGDIR=str(out/'mplcache'))
    with (out/'controller.log').open('a') as log:
        process=subprocess.Popen([sys.executable,'-B',str(frozen_entry(out)),'supervise','--run-dir',str(out)],
            stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,env=env)
    # Startup handshake only, not experiment monitoring.
    for _ in range(100):
        path=out/'controller.json'
        if path.exists() and read(path).get('pid')==process.pid:
            print(f'Started PID {process.pid}. Progress log at {out / "controller.log"}',flush=True)
            if wait:
                try:
                    code=process.wait()
                except KeyboardInterrupt:
                    raise SystemExit('Stopped waiting. The controller runs independently. Use status or stop.') from None
                result=status(out)
                if code or not result['complete']:
                    raise SystemExit(f'Run stopped before completion. Inspect {out / "controller.log"}.')
                if result['state']=='finished-with-issues':
                    print(f'Check the solver and memory statuses in {out / "all_results.csv"}.',file=sys.stderr)
            return process.pid
        if process.poll() is not None:raise RuntimeError(f'Controller failed at startup. See {out / "controller.log"}.')
        time.sleep(.1)
    raise RuntimeError('Startup acknowledgement missing; inspect controller.log before retrying')


def status(out):
    out=Path(out);config=load_config(out,verify=False);records=[read_record(out,config,s) for s in config['matrix']]
    terminal=sum(r is not None for r in records);valid=sum(bool(r and r.get('valid')) for r in records)
    active=running(out);completion=read(out/'completion.json')
    result=dict(state=completion['status'],running=active,terminal=terminal,expected=len(records),valid=valid,
                invalid=terminal-valid,pending=len(records)-terminal,complete=completion.get('complete',False))
    issues={r['id']:r['status'] for r in records if r and not r.get('valid')}
    if issues:result['invalid_records']=issues
    if not active and completion['status']=='running':result['state']='interrupted-or-controller-stopped'
    current=[]
    if active:
        for p in (out/'attempts').glob('*/*/process.json'):
            info=read(p)
            if info.get('start_token') and process_token(info['pid'])==info['start_token']:
                current.append(dict(id=p.parents[1].name,stage=read(p.parent/'stage.json')['stage']))
    result['active']=current;print(json.dumps(result,indent=2,ensure_ascii=False));return result


def retry(out,key):
    out=Path(out);config=load_config(out)
    if running(out):raise ValueError('Stop the run before retrying a terminal record')
    spec=next((s for s in config['matrix'] if s['id']==key),None)
    if spec is None:raise ValueError(f'Unknown record ID {key}. Check all_results.csv.')
    targets=[spec]+([s for s in config['matrix'] if s.get('dependency')==key] if key=='fLET-DART' else [])
    for target in targets:
        p=record_path(out,target['id'])
        if p.exists():
            archive=out/'record_history'/target['id'];archive.mkdir(parents=True,exist_ok=True)
            p.rename(archive/f'{len(list(archive.iterdir()))+1:03d}.json')
    w.write_json(out/'completion.json',dict(status='retry-prepared',complete=False,formal_experiment_started=True))
    print('Archived selected record and any DART dependents. Use start to resume.')


def finalize(out):
    import plot
    out=Path(out);config=load_config(out)
    records=[read_record(out,config,s) for s in config['matrix']]
    result=plot.finalize(out,config,records)
    w.write_json(out/'completion.json',dict(status='finished' if result['all_valid'] else 'finished-with-issues' if result['terminal']==result['expected'] else 'incomplete',
        complete=result['terminal']==result['expected'],formal_experiment_started=True,finished_at=now(),**result))
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare-run','start','supervise','worker','status','stop','retry','finalize'])
    p.add_argument('--run-dir',type=Path,required=True);p.add_argument('--timeout',type=int,default=1000);p.add_argument('--threads',type=int,default=64)
    p.add_argument('--workers',type=int,choices=[1,2],default=2);p.add_argument('--jobs',type=int,default=6)
    p.add_argument('--paper-grid',action='store_true',help='Prepare the full 21-point Figure 13 grid')
    p.add_argument('--wait',action='store_true',help='Wait for start to finish and print the final status')
    p.add_argument('--id');p.add_argument('--attempt',type=Path);a=p.parse_args()
    if a.wait and a.action!='start':p.error('--wait requires start')
    if a.paper_grid and a.action!='prepare-run':p.error('--paper-grid requires prepare-run')
    if a.action=='retry' and not a.id:p.error('retry requires --id from the results table')
    if a.action=='prepare-run':prepare(a.run_dir,a.timeout,a.threads,a.workers,a.jobs,a.paper_grid)
    elif a.action=='start':start(a.run_dir,wait=a.wait)
    elif a.action=='supervise':supervise(a.run_dir)
    elif a.action=='worker':worker(a.run_dir,a.id,a.attempt)
    elif a.action=='status':status(a.run_dir)
    elif a.action=='retry':retry(a.run_dir,a.id)
    elif a.action=='stop':
        if running(a.run_dir):os.kill(read(a.run_dir/'controller.json')['pid'],signal.SIGTERM);print('Stop requested; valid records are retained.')
        else:print('No active controller.')
    elif a.action=='finalize':
        if running(a.run_dir):raise ValueError('Do not finalize while running')
        # Run frozen plotting/validation code, even if the working tree changed.
        if Path(__file__).resolve()!=frozen_entry(a.run_dir).resolve():
            subprocess.run([sys.executable,'-B',str(frozen_entry(a.run_dir)),'finalize','--run-dir',str(a.run_dir.resolve())],check=True)
        else:finalize(a.run_dir)

if __name__=='__main__':main()
