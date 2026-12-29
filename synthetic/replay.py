"""Reconstruct sink timestamps from periodic logical reads. Standard library only."""
from fractions import Fraction
from functools import lru_cache
import math


@lru_cache(maxsize=3200)
def response_times(ordered):
    """Use exact execution costs on each core with the supplied priority order."""
    result={}
    for pos,(name,period,cost,core) in enumerate(ordered):
        c=Fraction(cost)
        higher=[(t,Fraction(x)) for _,t,x,k in ordered[:pos] if k==core]
        w=c
        while True:
            new=c+sum(math.ceil(w/t)*x for t,x in higher)
            if new==w or new>period:
                result[name]=new
                break
            w=new
    return result


def check_bounds(c):
    tasks=c['tasks']
    order=c['priority']
    if len(order)!=len(tasks) or set(order)!=set(tasks):
        raise ValueError('invalid priority permutation')
    bounds=response_times(tuple((i,tasks[i]['T'],tasks[i]['C'],tasks[i]['processor_id']) for i in order))
    if any(bounds[i]!=Fraction(t['L']) for i,t in tasks.items()):
        raise ValueError('response bounds disagree for '+c['workload'])


def replay(c):
    """Check every edge over H and recursively follow latest visible producer jobs.

    All comparisons on the time axis use native ticks. Negative job numbers refer
    to the preceding period, as required for steady-state data age and TD.
    """
    check_bounds(c)
    tasks, sink, reads = c['tasks'], c['sink'], c['reads']
    H = math.lcm(*(t['T'] for t in tasks.values()))
    if H != c['hyperperiod']:
        raise ValueError('hyperperiod mismatch')
    pred = {name: [] for name in tasks}
    errors = set()
    for p,i in c['edges']:
        pred[i].append(p)
        R = reads[i][p]
        if isinstance(R,list):
            T=tasks[i]['T']
            if len(R)!=H//T:
                raise ValueError('residue vector length mismatch')
            if any(x>y+T for x,y in zip(R,R[1:]+R[:1])):
                errors.add('order')
    for i,t in tasks.items():
        phase=max([t['phi_orig']]+[max(x) if isinstance(x,list) else x for x in reads[i].values()])
        if phase+Fraction(t['L'])>t['delta']:
            errors.add('window')
        if not 0 < t['delta']-phase <= t['T']:
            errors.add('window')
    @lru_cache(None)
    def extremes(i,j):
        t=tasks[i]
        if not pred[i]:
            stamp=j*t['T']+t['phi_orig']
            return stamp,stamp
        lo,hi=math.inf,-math.inf
        for p in pred[i]:
            R=reads[i][p]
            r=j*t['T']+(R[j%len(R)] if isinstance(R,list) else R)
            v=tasks[p]
            k=(r-v['delta'])//v['T']
            a,b=extremes(p,k)
            lo,hi=min(lo,a),max(hi,b)
        return lo,hi
    t=tasks[sink]
    td=mda=0
    for j in range(H//t['T']):
        a,b=extremes(sink,j)
        td=max(td,b-a)
        mda=max(mda,(j+1)*t['T']+t['delta']-a)
    extremes.cache_clear()
    td/=c['time_scale']
    mda/=c['time_scale']
    for key,value in [('td',td),('mda',mda)]:
        expected=c['expected_'+key]
        if expected is not None and abs(value-expected)>1.e-6:
            errors.add(key)
    if c.get('guard') is not None and mda>c['guard']+1.e-6:
        errors.add('guard')
    return td,mda,sorted(errors)
