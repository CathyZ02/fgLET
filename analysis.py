"""M1-byte：只按总剩余容量判层，保留 M0 的固定 DAG、服务与微序。"""
from collections import Counter, defaultdict
from fractions import Fraction as Q
from heapq import heappop, heappush
from itertools import product
from math import ceil, lcm

import networkx as nx

from src.region_analysis import integer_time
from src.residency_cut import best_closure, event_model, event_windows
from src.simulator import _compile


def _weights(data, demands, capacity):
    if demands.keys() != data['objects'].keys():
        raise ValueError("每个对象须有且只有一个正需求")
    if any(isinstance(x,(float,bool)) for x in [capacity,*demands.values()]):
        raise ValueError("容量和需求须精确编码")
    cap = Q(capacity)
    sizes = {x:Q(a) for x,a in demands.items()}
    if cap<0 or any(v<=0 for v in sizes.values()):
        raise ValueError("需要非负容量与正需求")
    return sizes, cap


def simulate_bytes(instance, demands, capacity, compute=None):
    """用物理单位输出可复算的完整时间/层轨迹；地址连续性不属于此模型。"""
    sizes, capacity = _weights(instance,demands,capacity)
    norm, scale = integer_time(instance)
    tasks, ops, objects, queues, owner, pred = _compile(norm)
    supplied={} if compute is None else compute
    costs={v:Q(s['wcet'],scale) for v,s in ops.items() if s['kind']=='compute'}
    if not supplied.keys() <= costs.keys():
        raise ValueError("只能设置纯计算")
    for v,c in supplied.items():
        if isinstance(c,(float,bool)):
            raise ValueError("纯计算取值须精确")
        d=Q(c)
        if not Q(ops[v]['bcet'],scale)<=d<=Q(ops[v]['wcet'],scale):
            raise ValueError("纯计算超界")
        costs[v]=d
    core={v:i for i,q in enumerate(queues) for v in q}
    successors=defaultdict(list)
    remaining={v:len(parents) for v,parents in pred.items()}
    for v,parents in pred.items():
        for parent in parents:
            successors[parent].append(v)
    tails=defaultdict(list)
    pending={}
    for x,o in objects.items():
        pending[x]=len(o['consumers'])
        for t in o['consumers']:
            tails[tasks[t]['ops'][-1]].append(x)
    agenda=[]
    def ready(v,clock):
        heappush(agenda,(max(clock,Q(tasks[owner[v]]['release'],scale)),1,core[v],v))
    for v in ops:
        if not remaining[v]:
            ready(v,0)
    used=Q(0)
    intervals,lifetimes={},{}
    while agenda:
        t,phase,rank,v=heappop(agenda)
        s=ops[v]
        if phase==0:
            for x in tails[v]:
                pending[x]-=1
                if not pending[x]:
                    lifetimes[x]['free']=str(t)
                    if lifetimes[x]['location']=='S':
                        used-=sizes[x]
            for child in successors[v]:
                remaining[child]-=1
                if not remaining[child]:
                    ready(child,t)
            continue
        if s['kind']=='compute':
            duration=costs[v]
        else:
            x=s['object']
            if s['kind']=='write':
                fast=used+sizes[x]<=capacity
                lifetimes[x]={'location':'S' if fast else 'D','alloc':str(t),'free':None}
                if fast:
                    used+=sizes[x]
            tier=lifetimes[x]['location']
            duration=Q(objects[x][s['kind']][tier],scale)
        end=t+duration
        intervals[v]={'start':str(t),'end':str(end)}
        heappush(agenda,(end,0,rank,v))
    if len(intervals)!=len(ops) or used or any(pending.values()):
        raise AssertionError("不完整的 M1 轨迹")
    return {'compute':{v:str(d) for v,d in costs.items()},'intervals':intervals,
            'lifetimes':lifetimes,'makespan':str(max(Q(row['end']) for row in intervals.values()))}


def influence(instance, demands, capacity, target=None):
    """时间前驱全保留；每次申请只加入仍可能贡献正字节的对象。"""
    sizes, cap = _weights(instance,demands,capacity)
    norm, scale = integer_time(instance)
    graph, rank, write, ends, owner, pred = event_model(norm)
    if target is not None and target not in pred:
        raise ValueError("未知目标")
    bounds=event_windows(norm,graph,owner,pred,{})
    ancestors={e:nx.ancestors(graph,e) for e in graph}
    def prior(a,b):
        return a in ancestors[b] or (bounds[a][1],rank[a]) < (bounds[b][0],rank[b])
    possible={x:[y for y in write if x!=y and sizes[y]<=cap and not prior(write[x],write[y])
                 and any(not prior(e,write[x]) for e in ends[y])] for x in write}
    fixed={x:('D' if sizes[x]>cap else 'S') for x in write
           if sizes[x]>cap or sizes[x]+sum(sizes[y] for y in possible[x])<=cap}
    pending=[('f',target)] if target is not None else [('f',v) for v in pred]
    seen=set()
    while pending:
        key=pending.pop()
        if key in seen:
            continue
        seen.add(key)
        phase,v=key
        if phase=='s':
            pending.extend(('f',u) for u in pred[v])
        elif phase=='f':
            pending.append(('s',v))
            op=norm['ops'][v]
            if op['kind']!='compute':
                x=op['object']
                service=norm['objects'][x][op['kind']]
                if service['S']!=service['D']:
                    pending.append(('p',x))
        elif v not in fixed:
            pending.append(write[v])
            for y in possible[v]:
                pending.extend([('p',y),write[y],*ends[y]])
    variables=sorted(v for k,v in seen if k=='f' and norm['ops'][v]['kind']=='compute'
                     and norm['ops'][v]['wcet']>norm['ops'][v]['bcet'])
    return {'variables':variables,'scale':scale,'events':sum(k!='p' for k,v in seen),
            'fixed':fixed,'possible':possible}


