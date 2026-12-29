#!/usr/bin/env python3
"""Run measured fLET-localTD/globalTD experiments with durable checkpoints.

The runner stores one checkpoint after every completed method, supports resume,
and periodically plots only completed real-fLET records. No inferred fLET
values are produced by this script.
"""

from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from datetime import datetime
import json
import hashlib
import math
import multiprocessing
import os
from pathlib import Path
import shlex
import shutil
import sys
import threading
import time
import traceback
from typing import Any

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import FgLET
from scripts.numbered_inputs import sampling_files
from scripts.make_paper_eval_figures import (
    generate_combined_eval_results_real_flet,
    generate_configuration_grid_4x4_real_flet,
)


FLET_METHODS = ("fLET_localTD", "fLET_globalTD")
RESULTS_NAME = "benchmark_results.csv"
DEBUG_NAME = "benchmark_debug_records.jsonl"
PROGRESS_NAME = "progress_real_flet_1000s.json"
CONFIG_NAME = "run_config.json"
PLOT_INPUT_NAME = "plot_input_completed_pairs_real_flet_1000s.csv"
LATEST_TD_FIGURE_STEM = "eval_real_flet_1000s_td_4x4_latest"
LATEST_RUNTIME_FIGURE_STEM = "eval_real_flet_1000s_runtime_4x4_latest"
LATEST_PAPER_FIGURE_STEM = "eval_results_2x2_real_flet_1000s_latest"


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_write_dataframe(path: Path, dataframe: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    dataframe.to_csv(temporary, index=False)
    os.replace(temporary, path)


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(
        FgLET._json_safe_debug_record(record),
        ensure_ascii=False,
    )
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if _is_missing(value):
        return False
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return bool(value)


def _yaml_key(path: Any) -> str:
    candidate = Path(str(path))
    if "benchmarks" in candidate.parts:
        benchmark_index = candidate.parts.index("benchmarks")
        return Path(*candidate.parts[benchmark_index:]).as_posix()
    if not candidate.is_absolute():
        candidate = REPO_ROOT / candidate
    return str(candidate.resolve())


def _merge_method_summary(
    target: dict[str, Any],
    source: dict[str, Any],
    method: str,
) -> None:
    allowed_markers = (
        ("fLET_localTD",)
        if method == "fLET_localTD"
        else ("fLET_globalTD", "fLET_sysTD")
    )
    for key, value in source.items():
        if _is_missing(value):
            continue
        if "fLET" in key and not any(marker in key for marker in allowed_markers):
            continue
        target[key] = value


def _check_flet_executables() -> None:
    missing = []
    if FgLET._find_flet_dart_executable() is None:
        missing.append("RunFLETDART.run (fLET_localTD)")
    if FgLET._find_flet_global_td_executable() is None:
        missing.append("RunFLETGlobalTD.run (fLET_globalTD)")
    if not missing:
        return
    missing_text = ", ".join(missing)
    raise SystemExit(
        "Missing executable(s): "
        f"{missing_text}.\n"
        "Follow baselines/README.md or set FLET_DART_BIN and FLET_GLOBAL_TD_BIN."
    )


def _parse_folder_shape(folder_name: str) -> tuple[int, int]:
    parts = folder_name.split("-")
    return int(parts[0].split("_")[1]), int(parts[2].split("_")[1])


def _discover_cases(
    base_dir: Path,
    benchmark_percent: float,
    max_dags_per_folder: int | None,
    max_total_dags: int | None,
) -> list[dict[str, Any]]:
    base_dir = base_dir.resolve()
    if base_dir.is_file() and base_dir.suffix in {".yaml", ".yml"}:
        n_tasks, max_in_out = FgLET._dag_size_summary_from_yaml(str(base_dir))
        return [
            {
                "yaml_file": str(base_dir),
                "n_tasks": n_tasks,
                "max_in_out": max_in_out,
            }
        ]

    groups: list[list[dict[str, Any]]] = []
    for folder in sorted(base_dir.iterdir()):
        if not folder.is_dir():
            continue
        try:
            n_tasks, max_in_out = _parse_folder_shape(folder.name)
        except (IndexError, ValueError):
            continue
        paths = sampling_files(folder)
        selected, _ = FgLET._select_benchmark_files(
            list(paths),
            benchmark_percent=benchmark_percent,
            max_dags_per_folder=max_dags_per_folder,
        )
        groups.append(
            [
                {
                    "yaml_file": str(paths[filename]),
                    "n_tasks": n_tasks,
                    "max_in_out": max_in_out,
                }
                for filename in selected
            ]
        )

    # Round-robin traversal gives early checkpoints coverage across all 16 cells.
    cases: list[dict[str, Any]] = []
    for sample_index in range(max((len(group) for group in groups), default=0)):
        for group in groups:
            if sample_index < len(group):
                cases.append(group[sample_index])
                if max_total_dags is not None and len(cases) >= max_total_dags:
                    return cases
    return cases


def _load_checkpoint(results_path: Path) -> dict[str, dict[str, Any]]:
    if not results_path.exists() or results_path.stat().st_size == 0:
        return {}
    try:
        dataframe = pd.read_csv(results_path)
    except pd.errors.EmptyDataError:
        return {}
    records: dict[str, dict[str, Any]] = {}
    for row in dataframe.to_dict(orient="records"):
        yaml_file = row.get("yaml_file")
        if _is_missing(yaml_file):
            continue
        records[_yaml_key(yaml_file)] = row
    return records


def _records_dataframe(records: dict[str, dict[str, Any]]) -> pd.DataFrame:
    dataframe = pd.DataFrame(records.values())
    sort_columns = [
        column
        for column in ("n_tasks", "max_in_out", "yaml_file")
        if column in dataframe.columns
    ]
    if sort_columns and not dataframe.empty:
        dataframe = dataframe.sort_values(sort_columns).reset_index(drop=True)
    return dataframe


def _completed_count(
    records: dict[str, dict[str, Any]],
    method: str,
) -> int:
    column = f"completed_{method}"
    return sum(_as_bool(record.get(column)) for record in records.values())


def _write_progress(
    progress_path: Path,
    records: dict[str, dict[str, Any]],
    total_cases: int,
    timeout_sec: int,
    state: str,
    workers: int = 1,
) -> None:
    local_count = _completed_count(records, "fLET_localTD")
    global_count = _completed_count(records, "fLET_globalTD")
    paired_count = sum(
        _as_bool(record.get("completed_fLET_localTD"))
        and _as_bool(record.get("completed_fLET_globalTD"))
        for record in records.values()
    )
    completed_methods = local_count + global_count
    total_methods = total_cases * len(FLET_METHODS)
    progress = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "state": state,
        "total_cases": total_cases,
        "total_method_runs": total_methods,
        "completed_method_runs": completed_methods,
        "remaining_method_runs": max(0, total_methods - completed_methods),
        "completed_fLET_localTD": local_count,
        "completed_fLET_globalTD": global_count,
        "completed_pairs": paired_count,
        "timeout_sec_per_method": timeout_sec,
        "parallel_workers": workers,
        "worst_case_remaining_hours": (
            math.ceil(max(0, total_methods - completed_methods) / workers)
            * timeout_sec
            / 3600
        ),
    }
    _atomic_write_text(
        progress_path,
        json.dumps(progress, ensure_ascii=False, indent=2) + "\n",
    )


