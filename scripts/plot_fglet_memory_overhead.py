#!/usr/bin/env python3
"""Compute and plot fgLET ring-buffer memory overhead from benchmark records.

The script reconstructs the optimized read-offset configuration recorded in
benchmark_debug_records.jsonl, then applies the producer-level ring-buffer
formula used in the paper:

    B_p = 1 + max_{(p,i),j} (lambda_p(a_i^j) - kappa_{p->i}(j)).

The reported memory unit is one producer output slot. Data sizes are benchmark
independent, so slot counts are the natural normalized overhead metric.
"""

from __future__ import annotations

import argparse
import json
import math
import os
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("MPLCONFIGDIR", str(REPO_ROOT / ".mplconfig"))
Path(os.environ["MPLCONFIGDIR"]).mkdir(parents=True, exist_ok=True)

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml


METHODS = [
    {
        "key": "MILP_perEdge_continuous",
        "record": "MILP_perEdge_continuous_record",
        "label": "1L-Edge",
        "color": "#0077BB",
        "dec_col": "decRate_MILP_perEdge_continuous",
    },
    {
        "key": "MILP_perEdgeJob_continuous",
        "record": "MILP_perEdgeJob_continuous_record",
        "label": "1L-EdgeJob",
        "color": "#33BBEE",
        "dec_col": "decRate_MILP_perEdgeJob_continuous",
    },
    {
        "key": "MILP_forkLayered_perEdge_continuous",
        "record": "MILP_forkLayered_perEdge_continuous_record",
        "label": "Layered-Edge",
        "color": "#009988",
        "dec_col": "decRate_MILP_forkLayered_perEdge_continuous",
    },
    {
        "key": "MILP_forkLayered_perEdgeJob_continuous",
        "record": "MILP_forkLayered_perEdgeJob_continuous_record",
        "label": "Layered-EdgeJob",
        "color": "#EE7733",
        "dec_col": "decRate_MILP_forkLayered_perEdgeJob_continuous",
    },
]

VALID_TOP_STATUS = {"optimal", "guarded-reverted"}
VALID_ROUND_STATUS = {"optimal"}


@dataclass
class Task:
    name: str
    T: int
    D: int
    phi: int
    pred_R: dict[str, tuple[int, dict[str, Any]]] = field(default_factory=dict)

    def s(self, j: int) -> int:
        return j * self.T + self.phi

    def w(self, j: int) -> int:
        return self.s(j) + self.D

    def get_R(self, pred_name: str, j: int) -> int:
        default_R, meta = self.pred_R.get(pred_name, (0, {}))
        job_mod_R = meta.get("job_mod_R")
        job_mod_n = meta.get("job_mod_n")
        if job_mod_R is not None:
            job_key = j % job_mod_n if job_mod_n else j
            if job_key in job_mod_R:
                return int(job_mod_R[job_key])
        return int(default_R)

    def r(self, pred_name: str, j: int) -> int:
        return self.s(j) + self.get_R(pred_name, j)

    def set_pred_R(
        self,
        pred_name: str,
        read_offset: int,
        *,
        job_key: int | None = None,
        job_mod_n: int | None = None,
    ) -> None:
        if job_key is None:
            self.pred_R[pred_name] = (int(read_offset), {})
            return

        default_R, meta = self.pred_R.get(pred_name, (0, {}))
        meta = dict(meta)
        job_mod_R = dict(meta.get("job_mod_R", {}))
        normalized_key = int(job_key) % int(job_mod_n) if job_mod_n else int(job_key)
        job_mod_R[normalized_key] = int(read_offset)
        meta["job_mod_R"] = job_mod_R
        if job_mod_n is not None:
            meta["job_mod_n"] = int(job_mod_n)
        self.pred_R[pred_name] = (int(default_R), meta)


@dataclass
class DagModel:
    tasks: dict[str, Task]
    preds: dict[str, list[str]]
    succs: dict[str, list[str]]
    hyperperiod: int


def _time_fraction(value: Any) -> Fraction:
    return Fraction(str(value)).limit_denominator(1_000_000)


def _time_scale(nodes: list[dict[str, Any]]) -> int:
    scale = 1
    for node in nodes:
        for key in ("period", "deadline", "phase"):
            if key in node:
                scale = math.lcm(scale, _time_fraction(node[key]).denominator)
    return scale


def _scaled_time(value: Any, scale: int) -> int:
    scaled = _time_fraction(value) * scale
    if scaled.denominator != 1:
        raise ValueError(f"Cannot represent YAML time value {value!r} at scale {scale}")
    return int(scaled)


