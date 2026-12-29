"""Two-stage trade-offs on paired inputs."""
import common
import pandas as pd
import matplotlib.pyplot as plt
import numpy as np

METHODS = (
    ("flet_global", "flet_global", "GlobalTD"),
    ("flet_dart", "flet_dart", "DART"),
    ("default_edge", "default_edge", "Edge"),
    ("default_edgejob", "default_edgejob", "EdgeJob"),
    ("dart_edge", "dart_edge", "Edge"),
    ("dart_edgejob", "dart_edgejob", "EdgeJob"),
)
TD_COLOR = "#EE7733"
MDA_COLOR = "#0077BB"
LAMBDA_POINTS = np.array([0, .05, .1, .15, .2, .25, .3, .35, .4, .45, .5, .75, 1])


def _method(key: str) -> dict:
    """Accept the shared module's color/marker/label mapping."""
    return common.method_style(key)


def _pipeline_panel(ax: plt.Axes, values: pd.DataFrame, alpha: float) -> dict:
    # Areas are the old figure's 12 / 138 / 82 pt^2 at native column width.
    scale = common.COLUMN_IN / 7.25
    plotted_means = {}
    for data_key, style_key, _ in METHODS:
        points = values.loc[values["method"].eq(data_key)]
        if points.empty:
            continue
        style = _method(style_key)
        ax.scatter(points["mda_reduction_pct"], points["td_reduction_pct"],
                   s=12 * scale**2, marker=style["marker"], alpha=alpha,
                   color=style["color"], linewidths=0, zorder=1)
    for data_key, style_key, _ in METHODS:
        points = values.loc[values["method"].eq(data_key)]
        if points.empty:
            continue
        style = _method(style_key)
        mean_x = points["mda_reduction_pct"].mean()
        mean_y = points["td_reduction_pct"].mean()
        ax.scatter([mean_x], [mean_y], s=138 * scale**2, marker="D",
                   color="white", edgecolor="white", linewidth=1, zorder=4)
        plotted_means[data_key] = ax.scatter(
            [mean_x], [mean_y], s=82 * scale**2, marker="D",
            color=style["color"], edgecolor="#222222", linewidth=.45,
            label=style["label"], zorder=5)
    ax.set_xlim(min(-3, values.mda_reduction_pct.min() - 3), 103)
    ax.set_ylim(min(-3, values.td_reduction_pct.min() - 3), 103)
    ax.set_xticks([0, 20, 40, 60, 80, 100])
    ax.set_yticks([0, 20, 40, 60, 80, 100])
    ax.axhline(0, color="#666666", linewidth=.5, linestyle="--")
    ax.axvline(0, color="#666666", linewidth=.5, linestyle="--")
    ax.grid(color="#DDDDDD", linewidth=.4)
    ax.set_axisbelow(True)
    ax.set_box_aspect(.90)
    ax.tick_params(labelsize=7.5, pad=1.6, length=2)
    return plotted_means


def plot_pipeline(values: pd.DataFrame) -> plt.Figure:
    """Preserve both scatter cohorts and enlarge the side-by-side axes."""
    common.configure()
    fig, axes = plt.subplots(1, 2, sharex=True, sharey=True,
                             figsize=(common.COLUMN_IN, 2.06))
    subset = values.loc[values["flet_nontimeout"].astype(str).str.lower().isin({"true", "1"})]
    plotted_means = _pipeline_panel(axes[0], values, .10)
    _pipeline_panel(axes[1], subset, .18)
    if subset.empty:
        axes[1].text(.5, .5, "No qualifying DAGs", transform=axes[1].transAxes,
                     ha="center", va="center", fontsize=7)
    axes[0].set_title("(a) All paired DAGs", fontsize=7.5, pad=3)
    axes[1].set_title("(b) fLET non-timeout", fontsize=7.5, pad=3)

    # Use the actual plotted mean diamonds with complete method names.
    # Four short labels share the first row; the two complete pipeline labels
    # share the second.  Both rows keep each individual label on one line.
    for keys, y, columnspacing in (
        ([row[0] for row in METHODS[:4]], .99, .15),
        ([row[0] for row in METHODS[4:]], .912, 1.2),
    ):
        items = [key for key in keys if key in plotted_means]
        if not items:
            continue
        fig.legend(handles=[plotted_means[key] for key in items],
                   labels=[plotted_means[key].get_label() for key in items],
                   loc="upper center", bbox_to_anchor=(.5, y),
                   ncol=len(items), frameon=False, fontsize=7, handletextpad=.25,
                   handlelength=.6, columnspacing=columnspacing, borderaxespad=0,
                   labelspacing=0, markerscale=.85, scatterpoints=1)

    fig.supxlabel("MDA reduction (%)", fontsize=8, y=.015)
    fig.supylabel("TD reduction (%)", fontsize=8, x=.01)
    fig.subplots_adjust(left=.14, right=.975, bottom=.155, top=.755, wspace=.12)
    return fig


