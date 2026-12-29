#!/usr/bin/env python3
"""Draw Figure 14 from a WATERS communication capacity sweep."""
from pathlib import Path
import argparse
import csv
import sys
from itertools import combinations
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

WIDTH = 237.36  # PDF points at manuscript column width
BLUE, ORANGE = "#0072B2", "#C54E00"
INK, RULE, GRID = "#182634", "#596F81", "#DCE2E7"
LIMITS = [75, 90, 100]

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 8.2,
    "pdf.fonttype": 42, "ps.fonttype": 42, "axes.labelsize": 8.8,
    "axes.spines.top": False, "axes.spines.right": False,
    "axes.edgecolor": INK, "axes.linewidth": .65, "axes.labelcolor": INK,
    "text.color": INK, "xtick.color": INK, "ytick.color": INK,
    "xtick.major.size": 2.7, "ytick.major.size": 2.7,
    "xtick.major.width": .65, "ytick.major.width": .65,
    "xtick.major.pad": 2.3, "ytick.major.pad": 2.3,
    "axes.axisbelow": True, "grid.color": GRID, "grid.linewidth": .45,
})

def observations(path):
    with path.open(newline="") as csvfile:
        rows = [r for r in csv.DictReader(csvfile) if r["graph"] == "waters"]
    records = {(int(r["A_us"]), r["percent"]): r for r in rows}
    ages = sorted({a for a, _ in records})
    caps = {"unlimited", *(str(limit) for limit in LIMITS)}
    if (len(ages) != 2 or len(rows) != len(records)
            or set(records) != {(a, cap) for a in ages for cap in caps}):
        raise ValueError("Expected two MDA bounds with unlimited, 75%, 90% and 100% WATERS rows each.")
    paired = {}
    for limit in LIMITS:
        pair = []
        for a in ages:
            r, free = records[a, str(limit)], records[a, "unlimited"]
            if any(row["status"] not in {"OPTIMAL_FIXED", "FEASIBLE"} for row in (r, free)):
                raise ValueError(f"Missing feasible result for MDA bound {a} and cap {limit}%.")
            if (int(r["B_B"]) != int(free["allocated_B"]) * limit // 100
                    or not 0 < int(r["allocated_B"]) <= int(r["B_B"])
                    or not 0 <= int(r["mda_us"]) <= a or int(r["td_us"]) < 0):
                raise ValueError(f"Inconsistent measurement for MDA bound {a} and cap {limit}%.")
            if limit == 100 and any(r[k] != free[k] for k in ("td_us", "mda_us", "allocated_B")):
                raise ValueError("Results for uncapped and 100% runs differ.")
            pair.append((int(r["mda_us"])/1000, int(r["td_us"])/1000, int(r["allocated_B"])))
        if pair[0][2] != pair[1][2]:
            raise ValueError("A single memory label requires equal allocations for both endpoints.")
        paired[limit] = pair
    return ages, paired

def dot(index):
    return dict(marker=["o","s"][index], markersize=[5,4.8][index],
                markerfacecolor=[BLUE,"white"][index], markeredgecolor=[BLUE,ORANGE][index],
                markeredgewidth=[.7,1.15][index], linestyle="none")

def key(fig, ages):
    handles = [Line2D([],[], **dot(i)) for i in range(2)]
    fig.legend(handles, [f"MDA bound {a/1000:g} ms" for a in ages],
               loc="upper center", bbox_to_anchor=(.5,.997), frameon=False, ncol=2,
               handletextpad=.3, handlelength=1, labelspacing=.3, columnspacing=1.25,
               borderaxespad=0, borderpad=.25)

def pairline(ax, points):
    ax.plot(*zip(*points), color=RULE, linewidth=1.1, zorder=2)
    for j,(x,y) in enumerate(points):
        ax.plot(x, y, zorder=3, **dot(j))

def export(fig, root, stem):
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    texts = [t for t in fig.findobj(matplotlib.text.Text)
             if t.get_visible() and t.get_text() and t.get_window_extent(renderer).width]
    for t in texts:
        assert t.get_fontsize() >= 8
        box = t.get_window_extent(renderer)
        assert fig.bbox.contains(*box.min) and fig.bbox.contains(*box.max), t.get_text()
    for a,b in combinations(texts,2):
        one,two = (t.get_window_extent(renderer) for t in [a,b])
        assert not one.overlaps(two), (a.get_text(), b.get_text())
    fig.savefig(root/(stem+".pdf"), metadata={"CreationDate":None})
    fig.savefig(root/(stem+".png"), dpi=300)
    plt.close(fig)

def scatter(ages, data, out):
    fig=plt.figure(figsize=(WIDTH/72, 151/72),dpi=160)
    key(fig, ages)
    ax=fig.add_axes([.165,.194,.815,.699])
    ax.set(xlim=(750,915), ylim=(0,420), xticks=[750,800,850,900],
           yticks=[0,100,200,300,400])
    ax.set_xlabel("Achieved MDA (ms)",labelpad=2)
    ax.set_ylabel("Maximum TD (ms)",labelpad=2)
    ax.grid()
    mask = dict(facecolor="white", edgecolor="none", pad=.55)
    for limit, rows in data.items():
        (x1,y1,b),(x2,y2,_) = rows
        pairline(ax,[(x1,y1),(x2,y2)])
        txt=f"{limit}% cap, {b/2**20:.2f} MiB used"
        if limit!=75:
            ax.annotate(txt, (x1,y1), xytext=(-1,-14 if limit==90 else -19),
                        ha="left", va="top",textcoords="offset points",bbox=mask)
        else:
            ax.annotate(txt, (x2,y2), xytext=(6,0), ha="left", va="center",
                        textcoords="offset points",bbox=mask)
    export(fig, out, "waters-paired")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--csv", type=Path, help="Capacity sweep CSV with eight WATERS rows")
    inputs.add_argument("--dart", type=Path, help="Run the capacity sweep from a WATERS fLET-DART record")
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.dart:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments/waters2019_verified"))
        from capacity_sweep import generate

        args.csv = args.out_dir / "sweep.csv"
        generate(args.dart, args.csv)
    ages, data = observations(args.csv)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    scatter(ages, data, args.out_dir)
    print(f"Figure 14 written to {args.out_dir}")


if __name__ == "__main__":
    main()