def _write_checkpoint(
    results_path: Path,
    progress_path: Path,
    records: dict[str, dict[str, Any]],
    total_cases: int,
    timeout_sec: int,
    state: str,
    workers: int = 1,
) -> None:
    _atomic_write_dataframe(results_path, _records_dataframe(records))
    _write_progress(
        progress_path,
        records,
        total_cases=total_cases,
        timeout_sec=timeout_sec,
        state=state,
        workers=workers,
    )


def _real_flet_columns(columns: list[str]) -> list[str]:
    markers = ("fLET_localTD", "fLET_globalTD", "fLET_sysTD")
    return [column for column in columns if any(marker in column for marker in markers)]


def _build_plot_input(
    real_results_path: Path,
    plot_input_path: Path,
    reference_csv: Path | None,
) -> int:
    if not real_results_path.exists():
        return 0
    try:
        real_df = pd.read_csv(real_results_path)
    except pd.errors.EmptyDataError:
        return 0
    required = ("completed_fLET_localTD", "completed_fLET_globalTD")
    if any(column not in real_df.columns for column in required):
        return 0
    paired = real_df[
        real_df["completed_fLET_localTD"].map(_as_bool)
        & real_df["completed_fLET_globalTD"].map(_as_bool)
    ].copy()
    if paired.empty:
        return 0

    if reference_csv is None or not reference_csv.exists():
        combined = paired
    else:
        reference = pd.read_csv(reference_csv)
        reference["_yaml_key"] = reference["yaml_file"].map(_yaml_key)
        reference = reference.drop_duplicates("_yaml_key", keep="last")
        reference_by_key = reference.set_index("_yaml_key")
        rows: list[dict[str, Any]] = []
        flet_columns = _real_flet_columns(list(reference.columns))
        for real_row in paired.to_dict(orient="records"):
            key = _yaml_key(real_row["yaml_file"])
            if key not in reference_by_key.index:
                base: dict[str, Any] = {}
            else:
                reference_row = reference_by_key.loc[key]
                if isinstance(reference_row, pd.DataFrame):
                    reference_row = reference_row.iloc[-1]
                base = reference_row.to_dict()
            for column in flet_columns:
                base[column] = math.nan
            for column, value in real_row.items():
                if (
                    column in {"yaml_file", "n_tasks", "max_in_out", "orig_maxTD"}
                    or column.startswith("completed_")
                    or column in _real_flet_columns([column])
                ):
                    base[column] = value
            rows.append(base)
        combined = pd.DataFrame(rows)

    _atomic_write_dataframe(plot_input_path, combined)
    return len(combined)


