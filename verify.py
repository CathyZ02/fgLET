"""M1-byte 独立连续 SMT、前缀枚举、事件轨迹、上确界与见证的交叉证据。"""
from fractions import Fraction as Q
from itertools import product
import json
from pathlib import Path

from benchmarks.phase04.external import _read, dask_graph
from extensions.m1_byte.analysis import exact_grid, group_budget, occupancy_cut, simulate_bytes
from extensions.m1_byte.oracle import ByteOracle
from extensions.m1_byte.zone import exact_zone
from verification.phase02_independent import numeral

ROOT = Path(__file__).resolve().parents[2]


def sample(path):
    return json.loads((ROOT/'counterexamples'/path).read_text())


def multiconsumer_cut():
    data = sample('phase02_cut/serial.json')
    data['cores'].append(['A2'])
    data['tasks']['A2'] = {'release':0, 'ops':['ra2']}
    data['ops']['ra2'] = {'kind':'read', 'object':'a'}
    data['objects']['a']['consumers'].append('A2')
    data['tasks']['B']['after'] = ['A2']
    return data, {'a':3, 'b':2, 'x':1}, 5


def prefix_peak(data, demand, capacity, target):
    """独立按所有拓扑理想枚举。这里不导入约简、maxflow 或模拟器的事件构图。"""
    pred = {}
    writes = {d['object']:v for v,d in data['ops'].items() if d['kind']=='write'}
    for queue in data['cores']:
        previous = None
        for t in queue:
            task = data['tasks'][t]
            for i, v in enumerate(task['ops']):
                op = data['ops'][v]
                earlier = set(op.get('after', []))
                if previous is not None:
                    earlier.add(previous)
                if i == 0:
                    earlier.update(data['tasks'][p]['ops'][-1] for p in task.get('after', []))
                if op['kind']=='read':
                    earlier.add(writes[op['object']])
                pred['s',v] = {('f',u) for u in earlier}
                pred['f',v] = {('s',v)}
                previous = v
    tails = {x:{('f',data['tasks'][t]['ops'][-1]) for t in row['consumers']}
             for x,row in data['objects'].items()}
    sizes = {x:Q(n) for x,n in demand.items() if Q(n)<=Q(capacity) and x!=target}
    pivot = ('s',writes[target])
    empty = frozenset()
    seen, stack = {empty}, [empty]
    peak = Q(0)
    eligible = 0
    while stack:
        done = stack.pop()
        if pred[pivot]<=done:
            eligible += 1
            live = sum((n for x,n in sizes.items() if ('s',writes[x]) in done and tails[x]-done), Q(0))
            peak = max(peak, live)
        for event, parents in pred.items():
            if event==pivot or event in done or not parents<=done:
                continue
            next_done = done | {event}
            if next_done not in seen:
                seen.add(next_done)
                stack.append(next_done)
    return {'examined_ideals':len(seen), 'ideals_at_pivot':eligible, 'peak_bytes':str(peak)}


def agree(oracle, data, weights, cap, point=None):
    actual = simulate_bytes(data,weights,cap,point)
    expected = oracle.replay(point)
    if actual != expected:
        raise AssertionError(('完整轨迹不一致',point))
    return actual


def upper_check(oracle, weights, budget):
    amounts = ' '.join(f'(ite {oracle.frame.signature[x]} 0 {numeral(Q(n))})'
                       for x,n in weights.items())
    predicate = f'(> (+ 0 {amounts}) {numeral(Q(budget["max_dram_bytes"]))})'
    result = oracle._check([oracle.frame], [predicate])
    if result!='unsat':
        raise AssertionError(('联合 DRAM 字节预算未获证实',result))
    return result


