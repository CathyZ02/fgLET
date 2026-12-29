#!/usr/bin/env python3
"""Verify writer-job solution-space equivalence for perEdge residue reduction.

The script compares two spaces for one producer->reader edge:

1. Direct integer search:
       q in [q_min, q_max]

2. Residue-reduced search:
       q = a * T_p + rho
       rho in candidate residues

For each q, the observable dataflow vector is the tuple of writer job ids read
by all selected reader jobs in one test set. This is the relevant solution
space for MILP_perEdge_continuous, because the edge shares one q across all
reader jobs.
"""

import argparse
import math
import random


def writer_vector(reader_times, writer_period, writer_phi, writer_deadline, q):
    return tuple(
        math.floor((s - q - writer_phi - writer_deadline) / writer_period)
        for s in reader_times
    )


def current_nonnegative_residues(reader_times, writer_period, writer_phi, writer_deadline):
    """Same residue cuts as the current q>=0 continuous model.

    For h(q)=floor((s-q-phi-D)/T), the writer job changes when q moves past
    c=(s-phi-D) mod T. For integer q>=0, the next interval starts at c+1.
    """
    cuts = {0, writer_period}
    for s in reader_times:
        c = (s - writer_phi - writer_deadline) % writer_period
        cut = c + 1
        if cut < writer_period:
            cuts.add(cut)
    sorted_cuts = sorted(cuts)
    return [
        start
        for start, end in zip(sorted_cuts, sorted_cuts[1:])
        if start < end
    ]


def boundary_residues(reader_times, writer_period, writer_phi, writer_deadline):
    """Candidate set proposed for both positive and negative q: {0} U {c}.

    Here c=(s-phi-D) mod T is the producer write-boundary residue itself,
    rather than the current q>=0 model's integer interval start c+1.
    """
    residues = {0}
    for s in reader_times:
        c = (s - writer_phi - writer_deadline) % writer_period
        residues.add(c)
    return sorted(residues)


def boundary_residues_with_window(
    reader_times,
    writer_period,
    writer_phi,
    writer_deadline,
    q_min,
    q_max,
):
    """Boundary residues plus both ends of the finite q window.

    Boundary residues {c} act like right-end representatives of dataflow cells.
    Therefore a finite upper bound can cut off the representative of the last
    feasible cell. Adding q_max mod T preserves that partial cell. Adding
    q_min mod T is symmetric and preserves the first partial cell.
    """
    residues = set(boundary_residues(
        reader_times,
        writer_period,
        writer_phi,
        writer_deadline,
    ))
    residues.add(q_min % writer_period)
    residues.add(q_max % writer_period)
    return sorted(residues)


def signed_residues_with_lower_boundary(
    reader_times,
    writer_period,
    writer_phi,
    writer_deadline,
    q_min,
    q_max,
):
    """A safer signed-q residue set.

    It starts from the q>=0 cell starts, then adds the lower and upper window
    residues. The lower residue is the important one for preserving the first
    partial cell when q_min < 0.
    """
    residues = set(current_nonnegative_residues(
        reader_times,
        writer_period,
        writer_phi,
        writer_deadline,
    ))
    residues.add(q_min % writer_period)
    residues.add(q_max % writer_period)
    return sorted(residues)


def direct_space(reader_times, writer_period, writer_phi, writer_deadline, q_min, q_max):
    vectors = {}
    for q in range(q_min, q_max + 1):
        vectors.setdefault(
            writer_vector(reader_times, writer_period, writer_phi, writer_deadline, q),
            [],
        ).append(q)
    return vectors


def residue_space(
    reader_times,
    writer_period,
    writer_phi,
    writer_deadline,
    q_min,
    q_max,
    residues,
):
    vectors = {}
    a_min = math.floor(q_min / writer_period) - 1
    a_max = math.floor(q_max / writer_period) + 1
    for rho in residues:
        for a in range(a_min, a_max + 1):
            q = a * writer_period + rho
            if q_min <= q <= q_max:
                vectors.setdefault(
                    writer_vector(reader_times, writer_period, writer_phi, writer_deadline, q),
                    [],
                ).append((q, a, rho))
    return vectors


def compare_case(reader_times, writer_period, writer_phi, writer_deadline, q_min, q_max, residues):
    direct = direct_space(
        reader_times,
        writer_period,
        writer_phi,
        writer_deadline,
        q_min,
        q_max,
    )
    reduced = residue_space(
        reader_times,
        writer_period,
        writer_phi,
        writer_deadline,
        q_min,
        q_max,
        residues,
    )
    direct_set = set(direct)
    reduced_set = set(reduced)
    return {
        "ok": direct_set == reduced_set,
        "direct_count": len(direct_set),
        "reduced_count": len(reduced_set),
        "missing": sorted(direct_set - reduced_set),
        "extra": sorted(reduced_set - direct_set),
        "direct": direct,
        "reduced": reduced,
    }