def _atomic_copy(source: Path, destination: Path) -> None:
    temporary = destination.with_name(f".{destination.name}.tmp")
    shutil.copy2(source, temporary)
    os.replace(temporary, destination)


def _generate_plot_snapshot(
    output_dir: Path,
    real_results_path: Path,
    plot_input_path: Path,
    reference_csv: Path | None,
    reason: str,
    plot_lock: threading.Lock,
) -> bool:
    if not plot_lock.acquire(blocking=False):
        print("Plot generation is already running; skip this snapshot.")
        return False
    try:
        paired_count = _build_plot_input(
            real_results_path,
            plot_input_path,
            reference_csv,
        )
        if paired_count == 0:
            print("No completed localTD/globalTD pair yet; skip figure generation.")
            return False

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        snapshot_dir = output_dir / "real_flet_hourly_plots" / f"{reason}_{timestamp}"
        output_name_prefix = "eval_real_flet_1000s"
        generated = generate_configuration_grid_4x4_real_flet(
            plot_input_path,
            snapshot_dir,
            output_name_prefix=output_name_prefix,
        )
        paper_output_name = "eval_results_2x2_real_flet_1000s"
        generated.extend(
            generate_combined_eval_results_real_flet(
                plot_input_path,
                snapshot_dir,
                output_name=paper_output_name,
            )
        )
        generated = list(dict.fromkeys(generated))
        latest_figures = (
            (
                f"{output_name_prefix}_td_4x4",
                LATEST_TD_FIGURE_STEM,
            ),
            (
                f"{output_name_prefix}_runtime_4x4",
                LATEST_RUNTIME_FIGURE_STEM,
            ),
            (
                paper_output_name,
                LATEST_PAPER_FIGURE_STEM,
            ),
        )
        for source_stem, destination_stem in latest_figures:
            for suffix in (".pdf", ".png"):
                source = snapshot_dir / f"{source_stem}{suffix}"
                destination = output_dir / f"{destination_stem}{suffix}"
                _atomic_copy(source, destination)
        manifest = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "reason": reason,
            "completed_pairs": paired_count,
            "plot_input_csv": str(plot_input_path),
            "snapshot_dir": str(snapshot_dir),
            "generated_files": generated,
            "flet_data_mode": "real-measured-no-imputation",
        }
        _atomic_write_text(
            output_dir / "latest_real_flet_plot_manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        )
        print(
            f"Generated real-fLET snapshot from {paired_count} paired DAGs: "
            f"{snapshot_dir}"
        )
        return True
    except Exception as exc:
        print(f"Failed to generate real-fLET snapshot: {exc}")
        traceback.print_exc()
        return False
    finally:
        plot_lock.release()


def _periodic_plot_worker(
    stop_event: threading.Event,
    interval_sec: int,
    output_dir: Path,
    real_results_path: Path,
    plot_input_path: Path,
    reference_csv: Path | None,
    plot_lock: threading.Lock,
) -> None:
    while not stop_event.wait(interval_sec):
        _generate_plot_snapshot(
            output_dir,
            real_results_path,
            plot_input_path,
            reference_csv,
            reason="hourly",
            plot_lock=plot_lock,
        )


def _write_run_config(
    config_path: Path,
    args: argparse.Namespace,
    output_dir: Path,
    case_count: int,
) -> None:
    config = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "command": shlex.join(sys.argv),
        "cwd": os.getcwd(),
        "base_dir": str(args.base_dir),
        "output_dir": str(output_dir),
        "methods": list(FLET_METHODS),
        "timeout_sec_per_method": args.timeout,
        "threads": args.threads,
        "parallel_workers": args.workers,
        "benchmark_percent": args.benchmark_percent,
        "max_dags_per_folder": args.max_dags_per_folder,
        "max_total_dags": args.max_total_dags,
        "case_count": case_count,
        "plot_interval_sec": args.plot_interval_sec,
        "reference_fglet_csv": (
            str(args.reference_fglet_csv)
            if args.reference_fglet_csv is not None
            else None
        ),
        "result_mode": "real-measured-no-imputation",
        "sink_da_constraint_for_globalTD": True,
        "sink_da_bound_factor": 1,
    }
    _atomic_write_text(
        config_path,
        json.dumps(config, ensure_ascii=False, indent=2) + "\n",
    )