def small_cases():
    tests=[]
    batch=sample('phase02_cut/batch.json')
    for cap in ['0','3/2','2','5/2']:
        tests.append(('batch-'+cap, batch, {'x':'3/2','y':1}, cap, None,
                      [{'q':v} for v in ('1','5/2','3','7/2','5')]))
    oblique=sample('phase02_regions/oblique.json')
    tests.append(('open-oblique',oblique,{'A':'1/2','P':'3/2','B':'3/2'},3,None,
                  [{'u':a,'q':b} for a,b in product((1,2,3),('1','5/2','39/10','4'))]))
    data,weights,cap=multiconsumer_cut()
    tests.append(('multireader-cut',data,weights,cap,'rx',[{'q':v} for v in ('1','5/2','3','5')]))
    rows={}
    for name,data,weights,cap,target,points in tests:
        oracle=ByteOracle(data,weights,cap)
        for point in points:
            agree(oracle,data,weights,cap,point)
        solver=oracle.extremum(target)
        grid=exact_grid(data,weights,cap,target)
        if (solver['status'],solver['value'],solver['attained'])!=('exact',grid['supremum'],grid['attained']):
            raise AssertionError(('上确界或可达性不一致',name,solver,grid))
        zone=exact_zone(data,weights,cap,target)
        if (zone['supremum'],zone['attained'])!=(grid['supremum'],grid['attained']):
            raise AssertionError(('加权 DBM 上确界或可达性不一致',name,zone,grid))
        zone_witness=agree(oracle,data,weights,cap,zone['witness'])
        observed = zone_witness['makespan'] if target is None else zone_witness['intervals'][target]['end']
        if Q(observed)!=Q(zone['grid_max']):
            raise AssertionError(('加权 DBM 见证不一致',name,observed,zone))
        budget=group_budget(data,weights,cap,list(weights))
        rows[name]={'weights':weights,'capacity':cap,'target':target,'verified_full_traces':len(points),
                    'inputs':points,'smt':solver,'grid':grid,'dbm':zone,'budget':budget,
                    'budget_violation_query':upper_check(oracle,weights,budget)}
    cut=occupancy_cut(data,weights,cap,'x')
    brute=prefix_peak(data,weights,cap,'x')
    # a 和 b 的最后消费者不可跨代并存；a 两尾不可比较，b 只有一尾。
    assert cut['prefix_peak_bytes']==brute['peak_bytes']=='3'
    assert cut['copy_upper_bytes']=='5' and 3<=5<=2*3
    rows['multireader-cut']['topological_prefix_enumeration']=brute
    rows['multireader-cut']['weighted_cut']=cut
    return rows


def ragged():
    data, target, weights = dask_graph(_read('dask_7x8x4'),224,weighted=True)
    # 同一原生形状、时间输入与映射；唯一差别为按真实 nbytes 或全部填充到最大块。
    out={}
    methods = [('native_bytes',weights), ('max_padded_bytes',dict.fromkeys(weights,128))]
    for name,sizes in methods:
        oracle=ByteOracle(data,sizes,224)
        reference=agree(oracle,data,sizes,224)
        supreme=oracle.extremum(target)
        witness=oracle.witness_at(target,supreme['value'])
        record={'capacity_bytes':224,'source':'dask_7x8x4','weights':sizes,'target':target,
                'wcet_trace':reference,'continuous_supremum':supreme,'equality_query':witness}
        if witness['status']=='sat':
            actual=agree(oracle,data,sizes,224,witness['compute'])
            assert actual['intervals'][target]['end']==supreme['value']
            record['maximum_trace']=actual
        else:
            assert witness['status']=='unsat' and not supreme['attained']
            record['near_open_upper']=oracle.threshold(target, Q(supreme['value'])-Q(1,1000))
            assert record['near_open_upper']=='sat'
        out[name]=record
    out['same_inputs_in_padded_model']=agree(ByteOracle(data,methods[1][1],224),
        data,methods[1][1],224,out['native_bytes']['equality_query']['compute'])
    for name,time in [('native_bytes','56'),('max_padded_bytes','59')]:
        assert out[name]['wcet_trace']['intervals'][target]['end']==time
    assert out['native_bytes']['continuous_supremum']['value']=='60'
    assert out['max_padded_bytes']['continuous_supremum']['value']=='63'
    return out


def main():
    out={'scope':'M1-byte additive capacity, positive durations; fixed experimental service contracts',
         'small':small_cases(),'ragged':ragged()}
    path=ROOT/'results/phase04/m1_byte.json'
    path.write_text(json.dumps(out,indent=2,ensure_ascii=False)+'\n')
    print('M1-byte',sum(v['verified_full_traces'] for v in out['small'].values()),
          'small traces;',out['small']['multireader-cut']['weighted_cut'],
          'ragged model supremum',out['ragged']['native_bytes']['continuous_supremum'])


if __name__=='__main__':
    main()
