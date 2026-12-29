"""Independent integer-event oracle for single-sink periodic DAGs.

Only standard Python. No solver code, historical bound, candidate generator or
solver-supplied read offsets are used to construct the exhaustive search.
"""
from collections import Counter
from itertools import product
from math import lcm
from fractions import Fraction
from pathlib import Path
import argparse
import json


def require(condition, msg):
    if not condition:
        raise ValueError(msg)


def integer_ticks(x, scale):
    v = Fraction(str(x)) * scale
    require(v.denominator == 1, "inexact time grid")
    return int(v)


class Events:
    def __init__(self, data):
        nodes = data["nodes"]
        self.scale = data["graph"]["ticks_per_ms"]
        self.sink = len(nodes)-1
        self.T, self.phase, self.D, self.L = [], [], [], []
        require(len(set(t["processor_id"] for t in nodes)) == len(nodes), "one task per CPU")
        for i, t in enumerate(nodes):
            require(i == t["id"], "topological node numbers required")
            for values, field in [(self.T, "period"), (self.phase, "phase"),
                                  (self.D, "deadline"), (self.L, "execution_time")]:
                values.append(integer_ticks(t[field], self.scale))
            require(0 <= self.phase[i] and 0 < self.L[i] <= self.D[i]
                    and self.phase[i]+self.D[i] <= self.T[i], "timing")
        self.H = lcm(*self.T)
        self.N = [self.H//t for t in self.T]
        self.edges = sorted([(e["source"], e["target"]) for e in data["links"]],
                            key=lambda e: (-e[1], e[0]))
        self.pred = [[p for p, r in self.edges if r == i] for i in range(len(nodes))]
        degree = Counter(p for p, i in self.edges)
        require(all(p < i for p, i in self.edges) and all(degree[i] for i in range(self.sink)),
                "topologically sorted, single sink required")
        self.candidate = {(p, i) for p, i in self.edges if not self.pred[p] or degree[p] > 1}

        def chains(i):
            if not self.pred[i]:
                return [(i,)]
            return [path+(i,) for p in self.pred[i] for path in chains(p)]
        self.paths = chains(self.sink)
        require(sorted(self.paths) == sorted(map(tuple, data["ECs"])), "missing or extra paths")

    def start(self, i, j):
        return j*self.T[i] + self.phase[i]

    def write(self, i, j):
        return self.start(i, j) + self.D[i]

    def score(self, mapping):
        td = age = 0
        ages = [0]*len(self.paths)
        for k in range(self.N[self.sink]):
            ts = []
            for b, path in enumerate(self.paths):
                j = k
                for p, i in reversed(list(zip(path, path[1:]))):
                    j = mapping[p, i, j]
                ts.append(self.start(path[0], j))
                ages[b] = max(ages[b], self.write(self.sink, k+1)-ts[-1])
            td = max(td, max(ts)-min(ts))
            age = max(age, self.write(self.sink, k+1)-min(ts))
        return td, age, ages

    def replay(self, offsets, free):
        """Replay completed solver patterns or the input schedule via a backwards clock scan."""
        o = self.sink
        live = [set() for _ in self.T]
        live[o] = set(range(self.N[o]))
        selected, equality = {}, 0
        require(set(offsets) == free, "incorrect free edges")
        for p, i in self.edges:
            a = offsets.get((p, i), [0]*self.N[i])
            require(len(a) == self.N[i] and all(type(v) is int for v in a), "residues")
            require(max(a) <= self.D[i]-self.L[i], "reader window")
            absolute = [self.start(i, j)+v for j, v in enumerate(a)]
            require(all(x <= y for x, y in zip(absolute, absolute[1:]+[absolute[0]+self.H])),
                    "cyclic read order")
            for j in live[i]:
                r = self.start(i, j)+a[j % self.N[i]]
                # At equality a publication is visible. Job numbers stay signed.
                t = r
                while (t-self.write(p, 0)) % self.T[p]:
                    t -= 1
                m = (t-self.write(p, 0))//self.T[p]
                equality += t == r
                selected[p, i, j] = m
                live[p].add(m)
        return selected, self.score(selected), equality

    def mappings(self, A, free):
        """Enumerate distinct live version maps; unobserved residues are existential."""
        o = self.sink
        need = [{} for _ in self.T]
        need[o] = {k: self.write(o, k+1)-A for k in range(self.N[o])}
        events = [[] for _ in self.T]
        # Absolute time sweep between the oldest legal source and last sink write.
        for t in range(min(need[o].values()), self.write(o, self.N[o]-1)+1):
            for p, period in enumerate(self.T):
                j, rem = divmod(t-self.write(p, 0), period)
                if not rem:
                    events[p].append((t, j))

        def visit(pos, pending, mapping):
            if pos == len(self.edges):
                yield mapping
                return
            p, i = self.edges[pos]
            choices = {}
            for j, cutoff in pending[i].items():
                cycle, residue = divmod(j, self.N[i])
                latest = self.write(i, j)-self.L[i] if (p, i) in free else self.start(i, j)
                options = [m-cycle*self.N[p] for t, m in events[p] if cutoff <= t <= latest]
                if (p, i) not in free:
                    options = options[-1:]
                if not self.pred[p]:
                    # A source's relevant event is its sample, before publication.
                    options = [m for m in options if self.start(p, m+cycle*self.N[p]) >= cutoff]
                choices[residue] = choices.get(residue, set(options)) & set(options)
                if not choices[residue]:
                    return
            residues = sorted(choices)
            for writers in product(*(sorted(choices[r]) for r in residues)):
                # On an adjustable edge the chosen write instants themselves are
                # admissible logical reads, including the wrap to the next period.
                if any(x > y for x, y in zip(writers, writers[1:]+(writers[0]+self.N[p],))):
                    continue
                chosen = dict(zip(residues, writers))
                further = pending.copy()
                further[p] = pending[p].copy()
                updated = mapping.copy()
                for j, cutoff in pending[i].items():
                    cycle, residue = divmod(j, self.N[i])
                    m = chosen[residue]+cycle*self.N[p]
                    updated[p, i, j] = m
                    further[p][m] = max(cutoff, further[p].get(m, cutoff))
                yield from visit(pos+1, further, updated)
        yield from visit(0, need, {})

    def solve(self, A, free, returned=None):
        best, witness = None, None
        count = ties = 0
        member = False
        optimal_ages = set()
        for mapping in self.mappings(A, free):
            td, age, _ = self.score(mapping)
            require(age <= A, "oracle emitted an invalid age")
            count += 1
            if best is None or td < best:
                best, witness, ties = td, mapping, 0
                optimal_ages.clear()
            if td == best:
                ties += 1
                optimal_ages.add(age)
            if mapping == returned:
                member = True
        return dict(count=count, td=best, ties=ties, ages=sorted(optimal_ages),
                    member=member, witness=rows(witness))

    def offset_cost(self, mapping, free, B, charged):
        """Minimize absolute adjustments in the *declared* finite domain.

        This second check runs after the unbounded-domain map enumeration.
        All reader residues must admit a read, even if their cost is zero.
        """
        total = 0
        for p, i in free:
            n = self.N[i]
            s = [self.start(i, j) for j in range(n)]
            lo = [x-B for x in s]
            hi = [x+self.D[i]-self.L[i] for x in s]
            for (u, v, j), m in mapping.items():
                if (p, i) != (u, v):
                    continue
                h, k = divmod(j, n)
                lo[k] = max(lo[k], self.write(p, m)-h*self.H)
                hi[k] = min(hi[k], self.write(p, m+1)-1-h*self.H)
            def cost(k, t):
                return abs(t-s[k]) if (p,i,k) in charged else 0
            best = None
            for first in range(lo[0], hi[0]+1):
                partial = {first: cost(0, first)}
                for k in range(1, n):
                    updated = {}
                    for t in range(max(first, lo[k]), min(first+self.H, hi[k])+1):
                        prev = min((v for x,v in partial.items() if x <= t), default=None)
                        if prev is not None:
                            updated[t] = prev + cost(k, t)
                    partial = updated
                    if not partial:
                        break
                if partial:
                    v = min(partial.values())
                    best = v if best is None else min(v, best)
            if best is None:
                return None
            total += best
        return total


def rows(mapping):
    return [list(key)+[m] for key, m in sorted((mapping or {}).items())]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", action="store_true",
                        help="show minimum TD per method and MDA limit, in milliseconds")
    args = parser.parse_args()
    if args.summary:
        print(f"{'Graph':<12} {'MDA limit':>10} {'Joint TD':>10} {'AllJoint TD':>12}  (ms)")
    for path in sorted(Path(__file__).with_name("inputs").glob("*.json")):
        doc = json.loads(path.read_text())
        g = Events(doc)
        for A in doc["graph"]["guards_ticks"]:
            times = []
            for label, edges in [("Joint", g.candidate), ("AllJoint", set(g.edges))]:
                result = g.solve(A, edges)
                if args.summary:
                    td = result["td"]
                    times.append("infeasible" if td is None else f"{td / g.scale:g}")
                else:
                    print(path.stem, A, label, result)
            if args.summary:
                print(f"{path.stem:<12} {A / g.scale:>10g} {times[0]:>10} {times[1]:>12}")
