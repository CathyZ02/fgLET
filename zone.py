"""M1-byte 完整 DBM，小图精确对照。共用差分矩阵原语，容量和分支属于 M1。"""
from fractions import Fraction as Q
from itertools import product

from extensions.m1_byte.analysis import _weights
from src.region_analysis import integer_time
from src.simulator import _compile
from src.zone_wcrt import Zone, split

def exact_zone(instance, demands, capacity, target=None):
    sizes, cap = _weights(instance, demands, capacity)
    norm, scale = integer_time(instance)
    tasks, ops, objects, cores, owner, pred = _compile(norm)
    if target is not None and target not in ops:
        raise ValueError('未知目标')
    k = 1 + sum(s['kind']=='compute' and s['bcet']<s['wcet'] for s in ops.values())
    start = {v: 2*i+1 for i,v in enumerate(ops)}
    end = {v: node+1 for v,node in start.items()}
    writes = {s['object']:v for v,s in ops.items() if s['kind']=='write'}
    rank = {v:i for i,row in enumerate(cores) for v in row}
    names = sorted(objects)
    goals = list(ops) if target is None else [target]

    def earliest(z, v):
        # 下界均已施加，按首个取等的源展开 max 等式。
        candidates = [(0, tasks[owner[v]]['release']*k), *((end[u], 0) for u in sorted(pred[v]))]
        for node, offset in candidates:
            same, z = split(z, node, start[v], offset)
            if same is not None:
                yield same
            if z is None:
                return

    def guard(z, x, sig, remaining, used):
        if used+sizes[x]>cap or used+sizes[x]+sum(sizes[y] for y in remaining)<=cap:
            if (used+sizes[x]<=cap)==(sig[x]=='S'):
                yield z
            return
        y,*rest = remaining
        wx,wy = writes[x],writes[y]
        before,later = split(z, start[wx], start[wy], 0 if rank[wy]<rank[wx] else -1)
        if later is not None:
            yield from guard(later, x, sig, rest, used)
        for t in objects[y]['consumers']:
            if before is None:
                return
            live,before = split(before, end[tasks[t]['ops'][-1]], start[wx], -1)
            if live is not None:
                yield from guard(live, x, sig, rest, used+sizes[y])
        if before is not None:
            yield from guard(before, x, sig, rest, used)

    best, witness, count = None, None, 0
    for locs in product(*[('D',) if sizes[o]>cap else ('S','D') for o in names]):
        sig = dict(zip(names,locs))
        z = Zone.universe(2*len(ops)+1)
        for v,s in ops.items():
            if s['kind']=='compute':
                lo,hi = s['bcet'],s['wcet']
            else:
                lo = hi = objects[s['object']][s['kind']][sig[s['object']]]
            z = z.add(start[v], end[v], hi*k).add(end[v], start[v], -lo*k)
            z = z.add(start[v], 0, -tasks[owner[v]]['release']*k)
            for p in pred[v]:
                z = z.add(start[v], end[p], 0)
        zones = [z]
        for v in ops:
            zones = [q for z in zones for q in earliest(z,v)]
        for x in names:
            candidates = [y for y in names if x!=y and sig[y]=='S']
            zones = [q for z in zones for q in guard(z,x,sig,candidates,0)]
        for z in zones:
            count += 1
            times = z.d[0]
            value = max(times[end[v]] for v in goals)
            if best is None or value>best:
                best = value
                witness = {v:str(Q(times[end[v]]-times[start[v]],k*scale))
                           for v,s in ops.items() if s['kind']=='compute'}
    if best is None:
        raise AssertionError('合法输入的区并集为空')
    return {'supremum':str(Q((best+k-1)//k,scale)), 'attained':best%k==0,
            'grid_max':str(Q(best,k*scale)), 'witness':witness, 'zones':count, 'K':k}
