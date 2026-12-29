#!/usr/bin/env python3
"""Plot completed pairs from the JSA P0-2 ablation while it is running."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import time
from datetime import datetime
from pathlib import Path

os.environ.setdefault(
    "MPLCONFIGDIR", str(Path(__file__).resolve().parents[1] / ".mplconfig")
)

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


GLOBAL = "Candidate-Global-EdgeJob"
LAYERED = "Candidate-Layered-EdgeJob"


def _atomic_save_figure(fig, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.stem}.{os.getpid()}{path.suffix}")
    fig.savefig(temporary, bbox_inches="tight")
    os.replace(temporary, path)


def _read_records(run_dir: Path) -> list[dict]:
    records = []
    for path in sorted((run_dir / "records").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if record.get("complete") is True:
            records.append(record)
    return records


def _input_path(record: dict) -> str:
    path = record.get("relative_yaml") or record.get("yaml_file")
    if not path:
        raise ValueError("A completed record has no input path")
    return str(path)


def _pairs(records: list[dict]) -> list[dict]:
    grouped = {}
    for record in records:
        grouped.setdefault(_input_path(record), {})[record.get("method")] = record
    pairs = []
    for methods in grouped.values():
        if GLOBAL not in methods or LAYERED not in methods:
            continue
        global_record = methods[GLOBAL]
        layered_record = methods[LAYERED]
        if not global_record.get("valid") or not layered_record.get("valid"):
            continue
        if global_record.get("max_td") is None or layered_record.get("max_td") is None:
            continue
        pairs.append({
            "case_index": global_record.get("case_index"),
            "configuration": global_record.get("configuration"),
            "default_td": float(global_record.get("default_max_td") or 0),
            "global_td": float(global_record["max_td"]),
            "layered_td": float(layered_record["max_td"]),
            "global_runtime": float(global_record.get("wall_time_sec") or 0),
            "layered_runtime": float(layered_record.get("wall_time_sec") or 0),
            "global_optimal": bool(global_record.get("solver_certified_optimal")),
            "global_status": global_record.get("status"),
            "layered_status": layered_record.get("status"),
        })
    return sorted(pairs, key=lambda row: row["case_index"] or 0)


def _write_summary(run_dir: Path, records: list[dict], pairs: list[dict]) -> None:
    optimal_pairs = [pair for pair in pairs if pair["global_optimal"]]
    gaps = [pair["layered_td"] - pair["global_td"] for pair in optimal_pairs]
    summary = {
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "completed_records": len(records),
        "valid_pairs": len(pairs),
        "global_certified_optimal_pairs": len(optimal_pairs),
        "mean_certified_td_gap": sum(gaps) / len(gaps) if gaps else None,
        "max_certified_td_gap": max(gaps) if gaps else None,
        "interpretation_ready": len(optimal_pairs) >= 10,
    }
    path = run_dir / "p0_2_plot_summary.json"
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    temporary.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _draw_gap_ecdf(ax, certified: list[dict]) -> bool:
    absolute_gaps = sorted(
        pair["layered_td"] - pair["global_td"] for pair in certified
    )
    normalized_gaps = sorted(
        100.0 * (pair["layered_td"] - pair["global_td"]) / pair["default_td"]
        for pair in certified
        if pair["default_td"] > 0
    )
    if not normalized_gaps:
        return False

    unique = []
    cumulative = []
    for value in normalized_gaps:
        if not unique or not math.isclose(value, unique[-1]):
            unique.append(value)
            cumulative.append(0)
        cumulative[-1] += 1
    running = 0
    fractions = []
    for count in cumulative:
        running += count
        fractions.append(running / len(normalized_gaps))
    span = max(unique[-1] - unique[0], 1.0)
    lower = unique[0] - 0.05 * span
    upper = unique[-1] + 0.05 * span
    ax.step(
        [lower, *unique, upper],
        [0.0, *fractions, 1.0],
        where="post",
        color="#4c78a8",
        linewidth=2,
    )
    ax.scatter(unique, fractions, color="#4c78a8", s=24, zorder=3)
    ax.set_xlim(lower, upper)
    ax.set_ylim(0, 1.03)
    ax.set_xlabel("TD loss relative to default LET (%)")
    ax.set_ylabel("Fraction of certified DAGs")
    ax.grid(alpha=0.2)

    exact = sum(math.isclose(gap, 0.0) for gap in absolute_gaps)
    exact_fraction = exact / len(absolute_gaps)
    ax.axhline(exact_fraction, color="#777777", linewidth=0.8, linestyle=":")
    ax.annotate(
        f"{exact}/{len(absolute_gaps)} ({100 * exact_fraction:.1f}%) exact",
        xy=(0, exact_fraction),
        xytext=(0.23, 0.78),
        textcoords="axes fraction",
        arrowprops={"arrowstyle": "->", "color": "#555555", "linewidth": 0.8},
        fontsize=8,
    )
    ax.annotate(
        f"maximum: {max(normalized_gaps):.1f}%",
        xy=(max(normalized_gaps), 1.0),
        xytext=(0.56, 0.84),
        textcoords="axes fraction",
        arrowprops={"arrowstyle": "->", "color": "#555555", "linewidth": 0.8},
        fontsize=8,
    )
    return True


def _plot_gap_distribution(
    run_dir: Path, pairs: list[dict], total_dags: int, snapshot: bool
) -> None:
    certified = [pair for pair in pairs if pair["global_optimal"]]
    if not certified:
        return

    fig, ax = plt.subplots(figsize=(4.7, 3.35))
    if not _draw_gap_ecdf(ax, certified):
        plt.close(fig)
        return

    ax.set_title(
        f"Layered gap to certified global optima "
        f"({len(certified)} of {total_dags} DAGs)",
        fontsize=10,
    )
    fig.tight_layout()
    stem = run_dir / "p0_2_optimality_gap_ecdf_latest"
    _atomic_save_figure(fig, stem.with_suffix(".pdf"))
    _atomic_save_figure(fig, stem.with_suffix(".png"))
    if snapshot:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        snapshot_stem = run_dir / "plots" / f"p0_2_optimality_gap_ecdf_{stamp}"
        _atomic_save_figure(fig, snapshot_stem.with_suffix(".pdf"))
        _atomic_save_figure(fig, snapshot_stem.with_suffix(".png"))
    plt.close(fig)


def make_plot(run_dir: Path, snapshot: bool = False) -> bool:
    records = _read_records(run_dir)
    pairs = _pairs(records)
    total_dags = len({_input_path(record) for record in records})
    _write_summary(run_dir, records, pairs)
    if not pairs:
        return False

    certified = [pair for pair in pairs if pair["global_optimal"]]
    if not certified:
        return False

    fig, axes = plt.subplots(1, 2, figsize=(8.2, 3.35))
    ax = axes[0]
    _draw_gap_ecdf(ax, certified)
    ax.set_title("Layered gap to certified global optima")

    ax = axes[1]
    global_runtime = [max(pair["global_runtime"], 1e-3) for pair in certified]
    layered_runtime = [max(pair["layered_runtime"], 1e-3) for pair in certified]
    boxes = ax.boxplot(
        [global_runtime, layered_runtime], tick_labels=["Global", "Layered"],
        patch_artist=True, showfliers=False,
    )
    for patch, color in zip(boxes["boxes"], ("#4c78a8", "#f28e2b")):
        patch.set_facecolor(color)
        patch.set_alpha(0.72)
    ax.scatter([1] * len(global_runtime), global_runtime, s=13, alpha=0.55, color="#244c6a")
    ax.scatter([2] * len(layered_runtime), layered_runtime, s=13, alpha=0.55, color="#9c5410")
    ax.set_yscale("log")
    ax.set_ylabel("Wall time (s, log scale)")
    ax.set_title("Runtime under the 1000-s budget")
    ax.grid(axis="y", alpha=0.2)

    fig.suptitle(
        f"P0-2: {len(certified)} DAGs with certified global optima",
        fontsize=10,
    )
    fig.tight_layout()
    stem = run_dir / "p0_2_gap_runtime_prelim_latest"
    _atomic_save_figure(fig, stem.with_suffix(".pdf"))
    _atomic_save_figure(fig, stem.with_suffix(".png"))
    if snapshot:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        snapshot_stem = run_dir / "plots" / f"p0_2_gap_runtime_prelim_{stamp}"
        _atomic_save_figure(fig, snapshot_stem.with_suffix(".pdf"))
        _atomic_save_figure(fig, snapshot_stem.with_suffix(".png"))
    plt.close(fig)
    _plot_gap_distribution(run_dir, pairs, total_dags, snapshot)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--interval-sec", type=int, default=3600)
    parser.add_argument("--snapshot", action="store_true")
    args = parser.parse_args()
    run_dir = args.run_dir.resolve()
    while True:
        made = make_plot(run_dir, snapshot=args.snapshot or args.watch)
        print(f"[{datetime.now().astimezone().isoformat(timespec='seconds')}] "
              f"plot={'updated' if made else 'waiting-for-pairs'}", flush=True)
        if not args.watch:
            return 0
        time.sleep(args.interval_sec)


if __name__ == "__main__":
    raise SystemExit(main())
