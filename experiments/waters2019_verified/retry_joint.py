#!/usr/bin/env python3
"""Isolated Joint retry using the W-C frozen worker; never alters the source run."""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time


def read(p): return json.loads(Path(p).read_text())
def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def write(p, x):
    p=Path(p);temp=p.with_suffix('.tmp');temp.write_text(json.dumps(x,indent=2)+'\n');temp.replace(p)
def digest(x): return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def setup(source,out):
    source=source.resolve();out=out.resolve()
    if out.exists(): raise ValueError('Use a new timestamped run directory')
    c=read(source/'run_config.json');assert digest({k:v for k,v in c.items() if k!='config_hash'})==c['config_hash']
    for rel,h in c['files'].items(): assert sha(source/rel)==h,rel
    out.mkdir(parents=True)
    for rel in c['files']:
        dst=out/rel;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source/rel,dst)
    frozen=out/'code_snapshot/experiments/waters2019_verified/retry_joint.py'
    shutil.copy2(__file__,frozen)
    c['files'][str(frozen.relative_to(out))]=sha(frozen)
    old_hash=c.pop('config_hash')
    c.update(stage='W-E-Joint-retry',created_at=datetime.now().astimezone().isoformat(),
        source_run=str(source),source_config_hash=old_hash,timeout_sec=1000,threads=64,workers=1,
        joint_max_variables=sys.maxsize,joint_max_constraints=sys.maxsize,
        matrix=[s for s in c['matrix'] if s['kind']=='joint'])
    c['binaries']={k:str(out/Path(v).relative_to(source)) for k,v in c['binaries'].items()}
    c['config_hash']=digest(c);write(out/'run_config.json',c)
    (out/'attempts').mkdir();(out/'records').mkdir()
    write(out/'completion.json',dict(status='prepared',complete=False,expected=1))
    (out/'README.md').write_text('Joint-only retry. Source: '+str(source)+'\n'
        'No variable/constraint count truncation. Original objective and fixed WCRT.\n'
        'CPLEX limit: 1000 s; 64 threads. Existing safety ceilings: 64 GiB address space,\n'
        '600 s construction, 1060 s solver-process stage, 600 s postprocessing.\n'
        'The frozen bridge also bounds its solver subprocess at 1030 s including model loading.\n'
        'This is an independent attempt, not a replacement of accepted results.\n')
    with (out/'controller.log').open('a') as log:
        proc=subprocess.Popen([sys.executable,'-B',str(frozen),'supervise','--run-dir',str(out)],
            stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,
            env={**os.environ,'OPENBLAS_NUM_THREADS':'1','PYTHONDONTWRITEBYTECODE':'1'})
    for _ in range(100):
        if (out/'controller.json').exists():
            print(out);print('Started controller PID',proc.pid);return
        if proc.poll() is not None:raise RuntimeError('Controller failed; see controller.log')
        time.sleep(.1)
    raise RuntimeError('No startup acknowledgement; inspect controller.log')

def supervise(out):
    # Import the copied, original experiment code, not current repository code.
    sys.path.insert(0,str(out/'code_snapshot/experiments/waters2019_verified'))
    import workflow as w
    c=w.load_config(out);spec=c['matrix'][0];attempt=out/'attempts'/spec['id']/'001';attempt.mkdir(parents=True)
    w.stage(attempt,'starting')
    write(out/'controller.json',dict(pid=os.getpid(),start_token=w.process_token(os.getpid())))
    write(out/'completion.json',dict(status='running',complete=False,expected=1))
    env={**os.environ,'OPENBLAS_NUM_THREADS':'1','OMP_NUM_THREADS':'1','MPLCONFIGDIR':str(out/'mplcache')}
    cmd=[sys.executable,'-B',str(w.frozen_entry(out)),'worker','--run-dir',str(out),'--id',spec['id'],'--attempt',str(attempt)]
    with (attempt/'worker.log').open('w') as log:
        proc=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,env=env)
        write(attempt/'process.json',dict(pid=proc.pid,start_token=w.process_token(proc.pid),command=cmd))
        def stop(*_):
            w.kill_group(proc);write(out/'completion.json',dict(status='interrupted',complete=False,expected=1));raise SystemExit(0)
        signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
        reason=None;started=time.monotonic()
        while proc.poll() is None:
            state=read(attempt/'stage.json');stage=state['stage']
            limit=c['solver_hard_limit_sec'] if stage=='solver' else c['postprocess_limit_sec'] if stage in ('memory','postprocessing') else c['build_limit_sec']
            if time.time()-state['started_epoch']>limit: reason=stage+'-hard-timeout'
            if time.monotonic()-started>c['record_hard_limit_sec']: reason='record-hard-timeout'
            if reason:w.kill_group(proc);break
            time.sleep(1)
        if proc.returncode:
            try:os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:pass
    p=attempt/'record.json'
    result=read(p) if p.exists() else w.failure_record(c,spec,attempt,reason or 'worker-error',proc.returncode)
    result['supervisor_wall_time_sec']=time.monotonic()-started
    write(out/'records'/f'{spec["id"]}.json',result)
    write(out/'completion.json',dict(status='finished' if result.get('valid') else 'finished-with-issues',complete=True,
        expected=1,terminal=1,valid=int(bool(result.get('valid'))),result_status=result['status'],finished_at=w.now()))
    print('Joint finished:',result['status'],'valid=',result.get('valid'),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['start','supervise','status'])
    p.add_argument('--run-dir',type=Path,required=True);p.add_argument('--source-run',type=Path);a=p.parse_args();out=a.run_dir.resolve()
    if a.action=='start':
        if a.source_run is None:p.error('--source-run is required')
        setup(a.source_run,out)
    elif a.action=='supervise':supervise(out)
    else:
        c=read(out/'completion.json');ctrl=read(out/'controller.json') if (out/'controller.json').exists() else {}
        try:
            st=Path(f'/proc/{ctrl["pid"]}/stat').read_text().rsplit(')',1)[1].split()
            c['running']=st[0]!='Z' and st[19]==ctrl['start_token']
        except (KeyError,FileNotFoundError,ProcessLookupError):c['running']=False
        states=list((out/'attempts').glob('*/*/stage.json'))
        if states:c['stage']=read(sorted(states)[-1])['stage']
        print(json.dumps(c,indent=2))
if __name__=='__main__':main()
