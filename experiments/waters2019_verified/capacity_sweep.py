"""Recompute the WATERS capacity sweep for Figure 14 from a valid fLET-DART record."""

import csv
import json
from pathlib import Path

import run
from waters.capacity.optimizer import Graph, ceil, key, size_data


def lower_size(g, p, k=1):
    # One descriptor and at least one read-slot code per outgoing edge.
    return k * g.sizes[key(p)] + g.N[p] + 32 + 17 * sum(a == p for a, i in g.E)


def planner(g, A):
    # The 33 Localization jobs index all sink ancestries, including wrap.
    def block(j):
        return g.latest(1, 3, g.latest(3, 7, j))

    n = g.N[1]
    samples = [[] for _ in range(n)]
    nextwrite = [0] * n
    for j in range(g.N[7]):
        q, b = divmod(block(j), n)
        samples[b].append(j - q * g.N[7])
    for j in range(g.N[8]):
        q, b = divmod(block(g.latest(7, 8, j)), n)
        nextwrite[b] = max(nextwrite[b], (j + 1) * g.T[8] + g.D[8] - q * g.H)
    anchors = {p: [g.latest(p, 1, b) for b in range(n)] for p in (0, 2)}

    def span(p, b):  # all constant choices for a block
        return range(ceil(nextwrite[b] - A - g.P[p], g.T[p]), g.latest(p, 7, min(samples[b])) + 1)

    def extend(p, x, b):
        q, k = divmod(b, n)
        return x[k] + q * g.N[p]

    def stream(p, x):
        return [extend(p, x, block(j)) for j in range(g.N[7])]

    def lidar():
        # Retain exactly the versions forced by Localization, use the
        # newest of those at each Planner job (one-slot alternative).
        from bisect import bisect_right

        base = anchors[0]
        yield "latest-forced", [
            extend(0, base, bisect_right(base, g.latest(0, 7, j)) - 1) for j in range(g.N[7])
        ]
        yield "aligned", stream(0, base)
        for b in range(n):
            # Move one block or coalesce two adjacent blocks on a new
            # version. Respect the preceding and following anchor indices.
            for length in [1, 2]:
                if b + length > n:
                    continue
                for m in span(0, b):
                    if length == 1 and m == base[b]:
                        continue
                    if not extend(0, base, b - 1) <= m <= extend(0, base, b + length):
                        continue
                    if length == 2 and m not in span(0, b + 1):
                        continue
                    x = base.copy()
                    x[b : b + length] = [m] * length
                    yield f"move-{b}x{length}-to-{m}", stream(0, x)

    t2 = g.col(
        2,
        {
            1: anchors[2],
            3: [extend(2, anchors[2], g.latest(1, 3, j)) for j in range(g.N[3])],
            7: stream(2, anchors[2]),
        },
    )
    fixed = [t2] + [g.latest_col(p) for p in (1, 3, 7)]

    def local_choices(x):
        windows = []
        for b in range(n):
            extra = [g.stamp(0, x[j % g.N[7]] + (j // g.N[7]) * g.N[0]) for j in samples[b]]
            stamps = [g.stamp(p, anchors[p][b]) for p in (0, 2)] + extra
            windows.append((min(stamps), max(stamps)))
        return windows

    def others(windows, policy):
        choices = {p: [] for p in (6, 5, 4)}
        for b, (lo, hi) in enumerate(windows):
            for p in choices:

                def score(m):
                    s = g.stamp(p, m)
                    return max(hi, s) - min(lo, s), abs(2 * s - lo - hi), m

                if p == 6 and policy == "late":
                    m = span(p, b)[-1]
                else:
                    m = min(span(p, b), key=score)
                choices[p].append(m)
                s = g.stamp(p, m)
                lo, hi = min(lo, s), max(hi, s)
        return [g.col(p, {7: stream(p, x)}) for p, x in choices.items()]

    return fixed, lidar, anchors[0], local_choices, others


def search_waters(g, A, B):
    fixed, lidar, anchors, windows, others = planner(g, A)
    partial = g.common + sum(x.cost for x in fixed)
    floor = sum(lower_size(g, p) for p in (4, 5, 6))
    best = None

    # The full latest-value pattern is always a legal first-stage fallback.
    def consider(cols, label):
        nonlocal best
        n = g.common + sum(c.cost for c in cols)
        if B is not None and n > B:
            return
        td, age = g.score(cols)
        if age > A:
            return
        rank = (td, n, age)
        if best is None or rank < best[0]:
            best = rank, cols, label

    consider([g.latest_col(p) for p in range(8)], "first-stage")
    for name, jobs in lidar():
        extremes = windows(jobs)
        if best and max(hi - lo for lo, hi in extremes) > best[0][0]:
            continue
        t0 = g.col(0, {1: anchors, 7: jobs})
        if B is not None and partial + t0.cost + floor > B:
            continue
        for policy in ["nearest", "late"]:
            consider(fixed + [t0] + others(extremes, policy), name + "-" + policy)
    return best


def refine(g, A, limit, incumbent):
    """Try the published two-slot LiDAR reachability refinement."""
    t = g.T

    def F(p, j):
        return g.stamp(p, j)

    def W(p, j):
        return j * t[p] + g.D[p]

    def source(j):
        b = g.latest(1, 3, g.latest(3, 7, j))
        return [F(p, g.latest(p, 1, b)) for p in (0, 2)]

    def event(m):
        return ceil(W(6, m) - g.P[7], t[7])

    def forced():
        odd = min(max(abs(F(6, m) - a) for a in source(event(m))) for m in range(1, g.N[6], 2))
        skip = min(max(a - F(6, m - 2) for a in source(event(m + 2) - 1)) for m in range(0, g.N[6], 2))
        return min(odd, skip)

    def gate(j, A, D):
        v = source(j) + [F(6, 2 * (g.latest(6, 7, j) // 2))]
        last = ceil(W(7, j + 1) - g.P[8], t[8]) - 1
        J = W(8, last + 1)
        if max(v) - min(v) > D or J - min(v) > A:
            return 1, 0
        return ceil(max(J - A, max(v) - D) - g.P[0], t[0]), min(
            g.latest(0, 7, j), (min(v) + D - g.P[0]) // t[0]
        )

    def reach(A, D, witness=False):
        # Cut after the first Localization read. At the next cut the
        # selected anchor must be in the same slot. The other slot must
        # reproduce its carried index, unless unused across that cut.
        assert D < forced()
        start = F(1, 0)
        a = g.latest(0, 1, 0)
        j0 = ceil(start - g.P[7], t[7])
        if not F(7, j0 - 1) < start < F(7, j0) or a != 2:
            raise ValueError("DART phases do not match the two-slot analysis assumptions")
        events = sorted(
            [(W(0, m), 0, m) for m in range(a + 1, a + 1 + g.N[0])]
            + [(F(7, j), 2, j) for j in range(j0, j0 + g.N[7])]
            + [(F(1, b), 1, g.latest(0, 1, b)) for b in range(1, g.N[1] + 1)]
        )
        assert start < events[0][0] and events[-1][0] == start + g.H
        limits = {j: gate(j, A, D) for _, k, j in events if k == 2}
        if any(l > h for l, h in limits.values()):
            return False
        low, high = limits[j0]
        # The second slot may be older than low, equivalent to leaving it unused.
        for other in range(low - 1, a):
            # Parameterize the seam by the first Planner choice; any
            # smaller previous job only relaxes the cyclic order condition.
            for first in (a, other):
                if not low <= first <= high:
                    continue
                states = {(a, other): first}
                paths = {(a, other): None}
                for _, k, j in events:
                    res = {}
                    new = {}

                    def add(dest, m):
                        if m < res.get(dest, 10**9):
                            res[dest] = m
                            if witness:
                                new[dest] = (paths[s], m) if k == 2 else paths[s]

                    for s, m in states.items():
                        if k == 0:
                            add(s, m)
                            add((j, s[1]), m)
                            add((s[0], j), m)
                        if k == 1 and j in s:
                            add(s, m)
                        if k == 2:
                            left, right = limits[j]
                            for z in s:
                                if max(left, m) <= z <= right and (j != j0 or z == first):
                                    add(s, z)
                    states, paths = res, new
                    if not states:
                        break
                for (x, y), prev in states.items():
                    if (
                        x == a + g.N[0]
                        and (other < low or y == other + g.N[0])
                        and prev <= first + g.N[0]
                    ):
                        if witness:
                            seq = [None] * g.N[7]
                            node = paths[x, y]
                            for j in reversed(range(j0, j0 + g.N[7])):
                                node, m = node
                                q, k = divmod(j, g.N[7])
                                seq[k] = m - q * g.N[0]
                            return seq
                        return True
        return False

    def fit(A, D):
        fixed, lidar, anchors, _, _ = planner(g, A)
        xs = reach(A, D, True)
        if not xs:
            return None
        zs = [g.latest(6, 7, j) // 2 * 2 for j in range(g.N[7])]
        cols = fixed + [g.col(0, {1: anchors, 7: xs}), g.col(6, {7: zs})]
        # For the two short-period sources choose the first feasible grid
        # point around the upper trunk anchor, grouping adjacent identical reads.
        v4, v5 = [], []
        for j, (m, z) in enumerate(zip(xs, zs)):
            samples = source(j) + [F(0, m), F(6, z)]
            end = W(8, ceil(W(7, j + 1) - g.P[8], t[8]))
            for p, row in ((5, v5), (4, v4)):
                lo = ceil(max(end - A, max(samples) - D) - g.P[p], t[p])
                hi = min(g.latest(p, 7, j), (min(samples) + D - g.P[p]) // t[p])
                if hi < lo:
                    return None
                v = max(lo, min(hi, ceil(source(j)[1] - g.P[p], t[p])))
                samples.append(F(p, v))
                row.append(v)
        cols.extend([g.col(4, {7: v4}), g.col(5, {7: v5})])
        return cols

    lo, hi = -1, forced() - 1
    if not reach(A, hi):
        return incumbent
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if reach(A, mid):
            hi = mid
        else:
            lo = mid
    cols = fit(A, hi)
    if cols:
        td, age = g.score(cols)
        alloc = g.common + sum(c.cost for c in cols)
        if alloc <= limit and age <= A and (incumbent is None or td < incumbent[0][0]):
            return ((td, alloc, age), cols, "two-slot-reachability")
    return incumbent


def generate(dart, csv_path):
    if not __debug__:
        raise ValueError("The capacity checks require Python assertions")
    record = json.loads(Path(dart).read_text())
    if record["id"] != "fLET-DART" or not record["valid"]:
        raise ValueError("Expected a valid fLET-DART result")
    fg = run.restore(run.INPUT, record["configuration"])
    tasks = {
        key(i): dict(T=task.T, phi=task.phi, delta=task.phi + task.D, L=fg.fixed_wcrt_by_task[key(i)])
        for i in range(9)
        for task in [fg.get_task(key(i))]
    }
    g = Graph("waters", tasks, run.EDGES, *size_data(run.ROOT / "waters/memory/bundles.json"))
    ages = record["metrics"]["mda_ticks"], record["default_metrics"]["mda_ticks"]
    if g.score([g.latest_col(p) for p in range(g.sink)])[1] != ages[0]:
        raise ValueError("DART record has inconsistent MDA")
    if ages[0] >= ages[1]:
        raise ValueError("Figure 14 requires two distinct MDA limits")
    rows = []
    for age in ages:
        for percent in (None, 75, 90, 100):
            cap = None if percent is None else base * percent // 100
            best = search_waters(g, age, cap)
            floor = g.common + sum(lower_size(g, p) for p in range(g.sink))
            if cap and cap < floor + g.sizes["t_0"] + g.sizes["t_6"]:
                best = refine(g, age, cap, best)
            if best is None:
                raise ValueError(f"No feasible schedule found at {age} µs, {percent}%")
            (td, allocated, mda), columns, strategy = best
            assert g.score(columns) == (td, mda)
            assert mda <= age and (cap is None or allocated <= cap)
            if percent is None:
                base = allocated
            rows.append(
                dict(
                    graph="waters",
                    A_us=age,
                    percent=percent or "unlimited",
                    B_B=cap,
                    status="FEASIBLE",
                    allocated_B=allocated,
                    td_us=td,
                    mda_us=mda,
                    strategy=strategy,
                )
            )
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
