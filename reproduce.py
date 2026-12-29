#!/usr/bin/env python3
"""Run the synthetic figure experiments on newly generated or existing DAGs."""
import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parent

FGLET = ("1L-Edge", "1L-EdgeJob", "Lyr-Edge", "Lyr-EdgeJob")
BASELINES = {
    5: ("LocalTD", "GlobalTD", *FGLET),
    6: ("Lyr-EdgeJob",),
    7: FGLET,
    9: ("GlobalTD", "Lyr-Edge", "Lyr-EdgeJob"),
    10: (),
}
GUARDS = ("0", "0.05", "0.1", "0.15", "0.2", "0.25", "0.3",
          "0.35", "0.4", "0.45", "0.5", "0.75", "1")


def plan(figures, out, inputs, samples, timeout, *, threads=1):
    """Share solves across figures and keep their paired input paths identical."""
    base, stages, plots = out / "base", out / "stages", out / "figures"
    steps = []
    if inputs is None:
        inputs = out / "inputs"
        steps.append(["scripts/generate_exp_bench.py", "--task-counts", 10,
                      "--samples-per-config", 1, "--output-dir", inputs])
    methods = list(dict.fromkeys(m for n in figures for m in BASELINES[n]))
    options = ["--base-dir", inputs, "--threads", threads, "--timeout", timeout]
    if methods:
        steps.append(["solve.py", *options, "--all", "--methods", *methods, "--out", base])
    else:
        steps.append(["solve.py", "--base-dir", inputs, "--all", "--check-inputs"])
    for n in figures:
        if n in (5, 7):
            steps.append(["plots/render.py", n, "--run-dir", base, "--out-dir", plots])
        if n == 6:
            steps.append(["plots/fair_scale.py", "--input-dir", base, "--out-dir", plots])
    if 9 in figures or 10 in figures:
        guards = GUARDS if 10 in figures else ("0",)
        steps.append(["scripts/run_jsa_td_mda_tradeoff.py", *options, "--samples-per-config", samples,
                      "--lambdas", *guards, "--skip-global", "--task-workers", 1,
                      "--layered-workers", 1, "--min-available-memory-gib", 2,
                      "--max-swap-growth-gib", 2, "--fail-on-pause", "--output-dir", stages])
        if 9 in figures:
            steps.append(["plots/render.py", 9, "--run-dir", stages, "--baseline-dir", base,
                          "--out-dir", plots])
        if 10 in figures:
            steps.append(["plots/render.py", 10, "--run-dir", stages, "--out-dir", plots])
    return methods, [[str(x) for x in step] for step in steps]


def check_sweep(folder, expected):
    report = json.loads((folder / "progress.json").read_text())
    counts = ("expected_records", "completed_records", "valid_records")
    if report["state"] != "completed" or any(report[k] != expected for k in counts):
        raise ValueError(f"Expected {expected} valid sweep records. See {folder / 'progress.json'} "
                         f"and {folder / 'runner.log'} before plotting.")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
        epilog="Example: python3 reproduce.py 6 7. See plots/README.md for other figures.")
    parser.add_argument("figures", type=int, nargs="+", choices=BASELINES)
    parser.add_argument("--inputs", type=Path, help="use ALL DAGs from a generator output directory")
    parser.add_argument("--out", type=Path, help="new output directory (default runs/synthetic, then -2, -3, ...)")
    parser.add_argument("--threads", type=int, default=1,
                        help="CPLEX thread limit per solve (default 1). Runs one experiment at a time.")
    parser.add_argument("--timeout", type=int, default=4,
                        help="time limit in seconds for all methods (default 4)")
    parser.add_argument("--dry-run", action="store_true", help="print commands without running them")
    args = parser.parse_args()
    for flag in ("threads", "timeout"):
        if getattr(args, flag) < 1:
            parser.error(f"--{flag} must be positive")
    figs = sorted(set(args.figures))
    inputs = args.inputs.resolve() if args.inputs else None
    out = args.out.resolve() if args.out else ROOT / "runs/synthetic"
    suffix = 1
    while out.exists():
        if args.out:
            parser.error(f"{out} already exists. Choose a new --out path.")
        suffix += 1
        out = ROOT / f"runs/synthetic-{suffix}"
    os.chdir(ROOT)
    samples, count = 1, 4
    if inputs:
        try:
            spec = json.loads((inputs / "generation_summary.json").read_text())
            samples = int(spec["samples_per_config"])
            count = samples * len(spec["task_counts"]) * len(spec["max_in_out_values"])
            if count < 1:
                raise ValueError("Empty input set")
        except (OSError, KeyError, ValueError, TypeError) as exc:
            parser.error(f"Use the output of scripts/generate_exp_bench.py with --inputs ({exc})")

    methods, steps = plan(figs, out, inputs, samples, args.timeout, threads=args.threads)
    commands = [shlex.join([sys.executable, *step]) for step in steps]
    print(f"Figures {', '.join(map(str, figs))} | {count} DAGs | 1 worker | "
          f"CPLEX thread limit {args.threads} | time limit {args.timeout} s", flush=True)
    if args.dry_run:
        print(*commands, sep="\n")
        return 0
    os.environ.setdefault("MPLBACKEND", "Agg")
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    try:
        from solve import prepare_solver
        from verify import check_python

        check_python()
        prepare_solver(methods, need_dart=9 in figs or 10 in figs)
        out.mkdir(parents=True)
        (out / "commands.txt").write_text("\n".join(commands) + "\n")
        for i, (step, command) in enumerate(zip(steps, commands), 1):
            print(f"\n[{i}/{len(steps)}] {command}", flush=True)
            code = subprocess.run([sys.executable, *step]).returncode
            if code:
                print(f"Step {i} stopped. Inspect {out} and the message above. "
                      "Earlier outputs are preserved.", file=sys.stderr)
                return code
            if step[0] == "scripts/run_jsa_td_mda_tradeoff.py":
                check_sweep(out / "stages", count * (2 + 2 * (len(GUARDS) if 10 in figs else 1)))
    except ImportError as exc:
        parser.error(f"{exc}. Run python3 -m pip install -r requirements.txt")
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        parser.error(str(exc))
    print(f"\nFigures saved in {out / 'figures'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
