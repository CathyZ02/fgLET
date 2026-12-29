"""Render synthetic Figures 5 and 7 using per-graph observations."""
from common import COLUMN_IN, method_style
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.ticker import LogLocator
import numpy as np

METHODS = [
    ("fLET_localTD", "fLET-LocalTD", "LocalTD", "///"),
    ("fLET_globalTD", "fLET-GlobalTD", "GlobalTD", "\\\\\\"),
    ("MILP_perEdge_continuous", "fgLET-1L-Edge", "1L-Edge", ""),
    ("MILP_perEdgeJob_continuous", "fgLET-1L-EdgeJob", "1L-EdgeJob", ""),
    ("MILP_forkLayered_perEdge_continuous", "fgLET-Lyr-Edge", "Lyr-Edge", ""),
    ("MILP_forkLayered_perEdgeJob_continuous", "fgLET-Lyr-EdgeJob", "Lyr-EdgeJob", ""),
]


def method_records():
    return [{"key": key, "label": label, "short": short, "hatch": hatch,
             **method_style(label)} for key, label, short, hatch in METHODS]


def style_axis(axis: plt.Axes, labelsize=7.5, ticksize=7.0, titlesize=7.5) -> None:
    axis.set_title(axis.get_title(), fontsize=titlesize, pad=1.5)
    axis.set_xlabel(axis.get_xlabel(), fontsize=labelsize, labelpad=1.0)
    axis.set_ylabel(axis.get_ylabel(), fontsize=labelsize, labelpad=1.0)
    axis.tick_params(axis="both", labelsize=ticksize, pad=.9)
    axis.set_axisbelow(True)
    axis.grid(axis="y", color="#DDDDDD", linewidth=.4)


def reductions(frame):
    fig, axes = plt.subplots(2, 2, figsize=(COLUMN_IN, COLUMN_IN))
    methods = method_records()
    offsets = np.linspace(-.34, .34, len(methods))
    width = min(.13, .68 / len(methods) * .9)
    for col, (group_col, xlabel) in enumerate([("max_in_out", "Max in/out degree"), ("n_tasks", "Tasks")]):
        groups = sorted(frame[group_col].dropna().unique())
        for gi, group in enumerate(groups):
            group_frame = frame[frame[group_col].eq(group)]
            for mi, method in enumerate(methods):
                values = group_frame[f"decRate_{method['key']}"].dropna().to_numpy(dtype=float)
                pos = gi + 1 + offsets[mi]
                if len(values):
                    parts = axes[0, col].violinplot([values], positions=[pos], widths=width,
                                                  showmeans=False, showmedians=False, showextrema=False)
                    for body in parts["bodies"]:
                        body.set(facecolor=method["color"], edgecolor="black", linewidth=.3,
                                 alpha=.88, hatch=method["hatch"])
                    axes[0, col].scatter([pos], [values.mean()], s=5.0, color="white",
                                         edgecolor="black", linewidth=.35, zorder=4)
                runtime = float(group_frame[f"time_sec_{method['key']}"].dropna().mean())
                axes[1, col].bar(pos, runtime, width=width, color=method["color"],
                                      edgecolor="black", linewidth=.35, hatch=method["hatch"], zorder=3)
        minimum = frame[[f"decRate_{m['key']}" for m in methods]].min().min()
        axes[0, col].set(ylim=(min(-3, 5*np.floor(minimum/5)), 104), yticks=np.arange(0, 101, 20),
                         xlabel=xlabel, title=f"({'ab'[col]}) TD vs. {'degree' if col == 0 else 'tasks'}")
        axes[0, col].set_ylabel("TD reduction (%)" if col == 0 else "")
        axes[1, col].set_yscale("log")
        axes[1, col].set(ylim=(1e-2, 2e3), yticks=10.0**np.arange(-2, 4), xlabel=xlabel,
                         title=f"({'cd'[col]}) Time vs. {'degree' if col == 0 else 'tasks'}")
        axes[1, col].set_ylabel("Mean opt. time (s)" if col == 0 else "")
        axes[1, col].yaxis.set_minor_locator(LogLocator(base=10, subs=np.arange(2, 10), numticks=100))
        for axis in axes[:, col]:
            axis.set_xticks(range(1, len(groups)+1), [str(int(g)) for g in groups])
            style_axis(axis, labelsize=7.2, ticksize=7.0, titlesize=7.4)
        axes[1, col].grid(axis="y", which="both", color="#DDDDDD", linewidth=.35)
    fig.legend(handles=[Patch(facecolor=m["color"], edgecolor="black", linewidth=.35,
                              hatch=m["hatch"], label=m["label"]) for m in methods],
               ncol=3, loc="upper left", bbox_to_anchor=(.012, .995, .976, 0), mode="expand",
               frameon=False, columnspacing=.4, handlelength=.65, handletextpad=.2,
               borderaxespad=0, borderpad=0, labelspacing=.30, fontsize=7.3)
    fig.subplots_adjust(left=.13, right=.995, bottom=.105, top=.86, wspace=.22, hspace=.47)

    return fig


