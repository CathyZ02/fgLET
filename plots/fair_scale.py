#!/usr/bin/env python3
"""Figure 6. Plot Lyr-EdgeJob wall time against jobs, chains and local version choices.

Use a solve.py output directory with its synthetic input YAMLs still available,
or a directory containing scaling.csv and version_counts.csv. Timing comes from
the run itself. Local counts are filtered by the data age constraint.
"""
import argparse
import csv
import json
from math import ceil, floor, lcm, log10
from pathlib import Path
import yaml

import matplotlib as mpl
mpl.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import NullLocator
import numpy as np

STYLE = {
    "font.family": "DejaVu Sans", "mathtext.fontset": "dejavusans",
    "font.size": 7.5, "axes.labelsize": 7.5, "axes.titlesize": 7.5,
    "xtick.labelsize": 7, "ytick.labelsize": 7, "legend.fontsize": 7.3,
    "axes.linewidth": .65, "xtick.major.width": .65, "ytick.major.width": .65,
    "xtick.major.size": 2.5, "ytick.major.size": 2.5,
    "xtick.major.pad": .9, "ytick.major.pad": .9, "axes.titlepad": 1.5,
    "axes.labelpad": 1, "axes.spines.top": False, "axes.spines.right": False,
    "axes.axisbelow": True, "grid.color": "#DDDDDD", "grid.linewidth": .4,
    "legend.frameon": False, "pdf.fonttype": 42, "ps.fonttype": 42,
}
GROUPS = [
    ("True", "Harmonic", "#0077BB", "o"),
    ("False", "Non-harmonic", "#EE7733", "^"),
]
PANELS = [
    ("(a) Time vs. jobs", "Jobs per hyperperiod", (0, 1500), [0, 500, 1000, 1500]),
    ("(b) Time vs. chains", "Effect chains", (0, 104), [0, 25, 50, 75, 100]),
    ("(c) Time vs. choices", "Local version choices", (7, 150000), [10, 100, 1000, 10000, 100000]),
]


