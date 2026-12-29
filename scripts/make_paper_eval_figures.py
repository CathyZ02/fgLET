#!/usr/bin/env python3
"""Plot TD reductions and elapsed times from solver output."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("MPLCONFIGDIR", str(REPO_ROOT / ".mplconfig"))
Path(os.environ["MPLCONFIGDIR"]).mkdir(parents=True, exist_ok=True)

import matplotlib.pyplot as plt
from matplotlib.patches import Patch
import numpy as np
import pandas as pd


METHODS = [
    {
        "key": "fLET_localTD",
        "label": "fLET_localTD",
        "dec_cols": ["decRate_fLET_localTD"],
        "time_cols": ["time_sec_fLET_localTD", "time_sec_opt_fLET_localTD"],
        "color": "#BBBBBB",
        "hatch": "///",
    },
    {
        "key": "fLET_globalTD",
        "label": "fLET_globalTD",
        "dec_cols": ["decRate_fLET_globalTD", "decRate_fLET_sysTD"],
        "time_cols": ["time_sec_fLET_globalTD", "time_sec_opt_fLET_globalTD", "time_sec_fLET_sysTD", "time_sec_opt_fLET_sysTD"],
        "color": "#777777",
        "hatch": "\\\\\\",
    },
    {
        "key": "edge",
        "label": "1L-Edge",
        "dec_cols": ["decRate_MILP_perEdge_continuous"],
        "time_cols": ["time_sec_MILP_perEdge_continuous"],
        "color": "#0077BB",
        "hatch": "",
    },
    {
        "key": "job",
        "label": "1L-EdgeJob",
        "dec_cols": ["decRate_MILP_perEdgeJob_continuous"],
        "time_cols": ["time_sec_MILP_perEdgeJob_continuous"],
        "color": "#33BBEE",
        "hatch": "",
    },
    {
        "key": "layer_edge",
        "label": "Layered-Edge",
        "dec_cols": ["decRate_MILP_forkLayered_perEdge_continuous"],
        "time_cols": ["time_sec_MILP_forkLayered_perEdge_continuous"],
        "color": "#009988",
        "hatch": "",
    },
    {
        "key": "layer_job",
        "label": "Layered-EdgeJob",
        "dec_cols": ["decRate_MILP_forkLayered_perEdgeJob_continuous"],
        "time_cols": ["time_sec_MILP_forkLayered_perEdgeJob_continuous"],
        "color": "#EE7733",
        "hatch": "",
    },
]

PANEL_TITLES = {
    "td_inout": "(a) TD vs. degree",
    "td_ntasks": "(b) TD vs. tasks",
    "time_inout": "(c) Time vs. degree",
    "time_ntasks": "(d) Time vs. tasks",
}

GRID_TASK_COUNTS = (10, 20, 30, 40)
GRID_MAX_IN_OUT = (2, 3, 4, 5)


def configure_matplotlib() -> None:
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans"],
            "font.size": 9,
            "axes.labelsize": 9,
            "xtick.labelsize": 8.5,
            "ytick.labelsize": 8.5,
            "legend.fontsize": 8.5,
            "figure.dpi": 300,
            "savefig.dpi": 300,
            "savefig.bbox": "tight",
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.linewidth": 0.6,
            "grid.linewidth": 0.4,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
        }
    )


def _method_list(methods: list[dict[str, str]] | None = None) -> list[dict[str, str]]:
    return METHODS if methods is None else methods


def _first_available_col(df: pd.DataFrame, columns: list[str]) -> str | None:
    for column in columns:
        if column in df.columns and not df[column].isna().all():
            return column
    return None


def _resolve_method_col(df: pd.DataFrame, method: dict[str, str], key: str) -> str | None:
    columns = method.get(f"{key}_cols")
    if columns is None:
        column = method.get(f"{key}_col")
        columns = [column] if column else []
    return _first_available_col(df, columns)


def _method_offsets(n_methods: int) -> np.ndarray:
    return np.linspace(-0.34, 0.34, n_methods)


def _violin_width(n_methods: int) -> float:
    return min(0.13, 0.68 / max(1, n_methods) * 0.9)


def _bar_width(n_methods: int) -> float:
    return min(0.14, 0.68 / max(1, n_methods) * 0.9)


def available_methods_for_combined(
    df: pd.DataFrame,
    method_specs: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    methods = []
    for method in _method_list(method_specs):
        dec_col = _resolve_method_col(df, method, "dec")
        if dec_col is None:
            continue
        method = dict(method)
        method["dec_col"] = dec_col
        time_col = _resolve_method_col(df, method, "time")
        if time_col is None:
            continue
        method["time_col"] = time_col
        methods.append(method)
    return methods


def legend_handles(methods: list[dict[str, str]] | None = None) -> list[Patch]:
    return [
        Patch(
            facecolor=method["color"],
            edgecolor="black",
            linewidth=0.4,
            hatch=method["hatch"],
            label=method["label"],
        )
        for method in _method_list(methods)
    ]


def combined_legend_handles(methods: list[dict[str, str]] | None = None) -> list[Patch]:
    return legend_handles(methods)


def save_figure(fig: plt.Figure, output_prefix: Path) -> None:
    fig.savefig(output_prefix.with_suffix(".pdf"))
    fig.savefig(output_prefix.with_suffix(".png"))
    plt.close(fig)


def plot_violin(
    df: pd.DataFrame,
    group_col: str,
    x_label: str,
    output_prefix: Path,
    methods: list[dict[str, str]] | None = None,
) -> None:
    methods = available_methods_for_combined(df) if methods is None else methods
    groups = sorted(df[group_col].dropna().unique())
    method_offsets = _method_offsets(len(methods))
    violin_width = _violin_width(len(methods))
    fig, ax = plt.subplots(figsize=(3.45, 2.25))

    for gi, group in enumerate(groups):
        group_df = df[df[group_col] == group]
        center = gi + 1
        for mi, method in enumerate(methods):
            values = group_df[method["dec_col"]].dropna().to_numpy(dtype=float)
            if values.size == 0:
                continue
            pos = center + method_offsets[mi]
            parts = ax.violinplot(
                [values],
                positions=[pos],
                widths=violin_width,
                showmeans=False,
                showmedians=False,
                showextrema=False,
            )
            for body in parts["bodies"]:
                body.set_facecolor(method["color"])
                body.set_edgecolor("black")
                body.set_linewidth(0.35)
                body.set_alpha(0.88)
                body.set_hatch(method["hatch"])
            ax.scatter(
                [pos],
                [values.mean()],
                s=9,
                color="white",
                edgecolor="black",
                linewidth=0.45,
                zorder=4,
            )

    ax.set_xticks(range(1, len(groups) + 1))
    ax.set_xticklabels([str(int(g)) for g in groups])
    ax.set_xlabel(x_label)
    ax.set_ylabel("Sink TD reduction (%)")
    ax.set_ylim(-3, 104)
    ax.grid(axis="y", linestyle="--", alpha=0.45)
    ax.legend(
        handles=legend_handles(methods),
        ncol=3,
        loc="lower center",
        bbox_to_anchor=(0.5, 1.02),
        frameon=False,
        columnspacing=0.9,
        handlelength=1.2,
    )
    fig.tight_layout(pad=0.3)
    save_figure(fig, output_prefix)


def plot_violin_on_ax(
    ax: plt.Axes,
    df: pd.DataFrame,
    group_col: str,
    x_label: str,
    panel_title: str,
    show_ylabel: bool,
    methods: list[dict[str, str]] | None = None,
) -> None:
    methods = _method_list(methods)
    groups = sorted(df[group_col].dropna().unique())
    method_offsets = _method_offsets(len(methods))
    violin_width = _violin_width(len(methods))

    for gi, group in enumerate(groups):
        group_df = df[df[group_col] == group]
        center = gi + 1
        for mi, method in enumerate(methods):
            values = group_df[method["dec_col"]].dropna().to_numpy(dtype=float)
            if values.size == 0:
                continue
            pos = center + method_offsets[mi]
            parts = ax.violinplot(
                [values],
                positions=[pos],
                widths=violin_width,
                showmeans=False,
                showmedians=False,
                showextrema=False,
            )
            for body in parts["bodies"]:
                body.set_facecolor(method["color"])
                body.set_edgecolor("black")
                body.set_linewidth(0.3)
                body.set_alpha(0.88)
                body.set_hatch(method["hatch"])
            ax.scatter(
                [pos],
                [values.mean()],
                s=7,
                color="white",
                edgecolor="black",
                linewidth=0.4,
                zorder=4,
            )

    ax.set_title(panel_title, fontsize=10.5, pad=2.5)
    ax.set_xticks(range(1, len(groups) + 1))
    ax.set_xticklabels([str(int(g)) for g in groups])
    ax.set_xlabel(x_label, fontsize=9.5, labelpad=1.8)
    ax.set_ylabel("TD reduction (%)" if show_ylabel else "", fontsize=9.5, labelpad=1.8)
    ax.tick_params(axis="both", labelsize=8.5, pad=1.2)
    ax.set_ylim(-3, 104)
    ax.grid(axis="y", linestyle="--", alpha=0.45)


def plot_runtime(
    df: pd.DataFrame,
    group_col: str,
    x_label: str,
    output_prefix: Path,
    methods: list[dict[str, str]] | None = None,
) -> pd.DataFrame:
    methods = available_methods_for_combined(df) if methods is None else methods
    groups = sorted(df[group_col].dropna().unique())
    method_offsets = _method_offsets(len(methods))
    bar_width = _bar_width(len(methods))
    fig, ax = plt.subplots(figsize=(3.45, 2.25))
    rows = []

    for gi, group in enumerate(groups):
        group_df = df[df[group_col] == group]
        center = gi + 1
        for mi, method in enumerate(methods):
            time_values = group_df[method["time_col"]].dropna()
            if time_values.empty:
                continue
            value = float(time_values.mean())
            source = "measured"
            rows.append(
                {
                    "group_col": group_col,
                    "group": int(group),
                    "method": method["label"],
                    "mean_time_sec": value,
                    "source": source,
                }
            )
            pos = center + method_offsets[mi]
            ax.bar(
                pos,
                value,
                width=bar_width,
                color=method["color"],
                edgecolor="black",
                linewidth=0.4,
                hatch=method["hatch"],
                zorder=3,
            )

    ax.set_xticks(range(1, len(groups) + 1))
    ax.set_xticklabels([str(int(g)) for g in groups])
    ax.set_xlabel(x_label)
    ax.set_ylabel("Average optimization time (s)")
    ax.set_yscale("log")
    ax.set_ylim(1e-2, 1e3)
    ax.grid(axis="y", which="both", linestyle="--", alpha=0.45, zorder=0)
    ax.legend(
        handles=legend_handles(methods),
        ncol=3,
        loc="lower center",
        bbox_to_anchor=(0.5, 1.02),
        frameon=False,
        columnspacing=0.9,
        handlelength=1.2,
    )
    fig.tight_layout(pad=0.3)
    save_figure(fig, output_prefix)
    return pd.DataFrame(rows)


def plot_runtime_on_ax(
    ax: plt.Axes,
    df: pd.DataFrame,
    group_col: str,
    x_label: str,
    panel_title: str,
    show_ylabel: bool,
    methods: list[dict[str, str]] | None = None,
    runtime_ylim: tuple[float, float] = (1e-2, 1e3),
) -> list[dict[str, object]]:
    methods = _method_list(methods)
    groups = sorted(df[group_col].dropna().unique())
    method_offsets = _method_offsets(len(methods))
    bar_width = _bar_width(len(methods))
    rows: list[dict[str, object]] = []

    for gi, group in enumerate(groups):
        group_df = df[df[group_col] == group]
        center = gi + 1
        for mi, method in enumerate(methods):
            time_values = group_df[method["time_col"]].dropna()
            if time_values.empty:
                continue
            value = float(time_values.mean())
            source = "measured"
            rows.append(
                {
                    "group_col": group_col,
                    "group": int(group),
                    "method": method["label"],
                    "mean_time_sec": value,
                    "source": source,
                }
            )
            pos = center + method_offsets[mi]
            ax.bar(
                pos,
                value,
                width=bar_width,
                color=method["color"],
                edgecolor="black",
                linewidth=0.35,
                hatch=method["hatch"],
                zorder=3,
            )

    ax.set_title(panel_title, fontsize=10.5, pad=2.5)
    ax.set_xticks(range(1, len(groups) + 1))
    ax.set_xticklabels([str(int(g)) for g in groups])
    ax.set_xlabel(x_label, fontsize=9.5, labelpad=1.8)
    ax.set_ylabel("Avg. time (s)" if show_ylabel else "", fontsize=9.5, labelpad=1.8)
    ax.tick_params(axis="both", labelsize=8.5, pad=1.2)
    ax.set_yscale("log")
    ax.set_ylim(*runtime_ylim)
    ax.grid(axis="y", which="both", linestyle="--", alpha=0.45, zorder=0)
    return rows


def plot_combined_eval_results(
    df: pd.DataFrame,
    output_prefix: Path,
    methods: list[dict[str, str]] | None = None,
    runtime_ylim: tuple[float, float] = (1e-2, 1e3),
) -> pd.DataFrame:
    methods = _method_list(methods)
    if not methods:
        raise ValueError("No available methods for the combined 2x2 evaluation figure")

    fig, axes = plt.subplots(2, 2, figsize=(7.25, 5.15))
    time_rows: list[dict[str, object]] = []

    plot_violin_on_ax(
        axes[0, 0],
        df,
        "max_in_out",
        "Max in/out",
        PANEL_TITLES["td_inout"],
        show_ylabel=True,
        methods=methods,
    )
    plot_violin_on_ax(
        axes[0, 1],
        df,
        "n_tasks",
        "Tasks",
        PANEL_TITLES["td_ntasks"],
        show_ylabel=False,
        methods=methods,
    )
    time_rows.extend(
        plot_runtime_on_ax(
            axes[1, 0],
            df,
            "max_in_out",
            "Max in/out",
            PANEL_TITLES["time_inout"],
            show_ylabel=True,
            methods=methods,
            runtime_ylim=runtime_ylim,
        )
    )
    time_rows.extend(
        plot_runtime_on_ax(
            axes[1, 1],
            df,
            "n_tasks",
            "Tasks",
            PANEL_TITLES["time_ntasks"],
            show_ylabel=False,
            methods=methods,
            runtime_ylim=runtime_ylim,
        )
    )

    fig.legend(
        handles=combined_legend_handles(methods),
        ncol=len(methods),
        loc="lower left",
        bbox_to_anchor=(0.01, 0.958, 0.98, 0.04),
        mode="expand",
        frameon=False,
        columnspacing=0.0,
        handlelength=0.55,
        handletextpad=0.10,
        borderaxespad=0.0,
        prop={"size": 11.2},
    )
    fig.subplots_adjust(
        left=0.078,
        right=0.995,
        bottom=0.085,
        top=0.895,
        wspace=0.20,
        hspace=0.34,
    )
    save_figure(fig, output_prefix)
    return pd.DataFrame(time_rows)


def write_real_flet_measurement_note(out_dir: Path) -> None:
    (out_dir / "real_flet_measurement_note.txt").write_text(
        "Elapsed times come from the recorded attempts, including timeouts where available. "
        "Missing TD values stay blank.\n",
        encoding="utf-8",
    )


def generate_combined_eval_results_real_flet(
    csv_path: str | Path,
    out_dir: str | Path,
    output_name: str = "eval_results_2x2_real_flet",
) -> list[str]:
    """Generate the paper 2x2 figure using measured fLET values only."""
    configure_matplotlib()
    csv_path = Path(csv_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    df = pd.read_csv(csv_path)
    missing_group_cols = [
        col for col in ("max_in_out", "n_tasks") if col not in df.columns
    ]
    if missing_group_cols:
        raise ValueError(f"CSV lacks required grouping columns: {missing_group_cols}")

    methods = available_methods_for_combined(df, METHODS)
    if not methods:
        raise ValueError("CSV has no measured method columns for the real-fLET figure")

    time_rows = plot_combined_eval_results(
        df,
        out_dir / output_name,
        methods=methods,
        runtime_ylim=(1e-2, 2e3),
    )
    runtime_csv = out_dir / "paper_runtime_mean_values_real_flet.csv"
    time_rows.to_csv(runtime_csv, index=False)
    write_real_flet_measurement_note(out_dir)
    return [
        f"{output_name}.pdf",
        f"{output_name}.png",
        runtime_csv.name,
        "real_flet_measurement_note.txt",
    ]


def _plot_configuration_grid_4x4(
    df: pd.DataFrame,
    output_prefix: Path,
    methods: list[dict[str, str]],
    metric: str,
) -> pd.DataFrame:
    if metric not in {"td", "runtime"}:
        raise ValueError(f"Unsupported 4x4 metric: {metric}")

    fig, axes = plt.subplots(
        len(GRID_TASK_COUNTS),
        len(GRID_MAX_IN_OUT),
        figsize=(11.0, 7.8),
        sharex=True,
        sharey=True,
    )
    rows: list[dict[str, object]] = []
    positions = np.arange(1, len(methods) + 1)

    for row_index, n_tasks in enumerate(GRID_TASK_COUNTS):
        for column_index, max_in_out in enumerate(GRID_MAX_IN_OUT):
            ax = axes[row_index, column_index]
            cell_df = df[
                (df["n_tasks"] == n_tasks)
                & (df["max_in_out"] == max_in_out)
            ]

            if metric == "td":
                plotted_values: list[np.ndarray] = []
                plotted_positions: list[int] = []
                plotted_methods: list[dict[str, str]] = []
                for position, method in zip(positions, methods):
                    values = (
                        cell_df[method["dec_col"]]
                        .dropna()
                        .to_numpy(dtype=float)
                    )
                    if values.size == 0:
                        continue
                    plotted_values.append(values)
                    plotted_positions.append(int(position))
                    plotted_methods.append(method)
                    rows.append(
                        {
                            "metric": "td_reduction_percent",
                            "n_tasks": n_tasks,
                            "max_in_out": max_in_out,
                            "method": method["label"],
                            "n": int(values.size),
                            "mean": float(np.mean(values)),
                            "median": float(np.median(values)),
                            "q25": float(np.percentile(values, 25)),
                            "q75": float(np.percentile(values, 75)),
                            "source": "measured",
                        }
                    )

                if plotted_values:
                    boxplot = ax.boxplot(
                        plotted_values,
                        positions=plotted_positions,
                        widths=0.62,
                        patch_artist=True,
                        showfliers=False,
                        medianprops={"color": "black", "linewidth": 0.8},
                        whiskerprops={"color": "#555555", "linewidth": 0.6},
                        capprops={"color": "#555555", "linewidth": 0.6},
                    )
                    for box, method in zip(
                        boxplot["boxes"],
                        plotted_methods,
                    ):
                        box.set_facecolor(method["color"])
                        box.set_edgecolor("black")
                        box.set_linewidth(0.45)
                        box.set_hatch(method["hatch"])
                    ax.scatter(
                        plotted_positions,
                        [float(np.mean(values)) for values in plotted_values],
                        s=12,
                        color="white",
                        edgecolor="black",
                        linewidth=0.45,
                        zorder=4,
                    )
                ax.axhline(0, color="#777777", linewidth=0.45, zorder=0)
                ax.set_ylim(-5, 105)
                ax.grid(axis="y", linestyle="--", alpha=0.35)
            else:
                for position, method in zip(positions, methods):
                    values = (
                        cell_df[method["time_col"]]
                        .dropna()
                        .to_numpy(dtype=float)
                    )
                    values = values[values > 0]
                    if values.size == 0:
                        continue
                    mean_value = float(np.mean(values))
                    rows.append(
                        {
                            "metric": "optimization_time_sec",
                            "n_tasks": n_tasks,
                            "max_in_out": max_in_out,
                            "method": method["label"],
                            "n": int(values.size),
                            "mean": mean_value,
                            "median": float(np.median(values)),
                            "q25": float(np.percentile(values, 25)),
                            "q75": float(np.percentile(values, 75)),
                            "source": "measured",
                        }
                    )
                    ax.bar(
                        position,
                        mean_value,
                        width=0.68,
                        color=method["color"],
                        edgecolor="black",
                        linewidth=0.45,
                        hatch=method["hatch"],
                        zorder=3,
                    )
                ax.set_yscale("log")
                ax.set_ylim(1e-2, 2e3)
                ax.grid(axis="y", which="both", linestyle="--", alpha=0.35)

            if row_index == 0:
                ax.set_title(
                    f"Max in/out = {max_in_out}",
                    fontsize=10,
                    pad=4,
                )
            if column_index == 0:
                ax.set_ylabel(
                    (
                        f"{n_tasks} tasks\nTD reduction (%)"
                        if metric == "td"
                        else f"{n_tasks} tasks\nTime (s)"
                    ),
                    fontsize=8.5,
                )
            ax.set_xticks(positions)
            ax.set_xticklabels([])
            ax.tick_params(axis="y", labelsize=7.5, pad=1)
            ax.text(
                0.98,
                0.94,
                f"n={len(cell_df)}" if len(cell_df) else "pending",
                transform=ax.transAxes,
                ha="right",
                va="top",
                fontsize=7.2,
                color="#555555",
                bbox={
                    "facecolor": "white",
                    "edgecolor": "none",
                    "alpha": 0.78,
                    "pad": 0.6,
                },
            )

    fig.legend(
        handles=combined_legend_handles(methods),
        ncol=len(methods),
        loc="lower left",
        bbox_to_anchor=(0.03, 0.955, 0.94, 0.035),
        mode="expand",
        frameon=False,
        columnspacing=0.0,
        handlelength=1.0,
        handletextpad=0.25,
        borderaxespad=0.0,
        prop={"size": 9.5},
    )
    fig.subplots_adjust(
        left=0.09,
        right=0.995,
        bottom=0.045,
        top=0.925,
        wspace=0.12,
        hspace=0.17,
    )
    save_figure(fig, output_prefix)
    return pd.DataFrame(rows)


def generate_configuration_grid_4x4_real_flet(
    csv_path: str | Path,
    out_dir: str | Path,
    output_name_prefix: str = "eval_real_flet_1000s",
) -> list[str]:
    """Generate measured-only 4x4 configuration grids for TD and runtime."""
    configure_matplotlib()
    csv_path = Path(csv_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    df = pd.read_csv(csv_path)
    missing_group_cols = [
        col for col in ("max_in_out", "n_tasks") if col not in df.columns
    ]
    if missing_group_cols:
        raise ValueError(f"CSV lacks required grouping columns: {missing_group_cols}")

    methods = available_methods_for_combined(df, METHODS)
    if not methods:
        raise ValueError("CSV has no measured method columns for the real-fLET grid")

    td_name = f"{output_name_prefix}_td_4x4"
    runtime_name = f"{output_name_prefix}_runtime_4x4"
    td_rows = _plot_configuration_grid_4x4(
        df,
        out_dir / td_name,
        methods,
        metric="td",
    )
    runtime_rows = _plot_configuration_grid_4x4(
        df,
        out_dir / runtime_name,
        methods,
        metric="runtime",
    )
    summary_csv = out_dir / f"{output_name_prefix}_4x4_summary.csv"
    pd.concat([td_rows, runtime_rows], ignore_index=True).to_csv(
        summary_csv,
        index=False,
    )
    write_real_flet_measurement_note(out_dir)
    return [
        f"{td_name}.pdf",
        f"{td_name}.png",
        f"{runtime_name}.pdf",
        f"{runtime_name}.png",
        summary_csv.name,
        "real_flet_measurement_note.txt",
    ]


def generate_combined_eval_results(
    csv_path: str | Path,
    out_dir: str | Path,
    output_name: str = "eval_results_2x2",
) -> list[str]:
    return generate_combined_eval_results_real_flet(
        csv_path,
        out_dir,
        output_name=output_name,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, required=True, help="benchmark_results.csv from a solver run")
    parser.add_argument("--out-dir", type=Path, default=Path("runs/figures"))
    args = parser.parse_args()
    generate_combined_eval_results_real_flet(args.csv, args.out_dir)
    generate_configuration_grid_4x4_real_flet(args.csv, args.out_dir)


if __name__ == "__main__":
    main()