def load_dag_model(yaml_file: Path) -> DagModel:
    with yaml_file.open("r") as f:
        data = yaml.safe_load(f)

    scale = _time_scale(data["nodes"])
    tasks: dict[str, Task] = {}
    preds: dict[str, list[str]] = {}
    succs: dict[str, list[str]] = {}

    for node in data["nodes"]:
        name = f"t_{int(node['id'])}"
        T = _scaled_time(node["period"], scale)
        D = _scaled_time(node.get("deadline", node["period"]), scale)
        phi = _scaled_time(node.get("phase", 0), scale)
        tasks[name] = Task(name=name, T=T, D=D, phi=phi)
        preds[name] = []
        succs[name] = []

    for link in data["links"]:
        pred = f"t_{int(link['source'])}"
        target = f"t_{int(link['target'])}"
        preds[target].append(pred)
        succs[pred].append(target)
        tasks[target].set_pred_R(pred, 0)

    H = 1
    for task in tasks.values():
        H = math.lcm(H, task.T)
    return DagModel(tasks=tasks, preds=preds, succs=succs, hyperperiod=H)


def apply_assignment(dag: DagModel, assignment: dict[str, Any]) -> bool:
    edge = assignment.get("edge")
    if not edge or "->" not in edge:
        return False
    pred_name, task_name = edge.split("->", 1)
    if task_name not in dag.tasks:
        return False
    read_offset = int(assignment.get("read_offset", 0))
    target = dag.tasks[task_name]
    job_mod_n = assignment.get("job_mod_n")
    job_keys = assignment.get("job_keys") or []
    job_read_offsets = assignment.get("job_read_offsets") or {}

    if job_mod_n is not None and job_keys:
        for job_key in job_keys:
            completed_offset = job_read_offsets.get(
                str(job_key),
                job_read_offsets.get(job_key, read_offset),
            )
            target.set_pred_R(
                pred_name,
                int(completed_offset),
                job_key=int(job_key),
                job_mod_n=int(job_mod_n),
            )
    elif job_mod_n is not None and assignment.get("job_key") is not None:
        target.set_pred_R(
            pred_name,
            read_offset,
            job_key=int(assignment["job_key"]),
            job_mod_n=int(job_mod_n),
        )
    else:
        target.set_pred_R(pred_name, read_offset)
    return True