def ceil_div(a, b):
    return -(-a // b)


def local_versions(periods, chains, solution):
    """Intersect each adjustable read window with all path-specific MDA limits."""
    sink = chains[0][-1]
    guard = solution["sink_default_maxDA_bound"] + periods[sink]
    sink_jobs = range(lcm(*periods) // periods[sink])
    offsets = {}
    total = 0
    for layer in [*solution["round_records"], solution["source_round_record"]]:
        if layer["status"] != "optimal" or layer.get("data_age_guard_reverted"):
            raise ValueError("Expected an optimal, accepted solution for every layer")
        mods, limits = {}, {}
        for a in layer["assignments"]:
            edge = tuple(int(t.removeprefix("t_")) for t in a["edge"].split("->"))
            mods[edge] = a["job_mod_n"]
            offsets.setdefault(edge, [0] * mods[edge])[a["job_key"]] = a["read_offset"]
        for chain in chains:
            path = list(zip(chain, chain[1:]))
            for i, (u, v) in enumerate(path):
                if (u, v) not in mods:
                    continue
                for j in sink_jobs:
                    # With upstream reads still at zero, find the earliest
                    # producer job h that satisfies this sink's age guard.
                    threshold = (j + 2) * periods[sink] - guard
                    h = ceil_div(threshold, periods[chain[0]])
                    for p, q in path[:i]:
                        h = ceil_div((h + 1) * periods[p], periods[q])
                    # Follow fixed downstream reads back to reader job k.
                    k = j
                    for p, q in reversed(path[i+1:]):
                        reads = offsets.get((p, q), [0])
                        k = (k * periods[q] + reads[k % len(reads)]) // periods[p] - 1
                    key = u, v, k % mods[u, v]
                    cap = k * periods[v] - (h + 1) * periods[u]
                    limits[key] = min(limits.get(key, cap), cap)
        if len(limits) != len(layer["assignments"]):
            raise ValueError("Missing critical reader assignments")
        for a in layer["assignments"]:
            u, v = (int(t.removeprefix("t_")) for t in a["edge"].split("->"))
            k = a["job_key"]
            lower, upper = a["q_lower"], min(a["q_upper"], limits[u, v, k])
            if not lower <= -a["read_offset"] <= upper:
                raise ValueError("Read outside its local MDA-constrained interval")
            base = k * periods[v]
            total += (base-lower) // periods[u] - (base-upper) // periods[u] + 1
    return total


def from_runs(directory):
    files = sorted(directory.glob("*-Lyr-EdgeJob.json"))
    if not files:
        raise ValueError("No Lyr-EdgeJob results or scaling.csv found")
    for file in files:
        row = json.loads(file.read_text())
        if (row["method"] != "Lyr-EdgeJob" or row["status"] != "optimal"
                or row["window_check"] != "pass" or row["replay_flags"]):
            raise ValueError(f"{file}: expected a valid optimal Lyr-EdgeJob result")
        source = Path(__file__).resolve().parents[1] / row["input"]
        model = yaml.safe_load(source.read_bytes())
        tasks = sorted(model["nodes"], key=lambda t: t["id"])
        if any(t.get("phase", 0) or t["period"] != t.get("deadline", t["period"])
               or t["period"] != int(t["period"]) for t in tasks):
            raise ValueError(f"{source}: expected synchronous, implicit-deadline synthetic tasks")
        periods = [int(t["period"]) * row["ticks_per_ms"] for t in tasks]
        harmonic = all(max(a, b) % min(a, b) == 0 for a in periods for b in periods)
        hyperperiod = lcm(*periods)
        jobs = sum(hyperperiod // t for t in periods)
        versions = local_versions(periods, model["ECs"], row["solution"])
        yield str(harmonic), (jobs, len(model["ECs"]), versions, row["wall_seconds"])


def from_csv(directory):
    with (directory / "version_counts.csv").open(newline="") as f:
        counts = {r["case"]: r for r in csv.DictReader(f)}
    with (directory / "scaling.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            if r["experiment"] != "X08" or r["method"] != "lyr":
                continue
            c = counts[r["case"]]
            if (r["valid"] != "True" or r["status"] != "optimal" or
                    not int(r["candidates"]) == int(c["raw_versions"]) >= int(c["versions"])):
                raise ValueError(f"Inconsistent timing or version count for {r['case']}")
            yield r["harmonic"], (int(r["jobs"]), int(r["chains"]),
                                  int(c["versions"]), float(r["wall_s"]))


def plot(directory, output):
    points = {key: [] for key, *_ in GROUPS}
    rows = from_csv(directory) if (directory / "scaling.csv").exists() else from_runs(directory)
    for key, values in rows:
        points[key].append(values)
    points = {key: np.asarray(rows) for key, rows in points.items() if rows}
    if not points:
        raise ValueError("No X08 Lyr-EdgeJob rows")
    data = np.vstack(list(points.values()))
    if not np.all(np.isfinite(data) & (data > 0)):
        raise ValueError("Expected positive times and counts")
    ymin = min(-2, floor(log10(data[:, 3].min())))
    ymax = max(2, ceil(log10(data[:, 3].max())))
    fig, axes = plt.subplots(1, 3, sharey=True, figsize=(492.65/72, 134/72), dpi=180)
    fig.subplots_adjust(left=.072, right=.976, top=.782, bottom=.183, wspace=.18)
    for i, (ax, (title, label, limits, ticks)) in enumerate(zip(axes, PANELS)):
        ax.set_yscale("log")
        if i == 2:
            ax.set_xscale("log")
            ax.xaxis.set_minor_locator(NullLocator())
        lo, hi = data[:, i].min(), data[:, i].max()
        if lo <= limits[0] or hi >= limits[1]:
            if i == 2:
                limits = (min(.9*lo, limits[0]), max(1.1*hi, limits[1]))
                ticks = [10**k for k in range(ceil(log10(limits[0])), floor(log10(limits[1]))+1)]
            else:
                step = ceil(1.04*hi / 4)
                limits, ticks = (0, 4*step), range(0, 4*step+1, step)
        ax.set(title=title, xlabel=label, xlim=limits, xticks=ticks, ylim=(10**ymin, 10**ymax))
        ax.set_yticks([10**k for k in range(ymin, ymax+1)])
        ax.yaxis.set_minor_locator(NullLocator())
        ax.grid(axis="y")
        for key, _, color, marker in GROUPS:
            if key not in points:
                continue
            xy = points[key][:, [i, 3]]
            ax.scatter(*xy.T, color=color, s=5.5, marker=marker, alpha=.33, linewidths=0)
            ax.scatter(*xy.mean(axis=0), marker="D", s=22, color=color,
                       edgecolor="black", linewidth=.45, zorder=4)
    axes[0].set_ylabel("Optimization time (s)")
    handles = [Line2D([], [], linestyle="none", marker=symbol, markersize=5,
                      color=color, markeredgewidth=.35, markeredgecolor="black",
                      label=f"{name} ({len(points[key])})")
               for key, name, color, symbol in GROUPS if key in points]
    fig.legend(handles=handles, loc="upper center", ncol=2, borderaxespad=0,
               handlelength=1, handletextpad=.3, columnspacing=1.7)
    output.mkdir(parents=True, exist_ok=True)
    fig.savefig(output / "fair_scale.pdf", metadata={"CreationDate": None})
    fig.savefig(output / "fair_scale.png", dpi=320)
    plt.close(fig)
    print(f"{len(data)} DAGs", output / "fair_scale.pdf", output / "fair_scale.png")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, default=Path("runs/figures"))
    args = parser.parse_args()
    try:
        with mpl.rc_context(STYLE):
            plot(args.input_dir, args.out_dir)
    except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
        parser.error(f"{args.input_dir}: {exc}")


if __name__ == "__main__":
    main()
