#!/usr/bin/env python3
"""Figure 8. Plot initial and verified TD loss distributions from per-instance.csv.

Columns: case, td0 (defLET TD), lyr (Lyr-EdgeJob TD), old_j_solver_lb,
old_j_incumbent, old_all_lb, old_all_ub, joint_lb, joint_ub, all_lb, all_ub.
Use integer ms for TD. Leave each unavailable initial bound pair empty.
Final lower and upper bounds must coincide for both reference optimizations.
"""
import argparse
from bisect import bisect_right
import csv
from fractions import Fraction
from math import ceil
from pathlib import Path
from statistics import mean

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

STEM = "td_loss_bounds"
PANELS = (("restriction", "(a) Joint − AllJoint"), ("layer", "(b) Lyr − Joint"))


def metrics(rows):
    result = {name: [] for name, _ in PANELS}
    cases = set()
    for r in rows:
        case = r["case"]
        if not case or case in cases:
            raise ValueError(f"Expected one row per case, got {case!r}")
        cases.add(case)
        baseline, v = int(r["td0"]), int(r["lyr"])
        # The feasible Lyr assignment provides an initial upper bound on both
        # optima. Only the initial solver results may narrow the shaded band.
        jl, ju, al, au = 0, v, 0, v
        if r["old_j_solver_lb"] or r["old_j_incumbent"]:
            jl = int(float(r["old_j_solver_lb"]))
            ju = min(ju, int(float(r["old_j_incumbent"])))
        if r["old_all_lb"] or r["old_all_ub"]:
            al = max(0, ceil(float(r["old_all_lb"]) - 1e-5))
            au = int(float(r["old_all_ub"]))
        # AllJoint has a larger feasible set than Joint.
        jl, au = max(jl, al), min(au, ju)
        j, a = int(r["joint_lb"]), int(r["all_lb"])
        if (j != int(r["joint_ub"]) or a != int(r["all_ub"])
                or r.get("both_closed", "True") != "True"):
            raise ValueError(f"{case}: verified curve requires closed Joint and AllJoint bounds")
        if not (baseline > 0 and jl <= j <= ju <= v and 0 <= al <= a <= au and a <= j):
            raise ValueError(f"{case}: invalid baseline or inconsistent TD bounds")
        intervals = {"restriction": (max(0, jl-au), ju-al, j-a),
                     "layer": (v-ju, v-jl, v-j)}
        for key, values in intervals.items():
            result[key].append(tuple(Fraction(100*d, baseline) for d in values))
    if not cases:
        raise ValueError("Empty CSV")
    return result


def cdf(points, values):
    ordered = sorted(values)
    return [100 * bisect_right(ordered, t) / len(ordered) for t in points]


def draw(rows, output):
    result = metrics(rows)
    xstep = max(15, ceil(max(hi for values in result.values() for _, hi, _ in values) / 4))
    xmax = 4 * xstep
    # Expand the paper's y range if a new sample has fewer zero-loss DAGs.
    initial = min(100 * sum(hi == 0 for _, hi, _ in values) / len(values)
                  for values in result.values())
    ymin = min(40, 20 * int(initial // 20))
    width, height = 237.36, 130.548  # Original PDF media box in bp.
    ink, muted, band, edge, line = "#142C3B", "#405664", "#C5DEF0", "#306B98", "#B52422"
    plt.rcParams.update({"font.family": "Liberation Sans", "pdf.fonttype": 42,
                         "font.size": 8.4, "text.color": ink, "axes.linewidth": .5,
                         "ytick.color": muted, "xtick.color": muted})
    fig = plt.figure(figsize=(width/72, height/72))
    for i, (name, title) in enumerate(PANELS):
        ax = fig.add_axes([(29 + 108*i)/width, 27/height, 93.5/width, 74/height])
        low, high, final = zip(*result[name])
        grid = sorted({0, xmax, *low, *high, *final})
        # The CDF lower boundary counts upper loss endpoints at or below x.
        bottom, top, observed = [cdf(grid, vals) for vals in (high, low, final)]
        x = list(map(float, grid))
        ax.fill_between(x, bottom, top, step="post", color=band, lw=0)
        for values in (bottom, top):
            ax.step(x, values, where="post", ls=(0, (3, 1.6)), color=edge, lw=.85)
        ax.step(x, observed, where="post", lw=1.4, color=line, zorder=4)
        ax.set_title(title, fontsize=8.9, fontweight="bold", pad=3, color=ink)
        ax.set(xlim=(0, xmax), ylim=(ymin, 102), xticks=range(0, xmax+1, xstep),
               yticks=range(ymin, 101, 20))
        ax.tick_params(length=0, labelsize=8, pad=2.5)
        ax.tick_params(axis="y", labelleft=(i == 0))
        ax.set_axisbelow(True)
        show_stats = ymin == 40 and bottom[bisect_right(x, .28*xmax) - 1] >= 66
        for tick in range(ymin + 20, 101, 20):
            ax.axhline(tick, xmax=.24 if show_stats and tick == 60 else 1,
                       color="#D4DFE5", lw=.5, zorder=0)
        ax.spines[["top", "right"]].set_visible(False)
        for spine in ("bottom", "left"):
            ax.spines[spine].set_color("#8BA0AF")
        # Retain the paper's in-panel labels only if the CDF leaves enough room.
        if show_stats:
            for label, value, y in (("Mean", mean(final), 60), ("Max.", max(final), 49)):
                ax.text(.30*xmax, y, label, va="center", fontsize=8.2)
                ax.text(.95*xmax, y, f"{float(value):.2f}%", va="center", ha="right", fontsize=8.4,
                        fontweight="bold", color=line if label == "Max." else ink)
    fig.legend([Patch(facecolor=band, edgecolor=edge, lw=.7, linestyle="--"),
                Line2D([], [], color=line, lw=1.4)],
               ["Initial CDF bounds", "Verified CDF"], ncol=2, frameon=False,
               loc="center", bbox_to_anchor=(.54, .947), fontsize=8.3,
               handlelength=1.9, columnspacing=1.8, handletextpad=.55)
    fig.text(5.6/width, 64/height, "Share of DAGs (%)", ha="center", va="center",
             rotation=90, fontsize=8.3)
    fig.text(.55, 5.8/height, "TD difference (% of defLET TD)", ha="center", va="center",
             fontsize=8.6)
    output.mkdir(exist_ok=True, parents=True)
    target = output / STEM
    fig.savefig(target.with_suffix(".pdf"), metadata={"CreationDate": None})
    fig.savefig(target.with_suffix(".png"), dpi=320)
    plt.close(fig)
    return {k: (float(mean(v[2] for v in values)), float(max(v[2] for v in values)))
            for k, values in result.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="per-instance.csv")
    parser.add_argument("--out-dir", type=Path, default=Path("runs/figures"))
    args = parser.parse_args()
    try:
        with args.input.open(encoding="utf-8", newline="") as f:
            stats = draw(csv.DictReader(f), args.out_dir)
    except (OSError, KeyError, ValueError) as exc:
        parser.error(f"{args.input}: {exc}")
    for name, label in PANELS:
        avg, peak = stats[name]
        print(f"{label}: mean {avg:.2f}%, maximum {peak:.2f}%")
    print(args.out_dir / f"{STEM}.pdf", args.out_dir / f"{STEM}.png")


if __name__ == "__main__":
    main()