def iter_effective_assignments(record: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    status = record.get("status", "missing")
    if status not in VALID_TOP_STATUS:
        return [], status

    assignments: list[dict[str, Any]] = []
    if "round_records" in record or "source_round_record" in record:
        for round_record in record.get("round_records") or []:
            if round_record.get("status") in VALID_ROUND_STATUS:
                assignments.extend(round_record.get("assignments") or [])
        source_round = record.get("source_round_record")
        if isinstance(source_round, dict) and source_round.get("status") in VALID_ROUND_STATUS:
            assignments.extend(source_round.get("assignments") or [])
    else:
        assignments.extend(record.get("assignments") or [])
    return assignments, status


def producer_job_at_or_before(task: Task, time: int) -> int:
    return (int(time) - task.phi - task.D) // task.T


def physical_release_offset(task: Task, pred_names: list[str], hyperperiod: int) -> int:
    """Use one nonnegative release offset for all jobs of a task."""
    return max(
        0,
        max(
            (task.get_R(pred, j)
             for j in range(hyperperiod // task.T) for pred in pred_names),
            default=0,
        ),
    )


def compute_buffer_slots(dag: DagModel) -> dict[str, Any]:
    producer_names = sorted(name for name, outs in dag.succs.items() if outs)
    buffer_by_producer = {name: 1 for name in producer_names}

    offset_values: list[int] = []
    for task_name, pred_names in dag.preds.items():
        if not pred_names:
            continue
        task = dag.tasks[task_name]
        job_count = dag.hyperperiod // task.T
        release_offset = physical_release_offset(task, pred_names, dag.hyperperiod)
        for j in range(job_count):
            logical_reads = [task.r(pred_name, j) for pred_name in pred_names]
            actual_read_time = task.s(j) + release_offset
            for pred_name, read_time in zip(pred_names, logical_reads):
                producer = dag.tasks[pred_name]
                required_job = producer_job_at_or_before(producer, read_time)
                newest_job = producer_job_at_or_before(producer, actual_read_time)
                overwrite_distance = newest_job - required_job
                if overwrite_distance < 0:
                    raise ValueError(
                        f"Negative overwrite distance on {pred_name}->{task_name} job {j}: "
                        f"lambda={newest_job}, kappa={required_job}"
                    )
                buffer_by_producer[pred_name] = max(
                    buffer_by_producer[pred_name],
                    1 + overwrite_distance,
                )
                offset_values.append(task.get_R(pred_name, j))

    producer_count = len(producer_names)
    total_slots = int(sum(buffer_by_producer.values()))
    extra_slots = int(total_slots - producer_count)
    extra_slots_per_producer = (extra_slots / producer_count) if producer_count else 0.0
    return {
        "producer_count": producer_count,
        "total_slots": total_slots,
        "extra_slots": extra_slots,
        "extra_slots_per_producer": extra_slots_per_producer,
        "slot_multiplier": (total_slots / producer_count) if producer_count else 1.0,
        "max_buffer_slots": int(max(buffer_by_producer.values()) if buffer_by_producer else 1),
        "mean_buffer_slots": float(np.mean(list(buffer_by_producer.values())) if buffer_by_producer else 1.0),
        "negative_offset_count": int(sum(1 for value in offset_values if value < 0)),
        "positive_offset_count": int(sum(1 for value in offset_values if value > 0)),
        "zero_offset_count": int(sum(1 for value in offset_values if value == 0)),
        "min_read_offset": int(min(offset_values) if offset_values else 0),
        "max_read_offset": int(max(offset_values) if offset_values else 0),
        "buffer_by_producer": json.dumps(buffer_by_producer, sort_keys=True),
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
            result_lookup[str(row["yaml_file"])] = row

    rows: list[dict[str, Any]] = []
    with debug_path.open("r") as f:
        for case_idx, line in enumerate(f):
            if not line.strip():
                continue
            debug_record = json.loads(line)
            yaml_file = str(debug_record["yaml_file"])
            yaml_path = REPO_ROOT / yaml_file
            result_row = result_lookup.get(yaml_file, {})
            n_tasks = int(debug_record.get("n_tasks") or result_row.get("n_tasks"))
            max_in_out = int(debug_record.get("max_in_out") or result_row.get("max_in_out"))

            for method in METHODS:
                record = debug_record.get(method["record"]) or {}
                assignments, status = iter_effective_assignments(record)
                if not assignments:
                    continue

                dag = load_dag_model(yaml_path)
                applied = 0
                for assignment in assignments:
                    if apply_assignment(dag, assignment):
                        applied += 1
                if applied == 0:
                    continue

                metrics = compute_buffer_slots(dag)
                dec_col = method["dec_col"]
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
                        "td_reduction_pct": result_row.get(dec_col, np.nan),
                        **metrics,
                    }
                )
    return pd.DataFrame(rows)


def summarize(records: pd.DataFrame) -> pd.DataFrame:
    if records.empty:
        return records
    group_cols = ["method", "method_label"]
    metrics = [
        "total_slots",
        "extra_slots",
        "extra_slots_per_producer",
        "slot_multiplier",
        "max_buffer_slots",
        "mean_buffer_slots",
        "td_reduction_pct",
    ]
    return (
        records.groupby(group_cols, as_index=False)[metrics]
        .agg(["count", "mean", "median", "min", "max"])
        .reset_index()
    )


def _method_order(records: pd.DataFrame) -> list[str]:
    present = set(records["method_label"].unique())
    return [method["label"] for method in METHODS if method["label"] in present]


def _method_color(label: str) -> str:
    for method in METHODS:
        if method["label"] == label:
            return method["color"]
    return "#555555"


def plot_grouped_bars(
    ax: plt.Axes,
    records: pd.DataFrame,
    *,
    x_col: str,
    y_col: str,
    ylabel: str,
    title: str,
) -> None:
    labels = _method_order(records)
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
            color=_method_color(label),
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
    ax.set_title(title, fontsize=9)
    ax.grid(axis="y", color="#DDDDDD", linewidth=0.5)
    ax.set_axisbelow(True)


def plot_tradeoff(ax: plt.Axes, records: pd.DataFrame) -> None:
    labels = _method_order(records)
    for label in labels:
        subset = records[records["method_label"] == label]
        ax.scatter(
            subset["slot_multiplier"],
            subset["td_reduction_pct"],
            s=9,
            alpha=0.16,
            color=_method_color(label),
            linewidths=0,
            zorder=1,
        )
    for label in labels:
        subset = records[records["method_label"] == label]
        mean_x = subset["slot_multiplier"].mean()
        mean_y = subset["td_reduction_pct"].mean()
        ax.scatter(
            [mean_x],
            [mean_y],
            s=104,
            marker="D",
            color="white",
            edgecolor="white",
            linewidth=1.2,
            zorder=5,
        )
        ax.scatter(
            [mean_x],
            [mean_y],
            s=64,
            marker="D",
            color=_method_color(label),
            edgecolor="black",
            linewidth=0.65,
            label=label,
            zorder=6,
        )
    ax.set_xlabel("Avg. retained versions per producer")
    ax.set_ylabel("Sink TD reduction (%)")
    ax.set_title("(d) TD reduction vs. memory", fontsize=9)
    ax.grid(color="#DDDDDD", linewidth=0.5)
    ax.set_axisbelow(True)


def save_single_plots(records: pd.DataFrame, out_dir: Path) -> None:
    single_specs = [
        ("n_tasks", "extra_slots", "Total extra buffer slots", "memory_extra_slots_vs_tasks"),
        ("max_in_out", "extra_slots", "Total extra buffer slots", "memory_extra_slots_vs_degree"),
        ("n_tasks", "slot_multiplier", "Avg. retained versions per producer", "memory_slot_multiplier_vs_tasks"),
        ("max_in_out", "slot_multiplier", "Avg. retained versions per producer", "memory_slot_multiplier_vs_degree"),
    ]
    for x_col, y_col, ylabel, stem in single_specs:
        fig, ax = plt.subplots(figsize=(4.8, 2.7))
        plot_grouped_bars(ax, records, x_col=x_col, y_col=y_col, ylabel=ylabel, title="")
        handles, labels = ax.get_legend_handles_labels()
        if handles:
            ax.legend(handles, labels, loc="upper left", ncol=2, fontsize=7, frameon=False)
        fig.tight_layout(pad=0.4)
        for ext in ("pdf", "png"):
            fig.savefig(out_dir / f"fglet_{stem}.{ext}", dpi=300, bbox_inches="tight")
        plt.close(fig)

    fig, ax = plt.subplots(figsize=(4.8, 3.0))
    plot_tradeoff(ax, records)
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        ax.legend(handles, labels, loc="best", fontsize=7, frameon=False)
    fig.tight_layout(pad=0.4)
    for ext in ("pdf", "png"):
        fig.savefig(out_dir / f"fglet_memory_td_tradeoff.{ext}", dpi=300, bbox_inches="tight")
    plt.close(fig)


def save_combined_plot(records: pd.DataFrame, out_dir: Path) -> None:
    plt.rcParams.update(
        {
            "font.size": 8,
            "axes.titlesize": 9,
            "axes.labelsize": 8,
            "xtick.labelsize": 7,
            "ytick.labelsize": 7,
            "legend.fontsize": 7,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
        }
    )
    fig, axes = plt.subplots(2, 2, figsize=(7.1, 4.7))
    plot_grouped_bars(
        axes[0, 0],
        records,
        x_col="max_in_out",
        y_col="extra_slots",
        ylabel="Total extra buffer slots",
        title="(a) Memory vs. degree",
    )
    plot_grouped_bars(
        axes[0, 1],
        records,
        x_col="n_tasks",
        y_col="extra_slots",
        ylabel="Total extra buffer slots",
        title="(b) Memory vs. tasks",
    )
    plot_grouped_bars(
        axes[1, 0],
        records,
        x_col="n_tasks",
        y_col="slot_multiplier",
        ylabel="Avg. retained versions per producer",
        title="(c) Normalized memory",
    )
    plot_tradeoff(axes[1, 1], records)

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
            bbox_to_anchor=(0.5, 0.995),
            columnspacing=1.4,
            handlelength=1.4,
        )
    fig.tight_layout(rect=(0, 0, 1, 0.91), pad=0.55, w_pad=0.9, h_pad=0.9)
    for ext in ("pdf", "png"):
        fig.savefig(out_dir / f"fglet_memory_overhead_2x2.{ext}", dpi=300, bbox_inches="tight")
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
        raise SystemExit("No memory records were reconstructed.")

    records_path = run_dir / "fglet_memory_overhead_records.csv"
    summary_path = run_dir / "fglet_memory_overhead_summary.csv"
    records.to_csv(records_path, index=False)
    summarize(records).to_csv(summary_path, index=False)
    save_single_plots(records, run_dir)
    save_combined_plot(records, run_dir)

    print(f"Wrote {records_path}")
    print(f"Wrote {summary_path}")
    print(f"Wrote {run_dir / 'fglet_memory_overhead_2x2.pdf'}")


if __name__ == "__main__":
    main()
