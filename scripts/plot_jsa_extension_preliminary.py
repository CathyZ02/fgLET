#!/usr/bin/env python3
"""Plot completed records from the preliminary JSA extension experiment."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import signal
import time

os.environ.setdefault(
    "MPLCONFIGDIR",
    str(Path(__file__).resolve().parents[1] / ".mplconfig"),
)

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
import numpy as np
import pandas as pd


METHODS = (
    "fLET-globalTD",
    "DART+Layered-Edge",
    "DART+Layered-EdgeJob",
)
COLORS = {
    "fLET-globalTD": "#4c78a8",
    "DART+Layered-Edge": "#f58518",
    "DART+Layered-EdgeJob": "#54a24b",
}
MARKERS = {
    "fLET-globalTD": "o",
    "DART+Layered-Edge": "s",
    "DART+Layered-EdgeJob": "^",
}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.tmp")
    shutil.copy2(source, temporary)
    os.replace(temporary, destination)


def _save_figure(fig, output_stem: Path) -> list[str]:
    generated = []
    for suffix in ("pdf", "png"):
        path = output_stem.with_suffix(f".{suffix}")
        temporary = path.with_name(f".{path.stem}.tmp.{suffix}")
        fig.savefig(temporary, format=suffix, bbox_inches="tight", dpi=220)
        os.replace(temporary, path)
        generated.append(str(path))
    plt.close(fig)
    return generated


def _bool_series(series: pd.Series) -> pd.Series:
    return series.map(
        lambda value: False
        if pd.isna(value)
        else value
        if isinstance(value, bool)
        else str(value).lower() in {"1", "true", "yes"}
    ).astype(bool)


def _configured_methods(run_dir: Path) -> tuple[str, ...]:
    config_path = run_dir / "run_config.json"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return METHODS
    configured = config.get("tradeoff_methods")
    if not isinstance(configured, list):
        return METHODS
    methods = tuple(method for method in METHODS if method in configured)
    return methods or METHODS


def _paired_valid(data: pd.DataFrame) -> pd.DataFrame:
    subset = data[data["method"].isin(METHODS) & data["lambda"].notna()].copy()
    if subset.empty:
        return subset
    subset["valid"] = _bool_series(subset["valid"])
    subset = subset[subset["valid"] & subset["max_td"].notna()]
    counts = (
        subset.groupby(["relative_yaml", "lambda"])["method"]
        .nunique()
        .rename("method_count")
        .reset_index()
    )
    paired_keys = counts[counts["method_count"] == len(METHODS)][["relative_yaml", "lambda"]]
    return subset.merge(paired_keys, on=["relative_yaml", "lambda"], how="inner")


def _td_improvement_mask(data: pd.DataFrame) -> pd.Series:
	start_td = pd.to_numeric(data["dart_start_td"], errors="coerce")
	optimized_td = pd.to_numeric(data["max_td"], errors="coerce")
	time_scale = pd.to_numeric(data["time_scale"], errors="coerce")
	minimum_change = 1.0 / time_scale.where(time_scale > 0)
	return (
		start_td.notna()
		& optimized_td.notna()
		& minimum_change.notna()
		& ((start_td - optimized_td) >= minimum_change - 1e-12)
	)


def _summary_table(paired: pd.DataFrame) -> pd.DataFrame:
    if paired.empty:
        return pd.DataFrame()
    rows = []
    for (method, lambda_value), group in paired.groupby(["method", "lambda"]):
        reductions = group["td_reduction_from_dart_pct"].dropna()
        rows.append({
            "method": method,
            "lambda": lambda_value,
            "paired_dags": group["relative_yaml"].nunique(),
            "median_td_reduction_pct": reductions.median() if not reductions.empty else np.nan,
            "q1_td_reduction_pct": reductions.quantile(0.25) if not reductions.empty else np.nan,
            "q3_td_reduction_pct": reductions.quantile(0.75) if not reductions.empty else np.nan,
			"td_improved_pct": 100.0 * _td_improvement_mask(group).mean(),
            "median_actual_mda": group["actual_mda"].median(),
            "median_runtime_sec": group["wall_time_sec"].median(),
            "budget_limited_pct": 100.0 * _bool_series(group["budget_limited"]).mean(),
        })
    return pd.DataFrame(rows).sort_values(["method", "lambda"])


def _plot_td_lambda(paired: pd.DataFrame):
    fig, ax = plt.subplots(figsize=(7.2, 4.5))
    for method in METHODS:
        method_data = paired[paired["method"] == method]
        if method_data.empty:
            continue
        grouped = method_data.groupby("lambda")["td_reduction_from_dart_pct"]
        x = np.array(sorted(grouped.groups), dtype=float)
        median = np.array([grouped.get_group(value).median() for value in x])
        q1 = np.array([grouped.get_group(value).quantile(0.25) for value in x])
        q3 = np.array([grouped.get_group(value).quantile(0.75) for value in x])
        ax.plot(
            x,
            median,
            color=COLORS[method],
            marker=MARKERS[method],
            linewidth=1.8,
            label=method,
        )
        ax.fill_between(x, q1, q3, color=COLORS[method], alpha=0.16)
    ax.axhline(0, color="#555555", linewidth=0.8, linestyle="--")
    ax.set_xlabel(r"Allowed MDA relaxation $\lambda$")
    ax.set_ylabel("Additional TD reduction after fLET-DART (%)")
    ax.grid(axis="y", alpha=0.25)
    ax.legend(frameon=False, fontsize=8)
    fig.tight_layout()
    return fig


def _plot_td_lambda_violin(paired: pd.DataFrame):
	lambda_values = sorted(paired["lambda"].dropna().unique())
	fig, ax = plt.subplots(figsize=(8.4, 4.8))
	group_centers = np.arange(len(lambda_values), dtype=float)
	method_offsets = np.linspace(-0.24, 0.24, len(METHODS))

	for method_index, method in enumerate(METHODS):
		for lambda_index, lambda_value in enumerate(lambda_values):
			values = pd.to_numeric(
				paired.loc[
					(paired["method"] == method)
					& np.isclose(paired["lambda"], lambda_value),
					"td_reduction_from_dart_pct",
				],
				errors="coerce",
			).dropna().to_numpy()
			if values.size == 0:
				continue

			position = group_centers[lambda_index] + method_offsets[method_index]
			violin = ax.violinplot(
				values,
				positions=[position],
				widths=0.20,
				showmeans=False,
				showmedians=False,
				showextrema=False,
			)
			for body in violin["bodies"]:
				body.set_facecolor(COLORS[method])
				body.set_edgecolor(COLORS[method])
				body.set_alpha(0.42)

			q1, median, q3 = np.quantile(values, [0.25, 0.5, 0.75])
			ax.vlines(position, q1, q3, color=COLORS[method], linewidth=2.1, zorder=3)
			ax.scatter(
				[position],
				[median],
				s=22,
				color=COLORS[method],
				edgecolor="white",
				linewidth=0.7,
				zorder=4,
			)

	paired_counts = [
		paired.loc[np.isclose(paired["lambda"], value), "relative_yaml"].nunique()
		for value in lambda_values
	]
	ax.set_xticks(group_centers)
	ax.set_xticklabels(
		[f"{value:g}\n$n={count}$" for value, count in zip(lambda_values, paired_counts)]
	)
	ax.axhline(0, color="#555555", linewidth=0.8, linestyle="--")
	ax.set_xlabel(r"Allowed MDA relaxation $\lambda$")
	ax.set_ylabel("Additional TD reduction after fLET-DART (%)")
	ax.grid(axis="y", alpha=0.25)
	fig.legend(
		handles=[Patch(facecolor=COLORS[method], alpha=0.55, label=method) for method in METHODS],
		frameon=False,
		fontsize=8,
		ncol=len(METHODS),
		loc="upper center",
		bbox_to_anchor=(0.5, 0.98),
	)
	fig.subplots_adjust(left=0.11, right=0.99, top=0.86, bottom=0.18)
	return fig


def _plot_td_improvement_rate(paired: pd.DataFrame):
	lambda_values = sorted(paired["lambda"].dropna().unique())
	fig, ax = plt.subplots(figsize=(8.2, 4.6))
	group_centers = np.arange(len(lambda_values), dtype=float)
	bar_width = min(0.32, 0.72 / max(1, len(METHODS)))

	for method_index, method in enumerate(METHODS):
		rates = []
		for lambda_value in lambda_values:
			group = paired[
				(paired["method"] == method)
				& np.isclose(paired["lambda"], lambda_value)
			]
			rates.append(100.0 * _td_improvement_mask(group).mean())
		positions = group_centers + (
			method_index - (len(METHODS) - 1) / 2
		) * bar_width
		bars = ax.bar(
			positions,
			rates,
			width=bar_width,
			color=COLORS[method],
			alpha=0.82,
			label=method,
		)
		ax.bar_label(bars, fmt="%.1f", padding=2, fontsize=7, rotation=90)

	paired_counts = [
		paired.loc[np.isclose(paired["lambda"], value), "relative_yaml"].nunique()
		for value in lambda_values
	]
	ax.set_xticks(group_centers)
	ax.set_xticklabels(
		[f"{value:g}\n$n={count}$" for value, count in zip(lambda_values, paired_counts)]
	)
	ax.set_ylim(0, 110)
	ax.set_xlabel(r"Allowed MDA relaxation $\lambda$")
	ax.set_ylabel("DAGs with further TD reduction (%)")
	ax.grid(axis="y", alpha=0.25)
	fig.legend(
		loc="upper center",
		ncol=len(METHODS),
		frameon=False,
		fontsize=8,
		bbox_to_anchor=(0.5, 0.98),
	)
	fig.subplots_adjust(left=0.11, right=0.99, top=0.84, bottom=0.19)
	return fig


def _plot_actual_mda_td(paired: pd.DataFrame):
	plot_data = paired[
		paired["normalized_actual_mda"].notna()
		& paired["td_reduction_from_dart_pct"].notna()
	].copy()
	lambda_values = sorted(plot_data["lambda"].dropna().unique())

	ncols = min(3, max(1, len(lambda_values)))
	nrows = int(np.ceil(len(lambda_values) / ncols))
	fig, axes_array = plt.subplots(
		nrows,
		ncols,
		figsize=(3.4 * ncols, 2.65 * nrows),
		sharex=True,
		sharey=True,
		squeeze=False,
	)
	axes = list(axes_array.flat)
	for index, lambda_value in enumerate(lambda_values):
		ax = axes[index]

		lambda_data = plot_data[np.isclose(plot_data["lambda"], lambda_value)]
		for method in METHODS:
			method_data = lambda_data[lambda_data["method"] == method]
			if method_data.empty:
				continue
			ax.scatter(
				method_data["normalized_actual_mda"],
				method_data["td_reduction_from_dart_pct"],
				s=22,
				alpha=0.62,
				color=COLORS[method],
				marker=MARKERS[method],
				label=method,
			)

		paired_dags = lambda_data["relative_yaml"].nunique()
		panel = chr(ord("a") + index)
		ax.set_title(
			rf"({panel}) $\lambda={lambda_value:g}$ ($n={paired_dags}$)",
			fontsize=10,
		)
		ax.axvline(0, color="#777777", linewidth=0.8, linestyle=":")
		ax.axvline(1, color="#777777", linewidth=0.8, linestyle=":")
		ax.axhline(0, color="#555555", linewidth=0.8, linestyle="--")
		ax.grid(alpha=0.2)

	for ax in axes[len(lambda_values):]:
		ax.set_visible(False)

	active_axes = axes[:len(lambda_values)]
	if active_axes:
		x_values = plot_data["normalized_actual_mda"].to_numpy(dtype=float)
		y_values = plot_data["td_reduction_from_dart_pct"].to_numpy(dtype=float)
		x_margin = max(0.04, 0.04 * (np.nanmax(x_values) - np.nanmin(x_values)))
		y_margin = max(3.0, 0.04 * (np.nanmax(y_values) - np.nanmin(y_values)))
		active_axes[0].set_xlim(
			np.nanmin(x_values) - x_margin, np.nanmax(x_values) + x_margin
		)
		active_axes[0].set_ylim(
			np.nanmin(y_values) - y_margin, np.nanmax(y_values) + y_margin
		)

		handles, labels = active_axes[0].get_legend_handles_labels()
		fig.legend(
			handles,
			labels,
			loc="lower center",
			ncol=len(METHODS),
			frameon=False,
			fontsize=9,
			bbox_to_anchor=(0.5, 0.01),
		)

	fig.supxlabel(
		r"Actual normalized MDA $(A-A_{DART})/(A_{LET}-A_{DART})$",
		y=0.075,
	)
	fig.supylabel("Additional TD reduction after fLET-DART (%)", x=0.015)
	fig.subplots_adjust(
		left=0.10,
		right=0.99,
		top=0.95,
		bottom=0.19,
		wspace=0.28,
		hspace=0.30,
	)
	return fig


def _plot_status_runtime(data: pd.DataFrame):
    subset = data[data["method"].isin(METHODS) & data["lambda"].notna()].copy()
    fig, axes = plt.subplots(1, 2, figsize=(10.2, 4.1))
    if subset.empty:
        for ax in axes:
            ax.text(0.5, 0.5, "No completed tradeoff records", ha="center", va="center")
            ax.set_axis_off()
        return fig

    status_table = pd.crosstab(subset["method"], subset["status"], normalize="index") * 100
    status_table = status_table.reindex([method for method in METHODS if method in status_table.index])
    bottom = np.zeros(len(status_table))
    status_colors = plt.cm.Set2(np.linspace(0, 1, max(1, len(status_table.columns))))
    for color, status in zip(status_colors, status_table.columns):
        values = status_table[status].to_numpy()
        axes[0].bar(status_table.index, values, bottom=bottom, label=status, color=color)
        bottom += values
    axes[0].set_ylabel("Completed records (%)")
    axes[0].tick_params(axis="x", rotation=25, labelsize=8)
    axes[0].legend(frameon=False, fontsize=7)

    runtime_groups = []
    labels = []
    for method in METHODS:
        values = pd.to_numeric(
            subset.loc[subset["method"] == method, "wall_time_sec"],
            errors="coerce",
        ).dropna()
        if values.empty:
            continue
        runtime_groups.append(values.to_numpy())
        labels.append(method)
    if runtime_groups:
        axes[1].boxplot(runtime_groups, tick_labels=labels, showfliers=False)
        axes[1].set_yscale("log")
        axes[1].set_ylabel("Wall-clock time (s, log scale)")
        axes[1].tick_params(axis="x", rotation=25, labelsize=8)
        axes[1].grid(axis="y", alpha=0.25)
    fig.tight_layout()
    return fig


def generate_snapshot(run_dir: Path, reason: str) -> bool:
    global METHODS
    METHODS = _configured_methods(run_dir)
    results_path = run_dir / "results_long.csv"
    if not results_path.exists() or results_path.stat().st_size == 0:
        print(f"[{_now()}] No results table yet; skip plotting.", flush=True)
        return False
    try:
        data = pd.read_csv(results_path)
    except (pd.errors.EmptyDataError, OSError) as exc:
        print(f"[{_now()}] Cannot read {results_path}: {exc}", flush=True)
        return False
    required = {"method", "relative_yaml", "lambda", "valid", "max_td"}
    if not required.issubset(data.columns):
        print(f"[{_now()}] Tradeoff records are not available yet.", flush=True)
        return False

    paired = _paired_valid(data)
    if paired.empty:
        print(f"[{_now()}] No complete configured-method pair yet; skip plotting.", flush=True)
        return False
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    snapshot_dir = run_dir / "plots" / "snapshots" / f"{reason}_{timestamp}"
    snapshot_dir.mkdir(parents=True, exist_ok=True)

    figures = {
        "p0_1_td_vs_lambda_prelim": _plot_td_lambda(paired),
		"p0_1_td_vs_lambda_violin_prelim": _plot_td_lambda_violin(paired),
		"p0_1_td_improvement_rate_prelim": _plot_td_improvement_rate(paired),
        "p0_1_actual_mda_td_prelim": _plot_actual_mda_td(paired),
        "p0_1_status_runtime_prelim": _plot_status_runtime(data),
    }
    generated = []
    for stem, fig in figures.items():
        generated.extend(_save_figure(fig, snapshot_dir / stem))
        for suffix in ("pdf", "png"):
            _atomic_copy(
                snapshot_dir / f"{stem}.{suffix}",
                run_dir / "plots" / f"{stem.replace('_prelim', '_latest')}.{suffix}",
            )

    summary = _summary_table(paired)
    summary_path = snapshot_dir / "p0_1_summary_prelim.csv"
    temporary = summary_path.with_name(f".{summary_path.name}.tmp")
    summary.to_csv(temporary, index=False)
    os.replace(temporary, summary_path)
    _atomic_copy(summary_path, run_dir / "plots" / "p0_1_summary_latest.csv")

    status_counts = data["status"].fillna("unknown").value_counts().to_dict()
    manifest = {
        "generated_at": _now(),
        "reason": reason,
        "completed_records": int(len(data)),
        "paired_dags": int(paired["relative_yaml"].nunique()),
        "paired_dag_lambda_points": int(
            paired[["relative_yaml", "lambda"]].drop_duplicates().shape[0]
        ),
        "status_counts": {str(key): int(value) for key, value in status_counts.items()},
        "snapshot_dir": str(snapshot_dir),
        "generated_files": generated + [str(summary_path)],
    }
    _atomic_write_text(
        run_dir / "plots" / "latest_plot_manifest.json",
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
    )
    print(
        f"[{_now()}] Plotted {manifest['paired_dags']} paired DAGs into {snapshot_dir}",
        flush=True,
    )
    return True


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--interval-sec", type=int, default=3600)
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    run_dir = args.run_dir.resolve()
    stopping = {"value": False}

    def _stop(_signum, _frame):
        stopping["value"] = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    generate_snapshot(run_dir, "initial")
    if not args.watch:
        return 0
    while not stopping["value"]:
        deadline = time.monotonic() + max(1, args.interval_sec)
        while not stopping["value"] and time.monotonic() < deadline:
            time.sleep(min(5, max(0.1, deadline - time.monotonic())))
        if not stopping["value"]:
            generate_snapshot(run_dir, "hourly")
    generate_snapshot(run_dir, "stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
