#!/usr/bin/env python3
"""Run the resumable JSA P0-2 Candidate-Global-vs-Layered ablation."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import multiprocessing
import os
import random
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import FgLET
from scripts.numbered_inputs import input_key, sampling_files
from scripts import check_jsa_candidate_global
from scripts import jsa_candidate_global_model as global_model


SCHEMA_VERSION = 1
METHOD_GLOBAL = "Candidate-Global-EdgeJob"
METHOD_LAYERED = "Candidate-Layered-EdgeJob"
METHODS = (METHOD_GLOBAL, METHOD_LAYERED)
STOP_REQUESTED = False


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", delete=False, dir=path.parent, prefix=f".{path.name}.", encoding="utf-8"
    ) as stream:
        temporary = Path(stream.name)
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _atomic_write_json(path: Path, value: Any) -> None:
    _atomic_write_text(path, json.dumps(value, indent=2, sort_keys=True) + "\n")


def _atomic_write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        _atomic_write_text(path, "")
        return
    fields = []
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", delete=False, dir=path.parent, prefix=f".{path.name}.",
        encoding="utf-8", newline=""
    ) as stream:
        temporary = Path(stream.name)
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _append_log(path: Path, message: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(f"[{_now()}] {message}\n")
        stream.flush()


def _parse_configuration(folder_name: str) -> tuple[int, int]:
    parts = folder_name.split("-")
    return int(parts[0].split("_")[1]), int(parts[2].split("_")[1])


def _discover_manifest(
    base_dir: Path,
    samples_per_config: int,
    seed: int,
    max_cases: int | None,
    task_counts: list[int],
    seed_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    base_dir = base_dir.resolve()
    if seed_rows and max_cases is not None and max_cases < len(seed_rows):
        raise ValueError("max_cases cannot exclude cases from the seed manifest")

    seeded_by_config: dict[str, list[dict[str, Any]]] = {}
    for row in seed_rows or []:
        path = (REPO_ROOT / row["relative_yaml"]).resolve()
        if not path.is_relative_to(base_dir):
            raise ValueError(f"Seed YAML is outside base_dir: {path}")
        if not path.is_file():
            raise ValueError(f"Seed YAML is missing: {path}")
        seeded_by_config.setdefault(row["configuration"], []).append({
            "yaml_file": str(path),
            "relative_yaml": (path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path).as_posix(),
            "dag_sha256": row["dag_sha256"],
            "n_tasks": int(row["n_tasks"]),
            "max_in_out": int(row["max_in_out"]),
            "configuration": row["configuration"],
            "sample_index": int(row["sample_index"]),
        })

    selected_task_counts = sorted(set(task_counts))
    groups = []
    for folder in sorted(base_dir.iterdir()):
        if not folder.is_dir():
            continue
        try:
            n_tasks, max_in_out = _parse_configuration(folder.name)
        except (IndexError, ValueError):
            continue
        if n_tasks not in selected_task_counts:
            continue
        paths = sampling_files(folder)
        files = sorted(paths)
        seeded = sorted(
            seeded_by_config.pop(folder.name, []), key=lambda row: row["sample_index"]
        )
        if len(seeded) > samples_per_config:
            raise ValueError(
                f"Seed manifest has {len(seeded)} cases for {folder.name}, "
                f"but samples_per_config={samples_per_config}"
            )
        if len(files) < samples_per_config:
            raise ValueError(f"{folder} has only {len(files)} eligible inputs")
        group_seed = int(
            hashlib.sha256(f"{seed}:{folder.name}".encode()).hexdigest()[:16], 16
        )
        if seeded:
            seeded_paths = {Path(row["yaml_file"]).resolve() for row in seeded}
            if len(seeded_paths) != len(seeded) or not seeded_paths.issubset(
                path.resolve() for path in paths.values()
            ):
                raise ValueError(f"Seed rows must be distinct eligible inputs in {folder}")
            remaining = [name for name in files if paths[name].resolve() not in seeded_paths]
            names = random.Random(group_seed).sample(remaining, samples_per_config - len(seeded))
            selected = [paths[name] for name in sorted(names)]
            group = seeded + [
                {
                    "yaml_file": str(path.resolve()),
                    "relative_yaml": (path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path).as_posix(),
                    "dag_sha256": _sha256_file(path),
                    "n_tasks": n_tasks,
                    "max_in_out": max_in_out,
                    "configuration": folder.name,
                    "sample_index": len(seeded) + sample_index,
                }
                for sample_index, path in enumerate(selected)
            ]
        else:
            names = random.Random(group_seed).sample(files, samples_per_config)
            selected = [paths[name] for name in sorted(names)]
            group = [
                {
                    "yaml_file": str(path.resolve()),
                    "relative_yaml": (path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path).as_posix(),
                    "dag_sha256": _sha256_file(path),
                    "n_tasks": n_tasks,
                    "max_in_out": max_in_out,
                    "configuration": folder.name,
                    "sample_index": sample_index,
                }
                for sample_index, path in enumerate(selected)
            ]
        groups.append(group)
    if seeded_by_config:
        raise ValueError(
            "Seed manifest contains unknown configurations: "
            + ", ".join(sorted(seeded_by_config))
        )
    groups_per_task_count = {
        task_count: sum(group[0]["n_tasks"] == task_count for group in groups)
        for task_count in selected_task_counts
    }
    malformed = {
        task_count: count
        for task_count, count in groups_per_task_count.items()
        if count != 4
    }
    if malformed:
        detail = ", ".join(
            f"{task_count}-task: {count}" for task_count, count in malformed.items()
        )
        raise ValueError(f"Expected four configurations per task count; found {detail}")

    rows = [dict(row) for row in (seed_rows or [])]
    seeded_paths = {row["relative_yaml"] for row in rows}
    for sample_index in range(samples_per_config):
        if max_cases is not None and len(rows) >= max_cases:
            break
        for group in groups:
            row = group[sample_index]
            if row["relative_yaml"] in seeded_paths:
                continue
            rows.append(row)
            if max_cases is not None and len(rows) >= max_cases:
                break
        if max_cases is not None and len(rows) >= max_cases:
            break
    for index, row in enumerate(rows, start=1):
        row["case_index"] = index
    for row in rows:
        row["input_key"] = input_key(row)
    return rows


def _read_manifest(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    seen = set()
    for row in rows:
        for key in ("case_index", "sample_index", "n_tasks", "max_in_out"):
            row[key] = int(row[key])
        yaml_path = (REPO_ROOT / row["relative_yaml"]).resolve()
        if not yaml_path.is_file() or str(yaml_path) in seen:
            raise ValueError(f"Invalid input path in {path}: {yaml_path}")
        seen.add(str(yaml_path))
        row["yaml_file"] = str(yaml_path)
        row["input_key"] = input_key(row)
    return rows


def _manifest_hash(rows: list[dict[str, Any]]) -> str:
    keys = (
        "case_index", "relative_yaml", "n_tasks",
        "max_in_out", "configuration", "sample_index",
    )
    return _canonical_hash([{key: row[key] for key in keys} for row in rows])


def _record_path(output_dir: Path, input_id: str, method: str) -> Path:
    method_slug = "".join(char if char.isalnum() else "_" for char in method).strip("_")
    return output_dir / "records" / f"{input_id}__{method_slug}.json"


def _read_record_by_input(output_dir: Path, input_id: str, method: str) -> dict[str, Any] | None:
    path = _record_path(output_dir, input_id, method)
    candidates = [path] if path.exists() else sorted((output_dir / "records").glob("?" * 20 + "__*.json"))
    for candidate in candidates:
        try:
            record = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if input_key(record) == input_id and record.get("method") == method:
            record["input_key"] = input_id
            return record
    return None


def _load_record(
    output_dir: Path, config_hash: str, input_id: str, method: str
) -> dict[str, Any] | None:
    record = _read_record_by_input(output_dir, input_id, method)
    expected = {"schema_version": SCHEMA_VERSION, "config_hash": config_hash,
                "method": method, "complete": True}
    return record if record and all(record.get(key) == value for key, value in expected.items()) else None


def _write_record(output_dir: Path, record: dict[str, Any]) -> None:
    record["input_key"] = input_key(record)
    _atomic_write_json(_record_path(output_dir, record["input_key"], record["method"]), record)


def _reuse_compatible_records(
    output_dir: Path,
    current_config: dict[str, Any],
    manifest: list[dict[str, Any]],
    source_dir: Path,
) -> int:
    source_config_path = source_dir / "run_config.json"
    if not source_config_path.is_file():
        raise ValueError(f"Missing source run_config.json: {source_dir}")
    source_config = json.loads(source_config_path.read_text(encoding="utf-8"))

    semantic_fields = (
        "schema_version", "experiment", "timeout_sec", "threads",
        "candidate_edges", "granularity", "initial_assignment", "mda_bound",
        "signed_offsets", "completion", "full_dag_mda_guard", "methods",
        "max_variables", "max_constraints",
    )
    mismatches = [
        field for field in semantic_fields
        if source_config.get(field) != current_config.get(field)
    ]
    semantic_dependencies = (
        "FgLET.py",
        "libfglet.so",
        "scripts/jsa_candidate_global_model.so",
        "scripts/jsa_p02_cplex_solver.cpp",
    )
    source_dependencies = source_config.get("dependency_sha256") or {}
    current_dependencies = current_config.get("dependency_sha256") or {}
    mismatches.extend(
        dependency for dependency in semantic_dependencies
        if source_dependencies.get(dependency) != current_dependencies.get(dependency)
    )
    if mismatches:
        raise ValueError(
            "Cannot reuse records because solver semantics differ: "
            + ", ".join(mismatches)
        )

    source_config_hash = source_config.get("config_hash")
    imported = 0
    for case in manifest:
        for method in METHODS:
            if _load_record(
                output_dir, current_config["config_hash"], case["input_key"], method
            ):
                continue
            source_record = _load_record(
                source_dir, source_config_hash, case["input_key"], method
            )
            if source_record is None:
                continue
            if source_record.get("status") in {"solver-error", "runner-exception"}:
                continue
            record = dict(source_record)
            record.update({
                "config_hash": current_config["config_hash"],
                "case_index": case["case_index"],
                "configuration": case["configuration"],
                "n_tasks": case["n_tasks"],
                "max_in_out": case["max_in_out"],
                "yaml_file": case["yaml_file"],
                "relative_yaml": case["relative_yaml"],
                "reused_from": str(source_dir),
                "reused_from_config_hash": source_config_hash,
                "reused_record_sha256": _canonical_hash(source_record),
                "imported_at": _now(),
            })
            _write_record(output_dir, record)
            imported += 1
    return imported


def _default_metrics(yaml_file: str) -> dict[str, Any]:
    fg = FgLET.load_dag_from_yaml(yaml_file)
    sink = fg.chains[0][-1].name
    min_td, avg_td, max_td = fg.TD_summary(sink)
    return {
        "sink_task": sink,
        "min_td": min_td,
        "avg_td": avg_td,
        "max_td": max_td,
        "max_mda": FgLET._sink_max_da_over_chains(fg, sink),
    }


def _layered_size(layered: dict[str, Any]) -> dict[str, int | None]:
    records = list(layered.get("round_records") or [])
    if layered.get("source_round_record"):
        records.append(layered["source_round_record"])

    def sum_fields(names: tuple[str, ...]) -> int | None:
        values = []
        for record in records:
            for name in names:
                if record.get(name) is not None:
                    values.append(int(record[name]))
                    break
        return sum(values) if values else None

    return {
        "layer_count": len(records),
        "q_variable_count": sum_fields(("q_variable_count", "variable_count")),
        "variable_count": sum_fields(("total_variable_count", "variable_count")),
        "constraint_count": sum_fields(("constraint_count", "lp_constraint_count")),
    }


def _layered_solver_time(layered: dict[str, Any]) -> float | None:
    records = list(layered.get("round_records") or [])
    if layered.get("source_round_record"):
        records.append(layered["source_round_record"])
    values = []
    for record in records:
        for key in ("solver_time_sec", "solve_time_sec", "time_sec"):
            if record.get(key) is not None:
                values.append(float(record[key]))
                break
    return sum(values) if values else None


def _actual_layered_edges(layered: dict[str, Any]) -> list[str]:
    records = list(layered.get("round_records") or [])
    if layered.get("source_round_record"):
        records.append(layered["source_round_record"])
    return sorted({edge for record in records for edge in record.get("optimized_edges", [])})


def _base_record(job: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    case = job["case"]
    return {
        "schema_version": SCHEMA_VERSION,
        "config_hash": job["config_hash"],
        "complete": True,
        "recorded_at": _now(),
        "method": job["method"],
        "dag_sha256": case["dag_sha256"],
        "input_key": case["input_key"],
        "case_index": case["case_index"],
        "configuration": case["configuration"],
        "n_tasks": case["n_tasks"],
        "max_in_out": case["max_in_out"],
        "yaml_file": case["yaml_file"],
        "relative_yaml": case["relative_yaml"],
        "timeout_sec": job["timeout_sec"],
        "threads": job["threads"],
        "mda_bound": baseline["max_mda"],
        "default_max_td": baseline["max_td"],
        "default_avg_td": baseline["avg_td"],
        "default_max_mda": baseline["max_mda"],
    }


def _run_job(job: dict[str, Any]) -> dict[str, Any]:
    os.environ["TMPDIR"] = job["tmp_dir"]
    Path(job["tmp_dir"]).mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    baseline = _default_metrics(job["case"]["yaml_file"])
    record = _base_record(job, baseline)
    try:
        yaml_file = job["case"]["yaml_file"]
        fg = FgLET.load_dag_from_yaml(yaml_file)
        expected_edges = sorted(global_model.candidate_edges(fg, yaml_file))
        expected_text = sorted("->".join(edge) for edge in expected_edges)

        if job["method"] == METHOD_GLOBAL:
            raw = global_model.solve_global(
                fg,
                yaml_file,
                mda_bound=baseline["max_mda"],
                timeout_sec=job["timeout_sec"],
                threads=job["threads"],
                max_variables=job["max_variables"],
                max_constraints=job["max_constraints"],
            )
            actual_edges = sorted(raw.get("optimized_edges", []))
            solver_certified_optimal = raw.get("status") == "optimal"
            size = {
                key: raw.get(key)
                for key in (
                    "q_variable_count", "binary_variable_count", "variable_count",
                    "constraint_count", "source_tuple_count", "read_option_event_count",
                )
            }
            solver_time = raw.get("solver_time_sec")
        else:
            raw = FgLET.optDAG_MILP_forkLayered_perEdgeJob_continuous(
                fg,
                yaml_file,
                milp_timeout_sec=job["timeout_sec"],
                milp_solver="cplex",
                milp_threads=job["threads"],
                enable_sink_da_constraint=True,
                sink_da_bound=baseline["max_mda"],
                milp_total_timeout_sec=job["timeout_sec"],
                fork_round_global_da_constraint=True,
                allow_positive_read_offset=True,
            )
            actual_edges = _actual_layered_edges(raw)
            solver_certified_optimal = False
            size = _layered_size(raw)
            solver_time = _layered_solver_time(raw)

        sink = baseline["sink_task"]
        min_td, avg_td, max_td = fg.TD_summary(sink)
        max_mda = FgLET._sink_max_da_over_chains(fg, sink)
        read_order = global_model.read_order_violations(fg, expected_edges)
        mda_violation = max_mda is None or max_mda > baseline["max_mda"] + 1e-12
        global_objective_mismatch = (
            job["method"] == METHOD_GLOBAL
            and raw.get("status") == "optimal"
            and not raw.get("objective_z_matches_real_maxTD", False)
        )
        valid = bool(
            raw.get("valid", True)
            and max_td is not None
            and max_mda is not None
            and not mda_violation
            and not read_order
            and not global_objective_mismatch
        )
        record.update({
            "status": raw.get("status", "unknown"),
            "raw_status": raw.get("status"),
            "valid": valid,
            "validation_status": "ok" if valid else "independent-evaluation-failed",
            "solver_certified_optimal": solver_certified_optimal,
            "solver_time_sec": solver_time,
            "wall_time_sec": time.perf_counter() - started,
            "min_td": min_td,
            "avg_td": avg_td,
            "max_td": max_td,
            "actual_mda": max_mda,
            "mda_bound_violation": mda_violation,
            "read_order_violation_count": len(read_order),
            "read_order_violations": read_order,
            "candidate_edges": expected_text,
            "candidate_edge_count": len(expected_text),
            "candidate_edge_definition_match": True,
            "optimized_edges_reported": actual_edges,
            "solver_objective": raw.get("solver_objective"),
            "solver_best_bound": raw.get("solver_best_bound"),
            "solver_mip_gap": raw.get("solver_mip_gap"),
            "solver_td_lower_bound": raw.get("solver_td_lower_bound"),
            "solver_td_absolute_gap": raw.get("solver_td_absolute_gap"),
            "incumbent_td": max_td,
            "model_size": size,
            "raw_solution": raw,
        })
    except Exception as exc:
        record.update({
            "status": "runner-exception",
            "valid": False,
            "validation_status": "exception",
            "wall_time_sec": time.perf_counter() - started,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        })
    return record


def _worker_initializer() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)


def _flatten_record(record: dict[str, Any]) -> dict[str, Any]:
    row = {
        key: record.get(key)
        for key in (
            "case_index", "configuration", "relative_yaml", "dag_sha256", "method",
            "status", "valid", "solver_certified_optimal", "timeout_sec", "threads",
            "default_max_td", "default_max_mda", "max_td", "avg_td", "actual_mda",
            "wall_time_sec", "solver_time_sec", "solver_best_bound", "solver_mip_gap",
            "build_time_sec", "stage2_time_sec", "model_import_overhead_sec",
            "postprocess_time_sec", "optimization_time_sec",
            "solver_td_lower_bound", "solver_td_absolute_gap",
            "candidate_edge_count", "read_order_violation_count", "mda_bound_violation",
        )
    }
    for key, value in (record.get("model_size") or {}).items():
        row[f"model_{key}"] = value
    return row


def _all_records(output_dir: Path) -> list[dict[str, Any]]:
    records = []
    for path in sorted((output_dir / "records").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if record.get("complete") is True:
            records.append(record)
    return sorted(records, key=lambda item: (item.get("case_index", 0), item.get("method", "")))


def _paired_rows(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_case = {}
    for record in records:
        by_case.setdefault(input_key(record), {})[record["method"]] = record
    rows = []
    for pair in by_case.values():
        if not all(method in pair for method in METHODS):
            continue
        global_record = pair[METHOD_GLOBAL]
        layered_record = pair[METHOD_LAYERED]
        both_valid = bool(global_record.get("valid") and layered_record.get("valid"))
        certified = bool(global_record.get("solver_certified_optimal"))
        global_td = global_record.get("max_td")
        layered_td = layered_record.get("max_td")
        rows.append({
            "case_index": global_record["case_index"],
            "configuration": global_record["configuration"],
            "relative_yaml": global_record["relative_yaml"],
            "dag_sha256": global_record["dag_sha256"],
            "both_valid": both_valid,
            "global_status": global_record.get("status"),
            "layered_status": layered_record.get("status"),
            "global_certified_optimal": certified,
            "global_td": global_td,
            "layered_td": layered_td,
            "layered_minus_global_td": (
                float(layered_td) - float(global_td)
                if both_valid and global_td is not None and layered_td is not None
                else None
            ),
            "certified_optimality_gap": (
                float(layered_td) - float(global_td)
                if both_valid and certified and global_td is not None and layered_td is not None
                else None
            ),
            "global_mda": global_record.get("actual_mda"),
            "layered_mda": layered_record.get("actual_mda"),
            "global_runtime_sec": global_record.get("wall_time_sec"),
            "layered_runtime_sec": layered_record.get("wall_time_sec"),
            "global_solver_best_bound": global_record.get("solver_best_bound"),
            "global_solver_mip_gap": global_record.get("solver_mip_gap"),
            "global_td_lower_bound": global_record.get("solver_td_lower_bound"),
            "global_td_absolute_gap": global_record.get("solver_td_absolute_gap"),
        })
    return sorted(rows, key=lambda row: row["case_index"])


def _write_aggregates(
    output_dir: Path, state: str, expected_count: int, active_jobs: int
) -> None:
    records = _all_records(output_dir)
    rows = [_flatten_record(record) for record in records]
    paired = _paired_rows(records)
    _atomic_write_csv(output_dir / "p0_2_global_vs_layered_prelim.csv", rows)
    _atomic_write_csv(output_dir / "p0_2_paired_prelim.csv", paired)
    status_counts = {}
    valid_count = 0
    for record in records:
        status_counts[record.get("status", "unknown")] = (
            status_counts.get(record.get("status", "unknown"), 0) + 1
        )
        valid_count += int(bool(record.get("valid")))
    progress = {
        "updated_at": _now(),
        "state": state,
        "expected_records": expected_count,
        "completed_records": len(records),
        "valid_records": valid_count,
        "active_jobs": active_jobs,
        "remaining_records": max(0, expected_count - len(records)),
        "paired_cases": len(paired),
        "certified_optimal_pairs": sum(
            int(bool(row.get("global_certified_optimal")) and bool(row.get("both_valid")))
            for row in paired
        ),
        "status_counts": status_counts,
    }
    _atomic_write_json(output_dir / "progress.json", progress)


def _memory_status() -> tuple[float, float]:
    values = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as stream:
            for line in stream:
                key, raw = line.split(":", 1)
                values[key] = float(raw.strip().split()[0]) / 1024 / 1024
    except (OSError, ValueError):
        return math.inf, 0.0
    available = values.get("MemAvailable", math.inf)
    swap_used = max(0.0, values.get("SwapTotal", 0.0) - values.get("SwapFree", 0.0))
    return available, swap_used


def _can_dispatch(args: argparse.Namespace) -> tuple[bool, str]:
    available, swap_used = _memory_status()
    load = os.getloadavg()[0]
    if available < args.min_available_memory_gib:
        return False, f"available-memory={available:.1f}GiB"
    if swap_used > args.max_swap_used_gib:
        return False, f"swap-used={swap_used:.1f}GiB"
    if load > args.max_load:
        return False, f"load1={load:.1f}"
    return True, "ok"


def _signal_handler(signum, _frame) -> None:
    global STOP_REQUESTED
    STOP_REQUESTED = True


def _run_jobs(
    output_dir: Path,
    jobs: list[dict[str, Any]],
    workers: int,
    args: argparse.Namespace,
    expected_count: int,
) -> bool:
    log_path = output_dir / "runner.log"
    futures = {}
    job_iter = iter(jobs)
    exhausted = False
    executor = ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_worker_initializer,
    )
    try:
        while True:
            if not STOP_REQUESTED and not exhausted:
                allowed, reason = _can_dispatch(args)
                if allowed:
                    while len(futures) < workers:
                        try:
                            job = next(job_iter)
                        except StopIteration:
                            exhausted = True
                            break
                        future = executor.submit(_run_job, job)
                        futures[future] = job
                        _append_log(
                            log_path,
                            f"Start {job['method']} case={job['case']['case_index']} "
                            f"{job['case']['relative_yaml']}",
                        )
                elif not futures:
                    _append_log(log_path, f"Pause dispatch: {reason}")
                    time.sleep(args.resource_check_interval_sec)
                    continue

            if not futures:
                if exhausted or STOP_REQUESTED:
                    break
                time.sleep(1)
                continue
            completed, _ = wait(futures, timeout=5, return_when=FIRST_COMPLETED)
            for future in completed:
                job = futures.pop(future)
                try:
                    record = future.result()
                except Exception as exc:
                    baseline = _default_metrics(job["case"]["yaml_file"])
                    record = _base_record(job, baseline)
                    record.update({
                        "status": "worker-exception",
                        "valid": False,
                        "validation_status": "exception",
                        "error": str(exc),
                        "traceback": traceback.format_exc(),
                    })
                _write_record(output_dir, record)
                _write_aggregates(
                    output_dir,
                    "stopping" if STOP_REQUESTED else "running",
                    expected_count,
                    len(futures),
                )
                _append_log(
                    log_path,
                    f"Finish {record['method']} case={record['case_index']} "
                    f"status={record.get('status')} valid={record.get('valid')}",
                )
        return not STOP_REQUESTED
    finally:
        executor.shutdown(wait=True, cancel_futures=True)


def _config_payload(args: argparse.Namespace, manifest: list[dict[str, Any]]) -> dict[str, Any]:
    dependencies = [
        REPO_ROOT / "FgLET.py",
        REPO_ROOT / "libfglet.so",
        Path(__file__).resolve(),
        REPO_ROOT / "scripts/jsa_candidate_global_model.so",
        REPO_ROOT / "scripts/jsa_p02_cplex_solver.cpp",
        REPO_ROOT / "scripts/numbered_inputs.py",
        REPO_ROOT / "scripts/check_jsa_candidate_global.py",
    ]
    git_commit = None
    return {
        "schema_version": SCHEMA_VERSION,
        "experiment": "jsa_p0_2_candidate_global_vs_layered",
        "base_dir": str(args.base_dir),
        "task_counts": sorted(set(args.task_counts)),
        "manifest_hash": _manifest_hash(manifest),
        "timeout_sec": args.timeout,
        "threads": args.threads,
        "workers": args.workers,
        "candidate_edges": "source+fork-outgoing-and-sink-reaching",
        "granularity": "EdgeJob",
        "initial_assignment": "default-LET",
        "mda_bound": "default-LET-MDA",
        "signed_offsets": True,
        "completion": "periodic-linear-interpolation",
        "full_dag_mda_guard": True,
        "best_bound_note": (
            "solver_best_bound and solver_mip_gap refer to the weighted "
            "lexicographic objective; solver_td_lower_bound is the derived TD bound"
        ),
        "methods": list(METHODS),
        "max_variables": args.max_variables,
        "max_constraints": args.max_constraints,
        "extend_from": str(args.extend_from) if args.extend_from else None,
        "dependency_sha256": {
            path.relative_to(REPO_ROOT).as_posix(): _sha256_file(path) for path in dependencies
        },
        "git_commit": git_commit,
    }


def _write_or_validate_config(
    output_dir: Path, args: argparse.Namespace, manifest: list[dict[str, Any]]
) -> tuple[dict[str, Any], str]:
    payload = _config_payload(args, manifest)
    config_hash = _canonical_hash(payload)
    path = output_dir / "run_config.json"
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        if existing.get("config_hash") != config_hash:
            raise SystemExit(
                "Resume configuration/code differs from the frozen run: "
                f"existing={existing.get('config_hash')} current={config_hash}"
            )
        return existing, config_hash
    config = {
        "created_at": _now(),
        "command": shlex.join(sys.argv),
        "cwd": str(Path.cwd()),
        "config_hash": config_hash,
        **payload,
    }
    _atomic_write_json(path, config)
    return config, config_hash


def _copy_snapshot(output_dir: Path) -> None:
    for relative in (
        "FgLET.py",
        "libfglet.so",
        "scripts/jsa_candidate_global_model.so",
        "scripts/jsa_p02_cplex_solver.cpp",
        "scripts/check_jsa_candidate_global.py",
        "scripts/run_jsa_candidate_global_ablation.py",
        "scripts/numbered_inputs.py",
    ):
        source = REPO_ROOT / relative
        target = output_dir / "code_snapshot" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-dir", type=Path, default=REPO_ROOT / "benchmarks/exp_bench_more")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--samples-per-config", type=int, default=5)
    parser.add_argument(
        "--task-counts", type=int, nargs="+", default=[10],
        help="task counts whose four topology configurations are included",
    )
    parser.add_argument("--seed", type=int, default=20260828)
    parser.add_argument("--max-cases", type=int, default=20)
    parser.add_argument("--timeout", type=int, default=1000)
    parser.add_argument("--threads", type=int, default=64)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--max-variables", type=int, default=500_000)
    parser.add_argument("--max-constraints", type=int, default=1_000_000)
    parser.add_argument("--min-available-memory-gib", type=float, default=128)
    parser.add_argument("--max-swap-used-gib", type=float, default=8)
    parser.add_argument("--max-load", type=float, default=120)
    parser.add_argument("--resource-check-interval-sec", type=int, default=60)
    parser.add_argument(
        "--extend-from", type=Path,
        help=(
            "preserve the source run's manifest cases and reuse compatible "
            "completed records"
        ),
    )
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--manifest-only", action="store_true")
    parser.add_argument("--semantic-gate-only", action="store_true")
    return parser.parse_args()


def _default_output_dir() -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return REPO_ROOT / "experiments/runs" / f"run_{stamp}-jsa_p0_2_global_layered"


def main() -> int:
    args = _parse_args()
    args.base_dir = args.base_dir.resolve()
    if args.extend_from:
        args.extend_from = args.extend_from.resolve()
    if not 1 <= args.workers <= 6:
        raise SystemExit("workers must lie in [1,6]")
    if not args.task_counts or any(task_count <= 0 for task_count in args.task_counts):
        raise SystemExit("task counts must be positive")
    if args.timeout <= 0 or args.threads <= 0:
        raise SystemExit("timeout and threads must be positive")
    output_dir = (args.output_dir or _default_output_dir()).resolve()
    if args.extend_from == output_dir:
        raise SystemExit("--extend-from must differ from --output-dir")
    if output_dir.exists() and not args.resume and any(output_dir.iterdir()):
        raise SystemExit(f"Output directory is not empty; use --resume: {output_dir}")
    if args.resume and not output_dir.exists():
        raise SystemExit(f"Cannot resume missing directory: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "records").mkdir(exist_ok=True)
    (output_dir / "tmp").mkdir(exist_ok=True)
    os.environ["TMPDIR"] = str(output_dir / "tmp")

    global_model.compile_p02_cplex_solver()
    gate_path = output_dir / "semantic_alignment.json"
    gate = check_jsa_candidate_global.run_check(min(args.timeout, 60), 1)
    _atomic_write_json(gate_path, gate)
    if not gate.get("passed"):
        _atomic_write_text(
            output_dir / "p0_2_model_alignment_findings.md",
            "# P0-2 model alignment\n\nThe tiny-DAG semantic gate failed. "
            "The numerical ablation was not started. See `semantic_alignment.json`.\n",
        )
        return 2
    _atomic_write_text(
        output_dir / "p0_2_model_alignment_findings.md",
        "# P0-2 model alignment\n\n"
        "The tiny-DAG gate confirms the signed read-cell semantics, periodic "
        "EdgeJob assignment, complete read order, candidate-edge definition, "
        "full-DAG MDA guard, and independent TD/MDA evaluation. Exhaustive "
        "enumeration and the global MILP return the same optimum.\n\n"
        "The global model includes every sink-relevant EdgeJob residue on the "
        "candidate edges. The layered method retains its critical-residue "
        "pruning. Therefore, the experiment compares the complete layered "
        "heuristic with a joint global oracle; it does not isolate only the "
        "effect of committing layers. Per-case model sizes expose this domain "
        "difference.\n",
    )
    if args.semantic_gate_only:
        print(f"Semantic gate passed: {gate_path}")
        return 0

    manifest_path = output_dir / "manifest.csv"
    if manifest_path.exists():
        manifest = _read_manifest(manifest_path)
        if any(not Path(row["yaml_file"]).is_relative_to(args.base_dir.resolve()) for row in manifest):
            raise SystemExit("Selected input directory differs from the frozen manifest")
    else:
        if args.resume:
            raise SystemExit("Cannot resume without manifest.csv")
        seed_rows = None
        if args.extend_from:
            seed_manifest = args.extend_from / "manifest.csv"
            if not seed_manifest.is_file():
                raise SystemExit(f"Missing seed manifest: {seed_manifest}")
            seed_rows = _read_manifest(seed_manifest)
        manifest = _discover_manifest(
            args.base_dir, args.samples_per_config, args.seed, args.max_cases,
            args.task_counts,
            seed_rows=seed_rows,
        )
        _atomic_write_csv(manifest_path, manifest)
    config, config_hash = _write_or_validate_config(output_dir, args, manifest)
    if not (output_dir / "code_snapshot").exists():
        _copy_snapshot(output_dir)

    if args.extend_from:
        imported = _reuse_compatible_records(
            output_dir, config, manifest, args.extend_from
        )
        if imported:
            _append_log(
                output_dir / "runner.log",
                f"Reused {imported} compatible records from {args.extend_from}",
            )

    expected_count = len(manifest) * len(METHODS)
    if args.manifest_only:
        _write_aggregates(output_dir, "manifest-only", expected_count, 0)
        print(output_dir)
        return 0

    jobs = []
    for case in manifest:
        for method in METHODS:
            if _load_record(output_dir, config_hash, case["input_key"], method):
                continue
            jobs.append({
                "case": case,
                "method": method,
                "config_hash": config_hash,
                "timeout_sec": args.timeout,
                "threads": args.threads,
                "max_variables": args.max_variables,
                "max_constraints": args.max_constraints,
                "tmp_dir": str(output_dir / "tmp"),
            })

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)
    _append_log(
        output_dir / "runner.log",
        f"Start/resume P0-2 cases={len(manifest)} pending={len(jobs)} "
        f"workers={args.workers} timeout={args.timeout}s threads={args.threads}",
    )
    _write_aggregates(output_dir, "running", expected_count, 0)
    completed_normally = _run_jobs(output_dir, jobs, args.workers, args, expected_count)
    final_state = "complete" if completed_normally else "interrupted"
    _write_aggregates(output_dir, final_state, expected_count, 0)
    _append_log(output_dir / "runner.log", f"Runner state={final_state}")
    print(output_dir)
    return 0 if completed_normally else 130


if __name__ == "__main__":
    raise SystemExit(main())