def plot_lambda(summary: pd.DataFrame) -> plt.Figure:
    """Use equal spans on the two axes, expanding them when a new run needs it."""
    common.configure()
    # Both guard plots use a height/width ratio of 0.42 at single-column width.
    fig, axes = plt.subplots(1, 2,
                             figsize=(common.COLUMN_IN, common.COLUMN_IN * 0.42))
    legend_handles = []
    mda_axes = []
    td_all = summary["mean_td_reduction_from_default_pct"]
    age_all = summary["mean_mda_reduction_from_default_pct"]
    bottom = min(70, 5 * np.floor(min(td_all.min(), age_all.min()+45)/5))
    top = max(95, 5 * np.ceil(max(td_all.max(), age_all.max()+45)/5))
    for panel, (ax, key, label) in enumerate(zip(axes, ("dart_edge", "dart_edgejob"),
                                               ("Edge", "EdgeJob"), strict=True)):
        points = summary.loc[summary["method"].eq(key)].sort_values("lambda")
        mda_ax = ax.twinx()
        mda_axes.append(mda_ax)
        td, = ax.plot(points["lambda"], points["mean_td_reduction_from_default_pct"],
                      color=TD_COLOR, marker="s", markersize=1.8, linewidth=.7,
                      linestyle="-", markeredgewidth=.4, label="TD reduction")
        mda, = mda_ax.plot(points["lambda"], points["mean_mda_reduction_from_default_pct"],
                          color=MDA_COLOR, marker="o", markersize=1.8, linewidth=.7,
                          linestyle="-", markeredgewidth=.4,
                          markerfacecolor=MDA_COLOR,
                          label="MDA reduction")
        legend_handles = [td, mda]
        ax.set_title(f"({chr(97 + panel)}) {label}", fontsize=7.5, pad=3)
        ax.set_xlim(-.025, 1.025)
        ax.set_xticks([0, .25, .5, .75, 1], ["0", "0.25", "0.5", "0.75", "1"])
        ax.set_ylim(bottom, top)
        ax.set_yticks(np.linspace(bottom, top, 6))
        mda_ax.set_ylim(bottom-45, top-45)
        mda_ax.set_yticks(np.linspace(bottom-45, top-45, 6))
        ax.tick_params(axis="both", labelsize=7, pad=1.4, length=2)
        ax.tick_params(axis="y", colors=TD_COLOR)
        mda_ax.tick_params(axis="y", colors=MDA_COLOR, labelsize=7, pad=1.4, length=2)
        mda_ax.spines["right"].set_visible(True)
        # The complete TD axes remains above MDA at intersections.
        ax.set_zorder(mda_ax.get_zorder() + 1)
        ax.patch.set_visible(False)
        # The TD axes remains above MDA, so gridlines must belong to the
        # lower MDA axes. Its axis-below setting keeps the blue curve visible.
        ax.grid(False)
        ax.set_axisbelow(True)
        mda_ax.grid(axis="y", color="#DDDDDD", linewidth=.4)
        mda_ax.set_axisbelow(True)
        if key == "dart_edgejob" and .25 in points["lambda"].values:
            mda_ax.axvline(.25, color="#666666", linestyle=":", linewidth=.6, zorder=1)
            ax.annotate(r"$\lambda=0.25$", xy=(.25, 77.5), xytext=(.66, 77.5),
                        ha="center", va="center", fontsize=7,
                        arrowprops={"arrowstyle": "->", "color": "#555555", "linewidth": .6},
                        bbox={"facecolor": "white", "edgecolor": "none", "pad": 1},
                        zorder=5)
    # The caption identifies every point as a cross-DAG mean.
    axes[0].set_ylabel("TD reduction (%)", color=TD_COLOR, fontsize=7.5, labelpad=2)
    mda_axes[-1].set_ylabel("MDA reduction (%)", color=MDA_COLOR, fontsize=7.5, labelpad=2)
    fig.supxlabel(r"MDA-guard relaxation $\lambda$", fontsize=8, y=.02)
    fig.legend(handles=legend_handles, loc="upper center", bbox_to_anchor=(.5, .98),
               ncol=2, frameon=False, fontsize=7, handletextpad=.4,
               columnspacing=1.2, handlelength=2, borderaxespad=0)
    fig.subplots_adjust(left=.13, right=.90, bottom=.24, top=.77, wspace=.38)
    return fig
