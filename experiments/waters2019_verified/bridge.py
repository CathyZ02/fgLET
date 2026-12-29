"""Opt-in experiment adapters. No old loader, global WCRT table, or result reuse.

Solver callback overrides are scoped to one serial worker; parallel runs must
use separate processes. Times in model/configurations are exact input ticks.
"""
import copy
from fractions import Fraction
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from unittest.mock import patch
import run as w

FgLET=w.FgLET
sys.path.insert(0,str(w.ROOT/'scripts'))
from scripts import jsa_candidate_global_model as joint
import plot_fglet_memory_overhead as mem
import plot_fglet_sbp_memory_overhead as sbp
# Reuse just the pure normalization functions; do not invoke its old run workflow.
_saved_path=list(sys.path)
_spec=importlib.util.spec_from_file_location('_waters_numeric',w.ROOT/'experiments/industrial_utilization/numeric_repair.py')
_numeric=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(_numeric)
sys.path[:]=_saved_path


def evaluate(fg):
    """Independent latest-write traversal, source READ TD, next-sink-write MDA."""
    w.check_configuration(fg)
    H=math.lcm(*(t.T for t in fg.tasks.values())); sink=fg.chains[0][-1]
    if any(c[-1].name!=sink.name for c in fg.chains):raise ValueError('Expected common sink')
    td=mda=0
    for j in range(H//sink.T):
        stamps=[]
        for chain in fg.chains:
            tasks=list(chain.tasks); k=j
            for p,i in reversed(list(zip(tasks,tasks[1:]))):
                k=(i.s(k)+i.getR(p.name,k)-p.phi-p.D)//p.T
            stamps.append(tasks[0].s(k))
        td=max(td,max(stamps)-min(stamps));mda=max(mda,sink.w(j+1)-min(stamps))
    return dict(td_ticks=td,mda_ticks=mda,td_ms=td/fg.time_scale,mda_ms=mda/fg.time_scale,
                publication_mda_ticks=mda-sink.T)


def memory_of(fg,data):
    w.check_configuration(fg)
    tasks={n:mem.Task(n,t.T,t.D,t.phi,copy.deepcopy(t.R)) for n,t in fg.tasks.items()}
    preds={n:[] for n in tasks};succs={n:[] for n in tasks}
    for edge in data['links']:
        p,i=f"t_{edge['source']}",f"t_{edge['target']}";preds[i].append(p);succs[p].append(i)
    original=sbp.greedy_periodic_coloring; checked=[]
    def coloring(intervals,period):
        colors=original(intervals,period); slots={}
        for j,(start,end) in intervals.items():
            if end-start>=period:raise ValueError('Version overlaps its next replica')
            for shift in (-period,0,period):
                slots.setdefault(colors[j],[]).append((start+shift,end+shift))
        # Independent sweep: no overlap (including equal endpoints) in each slot.
        for lifetimes in slots.values():
            lifetimes.sort()
            if any(a[1]>=b[0] for a,b in zip(lifetimes,lifetimes[1:])):
                raise ValueError('Periodic buffer conflict')
        checked.append(len(intervals));return colors
    with patch.object(sbp,'greedy_periodic_coloring',coloring):
        result=sbp.compute_sbp_memory(mem.DagModel(tasks,preds,succs,math.lcm(*(t.T for t in tasks.values()))))
    result.update(periodic_slot_safety_checked=True,checked_version_representatives=sum(checked))
    return result


def export_flet(fg,data,out):
    w.check_configuration(fg);out=Path(out);out.mkdir(parents=True,exist_ok=True)
    H=math.lcm(*(t.T for t in fg.tasks.values()))
    if any(t.phi or any(t.getR(p,j) for p in t.R for j in range(H//t.T)) for t in fg.tasks.values()):
        raise ValueError('fLET export expects the zero-phase initial configuration')
    ids=sorted(int(n[2:]) for n in fg.tasks)
    if ids!=list(range(len(ids))):raise ValueError('fLET requires contiguous original task ids')
    rows=['JobID,Period,ExecutionTime,DeadLine,processorId'];side=['FIXED_WCRT_V1 '+str(len(ids))]
    L=fg.fixed_wcrt_values()
    for i in ids:
        t=fg.tasks[f't_{i}'];rows.append(f'{i},{t.T},{t.C},{t.D},{t.processor_id}')
        side.append(f'{i} {t.T} {t.C} {t.processor_id} {t.priority} {L[t.name]}')
    for chain in data['ECs']:rows.append('@Chain:'+','.join(map(str,chain))+', ')
    for parents,sink in FgLET._yaml_fusion_forks(data):
        rows+=['@Fork_source:'+','.join(map(str,parents))+', ',f'@Fork_sink:{sink}, ']
    for e in data['links']:rows.append(f"*{e['source']},{e['target']}")
    csv=out/'tasks.csv';bounds=out/'fixed_wcrt.txt'
    csv.write_text('\n'.join(rows)+'\n');bounds.write_text('\n'.join(side)+'\n')
    w.write_json(out/'input_configuration.json',w.configuration(fg))
    return csv,bounds


def apply_od(fg,values):
    """Only phases and relative deadlines change; CPU C, core and L stay fixed."""
    if set(values)!=set(fg.tasks):raise ValueError('Incomplete fLET assignment')
    updated=copy.deepcopy(fg)
    for n,(offset,deadline) in values.items():
        if type(offset) is not int or type(deadline) is not int:raise ValueError('Nonintegral fLET tick')
        if offset<fg.tasks[n].phi or deadline>fg.tasks[n].phi+fg.tasks[n].D:
            raise ValueError('fLET assignment expands the input scheduling window')
        updated.tasks[n].phi=offset;updated.tasks[n].D=deadline-offset
    w.check_configuration(updated)
    for n,t in updated.tasks.items():fg.tasks[n].phi=t.phi;fg.tasks[n].D=t.D


def run_flet(fg,data,out,binaries,method,timeout=5,threads=2,search='wskip'):
    if method not in ('LocalTD','GlobalTD','DART') or search not in ('std','wskip'):
        raise ValueError('Unsupported fixed-WCRT fLET method')
    out=Path(out);csv,bounds=export_flet(fg,data,out);guard=evaluate(fg)['publication_mda_ticks']
    if method=='GlobalTD':
        cmd=[binaries['RunFLETGlobalTD.run'],str(csv),search,'orig',str(len(fg.chains)),str(timeout),str(threads),str(guard),str(bounds)]
    else:
        cmd=[binaries['RunFLETDART.run'],str(csv),'sensor_fusion' if method=='LocalTD' else 'data_age',search,'orig',str(len(fg.chains)),str(timeout),str(threads),str(bounds)]
    started=time.perf_counter();log=out/'flet.log'
    with log.open('w') as stream:
        try:ret=subprocess.run(cmd,stdout=stream,stderr=subprocess.STDOUT,timeout=timeout+30).returncode
        except subprocess.TimeoutExpired:
            record=dict(valid=False,status='hard-timeout-no-assignment',command=cmd,wall_time_sec=time.perf_counter()-started)
            w.write_json(out/'result.json',record);return record
    text=log.read_text(); matches=re.findall(r'^FLET_(?:DART|GLOBAL_TD)_RESULT (.*)$',text,re.M)
    record=dict(valid=False,status='no-assignment',command=cmd,returncode=ret,wall_time_sec=time.perf_counter()-started,
                certified_optimal=False,objective_semantics='source-write TD' if method=='GlobalTD' else method)
    if matches:
        native=dict(re.findall(r'(\w+)=([^\s]+)',matches[-1]));record['native']=native
        if ret==0 and native.get('schedulable')=='1' and native.get('variable_od')!='none':
            expected=','.join(f'{i}:{fg.fixed_wcrt_values()[f"t_{i}"]}' for i in range(len(fg.tasks)))
            if f'FIXED_WCRT_INPUT bounds={expected} priorities=' not in text:raise ValueError('Missing fixed-WCRT audit')
            od={}
            for part in native['variable_od'].split(','):
                i,o,d=part.split(':');o=Fraction(o);d=Fraction(d)
                if o.denominator!=1 or d.denominator!=1:raise ValueError('Fractional output tick')
                od[f't_{i}']=(int(o),int(d))
            apply_od(fg,od)
            # Native pattern is diagnostic; re-evaluated LET timing is authoritative.
            mismatches=[]
            for (p,i),pairs in FgLET._parse_flet_chain_perm(native.get('chain_perm','')).items():
                producer,reader=fg.tasks[f't_{p}'],fg.tasks[f't_{i}']
                for j,k in pairs.items():
                    actual=(reader.s(j)-producer.phi-producer.D)//producer.T
                    if actual!=k:mismatches.append([p,i,j,k,actual])
            record['pattern_mismatches']=mismatches
            # No global certificate is exposed by these preexisting fLET runners.
            limited=float(native.get('time_sec',0))>=timeout
            record.update(valid=not mismatches,status='budget-limited-feasible' if limited else 'completed-feasible',
                          budget_limited=limited,configuration=w.configuration(fg),metrics=evaluate(fg))
    w.write_json(out/'result.json',record);return record


def normalize_sparse(source,target,scale):
    """Equivalent sparse Joint model: C variables in ms, integer q still ticks."""
    F=Fraction; num=_numeric.number
    with Path(source).open() as src,Path(target).open('w') as dst:
        if src.readline().strip()!='FGLET_SPARSE_MILP_V1':raise ValueError('Bad sparse header')
        dst.write('FGLET_SPARSE_MILP_V1\n');head=src.readline();dst.write(head);n=int(head.split()[1]); types=[]
        for _ in range(n):
            lb,ub,kind,name,obj=src.readline().split();types.append(kind)
            factor=scale if kind=='C' else 1
            weight=1 if name=='z' else F(obj)*factor/scale
            dst.write(f'{num(F(lb)/factor)} {num(F(ub)/factor)} {kind} {name} {num(weight)}\n')
        head=src.readline();dst.write(head);count=int(head.split()[1])
        for _ in range(count):
            parts=src.readline().split();sense,rhs,nnz=parts[:3];tokens=parts[3:]
            while len(tokens)<2*int(nnz):
                line=src.readline()
                if not line:raise ValueError('Truncated sparse constraint')
                tokens.extend(line.split())
            if len(tokens)!=2*int(nnz):raise ValueError('Malformed sparse constraint')
            terms=[(int(tokens[i]),F(tokens[i+1])) for i in range(0,len(tokens),2)]
            divisor=scale if any(types[i]!='B' for i,c in terms) else 1
            dst.write(f'{sense} {num(F(rhs)/divisor)} {nnz}\n')
            for i,c in terms:dst.write(f'{i} {num(c*(scale if types[i]=="C" else 1)/divisor)}\n')
        if src.read().strip():raise ValueError('Trailing sparse data')
    return {'time_scale':scale,'continuous_variables_rescaled':types.count('C'),
            'integer_variables_unchanged':types.count('I'),'objective':'lex(TD,sum(abs(q)))'}


class SolverAdapter:
    def __init__(self,fg,out,binary):
        self.scale=fg.time_scale;self.out=Path(out);self.out.mkdir(parents=True,exist_ok=True)
        self.binary=str(binary);self.diagnostics=[]

    def invoke(self,path,timeout,threads,meta):
        env=os.environ.copy();env['FGLET_CPLEX_LOG_PATH']=str(path.with_suffix('.log'))
        cmd=[self.binary,str(path),str(timeout),str(threads),'--lex-td'];start=time.perf_counter()
        completed=subprocess.run(cmd,text=True,capture_output=True,env=env,timeout=timeout+30)
        path.with_suffix('.stdout').write_text(completed.stdout);path.with_suffix('.stderr').write_text(completed.stderr)
        raw=json.loads(completed.stdout)
        detail=dict(command=cmd,wall_time_sec=time.perf_counter()-start,metadata=meta,raw=raw)
        self.diagnostics.append(detail);w.write_json(path.with_suffix('.diagnostic.json'),detail)
        if not raw.get('solved'):raise RuntimeError('CPLEX returned no feasible assignment; see '+str(path))
        return raw

    @staticmethod
    def status(raw):
        limited=raw.get('timed_out',False) or FgLET._cplex_cpp_status_timed_out(raw.get('cplex_status'))
        return 'optimal' if raw['status']=='Optimal' and not limited else 'feasible-timeout' if limited else 'feasible'

    def solve_lp(self,lp_text,variable_names,solver='cplex',timeout=30,threads=0):
        if solver!='cplex':raise ValueError('Expected pinned CPLEX')
        prefix=self.out/f'layer_{len(self.diagnostics)}';path=prefix.with_suffix('.lp')
        normalized,meta=_numeric.normalize_lp(lp_text,self.scale,'lex')
        prefix.with_suffix('.ticks.lp').write_text(FgLET._lp_solve_text_to_cplex_lp(lp_text))
        path.write_text(FgLET._lp_solve_text_to_cplex_lp(normalized));raw=self.invoke(path,timeout,threads,meta)
        values={n:v*self.scale if _numeric.TIME_VAR.fullmatch(n) else v for n,v in raw['values'].items()}
        for n,coeffs in meta.get('tick_reconstruction',{}).items():
            if any(abs(raw['values'][key]-round(raw['values'][key]))>1e-4 for key in coeffs):
                raise ValueError('Nonintegral producer/residue variable')
            values[n]=sum(c*round(raw['values'][key]) for key,c in coeffs.items())
        return dict(solver='cplex_cpp',status=self.status(raw),timed_out=raw.get('timed_out',False),
                    values=values,objective=values['z'],solution_status=raw['status'],solution_status_value=raw['cplex_status'])

    def solve_sparse(self,model_path,timeout_sec,threads):
        path=self.out/'joint.ms.sparse';meta=normalize_sparse(model_path,path,self.scale)
        raw=self.invoke(path,timeout_sec,threads,meta)
        values={n:v*self.scale if n=='z' else v for n,v in raw['values'].items()}
        for n,v in values.items():
            if n.startswith('q_') and abs(v-round(v))>1e-4:raise ValueError('Nonintegral Joint offset')
        # Old postprocessor expects a weighted objective bound. Do not pass it a
        # lexicographic bound: raw TD best_bound (ms) is retained in diagnostics.
        return dict(solver='verified_cplex_lex',status=self.status(raw),timed_out=raw.get('timed_out',False),
                    values=values,solution_status=raw['status'],solution_status_value=raw['cplex_status'],
                    solver_time_sec=raw['solve_time_sec'],solver_best_bound=None,solver_objective=None)

    def summary(self):
        raw=[d['raw'] for d in self.diagnostics]
        stages=[r.get('multi_objective_stages',[]) for r in raw]
        return dict(solved_models=len(raw),td_certified_per_model=bool(raw) and all(s and s[0]['status']=='Optimal' for s in stages),
                    secondary_timed_out=any(r.get('timed_out') and s and s[0]['status']=='Optimal' for r,s in zip(raw,stages)),
                    timed_out=any(r.get('timed_out',False) for r in raw))


def run_fglet(fg,path,out,binary,granularity='Edge',layered=True,guard_ticks=None,timeout=10,threads=2):
    if granularity not in ('Edge','EdgeJob'):raise ValueError('Invalid granularity')
    before=w.configuration(fg);initial=evaluate(fg);sink=fg.chains[0][-1]
    guard_ticks=initial['mda_ticks'] if guard_ticks is None else guard_ticks
    pub_guard=guard_ticks-sink.T
    adapter=SolverAdapter(fg,out,binary)
    optimizer=getattr(FgLET,f'optDAG_MILP_{"forkLayered_" if layered else ""}per{granularity}_continuous')
    kwargs=dict(milp_timeout_sec=timeout,milp_solver='cplex',milp_threads=threads,
                enable_sink_da_constraint=True,sink_da_bound_factor=1.,allow_positive_read_offset=True)
    if layered:kwargs.update(sink_da_bound=pub_guard,milp_total_timeout_sec=timeout,fork_round_global_da_constraint=True)
    elif guard_ticks!=initial['mda_ticks']:raise ValueError('Explicit relaxed guard requires layered entry')
    start=time.perf_counter()
    with patch.object(FgLET,'_solve_cp_milp_model',adapter.solve_lp):raw=optimizer(fg,str(path),**kwargs)
    metrics=evaluate(fg)
    for n,t in fg.tasks.items():
        if (t.phi,t.D)!=(before['tasks'][n]['phi'],before['tasks'][n]['D']):raise ValueError('fgLET changed task timing')
    allowed={'optimal','feasible','feasible-timeout','guarded-reverted','empty-cp-graph','total-timeout'}
    record=dict(valid=raw.get('status') in allowed and metrics['mda_ticks']<=guard_ticks,
                status=raw.get('status'),raw=raw,metrics=metrics,guard_ticks=guard_ticks,
                wall_time_sec=time.perf_counter()-start,solver_summary=adapter.summary(),configuration=w.configuration(fg))
    if adapter.diagnostics and len(adapter.diagnostics)==1 and record['valid']:
        z=adapter.diagnostics[0]['raw']['objective']*fg.time_scale
        if z+1e-3<metrics['td_ticks'] or (adapter.summary()['td_certified_per_model'] and abs(z-metrics['td_ticks'])>1e-3):
            raise ValueError('MILP TD differs from independent source-read TD')
    w.write_json(Path(out)/'result.json',record);return record


def joint_preflight(fg,path):
    """Exercise Joint's own WCRT/read-bound path, stop before version expansion."""
    captured={};original=FgLET._q_lower_for_reader_task
    class Complete(Exception):pass
    def bound(model,name,**kwargs):
        value=original(model,name,**kwargs);captured[name]=value;return value
    def stop(*args,**kwargs):raise Complete()
    with patch.object(FgLET,'_q_lower_for_reader_task',bound),patch.object(joint,'_candidate_options',stop):
        try:joint.build_graph(fg,str(path))
        except Complete:pass
    expected={n:-(t.D-fg.fixed_wcrt_values()[n]) for n,t in fg.tasks.items()}
    if captured!=expected:raise ValueError('Joint fixed-WCRT preflight failed')
    return dict(status='passed',q_lower_by_task=captured,
                candidate_edges=sorted(list(e) for e in joint.candidate_edges(fg,str(path))),
                full_graph_constructed=False)


def run_joint(fg,path,out,binary,timeout=10,threads=2,max_variables=500000,max_constraints=1000000,build_only=False):
    w.check_configuration(fg);out=Path(out);out.mkdir(parents=True,exist_ok=True)
    adapter=SolverAdapter(fg,out,binary);guard=evaluate(fg)
    # Independent cap remains in place; use the original full read-decision graph.
    with patch.object(joint,'_solve_sparse_model',adapter.solve_sparse):
        raw=joint.solve_global(fg,str(path),guard['publication_mda_ticks'],timeout_sec=timeout,threads=threads,
            max_variables=max_variables,max_constraints=max_constraints,model_cache_path=str(out/'joint.ticks.sparse'),build_only=build_only)
    record=dict(status=raw['status'],raw=raw,valid=raw.get('valid',False),solver_summary=adapter.summary())
    if raw.get('valid') and not build_only:
        metrics=evaluate(fg)
        if metrics['mda_ticks']>guard['mda_ticks']:raise ValueError('Joint MDA guard violated')
        z=adapter.diagnostics[-1]['raw']['objective']*fg.time_scale
        if z+1e-3<metrics['td_ticks'] or (adapter.summary()['td_certified_per_model'] and abs(z-metrics['td_ticks'])>1e-3):
            raise ValueError('Joint TD mismatch')
        record.update(metrics=metrics,configuration=w.configuration(fg))
    w.write_json(out/'result.json',record);return record