def storage(records):
    methods = method_records()[2:]
    fig, axes = plt.subplots(2, 2, figsize=(COLUMN_IN, COLUMN_IN * 5.5 / 7.25))
    for axis, group_col, value, title, ylabel in [
        (axes[0, 0], "max_in_out", "payload_slot_multiplier", "(a) Payload vs. degree", "Mean slots/producer"),
        (axes[0, 1], "n_tasks", "payload_slot_multiplier", "(b) Payload vs. tasks", "Mean slots/producer"),
        (axes[1, 0], "n_tasks", "writer_slot_table_bytes", "(c) Writer-slot metadata", "Mean metadata (B)"),
    ]:
        groups = sorted(records[group_col].unique())
        width = .19
        for mi, method in enumerate(methods):
            grouped = records[records.method.eq(method["key"])].groupby(group_col)[value]
            means, errors = grouped.mean().reindex(groups), grouped.sem().reindex(groups)
            bars = axis.bar(np.arange(len(groups)) + (mi-1.5)*width, means, width=width,
                            color=method["color"], edgecolor="black", linewidth=.35,
                            yerr=errors, capsize=1.0, error_kw={"elinewidth": .45, "capthick": .45})
            np.testing.assert_allclose([bar.get_height() for bar in bars.patches], means)
            if errors.notna().all():
                segments = bars.errorbar.lines[2][0].get_segments()
                np.testing.assert_allclose([[segment[0, 1], segment[1, 1]] for segment in segments],
                             np.column_stack((means-errors, means+errors)))
        axis.set_xticks(range(len(groups)), [str(g) for g in groups])
        axis.set(xlabel="Max in/out degree" if group_col == "max_in_out" else "Tasks", ylabel=ylabel, title=title)
    axis = axes[1, 1]
    for method in methods:
        subset = records[records.method.eq(method["key"])]
        if subset.empty:
            raise ValueError(f"Missing storage results for {method['label']}")
        points = axis.scatter(subset.payload_slot_multiplier, subset.td_reduction_pct, s=5,
                              alpha=.16, color=method["color"], marker=method["marker"],
                              linewidths=.25 if method["marker"] in {"+", "x"} else 0, zorder=1)
        np.testing.assert_allclose(points.get_offsets(), subset[["payload_slot_multiplier", "td_reduction_pct"]])
    for method in methods:
        subset = records[records.method.eq(method["key"])]
        mean_xy = [subset.payload_slot_multiplier.mean(), subset.td_reduction_pct.mean()]
        diamond = axis.scatter(*mean_xy, s=22, marker="D", color=method["color"],
                               edgecolor="black", linewidth=.45, zorder=5)
        np.testing.assert_allclose(diamond.get_offsets()[0], mean_xy)
    axis.set(xlabel="Slots per producer", ylabel="TD reduction (%)", title="(d) TD vs. payload")
    if records.payload_slot_multiplier.max() > 31:
        axis.set_xticks([0, 10, 20, 30])
    else:
        axis.set_xlim(0, records.payload_slot_multiplier.max() * 1.14)
        axis.xaxis.set_major_locator(plt.MaxNLocator(4, integer=True, prune="upper"))
    axis.set_yticks([0, 50, 100])
    for axis in axes.flat:
        style_axis(axis, labelsize=7.5, ticksize=7.0, titlesize=7.4)
    for ax, end in zip(axes.flat, (10, 8, 1000)):
        if ax.get_ylim()[1] >= .5 * end:
            ax.set_yticks(np.linspace(0, end, 5))
    fig.legend(handles=[Patch(facecolor=m["color"], edgecolor="black", linewidth=.35,
                              label=m["label"]) for m in methods],
               loc="upper center", ncol=2, frameon=False, bbox_to_anchor=(.5, .995),
               columnspacing=1.2, handlelength=.8, handletextpad=.25, fontsize=7.3, labelspacing=.30,
               borderpad=0, borderaxespad=0)
    fig.subplots_adjust(left=.145, right=.995, bottom=.115, top=.86, wspace=.42, hspace=.53)
    # Keep the full-name two-row legend clear of the right panel's long ylabel.
    axes[0, 1].yaxis.label.set_y(.39)
    return fig
