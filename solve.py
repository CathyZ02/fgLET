#!/usr/bin/env python3
"""Run fgLET or fLET on a single YAML graph or a generated benchmark set."""
from pathlib import Path
import argparse
import csv
import hashlib
import json
import os
import shutil
import sys
import time

from scripts.numbered_inputs import BASE, fresh_entries

ROOT = Path(__file__).resolve().parent
METHODS={
    '1L-Edge': 'MILP_perEdge_continuous',
    '1L-EdgeJob': 'MILP_perEdgeJob_continuous',
    'Lyr-Edge': 'MILP_forkLayered_perEdge_continuous',
    'Lyr-EdgeJob': 'MILP_forkLayered_perEdgeJob_continuous',
    'LocalTD':'fLET_localTD',
    'GlobalTD':'fLET_globalTD',
}


def single_entry(path):
    """Read a standalone DAG with RM scheduling and one sink."""
    import networkx as nx
    import yaml
    from synthetic.solution_metrics import timeline_scale

    path = path.resolve()
    raw = path.read_bytes()
    try:
        data = yaml.safe_load(raw)
        nodes = data['nodes']
        if any('wcrt_bound' in task or 'core' in task for task in nodes):
            raise ValueError('Use the WATERS runner for fixed response-time bounds')
        if any('execution_time' not in task for task in nodes):
            raise ValueError('The solver requires execution_time on each task')
        if any(not (0 < task['execution_time'] <= task.get('deadline', task['period'])
                    <= task['period'] and 0 <= task.get('phase', 0) < task['period'])
               for task in nodes):
            raise ValueError('Invalid task timing parameters')
        graph = nx.DiGraph()
        graph.add_nodes_from(task['id'] for task in nodes)
        graph.add_edges_from((edge['source'], edge['target']) for edge in data['links'])
        sinks = [i for i, degree in graph.out_degree if degree == 0]
        if (len(nodes) < 2 or sorted(task['id'] for task in nodes) != list(range(len(nodes)))
                or len(graph) != len(nodes) or len(sinks) != 1
                or len(data['links']) != graph.number_of_edges()
                or not nx.is_directed_acyclic_graph(graph)):
            raise ValueError('Expected a single-sink DAG with task IDs 0 through n-1')
        chains = sorted(chain for i, degree in graph.in_degree if degree == 0
                        for chain in nx.all_simple_paths(graph, i, sinks[0]))
        if sorted(data['ECs']) != chains:
            raise ValueError('ECs must list all source-to-sink paths')
        scale = timeline_scale(data)
    except (KeyError, ValueError, TypeError, yaml.YAMLError, nx.NetworkXError) as exc:
        raise ValueError(f'Invalid input {path} ({exc})') from exc
    name = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
    return dict(case_index='1', n_tasks=str(len(nodes)), relative_yaml=str(name),
                max_in_out=str(max(degree for _, degree in (*graph.in_degree, *graph.out_degree))),
                dag_sha256=hashlib.sha256(raw).hexdigest(), ticks_per_ms=scale)


def select_inputs(args, entries):
    if args.all_entries or args.all:
        return entries
    if args.dag_id is not None:
        if not 0 <= args.dag_id < len(entries):
            raise ValueError(f'--dag-id must be in 0..{len(entries)-1}')
        return [entries[args.dag_id]]
    if not 1 <= args.case <= len(entries):
        raise ValueError(f'--case must be in 1..{len(entries)}')
    return [entries[args.case - 1]]


def prepare_solver(methods, need_dart=False):
    """Check only the selected methods, then build the shared adapter once."""
    import FgLET

    missing = []
    if 'LocalTD' in methods or need_dart:
        dart = FgLET._find_flet_dart_executable()
        if dart:
            # Pass the same driver to the separate two-stage process.
            os.environ['FLET_DART_BIN'] = str(Path(dart).resolve())
        else:
            missing.append('RunFLETDART.run (FLET_DART_BIN)')
    if 'GlobalTD' in methods and not FgLET._find_flet_global_td_executable():
        missing.append('RunFLETGlobalTD.run (FLET_GLOBAL_TD_BIN)')
    if missing:
        raise ValueError('Missing executable(s) ' + ', '.join(missing) +
                         '. Follow baselines/README.md to build the fLET drivers.')
    if not need_dart and not any(METHODS[m].startswith('MILP') for m in methods):
        return
    binary = ROOT / 'cp_milp_cplex_solver'
    if not binary.exists() or binary.stat().st_mtime < (ROOT / 'cp_milp_cplex_solver.cpp').stat().st_mtime:
        home = Path(os.environ.get('FGLET_CPLEX_HOME', '~/cplex')).expanduser().resolve()
        required = ['cplex/include/ilcplex/ilocplex.h', 'concert/include/ilconcert/iloenv.h',
                    'cplex/lib/x86-64_linux/static_pic/libcplex.a',
                    'cplex/lib/x86-64_linux/static_pic/libilocplex.a',
                    'concert/lib/x86-64_linux/static_pic/libconcert.a']
        for item in required:
            if not (home / item).is_file():
                raise ValueError(f'Missing {home / item}. Set FGLET_CPLEX_HOME to the '
                                 'CPLEX Studio directory containing cplex/ and concert/.')
        if not shutil.which('g++'):
            raise ValueError('Install g++ to build the CPLEX adapter.')
        os.environ['FGLET_CPLEX_HOME'] = str(home)
        print('Building the CPLEX adapter with g++ ...', flush=True)
    FgLET._compile_cp_milp_cplex_solver()


