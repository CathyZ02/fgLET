"""Deterministic integer search over producer-version sequences (standard library)."""
from pathlib import Path
import argparse, itertools, json
from collections import Counter
from functools import lru_cache
from dataclasses import dataclass
HERE=Path(__file__).resolve().parent

def ceil(x,y):return -(-x//y)
def key(i):return 't_'+str(i)
def load(name):
    return json.loads(Path(name).read_text())
def size_data(file):
    v=load(file)
    return v['sizes'],{tuple(k.split('->')):val for k,val in v['slices'].items()}

@dataclass
class Column:
    p:int
    versions:dict
    patterns:dict
    colors:list
    count:int
    cost:int
    intervals:dict

def paint(intervals,H,n):
    # First fit on the cyclic lifetimes, then try fewer colors by exhaustive search.
    marks=[255]*n
    last=[]
    for m,(a,b) in sorted(intervals.items()):
        assert 0<=b-a<H
        for s,(st,en) in enumerate(last):
            if en<a and b<st+H:
                last[s]=(st,b)
                marks[m]=s
                break
        else:
            marks[m]=len(last)
            last.append((a,b))
    if len(last)>2:
        ordered=sorted(intervals)
        adj={m:[] for m in ordered}
        for u,v in itertools.combinations(ordered,2):
            a,b=intervals[u]; c,d=intervals[v]
            if b>=c or d>=a+H:
                adj[u].append(v)
                adj[v].append(u)
        chosen={}
        def rec(k):
            if len(chosen)==len(ordered):return True
            v=ordered[len(chosen)]
            blocked={chosen[u] for u in adj[v] if u in chosen}
            for s in range(min(k,1+len(set(chosen.values())))):
                if s not in blocked:
                    chosen[v]=s
                    if rec(k):return True
                    del chosen[v]
            return False
        for k in range(2,len(last)):
            if rec(k):
                for u,c in chosen.items():marks[u]=c
                break
    return marks

class Graph:
    def __init__(self,name,tasks,edges,sizes,slices):
        self.name=name
        self.tasks=tasks
        self.sizes=sizes
        self.slices=slices
        self.E=sorted(edges)
        self.T,self.P,self.D=zip(*[(t['T'],t['phi'],t['delta']) for t in tasks.values()])
        from math import lcm
        self.H=lcm(*self.T)
        self.N=[self.H//t for t in self.T]
        self.sink=len(tasks)-1
        for t in tasks.values():assert 0<=t['phi']<=t['delta']-t['L'] and t['delta']<=t['T']
        self.common=32+32*len(tasks)+24*len(edges)+sum(sizes.values())+sum(n for _,n in slices.values())
    def latest(self,p,i,j):
        return (j*self.T[i]+self.P[i]-self.D[p])//self.T[p]
    def stamp(self,p,j):
        return j*self.T[p]+self.P[p]
    def col(self,p,mapping):
        n=self.N[p]
        last={}
        pats={}
        for i,jobs in mapping.items():
            assert len(jobs)==self.N[i] and all(a<=b for a,b in zip(jobs,jobs[1:])) and jobs[-1]<=jobs[0]+n
            left=[]
            for j,m in enumerate(jobs):
                q,r=divmod(m,n)
                a=m*self.T[p]+self.D[p]-j*self.T[i]
                assert a<=self.P[i]
                left.append(a)
                use=j*self.T[i]+self.P[i]-q*self.H
                last[r]=max(last.get(r,-1),use)
            # Keep logical offsets as an offline witness only. The packed reader
            # maps are compiled after coloring and depend on actual slot IDs.
            pats[key(p)+'->'+key(i)]=[max(left)] if max(left)-min(left)<self.T[p] else left
        intervals={m:(self.D[p]+m*self.T[p],u) for m,u in last.items()}
        colors=paint(intervals,self.H,n)
        k=max(c for c in colors if c!=255)+1
        assert 1<=k<=255
        read_bytes=0
        for jobs in mapping.values():
            first=colors[jobs[0]%n]
            read_bytes+=len(jobs) if any(colors[m%n]!=first for m in jobs) else 1
        cost=self.sizes[key(p)]*k+n+32+16*len(pats)+read_bytes
        return Column(p,mapping,pats,colors,k,cost,intervals)
    def latest_col(self,p):
        return self.col(p,{i:[self.latest(p,i,j) for j in range(self.N[i])] for a,i in self.E if a==p})
    def score(self,cols):
        reads={(c.p,i):a for c in cols for i,a in c.versions.items()}
        pred={i:[p for p,j in self.E if i==j] for i in range(len(self.T))}
        @lru_cache(None)
        def rec(i,j):
            if not pred[i]:
                s=self.stamp(i,j)
                return s,s
            q,r=divmod(j,self.N[i])
            a=[rec(p,reads[p,i][r]+q*self.N[p]) for p in pred[i]]
            return min(x for x,y in a),max(y for x,y in a)
        td=age=0
        for j in range(self.N[self.sink]):
            lo,hi=rec(self.sink,j)
            td=max(td,hi-lo)
            age=max(age,(j+1)*self.T[-1]+self.D[-1]-lo)
        return td,age

def small():
    cfg=load(HERE/'small.json')
    return Graph('small',cfg['tasks'],[(0,2),(1,2)],*size_data(HERE/'small-bundles.json'))

def allseq(g,p,A):
    # Inclusive range of every usable producer version at each sink job.
    T=g.T[-1]
    def recur(js):
        j=len(js)
        if j==g.N[-1]:
            yield g.col(p,{2:js})
            return
        lo=ceil((j+1)*T+g.D[-1]-A-g.P[p],g.T[p])
        hi=g.latest(p,2,j)
        if j:
            lo=max(lo,js[-1])
            hi=min(hi,js[0]+g.N[p])
        for m in range(lo,hi+1):yield from recur(js+[m])
    return list(recur([]))

def search_small(g,A,B,log):
    pool=[allseq(g,p,A) for p in (0,1)]
    best=None
    for x in pool[0]:
        for y in pool[1]:
            log['branches']+=1
            size=g.common+x.cost+y.cost
            if B is not None and size>B:
                log['pruned_bytes']+=1
                continue
            td=age=0
            for j,(m,n) in enumerate(zip(x.versions[2],y.versions[2])):
                a,b=g.stamp(0,m),g.stamp(1,n)
                td=max(td,abs(a-b))
                age=max(age,(j+1)*g.T[2]+g.D[2]-min(a,b))
            assert age<=A
            score=(td,size,age)
            if best is None or score<best[0]:best=(score,[x,y])
    return best


def main():
    parser = argparse.ArgumentParser(description="Optimize the three-task example under a memory cap.")
    parser.add_argument("--age-us", type=int, choices=(24000, 27000), default=24000)
    parser.add_argument("--bytes", type=int, help="maximum communication storage in bytes")
    args = parser.parse_args()
    graph = small()
    best = search_small(graph, args.age_us, args.bytes, Counter())
    if best is None:
        print("No feasible assignment under the specified limits.")
        return
    (td, size, age), columns = best
    assert graph.score(columns) == (td, age)
    print(json.dumps(dict(td_us=td, mda_us=age, bytes=size,
                          slots=[c.count for c in columns],
                          reads={edge: offsets for c in columns for edge, offsets in c.patterns.items()}),
                     indent=2))


if __name__ == "__main__":
    main()
