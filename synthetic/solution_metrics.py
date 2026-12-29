"""Evaluate a fresh solver assignment using the paper's sink timestamp definitions."""
from fractions import Fraction
import math
from pathlib import Path

import yaml
from synthetic.replay import replay, response_times


def timeline_scale(data):
    """Preserve fractional periods, phases and deadlines on the solver time axis."""
    fields = ['period', 'phase', 'deadline']
    if (data.get('graph') or {}).get('include_execution_time_in_scale'):
        fields.append('execution_time')
    return math.lcm(*(Fraction(str(task[field])).limit_denominator(10**6).denominator
                      for task in data['nodes'] for field in fields if field in task))


def _ticks(value, scale):
    ticks = Fraction(str(value)).limit_denominator(10**6) * scale
    if ticks.denominator != 1:
        raise ValueError(f'{value} cannot be represented at {scale} ticks per ms')
    return int(ticks)


def _read_offsets(tasks, reads, hyperperiod, solution):
    """Expand only the residues updated by a committed optimization round."""
    if 'round_records' in solution or 'source_round_record' in solution:
        rounds = list(solution.get('round_records') or []) + [solution.get('source_round_record') or {}]
    else:
        rounds = [solution]
    for step in rounds:
        if step.get('data_age_guard_reverted') or str(step.get('status','')).startswith('reverted'):
            continue
        last = {}
        for assignment in step.get('assignments') or []:
            p, i = assignment['edge'].split('->')
            current = reads[i][p]
            base = int(assignment.get('read_offset', 0))
            mod = assignment.get('job_mod_n')
            keys = assignment.get('job_keys') or []
            if not keys and assignment.get('job_key') is not None:
                keys = [assignment['job_key']]
            if mod is None or not keys:
                reads[i][p] = tasks[i]['phi_orig'] + base
                last.pop((p,i),None)
                continue
            values = assignment.get('job_read_offsets') or {}
            pattern = tuple((int(k), int(values.get(str(k),values.get(k,base)))) for k in keys)
            if last.get((p,i)) == (mod,pattern):
                continue
            last[p,i] = (mod,pattern)
            n = hyperperiod // tasks[i]['T']
            if not isinstance(current,list):
                current = [current] * n
            for residue, offset in pattern:
                for j in range(residue % int(mod), n, int(mod)):
                    current[j] = tasks[i]['phi_orig'] + offset
            reads[i][p] = current


def evaluate(path, method, solution):
    """Reconstruct dataflow from the task model and solver decisions."""
    raw = Path(path).read_bytes()
    data = yaml.safe_load(raw)
    flet = method.startswith('fLET')
    scale = int(solution['time_scale']) if flet else timeline_scale(data)
    od = {int(k):v for k,v in solution['variable_od'].items()} if flet else {}
    tasks = {}
    for node in data['nodes']:
        tid = int(node['id'])
        period = _ticks(node['period'], scale)
        if flet:
            phase, deadline = int(od[tid]['offset']), int(od[tid]['deadline'])
        else:
            phase = _ticks(node.get('phase', 0), scale)
            deadline = phase + _ticks(node.get('deadline', node['period']), scale)
        tasks[f't_{tid}'] = dict(
            T=period, C=Fraction(str(node['execution_time'])).limit_denominator(10**6)*scale,
            phi_orig=phase, delta=deadline, task_id=tid,
            processor_id=int(node.get('processor_id',node.get('processorId',1))))
    # The two solvers break equal-period priority ties in different orders.
    def rank(name):
        t = tasks[name]
        if flet:
            return -(Fraction(1,t['T']) + Fraction(t['task_id'],10**6))
        return t['T'], t['task_id']
    order = sorted(tasks,key=rank)
    bounds = response_times(tuple((i,tasks[i]['T'],tasks[i]['C'],tasks[i]['processor_id'])
                                  for i in order))
    for name,t in tasks.items():
        t['L'] = bounds[name]
    hyperperiod = math.lcm(*(t['T'] for t in tasks.values()))
    edges = [(f"t_{e['source']}",f"t_{e['target']}") for e in data['links']]
    reads = {name:{} for name in tasks}
    for p,i in edges:
        reads[i][p] = tasks[i]['phi_orig']
    if not flet:
        _read_offsets(tasks,reads,hyperperiod,solution)
    sink = f"t_{data['ECs'][0][-1]}"
    config = dict(workload=str(path),tasks=tasks,priority=order,reads=reads,edges=edges,
                  hyperperiod=hyperperiod,sink=sink,time_scale=scale,
                  expected_td=None,expected_mda=None)
    td,mda,flags = replay(config)
    return dict(paper_td_ms=td,paper_mda_ms=mda,
                window_check='insufficient' if 'window' in flags else 'pass',replay_flags=flags)