def compare_right_unbounded_prefix(
    reader_times,
    writer_period,
    writer_phi,
    writer_deadline,
    q_min,
    probe_q_max,
    residues,
):
    """Compare direct q in [q_min, probe_q_max] against a right-unbounded model.

    For boundary residues {c}, a q inside the last observed cell may be
    represented by the cell's right endpoint, which can lie after probe_q_max.
    Allowing candidates up to probe_q_max + T simulates the fact that the true
    domain has no upper bound.
    """
    direct = direct_space(
        reader_times,
        writer_period,
        writer_phi,
        writer_deadline,
        q_min,
        probe_q_max,
    )
    reduced = residue_space(
        reader_times,
        writer_period,
        writer_phi,
        writer_deadline,
        q_min,
        probe_q_max + writer_period,
        residues,
    )
    direct_set = set(direct)
    reduced_set = set(reduced)
    return {
        "ok": direct_set <= reduced_set,
        "direct_count": len(direct_set),
        "reduced_count": len(reduced_set),
        "missing": sorted(direct_set - reduced_set),
        "direct": direct,
        "reduced": reduced,
    }


def print_case(title, reader_times, writer_period, writer_phi, writer_deadline, q_min, q_max, residues):
    result = compare_case(
        reader_times,
        writer_period,
        writer_phi,
        writer_deadline,
        q_min,
        q_max,
        residues,
    )
    print(f"\n== {title} ==")
    print(f"T={writer_period}, phi={writer_phi}, D={writer_deadline}")
    print(f"reader_times={reader_times}, q_range=[{q_min}, {q_max}]")
    print(f"residues={residues}")
    print(f"direct vectors={result['direct_count']}, residue vectors={result['reduced_count']}")
    print(f"equivalent={result['ok']}")
    if not result["ok"]:
        print("missing vectors from residue model:")
        for vec in result["missing"][:10]:
            print(f"  {vec} from q={result['direct'][vec]}")
        print("extra vectors in residue model:")
        for vec in result["extra"][:10]:
            print(f"  {vec} from q/a/rho={result['reduced'][vec]}")


def print_right_unbounded_prefix_case(
    title,
    reader_times,
    writer_period,
    writer_phi,
    writer_deadline,
    q_min,
    probe_q_max,
    residues,
):
    result = compare_right_unbounded_prefix(
        reader_times,
        writer_period,
        writer_phi,
        writer_deadline,
        q_min,
        probe_q_max,
        residues,
    )
    print(f"\n== {title} ==")
    print(f"T={writer_period}, phi={writer_phi}, D={writer_deadline}")
    print(f"reader_times={reader_times}, q_range=[{q_min}, +inf), probe_q_max={probe_q_max}")
    print(f"residues={residues}")
    print(f"direct prefix vectors={result['direct_count']}, residue vectors within probe+T={result['reduced_count']}")
    print(f"prefix covered={result['ok']}")
    if not result["ok"]:
        print("missing vectors from residue model:")
        for vec in result["missing"][:10]:
            print(f"  {vec} from q={result['direct'][vec]}")


def run_fixed_examples():
    # User's minimal example: one reader job at s=5.
    reader_times = [5]
    T = 4
    phi = 0
    D = 4
    L = 8
    old_res = current_nonnegative_residues(reader_times, T, phi, D)
    print_case("q>=0, current residues, one reader job", reader_times, T, phi, D, 0, L, old_res)
    boundary_res = boundary_residues(reader_times, T, phi, D)
    print_case("q>=0, proposed boundary residues, one reader job", reader_times, T, phi, D, 0, L, boundary_res)
    boundary_window_res = boundary_residues_with_window(reader_times, T, phi, D, 0, L)
    print_case("q>=0, proposed boundary residues + window", reader_times, T, phi, D, 0, L, boundary_window_res)
    short_q_max = 2
    print_case(
        "q>=0, proposed boundary residues, one reader job, short upper bound",
        reader_times,
        T,
        phi,
        D,
        0,
        short_q_max,
        boundary_res,
    )
    boundary_window_res = boundary_residues_with_window(reader_times, T, phi, D, 0, short_q_max)
    print_case(
        "q>=0, proposed boundary residues + window, one reader job, short upper bound",
        reader_times,
        T,
        phi,
        D,
        0,
        short_q_max,
        boundary_window_res,
    )
    print_right_unbounded_prefix_case(
        "q>=0, proposed boundary residues, right-unbounded prefix, short probe",
        reader_times,
        T,
        phi,
        D,
        0,
        short_q_max,
        boundary_res,
    )

    # Same edge, several reader jobs sharing one perEdge q.
    reader_times = [5, 9, 13]
    old_res = current_nonnegative_residues(reader_times, T, phi, D)
    print_case("q>=0, current residues, shared perEdge q", reader_times, T, phi, D, 0, L, old_res)
    boundary_res = boundary_residues(reader_times, T, phi, D)
    print_case("q>=0, proposed boundary residues, shared perEdge q", reader_times, T, phi, D, 0, L, boundary_res)
    boundary_window_res = boundary_residues_with_window(reader_times, T, phi, D, 0, L)
    print_case("q>=0, proposed boundary residues + window, shared perEdge q", reader_times, T, phi, D, 0, L, boundary_window_res)

    # Signed q shows why adding the lower-bound residue matters.
    q_min = -3
    q_max = 8
    old_res = current_nonnegative_residues([5], T, phi, D)
    boundary_res = boundary_residues([5], T, phi, D)
    boundary_window_res = boundary_residues_with_window([5], T, phi, D, q_min, q_max)
    signed_res = signed_residues_with_lower_boundary([5], T, phi, D, q_min, q_max)
    print_case("signed q, old residues only", [5], T, phi, D, q_min, q_max, old_res)
    print_case("signed q, proposed boundary residues", [5], T, phi, D, q_min, q_max, boundary_res)
    print_case("signed q, proposed boundary residues + window", [5], T, phi, D, q_min, q_max, boundary_window_res)
    print_case("signed q, old residues + window boundary", [5], T, phi, D, q_min, q_max, signed_res)


