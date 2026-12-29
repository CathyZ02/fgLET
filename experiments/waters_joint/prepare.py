"""Validate the WATERS Lyr seed. Large sparse model generation requires an explicit --build."""
from pathlib import Path
import argparse
import json
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'experiments/waters2019_verified'))
import bridge as b


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--build',type=Path,help='new output directory for a high-memory Joint run')
    p.add_argument('--seed',type=Path,required=True,help='fgLET-Lyr-EdgeJob.json from the records directory of a WATERS run')
    args=p.parse_args()
    out=args.build
    path=ROOT/'benchmarks/waters2019_time_triggered_dag_wcrt_verified.yaml'
    seed=json.loads(args.seed.read_text())
    if not seed.get('valid') or seed.get('id') != 'fgLET-Lyr-EdgeJob':
        raise ValueError('Expected a valid fgLET-Lyr-EdgeJob record')
    fg=b.w.restore(path,seed['configuration'])
    initial,_=b.w.load_fg(path)
    metrics,default=b.evaluate(fg),b.evaluate(initial)
    if metrics!=seed.get('metrics') or metrics['mda_ticks']>default['mda_ticks']:
        raise ValueError('Warm start metrics disagree with the schedule or exceed the MDA limit')
    for name,t in fg.tasks.items():
        prev=initial.tasks[name]
        if (t.phi,t.D)!=(prev.phi,prev.D):
            raise ValueError('Warm start changes task timing')
    print(f"Verified WATERS warm start, TD = {metrics['td_ms']} ms, MDA = {metrics['mda_ms']} ms, guard = {default['mda_ms']} ms.")
    if out is None:
        return
    out.mkdir(parents=True,exist_ok=False)
    ticks=out/'joint.ticks.sparse'
    model=out/'joint.ms.sparse'
    built=b.joint.solve_global(initial,str(path),default['publication_mda_ticks'],
          max_variables=100_000_000,max_constraints=200_000_000,
          threads=16,timeout_sec=10800,model_cache_path=str(ticks),build_only=True)
    if built['status']!='model-built':
        raise RuntimeError(built['status'])
    (out/'model_build.json').write_text(json.dumps(built,default=str))
    b.normalize_sparse(ticks,model,fg.time_scale)
    meta=built['model_metadata']
    pairs=[]
    values={'z':metrics['td_ticks']}
    for q in meta['q_infos']:
        offset=fg.get_task(q['task_name']).getR(q['pred_name'],q['job_key'])
        values[q['name']]=-offset
        pairs.extend([(q['var_idx'],-offset),(q['abs_var_idx'],abs(offset)/fg.time_scale)])
    b.joint._apply_global_solution(initial,dict(values=values,status='feasible',solver='saved-lyr'),meta)
    if b.evaluate(initial)!=metrics:
        raise ValueError('Sparse model does not recover the Lyr schedule')
    with model.open() as f:
        if f.readline().strip()!='FGLET_SPARSE_MILP_V1':
            raise ValueError('Missing sparse model')
        _,n=f.readline().split()
        for j in range(int(n)):
            if f.readline().split()[3]=='z':
                pairs.append((j,metrics['td_ms']))
                break
        else:
            raise ValueError('Missing TD variable')
    with (out/'known_values.txt').open('w') as f:
        for j,val in pairs:
            f.write(f'{j} {val:.17g}\n')


if __name__=='__main__':
    main()