def result_status(method, solution, raw, timeout):
    """A schedulable fLET return alone gives no certificate of optimality."""
    if method.startswith('fLET') and raw == 'optimal':
        elapsed = solution.get('solver_time_sec')
        if elapsed is not None and float(elapsed) >= timeout:
            return 'budget-limited-feasible'
        return 'feasible'
    return raw


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base-dir',type=Path,help='input directory, defaults to benchmarks/exp_bench_more')
    p.add_argument('--per-group',type=int,help='expected files per group (defaults to the generator settings)')
    p.add_argument('--check-inputs',action='store_true',help='validate the inventory and selection without a solver')
    group=p.add_mutually_exclusive_group()
    group.add_argument('--case',type=int,default=1,help='one-based case index (default 1)')
    group.add_argument('--all',action='store_true',help='solve each selected case once')
    group.add_argument('--dag-id',type=int,help='zero-based numbered filename index')
    group.add_argument('--all-entries',action='store_true',help=argparse.SUPPRESS)
    group.add_argument('--input',type=Path,help='standalone YAML DAG, e.g. "benchmarks/RTSS 21.yaml"')
    p.add_argument('--methods',choices=METHODS,nargs='+',default=['Lyr-EdgeJob'])
    p.add_argument('--threads',type=int,default=1,help='CPLEX thread limit per solve (default 1)')
    p.add_argument('--timeout',type=int,default=30,help='seconds per solver call (a layered run can make several calls)')
    p.add_argument('--out',type=Path,default=Path('runs/one'))
    a=p.parse_args(argv)
    if a.timeout<1 or a.threads<1 or len(a.methods)!=len(set(a.methods)):
        p.error('Check time, threads or repeated methods')
    try:
        if a.input is not None:
            if a.base_dir is not None or a.per_group is not None:
                p.error('--base-dir and --per-group apply only to generated sets')
            entries = selected = [single_entry(a.input)]
            if selected[0]['ticks_per_ms'] != 1 and {'GlobalTD', 'LocalTD'}.intersection(a.methods):
                p.error('Use integer millisecond inputs with the fLET baselines')
        else:
            entries = fresh_entries(a.base_dir or BASE, a.per_group)
            selected = select_inputs(a, entries)
    except (ValueError, OSError, KeyError) as exc:
        p.error(str(exc))
    if a.check_inputs:
        print(f"{len(entries)} file{'s' if len(entries) != 1 else ''}, {len(selected)} selected per method")
        return 0
    out=a.out.resolve()
    if out.exists():
        p.error(f'{out} already exists. Give --out a new path to preserve earlier results.')
    os.chdir(ROOT)
    os.environ.setdefault('MPLCONFIGDIR',str(out.parent/'mpl-cache'))
    import FgLET
    from synthetic.solution_metrics import evaluate
    try:
        prepare_solver(a.methods)
    except (ValueError, OSError, RuntimeError) as exc:
        p.error(str(exc))
    out.mkdir(parents=True,exist_ok=False)
    failures=0
    with (out/'inputs.csv').open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=selected[0].keys())
        writer.writeheader()
        writer.writerows(selected)
    for row in selected:
        for label in a.methods:
            m=METHODS[label]
            file=row['relative_yaml']
            prefix=('dag_'+row['dag_id'] if a.all_entries or a.dag_id is not None
                    else row['case_index'])
            tag=prefix+'-'+label
            scale = row.get('ticks_per_ms', 1)
            rec=dict(input=file,sha256=row['dag_sha256'],method=label,timeout_s=a.timeout,threads=a.threads,
                     case_index=int(row['case_index']),ticks_per_ms=scale)
            if 'dag_id' in row:
                rec['dag_id']=int(row['dag_id'])
            start=time.perf_counter()
            try:
                result=FgLET.optimize_and_report_DAG(file,enabled_optimizers=[m],
                    milp_timeout_sec=a.timeout,milp_solver='cplex',milp_threads=a.threads,
                    milp_sink_da_constraint=True,milp_sink_da_bound_factor=1.0,
                    milp_fork_round_global_da_constraint=True,milp_allow_positive_read_offset=True)
                rec['wall_seconds']=time.perf_counter()-start
                summary,debug=FgLET._split_benchmark_result(result,int(row['n_tasks']),int(row['max_in_out']),file)
                solution=debug.get(m+'_record') or {}
                raw=solution.get('status',summary.get(m+'_status','unknown'))
                status=result_status(m,solution,raw,a.timeout)
                reported = summary.get('opt_maxTD_' + m)
                rec.update(summary=summary, solution=solution, status=status, raw_status=raw,
                           default_td=summary['orig_maxTD'] / scale,
                           reported_td=reported / scale if reported is not None else None)
                if not solution or rec['reported_td'] is None or status in {
                    'error', 'solver-error', 'skipped', 'python-timeout', 'parse-error',
                    'unschedulable', 'missing-executable', 'missing-da-bound-support'
                }:
                    failures+=1
                else:
                    rec.update(evaluate(file,m,solution))
                    if rec['replay_flags']:
                        failures+=1
                print(tag,status,'default TD (ms)',rec['default_td'],'reported TD (ms)',rec['reported_td'],
                      'paper TD/MDA (ms)',rec.get('paper_td_ms'),rec.get('paper_mda_ms'),
                      'window',rec.get('window_check','no_schedule'),flush=True)
            except Exception as exc:
                failures+=1
                rec.update(status='error',message=str(exc))
                print(tag,exc,file=sys.stderr)
            rec.setdefault('wall_seconds',time.perf_counter()-start)
            (out/(tag+'.json')).write_text(json.dumps(FgLET._json_safe_debug_record(rec),default=str,indent=2)+'\n')
    print(f'{len(selected) * len(a.methods)} attempts, {failures} failed checks or missing solutions. Results in {out}')
    return int(failures>0)


if __name__=='__main__':
    sys.exit(main())
