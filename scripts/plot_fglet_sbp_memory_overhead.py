#!/usr/bin/env python3
"""Compute static-buffer fgLET implementation memory overhead.

This script reconstructs the optimized fgLET
read-offset configuration from benchmark_debug_records.jsonl, builds periodic
producer-version lifetimes, colors their cross-period conflict graphs, and
reports:

* payload buffer slots, i.e., sum_p B_p^buf;
* writer slot-map metadata bytes, i.e., sum_p K_p N_p q(B_p^buf);
* TD reduction versus normalized static-buffer memory.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from collections import defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("MPLCONFIGDIR", str(REPO_ROOT / ".mplconfig"))
Path(os.environ["MPLCONFIGDIR"]).mkdir(parents=True, exist_ok=True)

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from plot_fglet_memory_overhead import (
    METHODS,
    VALID_ROUND_STATUS,
    VALID_TOP_STATUS,
    DagModel,
    apply_assignment,
    iter_effective_assignments,
    load_dag_model,
    physical_release_offset,
)


def producer_job_at_or_before(task, time: int) -> int:
    return (int(time) - task.phi - task.D) // task.T


def index_byte_width(buffer_slots: int) -> int:
    if buffer_slots <= 2**8:
        return 1
    if buffer_slots <= 2**16:
        return 2
    if buffer_slots <= 2**32:
        return 4
    return 8


def canonical_yaml_key(path_value: Any) -> str:
    """Normalize absolute and repository-relative benchmark paths for joins."""
    path = Path(str(path_value))
    if not path.is_absolute():
        path = REPO_ROOT / path
    return str(path.resolve())


def periodic_intervals_overlap(
    first: tuple[int, int], second: tuple[int, int], mapping_period: int
) -> bool:
    """Return whether two closed lifetimes conflict under periodic repetition."""
    first_start, first_end = first
    second_start, second_end = second
    for shift in (-mapping_period, 0, mapping_period):
        if max(first_start, second_start + shift) <= min(
            first_end, second_end + shift
        ):
            return True
    return False


def greedy_periodic_coloring(
    intervals: dict[int, tuple[int, int]], mapping_period: int
) -> dict[int, int]:
    """Color the finite periodic conflict graph in write-time order."""
    colors: dict[int, int] = {}
    order = sorted(intervals, key=lambda job: (*intervals[job], job))
    for job in order:
        forbidden = {
            colors[other]
            for other in colors
            if periodic_intervals_overlap(
                intervals[job], intervals[other], mapping_period
            )
        }
        color = 0
        while color in forbidden:
            color += 1
        colors[job] = color
    return colors


def compute_sbp_memory(dag: DagModel) -> dict[str, Any]:
    """Compute static-buffer payload and index-table memory for one fgLET config."""
    H = dag.hyperperiod
    producer_names = sorted(name for name, outs in dag.succs.items() if outs)
    uses_by_producer: dict[str, dict[int, list[int]]] = {
        name: defaultdict(list) for name in producer_names
    }

    # Canonicalize every use in one reader hyperperiod to the corresponding
    # producer version in [0, N_p).  The adjusted use time may lie beyond H;
    # this is exactly the cross-hyperperiod lifetime that the periodic map must
    # preserve.
    for task_name, pred_names in dag.preds.items():
        if not pred_names:
            continue
        task = dag.tasks[task_name]
        jobs_per_hp = H // task.T
        release_offset = physical_release_offset(task, pred_names, H)
        for j in range(jobs_per_hp):
            logical_reads = [task.r(pred_name, j) for pred_name in pred_names]
            actual_read_time = task.s(j) + release_offset
            for pred_name, read_time in zip(pred_names, logical_reads):
                producer = dag.tasks[pred_name]
                selected_job = producer_job_at_or_before(producer, read_time)
                producer_jobs_per_hp = H // producer.T
                representative = selected_job % producer_jobs_per_hp
                period_shift = (
                    (representative - selected_job) // producer_jobs_per_hp
                )
                uses_by_producer[pred_name][representative].append(
                    actual_read_time + period_shift * H
                )

    buffer_by_producer: dict[str, int] = {}
    live_interval_count_by_producer: dict[str, int] = {}
    writer_table_bytes_by_producer: dict[str, int] = {}
    mapping_periods_by_producer: dict[str, int] = {}
    for pred_name in producer_names:
        producer = dag.tasks[pred_name]
        jobs_per_hp = H // producer.T
        base_intervals: dict[int, tuple[int, int]] = {}
        for producer_job, use_times in uses_by_producer[pred_name].items():
            last_use = max(use_times)
            start = producer.w(producer_job)
            end = last_use
            if end < start:
                raise ValueError(
                    f"Invalid lifetime for {pred_name}^{producer_job}: "
                    f"start={start}, end={end}"
                )
            base_intervals[producer_job] = (start, end)

        max_lifetime = max(
            (end - start for start, end in base_intervals.values()), default=0
        )
        mapping_hyperperiods = 1 + max_lifetime // H
        mapping_period = mapping_hyperperiods * H
        mapping_jobs = mapping_hyperperiods * jobs_per_hp
        periodic_intervals = {
            producer_job + period * jobs_per_hp: (
                start + period * H,
                end + period * H,
            )
            for period in range(mapping_hyperperiods)
            for producer_job, (start, end) in base_intervals.items()
        }
        colors = greedy_periodic_coloring(periodic_intervals, mapping_period)
        buffer_slots = max(colors.values(), default=0) + 1
        writer_table_bytes = mapping_jobs * index_byte_width(buffer_slots)
        buffer_by_producer[pred_name] = int(buffer_slots)
        live_interval_count_by_producer[pred_name] = len(periodic_intervals)
        writer_table_bytes_by_producer[pred_name] = int(writer_table_bytes)
        mapping_periods_by_producer[pred_name] = int(mapping_hyperperiods)

    producer_count = len(producer_names)
    payload_slots = int(sum(buffer_by_producer.values()))
    extra_payload_slots = int(payload_slots - producer_count)
    writer_slot_table_bytes = int(sum(writer_table_bytes_by_producer.values()))
    return {
        "producer_count": producer_count,
        "payload_slots": payload_slots,
        "extra_payload_slots": extra_payload_slots,
        "payload_slot_multiplier": (payload_slots / producer_count) if producer_count else 1.0,
        "max_payload_slots_per_producer": int(max(buffer_by_producer.values()) if buffer_by_producer else 1),
        "mean_payload_slots_per_producer": float(np.mean(list(buffer_by_producer.values())) if buffer_by_producer else 1.0),
        "writer_slot_table_bytes": writer_slot_table_bytes,
        "max_writer_slot_table_bytes": int(max(writer_table_bytes_by_producer.values()) if writer_table_bytes_by_producer else 0),
        "max_mapping_period_hyperperiods": int(max(mapping_periods_by_producer.values()) if mapping_periods_by_producer else 1),
        "mean_mapping_period_hyperperiods": float(np.mean(list(mapping_periods_by_producer.values())) if mapping_periods_by_producer else 1.0),
        "buffer_by_producer": json.dumps(buffer_by_producer, sort_keys=True),
        "writer_table_bytes_by_producer": json.dumps(writer_table_bytes_by_producer, sort_keys=True),
        "mapping_periods_by_producer": json.dumps(mapping_periods_by_producer, sort_keys=True),
        "live_interval_count_by_producer": json.dumps(live_interval_count_by_producer, sort_keys=True),
    }


def make_records(run_dir: Path) -> pd.DataFrame:
    debug_path = run_dir / "benchmark_debug_records.jsonl"
    results_path = run_dir / "benchmark_results.csv"
    if not debug_path.exists():
        raise FileNotFoundError(
            f"Cannot reconstruct the schedule without {debug_path}"
        )

    result_lookup: dict[str, dict[str, Any]] = {}
    if results_path.exists():
        results_df = pd.read_csv(results_path)
        for row in results_df.to_dict("records"):
            result_lookup[canonical_yaml_key(row["yaml_file"])] = row

    rows: list[dict[str, Any]] = []
    with debug_path.open("r") as f:
        for case_idx, line in enumerate(f):
            if not line.strip():
                continue
            debug_record = json.loads(line)
            yaml_file = str(debug_record["yaml_file"])
            yaml_path = REPO_ROOT / yaml_file
            result_row = result_lookup.get(canonical_yaml_key(yaml_file), {})
            n_tasks = int(debug_record.get("n_tasks") or result_row.get("n_tasks"))
            max_in_out = int(debug_record.get("max_in_out") or result_row.get("max_in_out"))

            for method in METHODS:
                record = debug_record.get(method["record"]) or {}
                assignments, status = iter_effective_assignments(record)
                if status not in VALID_TOP_STATUS or not assignments:
                    continue

                dag = load_dag_model(yaml_path)
                applied = 0
                for assignment in assignments:
                    if apply_assignment(dag, assignment):
                        applied += 1
                if applied == 0:
                    continue

                metrics = compute_sbp_memory(dag)
                rows.append(
                    {
                        "case_idx": case_idx,
                        "yaml_file": yaml_file,
                        "n_tasks": n_tasks,
                        "max_in_out": max_in_out,
                        "method": method["key"],
                        "method_label": method["label"],
                        "status": status,
                        "assignment_count": len(assignments),
                        "applied_assignment_count": applied,
                        "td_reduction_pct": result_row.get(method["dec_col"], np.nan),
                        **metrics,
                    }
                )
    return pd.DataFrame(rows)


def summarize(records: pd.DataFrame) -> pd.DataFrame:
    metrics = [
        "payload_slots",
        "extra_payload_slots",
        "payload_slot_multiplier",
        "max_payload_slots_per_producer",
        "writer_slot_table_bytes",
        "td_reduction_pct",
    ]
    return (
        records.groupby(["method", "method_label"], as_index=False)[metrics]
        .agg(["count", "mean", "median", "min", "max"])
        .reset_index()
    )


def method_order(records: pd.DataFrame) -> list[str]:
    present = set(records["method_label"].unique())
    return [method["label"] for method in METHODS if method["label"] in present]


def method_color(label: str) -> str:
    for method in METHODS:
        if method["label"] == label:
            return method["color"]
    return "#555555"


def grouped_bar(ax, records: pd.DataFrame, x_col: str, y_col: str, ylabel: str, title: str) -> None:
    labels = method_order(records)
    groups = sorted(records[x_col].dropna().unique())
    x = np.arange(len(groups), dtype=float)
    width = 0.78 / max(1, len(labels))
    for idx, label in enumerate(labels):
        subset = records[records["method_label"] == label]
        means = []
        errs = []
        for group in groups:
            values = subset.loc[subset[x_col] == group, y_col].dropna().astype(float)
            means.append(values.mean() if len(values) else np.nan)
            errs.append(values.std(ddof=1) / math.sqrt(len(values)) if len(values) > 1 else 0.0)
        positions = x - 0.39 + width / 2 + idx * width
        ax.bar(
            positions,
            means,
            width=width,
            color=method_color(label),
            edgecolor="black",
            linewidth=0.35,
            yerr=errs,
            capsize=1.5,
            label=label,
        )
    ax.set_xticks(x)
    ax.set_xticklabels([str(int(group)) for group in groups])
    ax.set_xlabel("Tasks" if x_col == "n_tasks" else "Max in/out degree")
    ax.set_ylabel(ylabel)
    ax.set_title(title, fontsize=10.5, pad=2.5)
    ax.grid(axis="y", color="#DDDDDD", linewidth=0.5)
    ax.set_axisbelow(True)


def tradeoff(ax, records: pd.DataFrame) -> None:
    labels = method_order(records)
    for label in labels:
        subset = records[records["method_label"] == label]
        ax.scatter(
            subset["payload_slot_multiplier"],
            subset["td_reduction_pct"],
            s=9,
            alpha=0.16,
            color=method_color(label),
            linewidths=0,
            zorder=1,
        )
    for label in labels:
        subset = records[records["method_label"] == label]
        mean_x = subset["payload_slot_multiplier"].mean()
        mean_y = subset["td_reduction_pct"].mean()
        ax.scatter([mean_x], [mean_y], s=104, marker="D", color="white", edgecolor="white", zorder=5)
        ax.scatter(
            [mean_x],
            [mean_y],
            s=64,
            marker="D",
            color=method_color(label),
            edgecolor="black",
            linewidth=0.65,
            label=label,
            zorder=6,
        )
    ax.set_xlabel("Avg. retained versions per producer")
    ax.set_ylabel("Sink TD reduction (%)")
    ax.set_title("(d) TD reduction vs. static-buffer memory", fontsize=10.5, pad=2.5)
    ax.grid(color="#DDDDDD", linewidth=0.5)
    ax.set_axisbelow(True)


def save_combined_plot(records: pd.DataFrame, out_dir: Path) -> None:
    plt.rcParams.update(
        {
            "font.size": 9,
            "axes.titlesize": 10.5,
            "axes.labelsize": 9.5,
            "xtick.labelsize": 8.5,
            "ytick.labelsize": 8.5,
            "legend.fontsize": 8.5,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
        }
    )
    fig, axes = plt.subplots(2, 2, figsize=(7.25, 5.15))
    grouped_bar(
        axes[0, 0],
        records,
        "max_in_out",
        "payload_slot_multiplier",
        "Avg. retained versions / producer",
        "(a) Static-buffer memory vs. degree",
    )
    grouped_bar(
        axes[0, 1],
        records,
        "n_tasks",
        "payload_slot_multiplier",
        "Avg. retained versions / producer",
        "(b) Static-buffer memory vs. tasks",
    )
    grouped_bar(
        axes[1, 0],
        records,
        "n_tasks",
        "writer_slot_table_bytes",
        "Writer slot-map bytes",
        "(c) Slot-map metadata",
    )
    tradeoff(axes[1, 1], records)

    handles, labels = axes[0, 0].get_legend_handles_labels()
    for ax in axes.ravel():
        legend = ax.get_legend()
        if legend is not None:
            legend.remove()
    if handles:
        fig.legend(
            handles,
            labels,
            loc="upper center",
            ncol=len(labels),
            frameon=False,
            bbox_to_anchor=(0.5, 0.997),
            columnspacing=1.15,
            handlelength=1.25,
            prop={"size": 12.5},
        )
    fig.tight_layout(rect=(0, 0, 1, 0.91), pad=0.62, w_pad=1.0, h_pad=0.95)
    for ext in ("pdf", "png"):
        fig.savefig(out_dir / f"fglet_sbp_memory_overhead_2x2.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def save_single_plots(records: pd.DataFrame, out_dir: Path) -> None:
    specs = [
        ("n_tasks", "extra_payload_slots", "Extra payload slots", "sbp_extra_payload_slots_vs_tasks"),
        ("max_in_out", "extra_payload_slots", "Extra payload slots", "sbp_extra_payload_slots_vs_degree"),
        ("n_tasks", "payload_slot_multiplier", "Avg. retained versions per producer", "sbp_retained_versions_vs_tasks"),
        ("max_in_out", "payload_slot_multiplier", "Avg. retained versions per producer", "sbp_retained_versions_vs_degree"),
        ("n_tasks", "writer_slot_table_bytes", "Writer slot-map bytes", "sbp_slot_map_bytes_vs_tasks"),
    ]
    for x_col, y_col, ylabel, stem in specs:
        fig, ax = plt.subplots(figsize=(4.8, 2.7))
        grouped_bar(ax, records, x_col, y_col, ylabel, "")
        handles, labels = ax.get_legend_handles_labels()
        if handles:
            ax.legend(handles, labels, loc="upper left", ncol=2, fontsize=7, frameon=False)
        fig.tight_layout(pad=0.4)
        for ext in ("pdf", "png"):
            fig.savefig(out_dir / f"fglet_{stem}.{ext}", dpi=300, bbox_inches="tight")
        plt.close(fig)

    fig, ax = plt.subplots(figsize=(4.8, 3.0))
    tradeoff(ax, records)
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        ax.legend(handles, labels, loc="best", fontsize=7, frameon=False)
    fig.tight_layout(pad=0.4)
    for ext in ("pdf", "png"):
        fig.savefig(out_dir / f"fglet_sbp_memory_td_tradeoff.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def save_ring_comparison(records: pd.DataFrame, run_dir: Path) -> None:
    ring_path = run_dir / "fglet_memory_overhead_records.csv"
    if not ring_path.exists():
        return
    ring = pd.read_csv(ring_path)
    ring_key_cols = ["yaml_file", "method_label"]
    merged = records.merge(
        ring[ring_key_cols + ["slot_multiplier"]],
        on=ring_key_cols,
        how="inner",
        suffixes=("_sbp", "_ring"),
    )
    if merged.empty:
        return

    summary_rows = []
    for label, group in merged.groupby("method_label"):
        summary_rows.append(
            {
                "method_label": label,
                "Static buffer": group["payload_slot_multiplier"].mean(),
                "Ring": group["slot_multiplier"].mean(),
            }
        )
    summary = pd.DataFrame(summary_rows)
    labels = method_order(records)
    x = np.arange(len(labels), dtype=float)
    width = 0.34
    fig, ax = plt.subplots(figsize=(5.2, 2.6))
    sbp_vals = [summary.loc[summary["method_label"] == label, "Static buffer"].iloc[0] for label in labels]
    ring_vals = [summary.loc[summary["method_label"] == label, "Ring"].iloc[0] for label in labels]
    ax.bar(x - width / 2, sbp_vals, width=width, label="Static buffer mapping", color="#009988", edgecolor="black", linewidth=0.35)
    ax.bar(x + width / 2, ring_vals, width=width, label="Ring buffer", color="#BBBBBB", edgecolor="black", linewidth=0.35)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=15, ha="right")
    ax.set_ylabel("Avg. retained versions per producer")
    ax.grid(axis="y", color="#DDDDDD", linewidth=0.5)
    ax.set_axisbelow(True)
    ax.legend(frameon=False, fontsize=8)
    fig.tight_layout(pad=0.4)
    for ext in ("pdf", "png"):
        fig.savefig(run_dir / f"fglet_sbp_vs_ring_memory.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run-dir",
        required=True,
        type=Path,
        help="Benchmark run directory containing benchmark_debug_records.jsonl.",
    )
    args = parser.parse_args()
    run_dir = args.run_dir.resolve()
    records = make_records(run_dir)
    if records.empty:
        raise SystemExit("No static-buffer memory records were reconstructed.")

    records_path = run_dir / "fglet_sbp_memory_overhead_records.csv"
    summary_path = run_dir / "fglet_sbp_memory_overhead_summary.csv"
    records.to_csv(records_path, index=False)
    summarize(records).to_csv(summary_path, index=False)
    save_single_plots(records, run_dir)
    save_combined_plot(records, run_dir)
    save_ring_comparison(records, run_dir)
    print(f"Wrote {records_path}")
    print(f"Wrote {summary_path}")
    print(f"Wrote {run_dir / 'fglet_sbp_memory_overhead_2x2.pdf'}")


if __name__ == "__main__":
    main()
