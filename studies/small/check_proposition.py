"""Replay the four-task counterexample in Section 5.2 using integer ticks."""
from math import lcm


TA, TB, TC, TO = 2, 4, 4, 3
LB, LO = 3, 1
H = lcm(TA, TB, TC, TO)
SINK = range(0, H, TO)


def nominal(read, period):
    """Reference time of the last job to write no later than read."""
    return (read // period - 1) * period


def schedule(ab, bo, co):
    # Constant edge offsets preserve order and repeat across hyperperiods.
    assert max(0, ab) + LB <= TB and max(0, bo, co) + LO <= TO
    b_jobs = [nominal(t + bo, TB) for t in SINK]
    via_b = [nominal(b + ab, TA) for b in b_jobs]
    direct = [nominal(t + co, TC) for t in SINK]
    td = max(abs(a - c) for a, c in zip(via_b, direct))
    mda = max(t + 2 * TO - min(a, c) for t, a, c in zip(SINK, via_b, direct))
    print((ab, bo, co), "source timestamps", via_b, direct, "TD/MDA", (td, mda))
    return via_b, direct, td, mda


def main():
    a, c, td, guard = schedule(0, 0, 0)
    assert (a, c, td, guard) == ([-6, -6, -2, 2], [-4, -4, 0, 4], 2, 15)

    # With b->o fixed, these constraints hold for *any* job-specific choices
    # on the two source edges, even if we relax all inter-job constraints.
    t = SINK[1]
    b = nominal(t, TB)
    assert b == nominal(SINK[0], TB) == -4
    earliest = t + 2 * TO - guard
    latest_a = nominal(b + TB - LB, TA)
    latest_c = nominal(t + TO - LO, TC)
    a_grid = list(range(latest_a, earliest - 1, -TA))
    c_grid = list(range(latest_c, earliest - 1, -TC))
    assert a_grid == [-6] and c_grid == [0, -4]
    bound = min(abs(x - y) for x in a_grid for y in c_grid)
    assert bound == td
    print("Second sink job, candidate TD lower bound", bound)

    aligned = [-8, -4, 0, 0]
    assert schedule(-2, 2, -2) == (aligned, aligned, 0, guard)


if __name__ == "__main__":
    main()