def run_random_tests(seed, trials, signed, residue_mode="current"):
    rng = random.Random(seed)
    failures = 0
    for trial in range(trials):
        T = rng.randint(2, 20)
        phi = rng.randint(0, T - 1)
        D = rng.randint(0, T)
        n = rng.randint(1, 8)
        reader_times = [rng.randint(0, 4 * T) for _ in range(n)]
        q_max = rng.randint(0, 5 * T)
        if residue_mode == "boundary":
            residues = boundary_residues(reader_times, T, phi, D)
            q_min = -rng.randint(0, 3 * T) if signed else 0
        elif residue_mode == "boundary_window":
            q_min = -rng.randint(0, 3 * T) if signed else 0
            residues = boundary_residues_with_window(reader_times, T, phi, D, q_min, q_max)
        elif signed:
            q_min = -rng.randint(0, 3 * T)
            residues = signed_residues_with_lower_boundary(reader_times, T, phi, D, q_min, q_max)
        else:
            q_min = 0
            residues = current_nonnegative_residues(reader_times, T, phi, D)
        result = compare_case(reader_times, T, phi, D, q_min, q_max, residues)
        if not result["ok"]:
            failures += 1
            print_case(
                f"random failure #{failures} at trial {trial}",
                reader_times,
                T,
                phi,
                D,
                q_min,
                q_max,
                residues,
            )
            if failures >= 5:
                break
    mode = "signed" if signed else "q>=0"
    if residue_mode != "current":
        mode = f"{mode}, {residue_mode} residues"
    print(f"\nRandom {mode} tests: {trials} trials, failures={failures}")
    return failures


def run_random_right_unbounded_prefix_tests(seed, trials):
    rng = random.Random(seed)
    failures = 0
    for trial in range(trials):
        T = rng.randint(2, 20)
        phi = rng.randint(0, T - 1)
        D = rng.randint(0, T)
        n = rng.randint(1, 8)
        reader_times = [rng.randint(0, 4 * T) for _ in range(n)]
        q_min = -rng.randint(0, 3 * T)
        probe_q_max = rng.randint(0, 5 * T)
        residues = boundary_residues(reader_times, T, phi, D)
        result = compare_right_unbounded_prefix(
            reader_times,
            T,
            phi,
            D,
            q_min,
            probe_q_max,
            residues,
        )
        if not result["ok"]:
            failures += 1
            print_right_unbounded_prefix_case(
                f"right-unbounded prefix failure #{failures} at trial {trial}",
                reader_times,
                T,
                phi,
                D,
                q_min,
                probe_q_max,
                residues,
            )
            if failures >= 5:
                break
    print(f"\nRandom right-unbounded prefix tests: {trials} trials, failures={failures}")
    return failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--signed", action="store_true")
    args = parser.parse_args()

    run_fixed_examples()
    run_random_tests(args.seed, args.trials, signed=False)
    run_random_tests(args.seed, args.trials, signed=True)
    run_random_tests(args.seed, args.trials, signed=False, residue_mode="boundary")
    run_random_tests(args.seed, args.trials, signed=True, residue_mode="boundary")
    run_random_tests(args.seed, args.trials, signed=False, residue_mode="boundary_window")
    run_random_tests(args.seed, args.trials, signed=True, residue_mode="boundary_window")
    run_random_right_unbounded_prefix_tests(args.seed, args.trials)


if __name__ == "__main__":
    main()