def _validate_resume_config(
    config_path: Path,
    args: argparse.Namespace,
    case_count: int,
) -> None:
    if not config_path.exists():
        raise SystemExit("Cannot resume without run_config.json")
    existing = json.loads(config_path.read_text(encoding="utf-8"))
    expected = {
        "base_dir": str(args.base_dir),
        "methods": list(FLET_METHODS),
        "timeout_sec_per_method": args.timeout,
        "threads": args.threads,
        "benchmark_percent": args.benchmark_percent,
        "max_dags_per_folder": args.max_dags_per_folder,
        "max_total_dags": args.max_total_dags,
        "case_count": case_count,
    }
    mismatches = [
        f"{key}: existing={existing.get(key)!r}, requested={value!r}"
        for key, value in expected.items()
        if existing.get(key) != value
    ]
    if mismatches:
        raise SystemExit(
            "Resume configuration does not match the existing run:\n  "
            + "\n  ".join(mismatches)
        )


def _copy_code_snapshot(output_dir: Path) -> None:
    snapshot = output_dir / "code_snapshot"
    snapshot.mkdir(parents=True, exist_ok=True)
    for relative in (
        "FgLET.py",
        "libfglet.so",
        "scripts/run_real_flet_1000s_benchmark.py",
        "scripts/numbered_inputs.py",
        "scripts/make_paper_eval_figures.py",
        "LET_OPT/RunSingleFile/RunFLETDART.cpp",
        "LET_OPT/RunSingleFile/RunFLETGlobalTD.cpp",
    ):
        source = REPO_ROOT / relative
        if not source.exists():
            continue
        destination = snapshot / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def _default_output_dir(args: argparse.Namespace) -> Path:
    output_dir = Path(
        FgLET._timestamped_benchmark_output_dir(
            output_root=REPO_ROOT / "experiments/runs",
            base_dir=args.base_dir,
            benchmark_percent=args.benchmark_percent,
            max_dags_per_folder=args.max_dags_per_folder,
            enabled_optimizer_names=FLET_METHODS,
            milp_timeout_sec=args.timeout,
            milp_solver="cplex",
            milp_threads=args.threads,
            milp_sink_da_constraint=True,
            milp_sink_da_bound_factor=1,
            milp_fork_round_global_da_constraint=True,
            milp_allow_positive_read_offset=True,
        )
    )
    if args.max_total_dags is not None:
        output_dir = output_dir.with_name(
            f"{output_dir.name}-total{args.max_total_dags}"
        )
    return output_dir