def exact_grid(instance, demands, capacity, target=None):
    closure=influence(instance,demands,capacity,target)
    variables=closure['variables']
    norm,scale=integer_time(instance)
    k=len(variables)+1
    best=None
    witness={}
    checks=0
    axes=[range(norm['ops'][v]['bcet']*k,norm['ops'][v]['wcet']*k+1) for v in variables]
    for coords in product(*axes):
        point={v:Q(d,scale*k) for v,d in zip(variables,coords)}
        tr=simulate_bytes(instance,demands,capacity,point)
        score=Q(tr['makespan'] if target is None else tr['intervals'][target]['end'])
        if best is None or score>best:
            best,witness=score,tr['compute']
        checks+=1
    return {'supremum':str(Q(ceil(best*scale),scale)),'attained':(best*scale).denominator==1,
            'grid_max':str(best),'witness':witness,'grid_points':checks,'K':k,'closure':closure}


def group_budget(instance, demands, capacity, group):
    """第一笔溢出的已承认字节下界，只取可编程核查的外部候选包络。"""
    sizes,cap=_weights(instance,demands,capacity)
    group=set(group)
    if not group or not group<=sizes.keys():
        raise ValueError("需要非空合法组")
    candidates=influence(instance,demands,capacity)['possible']
    unit=Q(1,lcm(cap.denominator,*(s.denominator for s in sizes.values())))
    outside={x:min(cap,sum((sizes[y] for y in candidates[x] if y not in group),Q(0))) for x in group}
    # 实际未选层未知，取所有可能的首个 D 申请给出的最弱保证。
    first={x:max(Q(0),cap-sizes[x]-outside[x]+unit) for x in group}
    total=sum(sizes[x] for x in group)
    guarantee=min(total,min(first.values()))
    return {'max_dram_bytes':str(total-guarantee),'min_sram_bytes':str(guarantee),
            'if_spill_sram_bytes':{x:str(first[x]) for x in sorted(group)},
            'outside_bytes':{x:str(outside[x]) for x in sorted(group)}}

def occupancy_cut(instance, demands, capacity, target_object, subset=None):
    """目标写之前的拓扑前缀活字节上界。对极大消费者选择取最大，并计算一次复制割松弛。"""
    sizes, cap = _weights(instance, demands, capacity)
    norm, _ = integer_time(instance)
    graph, _, writes, tails, _, _ = event_model(norm)
    pivot = writes[target_object]
    pool = set(writes) if subset is None else set(subset)
    if not pool <= writes.keys():
        raise ValueError("候选集合含未知对象")
    before, after = nx.ancestors(graph, pivot), nx.descendants(graph, pivot)
    candidates = sorted(y for y in pool if y != target_object and sizes[y] <= cap
                        and writes[y] not in after and any(e not in before for e in tails[y]))
    scale = lcm(*(sizes[y].denominator for y in candidates))
    weights = {y: int(sizes[y]*scale) for y in candidates}
    selectors = {y: [e for e in tails[y] if not any(
        e != other and nx.has_path(graph, e, other) for other in tails[y])] for y in candidates}
    copies = Counter()
    for y in candidates:
        copies[writes[y]] += weights[y]*len(selectors[y])
        for event in selectors[y]:
            copies[event] -= weights[y]
    copied = min(sum(weights.values()), best_closure(graph, copies, pivot))
    best = 0
    choices = 0
    for chosen in product(*(selectors[y] for y in candidates)):
        score = Counter()
        for y, end in zip(candidates, chosen):
            score[writes[y]] += weights[y]
            score[end] -= weights[y]
        best = max(best, best_closure(graph, score, pivot))
        choices += 1
    return {'prefix_peak_bytes':str(Q(best, scale)), 'copy_upper_bytes':str(Q(copied, scale)),
            'sram_upper_bytes':str(min(cap, Q(best, scale))), 'candidates':candidates,
            'witness_combinations':choices}