def _run_method(
    case: dict[str, Any],
    method: str,
    timeout_sec: int,
    threads: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    result = FgLET.optimize_and_report_DAG(
        case["yaml_file"],
        enabled_optimizers=[method],
        milp_timeout_sec=timeout_sec,
        milp_solver="cplex",
        milp_threads=threads,
        milp_sink_da_constraint=True,
        milp_sink_da_bound_factor=1,
        milp_fork_round_global_da_constraint=True,
        milp_allow_positive_read_offset=True,
    )
    return FgLET._split_benchmark_result(
        result,
        case["n_tasks"],
        case["max_in_out"],
        case["yaml_file"],
    )


def _run_method_timed(
    case: dict[str, Any],
    method: str,
    timeout_sec: int,
    threads: int,
) -> tuple[tuple[dict[str, Any], dict[str, Any]], float]:
    started = time.perf_counter()
    outcome = _run_method(case, method, timeout_sec, threads)
    return outcome, time.perf_counter() - started


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run real fLET-localTD/globalTD searches with method-level "
            "checkpoints and hourly measured-result figures."
        )
    )
    parser.add_argument(
        "--base-dir",
        type=Path,
        default=REPO_ROOT / "benchmarks/exp_bench_more",
    )
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--timeout", type=int, default=1000)
    parser.add_argument("--threads", type=int, default=64)
    parser.add_argument(
        "--workers",
        type=int,
        choices=range(1, 7),
        default=1,
        help=(
            "Number of concurrent method processes across DAGs. The parent "
            "remains the sole checkpoint writer."
        ),
    )
    parser.add_argument("--benchmark-percent", type=float, default=100)
    parser.add_argument("--max-dags-per-folder", type=int)
    parser.add_argument("--max-total-dags", type=int)
    parser.add_argument("--plot-interval-sec", type=int, default=3600)
    parser.add_argument(
        "--reference-fglet-csv",
        type=Path,
        default=None,
        help=(
            "Existing measured fgLET CSV used only to add the four fgLET "
            "methods for the same completed DAGs in the periodic figure."
        ),
    )
    parser.add_argument(
        "--no-reference-fglet",
        action="store_true",
        help="Plot only the two measured fLET methods.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from an existing output directory.",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    _check_flet_executables()
    args.base_dir = args.base_dir.resolve()
    if args.no_reference_fglet:
        args.reference_fglet_csv = None
    elif args.reference_fglet_csv is not None:
        args.reference_fglet_csv = args.reference_fglet_csv.resolve()
        if not args.reference_fglet_csv.is_file():
            raise SystemExit(f"Missing reference results: {args.reference_fglet_csv}")

    output_dir = (
        args.output_dir.resolve()
        if args.output_dir is not None
        else _default_output_dir(args)
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    results_path = output_dir / RESULTS_NAME
    debug_path = output_dir / DEBUG_NAME
    progress_path = output_dir / PROGRESS_NAME
    config_path = output_dir / CONFIG_NAME
    plot_input_path = output_dir / PLOT_INPUT_NAME

    if results_path.exists() and not args.resume:
        raise SystemExit(
            f"{results_path} already exists; pass --resume to continue safely."
        )

    cases = _discover_cases(
        args.base_dir,
        args.benchmark_percent,
        args.max_dags_per_folder,
        args.max_total_dags,
    )
    if not cases:
        raise SystemExit(f"No DAG YAML files selected from {args.base_dir}")

    records = _load_checkpoint(results_path) if args.resume else {}
    inputs = {_yaml_key(case["yaml_file"]): Path(case["yaml_file"]) for case in cases}
    for case in cases:
        case["dag_sha256"] = hashlib.sha256(Path(case["yaml_file"]).read_bytes()).hexdigest()
    if args.resume:
        _validate_resume_config(config_path, args, len(cases))
        for key, record in records.items():
            if key not in inputs:
                raise SystemExit(f"Unknown checkpoint input {key}")
    _write_run_config(config_path, args, output_dir, len(cases))
    _copy_code_snapshot(output_dir)
    _write_checkpoint(
        results_path,
        progress_path,
        records,
        total_cases=len(cases),
        timeout_sec=args.timeout,
        state="running",
        workers=args.workers,
    )

    print(f"Output directory: {output_dir}")
    print(f"Selected DAGs: {len(cases)}")
    print(
        f"Methods: {', '.join(FLET_METHODS)}; "
        f"timeout={args.timeout}s each; threads={args.threads}; "
        f"workers={args.workers}"
    )
    print(
        "Worst-case fLET wall time at the configured worker limit: "
        f"{math.ceil(len(cases) * len(FLET_METHODS) / args.workers) * args.timeout / 3600:.1f} "
        "hours"
    )

    stop_event = threading.Event()
    plot_lock = threading.Lock()
    plot_thread = threading.Thread(
        target=_periodic_plot_worker,
        args=(
            stop_event,
            max(1, args.plot_interval_sec),
            output_dir,
            results_path,
            plot_input_path,
            args.reference_fglet_csv,
            plot_lock,
        ),
        name="real-flet-hourly-plot",
        daemon=True,
    )
    plot_thread.start()

    interrupted = False
    first_plot_generated = all(
        (output_dir / f"{stem}.pdf").exists()
        for stem in (
            LATEST_TD_FIGURE_STEM,
            LATEST_RUNTIME_FIGURE_STEM,
            LATEST_PAPER_FIGURE_STEM,
        )
    )

    def record_failure(case: dict[str, Any], method: str, exc: Exception) -> None:
        failure = {
            "recorded_at": datetime.now().isoformat(timespec="seconds"),
            "yaml_file": case["yaml_file"],
            "n_tasks": case["n_tasks"],
            "max_in_out": case["max_in_out"],
            "optimizer": method,
            "status": "runner-exception",
            "message": str(exc),
            "traceback": traceback.format_exc(),
        }
        _append_jsonl(debug_path, failure)
        print(f"Method failed and remains pending: {exc}")

    def checkpoint_result(
        case: dict[str, Any],
        method: str,
        method_wall_time_sec: float,
        outcome: tuple[dict[str, Any], dict[str, Any]],
    ) -> bool:
        nonlocal first_plot_generated
        summary, debug = outcome
        method_status = summary.get(f"{method}_status")
        if method_status in {None, "skipped", "missing-executable"}:
            failure = {
                "recorded_at": datetime.now().isoformat(timespec="seconds"),
                "yaml_file": case["yaml_file"],
                "dag_sha256": case["dag_sha256"],
                "n_tasks": case["n_tasks"],
                "max_in_out": case["max_in_out"],
                "optimizer": method,
                "status": "invalid-method-status",
                "method_status": method_status,
            }
            _append_jsonl(debug_path, failure)
            print(
                f"{method} remains pending because its status is "
                f"{method_status}."
            )
            return False

        key = _yaml_key(case["yaml_file"])
        record = records[key]
        completed_column = f"completed_{method}"
        _merge_method_summary(record, summary, method)
        record[completed_column] = True
        record[f"completed_at_{method}"] = datetime.now().isoformat(
            timespec="seconds"
        )
        record[f"runner_wall_time_sec_{method}"] = method_wall_time_sec
        record[f"runner_parallel_workers_{method}"] = args.workers
        debug.update(
            {
                "recorded_at": datetime.now().isoformat(timespec="seconds"),
                "optimizer": method,
                "result_mode": "real-measured-no-imputation",
                "runner_parallel_workers": args.workers,
            }
        )
        _append_jsonl(debug_path, debug)
        _write_checkpoint(
            results_path,
            progress_path,
            records,
            total_cases=len(cases),
            timeout_sec=args.timeout,
            state="running",
            workers=args.workers,
        )
        print(
            f"Checkpointed {method} after "
            f"{record[f'runner_wall_time_sec_{method}']:.1f}s"
        )

        if (
            not first_plot_generated
            and _as_bool(record.get("completed_fLET_localTD"))
            and _as_bool(record.get("completed_fLET_globalTD"))
        ):
            first_plot_generated = _generate_plot_snapshot(
                output_dir,
                results_path,
                plot_input_path,
                args.reference_fglet_csv,
                reason="initial",
                plot_lock=plot_lock,
            )
        return True

    pending_jobs: list[tuple[int, dict[str, Any], str]] = []
    for case_index, case in enumerate(cases, start=1):
        key = _yaml_key(case["yaml_file"])
        record = records.setdefault(
            key,
            {
                "yaml_file": case["yaml_file"],
                "dag_sha256": case["dag_sha256"],
                "n_tasks": case["n_tasks"],
                "max_in_out": case["max_in_out"],
            },
        )
        for method in FLET_METHODS:
            if _as_bool(record.get(f"completed_{method}")):
                print(
                    f"[{case_index}/{len(cases)}] skip completed "
                    f"{method}: {case['yaml_file']}"
                )
                continue
            pending_jobs.append((case_index, case, method))

    executor = None
    try:
        if args.workers == 1:
            for case_index, case, method in pending_jobs:
                print(
                    f"[{case_index}/{len(cases)}] start {method}: "
                    f"{case['yaml_file']}"
                )
                method_started = time.perf_counter()
                try:
                    outcome = _run_method(
                        case,
                        method,
                        timeout_sec=args.timeout,
                        threads=args.threads,
                    )
                except KeyboardInterrupt:
                    raise
                except Exception as exc:
                    record_failure(case, method, exc)
                    continue
                checkpoint_result(
                    case,
                    method,
                    time.perf_counter() - method_started,
                    outcome,
                )
        else:
            executor = ProcessPoolExecutor(
                max_workers=args.workers,
                mp_context=multiprocessing.get_context("spawn"),
            )
            job_iterator = iter(pending_jobs)
            futures: dict[Any, tuple[dict[str, Any], str]] = {}

            def fill_worker_slots() -> None:
                while len(futures) < args.workers:
                    try:
                        case_index, case, method = next(job_iterator)
                    except StopIteration:
                        return
                    print(
                        f"[{case_index}/{len(cases)}] start {method}: "
                        f"{case['yaml_file']}"
                    )
                    future = executor.submit(
                        _run_method_timed,
                        case,
                        method,
                        args.timeout,
                        args.threads,
                    )
                    futures[future] = (case, method)

            fill_worker_slots()
            while futures:
                completed, _ = wait(futures, return_when=FIRST_COMPLETED)
                for future in completed:
                    case, method = futures.pop(future)
                    try:
                        outcome, method_wall_time_sec = future.result()
                    except KeyboardInterrupt:
                        raise
                    except Exception as exc:
                        record_failure(case, method, exc)
                        continue
                    checkpoint_result(
                        case,
                        method,
                        method_wall_time_sec,
                        outcome,
                    )
                fill_worker_slots()
    except KeyboardInterrupt:
        interrupted = True
        print("\nCtrl+C received; preserving completed method records.")
    finally:
        if executor is not None:
            executor.shutdown(wait=not interrupted, cancel_futures=interrupted)
        stop_event.set()
        try:
            plot_thread.join(timeout=30)
            _write_checkpoint(
                results_path,
                progress_path,
                records,
                total_cases=len(cases),
                timeout_sec=args.timeout,
                state="interrupted" if interrupted else "completed",
                workers=args.workers,
            )
            _generate_plot_snapshot(
                output_dir,
                results_path,
                plot_input_path,
                args.reference_fglet_csv,
                reason="interrupted" if interrupted else "final",
                plot_lock=plot_lock,
            )
        except KeyboardInterrupt:
            interrupted = True
            print("\nSecond Ctrl+C received during finalization; saving tables only.")
            _write_checkpoint(
                results_path,
                progress_path,
                records,
                total_cases=len(cases),
                timeout_sec=args.timeout,
                state="interrupted",
                workers=args.workers,
            )
        print(f"Results: {results_path}")
        print(f"Debug records: {debug_path}")
        print(f"Progress: {progress_path}")

    return 130 if interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())
