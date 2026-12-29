#!/usr/bin/env python3
"""Run the preliminary JSA TD--MDA tradeoff experiment durably.

The record files under ``records/`` are the source of truth.  Each completed
case is written atomically and can be reused after interruption or host reboot.
"""

from __future__ import annotations

import argparse
import csv
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from datetime import datetime
import hashlib
import json
import math
import multiprocessing
import os
from pathlib import Path
import random
import shlex
import shutil
import signal
import subprocess
import sys
import time
import traceback
from typing import Any, Callable


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import FgLET
from scripts.numbered_inputs import input_key, sampling_files


SCHEMA_VERSION = 1
METHOD_DART = "fLET-DART"
METHOD_GLOBAL = "fLET-globalTD"
METHOD_EDGE = "DART+Layered-Edge"
METHOD_EDGE_JOB = "DART+Layered-EdgeJob"
TRADEOFF_METHODS = (METHOD_GLOBAL, METHOD_EDGE, METHOD_EDGE_JOB)
PERIOD_FIX_UNAFFECTED_METHODS = ("Default-LET", METHOD_DART, METHOD_EDGE)


def _enabled_tradeoff_methods(args: argparse.Namespace) -> tuple[str, ...]:
    if args.skip_global:
        return (METHOD_EDGE, METHOD_EDGE_JOB)
    return TRADEOFF_METHODS


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_write_json(path: Path, value: Any) -> None:
    text = json.dumps(
        FgLET._json_safe_debug_record(value),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    _atomic_write_text(path, text + "\n")


def _atomic_write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    columns = sorted({key for row in rows for key in row})
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _append_log(path: Path, message: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = f"[{_now()}] {message}\n"
    with path.open("a", encoding="utf-8") as stream:
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())
    print(line, end="", flush=True)


def _parse_folder_shape(folder_name: str) -> tuple[int, int]:
    parts = folder_name.split("-")
    return int(parts[0].split("_")[1]), int(parts[2].split("_")[1])


def _discover_manifest_rows(
    base_dir: Path,
    samples_per_config: int,
    seed: int,
    max_cases: int | None,
) -> list[dict[str, Any]]:
    base_dir = base_dir.resolve()
    grouped: list[list[dict[str, Any]]] = []
    for folder in sorted(base_dir.iterdir()):
        if not folder.is_dir():
            continue
        try:
            n_tasks, max_in_out = _parse_folder_shape(folder.name)
        except (IndexError, ValueError):
            continue
        paths = sampling_files(folder)
        files = sorted(paths)
        if len(files) < samples_per_config:
            raise ValueError(
                f"{folder} has {len(files)} eligible inputs, fewer than requested "
                f"{samples_per_config}"
            )
        group_seed = int(
            hashlib.sha256(f"{seed}:{folder.name}".encode("utf-8")).hexdigest()[:16],
            16,
        )
        names = random.Random(group_seed).sample(files, samples_per_config)
        chosen = [paths[name] for name in sorted(names)]
        grouped.append([
            {
                "yaml_file": str(path.resolve()),
                "relative_yaml": (path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path).as_posix(),
                "dag_sha256": _sha256_file(path),
                "n_tasks": n_tasks,
                "max_in_out": max_in_out,
                "configuration": folder.name,
                "sample_index": sample_index,
            }
            for sample_index, path in enumerate(chosen)
        ])

    rows: list[dict[str, Any]] = []
    for sample_index in range(samples_per_config):
        for group in grouped:
            if sample_index < len(group):
                rows.append(group[sample_index])
                if max_cases is not None and len(rows) >= max_cases:
                    break
        if max_cases is not None and len(rows) >= max_cases:
            break
    for case_index, row in enumerate(rows, start=1):
        row["case_index"] = case_index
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
    stable = [
        {
            key: row[key]
            for key in (
                "case_index",
                "relative_yaml",
                "n_tasks",
                "max_in_out",
                "configuration",
                "sample_index",
            )
        }
        for row in rows
    ]
    return _canonical_hash(stable)


def _lambda_text(value: float | None) -> str:
    if value is None:
        return "na"
    return f"{value:.6g}".replace("-", "m").replace(".", "p")


def _record_id(input_id: str, method: str, lambda_value: float | None) -> str:
    method_text = "".join(char if char.isalnum() else "_" for char in method).strip("_")
    return f"{input_id}__{method_text}__lambda_{_lambda_text(lambda_value)}"


def _record_path(
    output_dir: Path,
    input_id: str,
    method: str,
    lambda_value: float | None,
) -> Path:
    return output_dir / "records" / f"{_record_id(input_id, method, lambda_value)}.json"


def _load_valid_record(
    output_dir: Path,
    config_hash: str,
    input_id: str,
    method: str,
    lambda_value: float | None,
) -> dict[str, Any] | None:
    path = _record_path(output_dir, input_id, method, lambda_value)
    candidates = [path] if path.exists() else sorted((output_dir / "records").glob("?" * 20 + "__*.json"))
    record = None
    for candidate in candidates:
        try:
            current = json.loads(candidate.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if (input_key(current) == input_id and current.get("method") == method
                and current.get("lambda") == lambda_value):
            record = current
            record["input_key"] = input_id
            break
    if record is None:
        return None
    expected = {
        "schema_version": SCHEMA_VERSION,
        "config_hash": config_hash,
        "method": method,
    }
    if any(record.get(key) != value for key, value in expected.items()):
        return None
    recorded_lambda = record.get("lambda")
    if lambda_value is None:
        if recorded_lambda is not None:
            return None
    elif recorded_lambda is None or not math.isclose(
        float(recorded_lambda), float(lambda_value), abs_tol=1e-12
    ):
        return None
    return record if record.get("complete") is True else None


def _write_record(output_dir: Path, record: dict[str, Any]) -> Path:
    record["input_key"] = input_key(record)
    path = _record_path(
        output_dir,
        record["input_key"],
        record["method"],
        record.get("lambda"),
    )
    _atomic_write_json(path, record)
    return path


def _base_record(job: dict[str, Any], method: str, lambda_value: float | None) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "config_hash": job["config_hash"],
        "complete": True,
        "recorded_at": _now(),
        "dag_sha256": job["case"]["dag_sha256"],
        "input_key": input_key(job["case"]),
        "yaml_file": job["case"]["yaml_file"],
        "relative_yaml": job["case"]["relative_yaml"],
        "case_index": job["case"]["case_index"],
        "n_tasks": job["case"]["n_tasks"],
        "max_in_out": job["case"]["max_in_out"],
        "configuration": job["case"]["configuration"],
        "method": method,
        "lambda": lambda_value,
        "timeout_sec": job["timeout_sec"],
        "threads": job["threads"],
    }


def _evaluate_flet_assignment(yaml_file: str, raw: dict[str, Any]) -> dict[str, Any]:
    variable_od = FgLET._normalize_flet_variable_od(raw.get("variable_od"))
    chain_perm = FgLET._normalize_flet_chain_perm(raw.get("chain_perm"))
    time_scale = raw.get("time_scale")
    if not variable_od or not time_scale:
        return {"valid": False, "validation_status": "missing-flet-assignment"}
    if not chain_perm:
        fg_for_mapping = FgLET.load_dag_from_yaml(yaml_file)
        chain_perm = FgLET._build_flet_chain_perm_from_variable_od(
            fg_for_mapping,
            variable_od,
            int(time_scale),
        )
    fg = FgLET.load_dag_from_yaml(yaml_file)
    timing = FgLET._apply_flet_variable_od_to_fg(
        fg,
        yaml_file,
        variable_od,
        int(time_scale),
    )
    if timing.get("status") != "ok":
        return {
            "valid": False,
            "validation_status": "invalid-flet-timing",
            "timing_record": timing,
        }
    mapping = FgLET._apply_flet_chain_perm_to_fg(fg, chain_perm)
    if mapping.get("status") not in {"ok", "empty"}:
        return {
            "valid": False,
            "validation_status": "invalid-flet-dataflow",
            "timing_record": timing,
            "mapping_record": mapping,
        }
    sink = fg.chains[0][-1].name
    min_td, avg_td, max_td = fg.TD_summary(sink)
    max_mda = FgLET._sink_max_da_over_chains(fg, sink)
    scale = int(time_scale)
    return {
        "valid": max_td is not None and max_mda is not None,
        "validation_status": "ok" if max_td is not None and max_mda is not None else "missing-metric",
        "time_scale": scale,
        "min_td": None if min_td is None else min_td / scale,
        "avg_td": None if avg_td is None else avg_td / scale,
        "max_td": None if max_td is None else max_td / scale,
        "actual_mda": None if max_mda is None else max_mda / scale,
        "max_td_ticks": max_td,
        "actual_mda_ticks": max_mda,
        "timing_record": timing,
        "mapping_record": mapping,
        "normalized_variable_od": variable_od,
        "normalized_chain_perm": chain_perm,
    }


def _default_assignment(yaml_file: str) -> tuple[dict[str, Any], dict[str, Any]]:
    with open(yaml_file, "r", encoding="utf-8") as stream:
        data = FgLET.yaml.safe_load(stream)
    time_scale = math.lcm(
        FgLET._yaml_time_scale(
            data["nodes"],
            include_execution_time=FgLET._yaml_include_execution_time_in_scale(data),
        ),
        100,
    )
    variable_od = {}
    nonzero_phases = []
    for node in data["nodes"]:
        task_id = int(node["id"])
        yaml_phase = FgLET._scaled_yaml_time(node.get("phase", 0), time_scale)
        if yaml_phase:
            nonzero_phases.append(task_id)
        offset = 0
        deadline = FgLET._scaled_yaml_time(
            node.get("deadline", node["period"]),
            time_scale,
        )
        variable_od[task_id] = {
            "offset": offset,
            "deadline": offset + deadline,
        }
    fg = FgLET.load_dag_from_yaml(yaml_file)
    chain_perm = FgLET._build_flet_chain_perm_from_variable_od(
        fg,
        variable_od,
        time_scale,
    )
    raw = {
        "status": "optimal",
        "objective_name": "default_let",
        "time_scale": time_scale,
        "variable_od": variable_od,
        "chain_perm": chain_perm,
        "solver_time_sec": 0.0,
    }
    evaluation = _evaluate_flet_assignment(yaml_file, raw)
    if nonzero_phases:
        evaluation["nonzero_yaml_phase_task_ids"] = nonzero_phases
        evaluation["valid"] = False
        evaluation["validation_status"] = "unsupported-nonzero-yaml-phase"
    return raw, evaluation


def _classify_solver_status(raw: dict[str, Any], timeout_sec: int) -> tuple[str, bool]:
    raw_status = str(raw.get("status", "unknown"))
    solver_time = raw.get("solver_time_sec")
    budget_limited = False
    try:
        budget_limited = float(solver_time) >= max(0.0, float(timeout_sec) - 1.0)
    except (TypeError, ValueError):
        pass
    if raw_status == "optimal" and budget_limited:
        return "budget-limited-feasible", True
    return raw_status, budget_limited


def _record_from_flet_solution(
    job: dict[str, Any],
    method: str,
    lambda_value: float | None,
    raw: dict[str, Any],
    source: str,
    wall_time_sec: float,
) -> dict[str, Any]:
    record = _base_record(job, method, lambda_value)
    evaluation = _evaluate_flet_assignment(job["case"]["yaml_file"], raw)
    status, budget_limited = _classify_solver_status(raw, job["timeout_sec"])
    record.update({
        "status": status,
        "raw_status": raw.get("status"),
        "budget_limited": budget_limited,
        "source": source,
        "wall_time_sec": wall_time_sec,
        "solver_time_sec": raw.get("solver_time_sec"),
        "valid": bool(evaluation.get("valid")),
        "validation_status": evaluation.get("validation_status"),
        "max_td": evaluation.get("max_td"),
        "avg_td": evaluation.get("avg_td"),
        "actual_mda": evaluation.get("actual_mda"),
        "time_scale": evaluation.get("time_scale") or raw.get("time_scale"),
        "raw_solution": raw,
        "evaluation": evaluation,
    })
    return record


def _run_dart_worker(job: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        raw = FgLET.run_flet_dart_baseline(
            job["case"]["yaml_file"],
            timeout_sec=job["timeout_sec"],
            threads=job["threads"],
            objective="data_age",
        )
        return _record_from_flet_solution(
            job,
            METHOD_DART,
            None,
            raw,
            "measured",
            time.perf_counter() - started,
        )
    except Exception as exc:
        record = _base_record(job, METHOD_DART, None)
        record.update({
            "status": "runner-exception",
            "valid": False,
            "validation_status": "exception",
            "wall_time_sec": time.perf_counter() - started,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        })
        return record


def _run_global_worker(job: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        raw = FgLET.run_flet_global_td_baseline(
            job["case"]["yaml_file"],
            timeout_sec=job["timeout_sec"],
            threads=job["threads"],
            sink_da_bound=job["mda_bound"],
            sink_da_bound_factor=1.0,
        )
        record = _record_from_flet_solution(
            job,
            METHOD_GLOBAL,
            job["lambda"],
            raw,
            "measured",
            time.perf_counter() - started,
        )
        _attach_budget_validation(record, job)
        return record
    except Exception as exc:
        record = _base_record(job, METHOD_GLOBAL, job["lambda"])
        record.update({
            "status": "runner-exception",
            "valid": False,
            "validation_status": "exception",
            "mda_bound": job["mda_bound"],
            "wall_time_sec": time.perf_counter() - started,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        })
        return record


def _attach_budget_validation(record: dict[str, Any], job: dict[str, Any]) -> None:
    bound = float(job["mda_bound"])
    scale = int(record.get("time_scale") or 1)
    effective_bound = math.ceil(bound * scale - 1e-9) / scale
    actual = record.get("actual_mda")
    violation = actual is not None and float(actual) > effective_bound + 1e-12
    record.update({
        "mda_bound": bound,
        "effective_mda_bound": effective_bound,
        "a_dart": job["a_dart"],
        "a_let": job["a_let"],
        "dart_start_td": job["dart_start_td"],
        "mda_bound_violation": bool(violation),
    })
    if violation:
        record["valid"] = False
        record["validation_status"] = "mda-bound-violation"


def _run_layered_worker(job: dict[str, Any]) -> dict[str, Any]:
    method = METHOD_EDGE if job["layered_kind"] == "perEdge" else METHOD_EDGE_JOB
    started = time.perf_counter()
    try:
        combo, _ = FgLET._run_flet_dart_layered_combo(
            job["case"]["yaml_file"],
            job["start_solution"],
            job["layered_kind"],
            milp_timeout_sec=job["timeout_sec"],
            milp_solver="cplex",
            milp_threads=job["threads"],
            enable_sink_da_constraint=True,
            sink_da_bound_factor=1.0,
            sink_da_bound=job["mda_bound"],
            milp_total_timeout_sec=job["timeout_sec"],
            fork_round_global_da_constraint=True,
            allow_positive_read_offset=True,
            allow_unguarded_fallback=False,
        )
        status = combo.get("status", "unknown")
        record = _base_record(job, method, job["lambda"])
        record.update({
            "status": status,
            "raw_status": status,
            "budget_limited": status in {"feasible-timeout", "total-timeout"},
            "source": "measured",
            "wall_time_sec": time.perf_counter() - started,
            "solver_time_sec": _layered_solver_time(combo.get("layered_record")),
            "valid": (
                combo.get("maxTD_after") is not None
                and combo.get("sink_chain_maxDA_after_flet_timing") is not None
                and not combo.get("violates_flet_da_bound", False)
                and not combo.get("used_fallback_without_milp_da_constraint", False)
            ),
            "validation_status": (
                "ok"
                if not combo.get("violates_flet_da_bound", False)
                and not combo.get("used_fallback_without_milp_da_constraint", False)
                else "invalid-layered-guard"
            ),
            "max_td": combo.get("maxTD_after"),
            "avg_td": combo.get("avgTD_after"),
            "actual_mda": combo.get("sink_chain_maxDA_after_flet_timing"),
            "time_scale": combo.get("time_scale"),
            "raw_solution": combo,
        })
        _attach_budget_validation(record, job)
        return record
    except Exception as exc:
        record = _base_record(job, method, job["lambda"])
        record.update({
            "status": "runner-exception",
            "valid": False,
            "validation_status": "exception",
            "mda_bound": job["mda_bound"],
            "wall_time_sec": time.perf_counter() - started,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        })
        return record


def _layered_solver_time(layered: dict[str, Any] | None) -> float | None:
    if not isinstance(layered, dict):
        return None
    records = list(layered.get("round_records") or [])
    if layered.get("source_round_record"):
        records.append(layered["source_round_record"])
    values = []
    for record in records:
        for key in ("solver_time_sec", "time_sec", "solve_time_sec"):
            value = record.get(key)
            if value is not None:
                try:
                    values.append(float(value))
                except (TypeError, ValueError):
                    pass
                break
    return sum(values) if values else None


def _read_jsonl(path: Path):
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def _resolve_record_yaml(record: dict[str, Any]) -> Path | None:
    value = record.get("yaml_file")
    if not value:
        return None
    path = Path(str(value))
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path if path.exists() else None


def _load_history_by_input(
    run_dir: Path | None,
    record_key: str,
    selected_inputs: set[str],
) -> dict[str, dict[str, Any]]:
    if run_dir is None:
        return {}
    debug_path = run_dir / "benchmark_debug_records.jsonl"
    cache: dict[str, dict[str, Any]] = {}
    for outer in _read_jsonl(debug_path) or []:
        raw = outer.get(record_key)
        if not isinstance(raw, dict) or not FgLET._is_reusable_flet_dart_record(raw):
            continue
        yaml_path = _resolve_record_yaml(outer)
        if yaml_path is None:
            continue
        input_id = input_key(outer)
        if input_id not in selected_inputs:
            continue
        normalized = dict(raw)
        normalized["chain_perm"] = FgLET._normalize_flet_chain_perm(raw.get("chain_perm"))
        normalized["variable_od"] = FgLET._normalize_flet_variable_od(raw.get("variable_od"))
        normalized["reuse_source"] = str(debug_path)
        cache[input_id] = normalized

    # A previous preliminary run stores one normalized record per JSONL line.
    # Accept those records as checkpoints when only operational concurrency changes.
    results_path = run_dir / "results_raw.jsonl"
    for record in _read_jsonl(results_path) or []:
        if record.get("method") != METHOD_DART or not record.get("valid"):
            continue
        raw = record.get("raw_solution")
        if not isinstance(raw, dict) or not FgLET._is_reusable_flet_dart_record(raw):
            continue
        input_id = input_key(record)
        if input_id not in selected_inputs:
            continue
        normalized = dict(raw)
        normalized["chain_perm"] = FgLET._normalize_flet_chain_perm(raw.get("chain_perm"))
        normalized["variable_od"] = FgLET._normalize_flet_variable_od(raw.get("variable_od"))
        normalized["reuse_source"] = str(results_path)
        cache[input_id] = normalized
    return cache


def _load_global_history_by_input(
    run_dir: Path | None,
    selected_inputs: set[str],
) -> dict[str, dict[str, Any]]:
    if run_dir is None:
        return {}
    debug_path = run_dir / "benchmark_debug_records.jsonl"
    cache: dict[str, dict[str, Any]] = {}
    for outer in _read_jsonl(debug_path) or []:
        raw = outer.get("fLET_globalTD_record")
        if not isinstance(raw, dict) or not raw.get("variable_od"):
            continue
        yaml_path = _resolve_record_yaml(outer)
        if yaml_path is None:
            continue
        input_id = input_key(outer)
        if input_id not in selected_inputs:
            continue
        normalized = dict(raw)
        normalized["chain_perm"] = FgLET._normalize_flet_chain_perm(raw.get("chain_perm"))
        normalized["variable_od"] = FgLET._normalize_flet_variable_od(raw.get("variable_od"))
        normalized["reuse_source"] = str(debug_path)
        cache[input_id] = normalized

    results_path = run_dir / "results_raw.jsonl"
    for record in _read_jsonl(results_path) or []:
        if record.get("method") != METHOD_GLOBAL or not record.get("valid"):
            continue
        raw = record.get("raw_solution")
        if not isinstance(raw, dict) or not raw.get("variable_od"):
            continue
        input_id = input_key(record)
        if input_id not in selected_inputs:
            continue
        normalized = dict(raw)
        normalized["chain_perm"] = FgLET._normalize_flet_chain_perm(raw.get("chain_perm"))
        normalized["variable_od"] = FgLET._normalize_flet_variable_od(raw.get("variable_od"))
        normalized["reuse_source"] = str(results_path)
        cache[input_id] = normalized
    return cache


def _complete_reuse_compatible(
    run_dir: Path | None,
    args: argparse.Namespace,
) -> tuple[bool, str]:
    if run_dir is None:
        return False, "not configured"
    config_path = run_dir / "run_config.json"
    if not config_path.exists():
        return False, f"missing {config_path}"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        return False, f"cannot read source config: {exc}"

    expected = {
        "timeout_sec": args.timeout,
        "threads": args.threads,
        "flet_method": "wskip",
        "priority": "RM",
        "layered_candidate_edges": "source+non-source-fork-outgoing",
        "layered_modes": ["perEdge_continuous", "perEdgeJob_continuous"],
        "absolute_mda_guard": True,
        "strict_guard_no_fallback": True,
        "fork_round_global_da_constraint": True,
        "allow_positive_read_offset": True,
        "fglet_core_sha256": _sha256_file(REPO_ROOT / "libfglet.so"),
    }
    mismatches = [
        key for key, value in expected.items()
        if config.get(key) != value
    ]
    source_lambdas = {float(value) for value in config.get("lambdas", [])}
    if not set(args.lambdas).issubset(source_lambdas):
        mismatches.append("lambdas")
    if mismatches:
        return False, "mismatched fields: " + ", ".join(mismatches)
    return True, "ok"


def _unaffected_reuse_compatible(
    run_dir: Path | None,
    args: argparse.Namespace,
) -> tuple[bool, str]:
    """Validate records whose semantics are independent of EdgeJob ETIOS."""
    if run_dir is None:
        return False, "not configured"
    config_path = run_dir / "run_config.json"
    if not config_path.exists():
        return False, f"missing {config_path}"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        return False, f"cannot read source config: {exc}"

    expected = {
        "timeout_sec": args.timeout,
        "threads": args.threads,
        "flet_method": "wskip",
        "priority": "RM",
        "layered_candidate_edges": "source+non-source-fork-outgoing",
        "absolute_mda_guard": True,
        "strict_guard_no_fallback": True,
        "fork_round_global_da_constraint": True,
        "allow_positive_read_offset": True,
    }
    mismatches = [
        key for key, value in expected.items()
        if config.get(key) != value
    ]
    source_lambdas = {float(value) for value in config.get("lambdas", [])}
    if not set(args.lambdas).issubset(source_lambdas):
        mismatches.append("lambdas")
    source_methods = set(config.get("tradeoff_methods", []))
    if METHOD_EDGE not in source_methods:
        mismatches.append("tradeoff_methods")
    if mismatches:
        return False, "mismatched fields: " + ", ".join(mismatches)
    return True, "ok"


def _load_unaffected_reuse_records(
    run_dir: Path | None,
    selected_inputs: set[str],
    lambdas: list[float],
) -> dict[tuple[str, str, float | None], dict[str, Any]]:
    """Load only methods unaffected by the EdgeJob ETIOS-period fix."""
    if run_dir is None:
        return {}
    allowed_lambdas = set(lambdas)
    records = {}
    for path in sorted((run_dir / "records").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        input_id = input_key(record)
        method = record.get("method")
        lambda_value = record.get("lambda")
        if (
            record.get("complete") is not True
            or not record.get("valid")
            or input_id not in selected_inputs
            or method not in PERIOD_FIX_UNAFFECTED_METHODS
        ):
            continue
        if method == METHOD_EDGE:
            if lambda_value is None or float(lambda_value) not in allowed_lambdas:
                continue
            lambda_value = float(lambda_value)
        elif lambda_value is not None:
            continue
        records[(input_id, method, lambda_value)] = record
    return records


def _load_complete_reuse_records(
    run_dir: Path | None,
    selected_inputs: set[str],
    tradeoff_methods: tuple[str, ...],
    lambdas: list[float],
) -> dict[tuple[str, str, float | None], dict[str, Any]]:
    if run_dir is None:
        return {}
    allowed_methods = {"Default-LET", METHOD_DART, *tradeoff_methods}
    allowed_lambdas = set(lambdas)
    records = {}
    for path in sorted((run_dir / "records").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        input_id = input_key(record)
        method = record.get("method")
        lambda_value = record.get("lambda")
        if (
            record.get("complete") is not True
            or input_id not in selected_inputs
            or method not in allowed_methods
        ):
            continue
        if method in tradeoff_methods:
            if lambda_value is None or float(lambda_value) not in allowed_lambdas:
                continue
            lambda_value = float(lambda_value)
        elif lambda_value is not None:
            continue
        records[(input_id, method, lambda_value)] = record
    return records


def _rebase_reused_record(
    record: dict[str, Any],
    job: dict[str, Any],
    reuse_run: Path,
    source: str = "reused-complete-run",
) -> dict[str, Any]:
    rebased = dict(record)
    rebased.update({
        "schema_version": SCHEMA_VERSION,
        "config_hash": job["config_hash"],
        "complete": True,
        "recorded_at": _now(),
        "dag_sha256": job["case"]["dag_sha256"],
        "input_key": input_key(job["case"]),
        "yaml_file": job["case"]["yaml_file"],
        "relative_yaml": job["case"]["relative_yaml"],
        "case_index": job["case"]["case_index"],
        "n_tasks": job["case"]["n_tasks"],
        "max_in_out": job["case"]["max_in_out"],
        "configuration": job["case"]["configuration"],
        "source": source,
        "reuse_source": str(reuse_run / "records"),
        "original_recorded_at": record.get("recorded_at"),
        "original_source": record.get("source"),
    })
    return rebased


def _history_matches_solver_budget(
    run_dir: Path | None,
    timeout_sec: int,
    threads: int,
) -> bool:
    if run_dir is None:
        return False
    config_path = run_dir / "run_config.json"
    if not config_path.exists():
        return False
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False
    recorded_timeout = config.get(
        "timeout_sec_per_method",
        config.get("milp_timeout_sec", config.get("timeout_sec")),
    )
    recorded_threads = config.get("threads", config.get("milp_threads"))
    try:
        return int(recorded_timeout) == int(timeout_sec) and int(recorded_threads) == int(threads)
    except (TypeError, ValueError):
        return False


def _summary_row(record: dict[str, Any]) -> dict[str, Any]:
    excluded = {"raw_solution", "evaluation", "traceback"}
    row = {}
    for key, value in record.items():
        if key in excluded or isinstance(value, (dict, list, tuple)):
            continue
        row[key] = value
    if record.get("dart_start_td") not in (None, 0) and record.get("max_td") is not None:
        row["td_reduction_from_dart_pct"] = (
            (float(record["dart_start_td"]) - float(record["max_td"]))
            / float(record["dart_start_td"])
            * 100.0
        )
    a_dart = record.get("a_dart")
    a_let = record.get("a_let")
    actual = record.get("actual_mda")
    if None not in (a_dart, a_let, actual) and float(a_let) > float(a_dart):
        row["normalized_actual_mda"] = (
            (float(actual) - float(a_dart)) / (float(a_let) - float(a_dart))
        )
    return row


def _all_records(output_dir: Path) -> list[dict[str, Any]]:
    records = []
    for path in sorted((output_dir / "records").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if record.get("complete") is True:
            records.append(record)
    return records


def _write_aggregates(
    output_dir: Path,
    state: str,
    expected_count: int,
    active_jobs: int,
) -> None:
    records = _all_records(output_dir)
    rows = [_summary_row(record) for record in records]
    _atomic_write_csv(output_dir / "results_long.csv", rows)
    raw_text = "".join(
        json.dumps(FgLET._json_safe_debug_record(record), ensure_ascii=False) + "\n"
        for record in records
    )
    _atomic_write_text(output_dir / "results_raw.jsonl", raw_text)
    status_counts: dict[str, int] = {}
    valid_count = 0
    for record in records:
        status = str(record.get("status", "unknown"))
        status_counts[status] = status_counts.get(status, 0) + 1
        valid_count += int(bool(record.get("valid")))
    progress = {
        "updated_at": _now(),
        "state": state,
        "expected_records": expected_count,
        "completed_records": len(records),
        "valid_records": valid_count,
        "remaining_records": max(0, expected_count - len(records)),
        "active_jobs": active_jobs,
        "status_counts": status_counts,
    }
    _atomic_write_json(output_dir / "progress.json", progress)


def _available_memory_gib() -> float:
    values = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, raw = line.split(":", 1)
            values[key] = int(raw.strip().split()[0])
    except (OSError, ValueError):
        return float("inf")
    return values.get("MemAvailable", 0) / 1024 / 1024


def _swap_used_gib() -> float:
    values = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, raw = line.split(":", 1)
            values[key] = int(raw.strip().split()[0])
    except (OSError, ValueError):
        return 0.0
    return max(0, values.get("SwapTotal", 0) - values.get("SwapFree", 0)) / 1024 / 1024


def _can_dispatch(args: argparse.Namespace) -> tuple[bool, str]:
    try:
        load_one = os.getloadavg()[0]
    except OSError:
        load_one = 0.0
    available = _available_memory_gib()
    swap_used = _swap_used_gib()
    reasons = []
    if load_one > args.max_load:
        reasons.append(f"load1={load_one:.1f}>{args.max_load:.1f}")
    if available < args.min_available_memory_gib:
        reasons.append(
            f"MemAvailable={available:.1f}GiB<{args.min_available_memory_gib:.1f}GiB"
        )
    if swap_used > args.max_swap_used_gib:
        reasons.append(f"swap={swap_used:.1f}GiB>{args.max_swap_used_gib:.1f}GiB")
    if reasons and args.fail_on_pause:
        raise SystemExit("Resource check stopped the sweep: " + ", ".join(reasons)
                         + ". Check the limits in --help before retrying.")
    return not reasons, ", ".join(reasons)


def _worker_initializer() -> None:
    # The parent owns graceful Ctrl+C handling and checkpoint finalization.
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _run_lane(
    jobs: list[dict[str, Any]],
    worker: Callable[[dict[str, Any]], dict[str, Any]],
    workers: int,
    args: argparse.Namespace,
    output_dir: Path,
    config_hash: str,
    expected_count: int,
    stop_requested: Callable[[], bool],
    log_path: Path,
) -> bool:
    pending = iter(jobs)
    futures: dict[Any, dict[str, Any]] = {}
    exhausted = False
    executor = ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_worker_initializer,
    )
    try:
        while futures or not exhausted:
            while not stop_requested() and not exhausted and len(futures) < workers:
                allowed, reason = _can_dispatch(args)
                if not allowed:
                    _append_log(log_path, f"Pause dispatch: {reason}")
                    time.sleep(args.resource_check_interval_sec)
                    break
                try:
                    job = next(pending)
                except StopIteration:
                    exhausted = True
                    break
                future = executor.submit(worker, job)
                futures[future] = job
                _append_log(
                    log_path,
                    f"Start {job['method']} lambda={job.get('lambda')} "
                    f"case={job['case']['case_index']} {job['case']['relative_yaml']}",
                )
            if not futures:
                if stop_requested() or exhausted:
                    break
                time.sleep(1)
                continue
            completed, _ = wait(futures, timeout=5, return_when=FIRST_COMPLETED)
            for future in completed:
                job = futures.pop(future)
                try:
                    record = future.result()
                except Exception as exc:
                    record = _base_record(job, job["method"], job.get("lambda"))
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
                    state="stopping" if stop_requested() else "running",
                    expected_count=expected_count,
                    active_jobs=len(futures),
                )
                _append_log(
                    log_path,
                    f"Finish {record['method']} lambda={record.get('lambda')} "
                    f"case={record['case_index']} status={record.get('status')} "
                    f"valid={record.get('valid')}",
                )
        return not stop_requested()
    finally:
        executor.shutdown(wait=True, cancel_futures=True)


def _run_two_lanes(
    task_jobs: list[dict[str, Any]],
    layered_jobs: list[dict[str, Any]],
    args: argparse.Namespace,
    output_dir: Path,
    expected_count: int,
    stop_requested: Callable[[], bool],
    log_path: Path,
) -> bool:
    queues = {
        "task": {
            "jobs": iter(task_jobs),
            "worker": _run_global_worker,
            "limit": args.task_workers,
            "futures": {},
            "exhausted": False,
        },
        "layered": {
            "jobs": iter(layered_jobs),
            "worker": _run_layered_worker,
            "limit": args.layered_workers,
            "futures": {},
            "exhausted": False,
        },
    }
    executors = {
        name: ProcessPoolExecutor(
            max_workers=lane["limit"],
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_worker_initializer,
        )
        for name, lane in queues.items()
        if lane["limit"] > 0
    }
    try:
        while True:
            active = sum(len(lane["futures"]) for lane in queues.values())
            if active == 0 and all(lane["exhausted"] for lane in queues.values()):
                break
            allowed, reason = _can_dispatch(args)
            for name, lane in queues.items():
                if name not in executors or stop_requested() or not allowed:
                    continue
                while not lane["exhausted"] and len(lane["futures"]) < lane["limit"]:
                    try:
                        job = next(lane["jobs"])
                    except StopIteration:
                        lane["exhausted"] = True
                        break
                    future = executors[name].submit(lane["worker"], job)
                    lane["futures"][future] = job
                    _append_log(
                        log_path,
                        f"Start {job['method']} lambda={job.get('lambda')} "
                        f"case={job['case']['case_index']} {job['case']['relative_yaml']}",
                    )
            all_futures = {
                future: (name, job)
                for name, lane in queues.items()
                for future, job in lane["futures"].items()
            }
            if not all_futures:
                if stop_requested():
                    break
                if not allowed:
                    _append_log(log_path, f"Pause dispatch: {reason}")
                    time.sleep(args.resource_check_interval_sec)
                    continue
                if all(lane["exhausted"] for lane in queues.values()):
                    break
                time.sleep(1)
                continue
            completed, _ = wait(all_futures, timeout=5, return_when=FIRST_COMPLETED)
            for future in completed:
                lane_name, job = all_futures[future]
                queues[lane_name]["futures"].pop(future, None)
                try:
                    record = future.result()
                except Exception as exc:
                    record = _base_record(job, job["method"], job.get("lambda"))
                    record.update({
                        "status": "worker-exception",
                        "valid": False,
                        "validation_status": "exception",
                        "error": str(exc),
                        "traceback": traceback.format_exc(),
                    })
                _write_record(output_dir, record)
                active_after = sum(len(lane["futures"]) for lane in queues.values())
                _write_aggregates(
                    output_dir,
                    state="stopping" if stop_requested() else "running",
                    expected_count=expected_count,
                    active_jobs=active_after,
                )
                _append_log(
                    log_path,
                    f"Finish {record['method']} lambda={record.get('lambda')} "
                    f"case={record['case_index']} status={record.get('status')} "
                    f"valid={record.get('valid')}",
                )
            if stop_requested() and not any(lane["futures"] for lane in queues.values()):
                break
        return not stop_requested()
    finally:
        for executor in executors.values():
            executor.shutdown(wait=True, cancel_futures=True)


def _make_default_record(job: dict[str, Any]) -> dict[str, Any]:
    raw, evaluation = _default_assignment(job["case"]["yaml_file"])
    record = _base_record(job, "Default-LET", None)
    record.update({
        "status": "fixed",
        "source": "computed",
        "wall_time_sec": 0.0,
        "solver_time_sec": 0.0,
        "valid": bool(evaluation.get("valid")),
        "validation_status": evaluation.get("validation_status"),
        "max_td": evaluation.get("max_td"),
        "avg_td": evaluation.get("avg_td"),
        "actual_mda": evaluation.get("actual_mda"),
        "time_scale": evaluation.get("time_scale"),
        "raw_solution": raw,
        "evaluation": evaluation,
    })
    return record


def _selected_start(
    default_record: dict[str, Any],
    dart_record: dict[str, Any],
) -> tuple[str, dict[str, Any], float, float]:
    default_mda = default_record.get("actual_mda")
    dart_mda = dart_record.get("actual_mda")
    if default_mda is None:
        raise ValueError("Default LET MDA is missing")
    if dart_record.get("valid") and dart_mda is not None and dart_mda <= default_mda + 1e-12:
        return (
            METHOD_DART,
            dart_record["raw_solution"],
            float(dart_mda),
            float(dart_record["max_td"]),
        )
    return (
        "Default-LET",
        default_record["raw_solution"],
        float(default_mda),
        float(default_record["max_td"]),
    )


def _expected_record_count(
    case_count: int,
    lambda_count: int,
    tradeoff_method_count: int,
) -> int:
    return case_count * (2 + tradeoff_method_count * lambda_count)


def _config_payload(args: argparse.Namespace, manifest_rows: list[dict[str, Any]]) -> dict[str, Any]:
    binaries = {}
    for name, value in (("dart", args.dart_bin), ("global", args.global_bin)):
        path = Path(value).resolve() if value else None
        binaries[name] = {
            "path": str(path) if path else None,
            "sha256": _sha256_file(path) if path and path.exists() else None,
        }
    git_commit = None
    return {
        "schema_version": SCHEMA_VERSION,
        "experiment": "jsa_td_mda_tradeoff_preliminary",
        "base_dir": str(args.base_dir.resolve()),
        "manifest_hash": _manifest_hash(manifest_rows),
        "lambdas": args.lambdas,
        "tradeoff_methods": list(_enabled_tradeoff_methods(args)),
        "unaffected_reuse_run": (
            str(args.reuse_unaffected_run) if args.reuse_unaffected_run else None
        ),
        "unaffected_reuse_policy": (
            list(PERIOD_FIX_UNAFFECTED_METHODS)
            if args.reuse_unaffected_run else []
        ),
        "timeout_sec": args.timeout,
        "threads": args.threads,
        "task_workers": args.task_workers,
        "layered_workers": args.layered_workers,
        "solver": "cplex",
        "flet_method": "wskip",
        "priority": "RM",
        "layered_candidate_edges": "source+non-source-fork-outgoing",
        "layered_modes": ["perEdge_continuous", "perEdgeJob_continuous"],
        "absolute_mda_guard": True,
        "strict_guard_no_fallback": True,
        "fork_round_global_da_constraint": True,
        "allow_positive_read_offset": True,
        "fglet_core_sha256": _sha256_file(REPO_ROOT / "libfglet.so"),
        "runner_sha256": _sha256_file(Path(__file__).resolve()),
        "sampling_sha256": _sha256_file(REPO_ROOT / "scripts/numbered_inputs.py"),
        "git_commit": git_commit,
        "binaries": binaries,
    }


def _copy_code_snapshot(output_dir: Path) -> None:
    snapshot_dir = output_dir / "code_snapshot"
    for relative in (
        "FgLET.py",
        "libfglet.so",
        "scripts/run_jsa_td_mda_tradeoff.py",
        "scripts/plot_jsa_extension_preliminary.py",
        "scripts/numbered_inputs.py",
    ):
        source = REPO_ROOT / relative
        if not source.exists():
            continue
        destination = snapshot_dir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def _write_or_validate_config(
    output_dir: Path,
    args: argparse.Namespace,
    manifest_rows: list[dict[str, Any]],
) -> tuple[dict[str, Any], str]:
    path = output_dir / "run_config.json"
    payload = _config_payload(args, manifest_rows)
    config_hash = _canonical_hash(payload)
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        if existing.get("config_hash") != config_hash:
            raise SystemExit(
                "Resume configuration/code differs from the frozen run. "
                f"Existing={existing.get('config_hash')}, current={config_hash}."
            )
        return existing, config_hash
    config = {
        "created_at": _now(),
        "command": shlex.join(sys.argv),
        "cwd": str(Path.cwd()),
        "config_hash": config_hash,
        **payload,
        "dart_reuse_run": str(args.dart_reuse_run) if args.dart_reuse_run else None,
        "global_reuse_run": str(args.global_reuse_run) if args.global_reuse_run else None,
        "complete_reuse_run": (
            str(args.complete_reuse_run) if args.complete_reuse_run else None
        ),
        "plot_interval_sec": args.plot_interval_sec,
    }
    _atomic_write_json(path, config)
    return config, config_hash


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-dir", type=Path, default=REPO_ROOT / "benchmarks/exp_bench_more")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--samples-per-config", type=int, default=2)
    parser.add_argument("--seed", type=int, default=20260826)
    parser.add_argument("--max-cases", type=int)
    parser.add_argument("--lambdas", type=float, nargs="+", default=[0, 0.25, 0.5, 0.75, 1])
    parser.add_argument("--timeout", type=int, default=1000)
    parser.add_argument("--threads", type=int, default=64)
    parser.add_argument("--task-workers", type=int, default=6)
    parser.add_argument("--layered-workers", type=int, default=6)
    parser.add_argument("--plot-interval-sec", type=int, default=3600)
    parser.add_argument("--dart-reuse-run", type=Path)
    parser.add_argument("--global-reuse-run", type=Path)
    parser.add_argument(
        "--complete-reuse-run",
        type=Path,
        help="reuse complete records from a semantically compatible run",
    )
    parser.add_argument(
        "--reuse-unaffected-run",
        type=Path,
        help=(
            "reuse only Default-LET, fLET-DART, and DART+Layered-Edge "
            "records after an EdgeJob-only semantic fix"
        ),
    )
    parser.add_argument(
        "--skip-global",
        action="store_true",
        help="run only the two DART+layered tradeoff methods",
    )
    parser.add_argument(
        "--dart-bin",
        type=Path,
        default=Path(os.environ.get("FLET_DART_BIN", REPO_ROOT / "LET_OPT/build/RunSingleFile/RunFLETDART.run")),
    )
    parser.add_argument(
        "--global-bin",
        type=Path,
        default=Path(os.environ.get("FLET_GLOBAL_TD_BIN", REPO_ROOT / "LET_OPT/build/RunSingleFile/RunFLETGlobalTD.run")),
    )
    parser.add_argument("--min-available-memory-gib", type=float, default=128)
    swap = parser.add_mutually_exclusive_group()
    swap.add_argument("--max-swap-used-gib", type=float, default=8)
    swap.add_argument("--max-swap-growth-gib", type=float,
                      help="limit extra swap used since launch instead of total swap")
    parser.add_argument("--fail-on-pause", action="store_true",
                        help="exit if a resource check would pause dispatch")
    parser.add_argument("--max-load", type=float, default=120)
    parser.add_argument("--resource-check-interval-sec", type=int, default=60)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--manifest-only", action="store_true")
    return parser.parse_args()


def _default_output_dir() -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return REPO_ROOT / "experiments/runs" / f"run_{stamp}-jsa_td_mda_tradeoff_prelim"


def main() -> int:
    args = _parse_args()
    if args.max_swap_growth_gib is not None:
        if not math.isfinite(args.max_swap_growth_gib) or args.max_swap_growth_gib < 0:
            raise SystemExit("--max-swap-growth-gib must be finite and nonnegative")
        args.max_swap_used_gib = _swap_used_gib() + args.max_swap_growth_gib
    args.base_dir = args.base_dir.resolve()
    args.dart_reuse_run = args.dart_reuse_run.resolve() if args.dart_reuse_run else None
    args.global_reuse_run = args.global_reuse_run.resolve() if args.global_reuse_run else None
    args.complete_reuse_run = (
        args.complete_reuse_run.resolve() if args.complete_reuse_run else None
    )
    args.reuse_unaffected_run = (
        args.reuse_unaffected_run.resolve() if args.reuse_unaffected_run else None
    )
    if args.complete_reuse_run and args.reuse_unaffected_run:
        raise SystemExit(
            "--complete-reuse-run and --reuse-unaffected-run are mutually exclusive"
        )
    args.dart_bin = args.dart_bin.resolve()
    args.global_bin = args.global_bin.resolve()
    if not 1 <= args.task_workers <= 6:
        raise SystemExit("task-workers must lie in [1,6]")
    if not 1 <= args.layered_workers <= 6:
        raise SystemExit("layered-workers must lie in [1,6]")
    if not args.lambdas or any(value < 0 or value > 1 for value in args.lambdas):
        raise SystemExit("All lambda values must lie in [0,1]")
    args.lambdas = sorted(set(float(value) for value in args.lambdas))

    output_dir = args.output_dir.resolve() if args.output_dir else _default_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "manifest.csv"
    if manifest_path.exists():
        manifest_rows = _read_manifest(manifest_path)
        if any(not Path(row["yaml_file"]).is_relative_to(args.base_dir.resolve()) for row in manifest_rows):
            raise SystemExit("Selected input directory differs from the frozen manifest")
    else:
        if args.resume:
            raise SystemExit(f"Cannot resume without frozen manifest: {manifest_path}")
        manifest_rows = _discover_manifest_rows(
            args.base_dir,
            args.samples_per_config,
            args.seed,
            args.max_cases,
        )
        _atomic_write_csv(manifest_path, manifest_rows)
    if not manifest_rows:
        raise SystemExit("No DAGs selected")

    _, config_hash = _write_or_validate_config(output_dir, args, manifest_rows)
    _copy_code_snapshot(output_dir)
    if (output_dir / "records").exists() and not args.resume:
        if any((output_dir / "records").glob("*.json")):
            raise SystemExit("Record files already exist; pass --resume")
    (output_dir / "records").mkdir(parents=True, exist_ok=True)
    (output_dir / "tmp").mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str((output_dir / "tmp").resolve())
    os.environ["FLET_DART_BIN"] = str(args.dart_bin)
    os.environ["FLET_GLOBAL_TD_BIN"] = str(args.global_bin)
    if not args.dart_bin.is_file() or not os.access(args.dart_bin, os.X_OK):
        raise SystemExit(f"DART executable is missing or not executable: {args.dart_bin}")
    if not args.skip_global and (not args.global_bin.is_file() or not os.access(args.global_bin, os.X_OK)):
        raise SystemExit(f"Global-TD executable is missing or not executable: {args.global_bin}")

    log_path = output_dir / "runner.log"
    tradeoff_methods = _enabled_tradeoff_methods(args)
    expected_count = _expected_record_count(
        len(manifest_rows),
        len(args.lambdas),
        len(tradeoff_methods),
    )
    _write_aggregates(output_dir, "initializing", expected_count, 0)
    _append_log(log_path, f"Output directory: {output_dir}")
    _append_log(
        log_path,
        f"Cases={len(manifest_rows)}, lambdas={args.lambdas}, timeout={args.timeout}s, "
        f"threads={args.threads}, workers={args.task_workers}+{args.layered_workers}, "
        f"methods={list(tradeoff_methods)}",
    )
    if args.manifest_only:
        _write_aggregates(output_dir, "manifest-only", expected_count, 0)
        return 0

    stopping = {"requested": False, "count": 0}

    def _handle_signal(signum, _frame):
        stopping["requested"] = True
        stopping["count"] += 1
        _append_log(
            log_path,
            f"Signal {signum} received; stop dispatching and wait for active cases.",
        )

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    stop_requested = lambda: bool(stopping["requested"])

    selected_inputs = {row["input_key"] for row in manifest_rows}
    base_jobs = {
        row["input_key"]: {
            "case": row,
            "config_hash": config_hash,
            "timeout_sec": args.timeout,
            "threads": args.threads,
        }
        for row in manifest_rows
    }

    if args.reuse_unaffected_run is not None:
        compatible, reason = _unaffected_reuse_compatible(
            args.reuse_unaffected_run,
            args,
        )
        if not compatible:
            raise SystemExit(f"Unaffected-record reuse run is incompatible: {reason}")
        unaffected_history = _load_unaffected_reuse_records(
            args.reuse_unaffected_run,
            selected_inputs,
            args.lambdas,
        )
        for (input_id, _method, _lambda), record in unaffected_history.items():
            if _load_valid_record(
                output_dir,
                config_hash,
                input_id,
                record["method"],
                record.get("lambda"),
            ):
                continue
            _write_record(
                output_dir,
                _rebase_reused_record(
                    record,
                    base_jobs[input_id],
                    args.reuse_unaffected_run,
                    source="reused-unaffected-period-fix",
                ),
            )
        _write_aggregates(output_dir, "reusing-unaffected-records", expected_count, 0)
        _append_log(
            log_path,
            f"Unaffected-record reuse: {len(unaffected_history)} records from "
            f"{args.reuse_unaffected_run}, methods={PERIOD_FIX_UNAFFECTED_METHODS}",
        )

    if args.complete_reuse_run is not None:
        compatible, reason = _complete_reuse_compatible(args.complete_reuse_run, args)
        if not compatible:
            raise SystemExit(f"Complete reuse run is incompatible: {reason}")
        complete_history = _load_complete_reuse_records(
            args.complete_reuse_run,
            selected_inputs,
            tradeoff_methods,
            args.lambdas,
        )
        for (input_id, _method, _lambda), record in complete_history.items():
            _write_record(
                output_dir,
                _rebase_reused_record(
                    record,
                    base_jobs[input_id],
                    args.complete_reuse_run,
                ),
            )
        _write_aggregates(output_dir, "reusing-complete-records", expected_count, 0)
        _append_log(
            log_path,
            f"Complete-record reuse: {len(complete_history)} records from "
            f"{args.complete_reuse_run}",
        )

    dart_reuse_run = (
        args.dart_reuse_run
        if _history_matches_solver_budget(args.dart_reuse_run, args.timeout, args.threads)
        else None
    )
    global_reuse_run = (
        args.global_reuse_run
        if not args.skip_global
        and _history_matches_solver_budget(args.global_reuse_run, args.timeout, args.threads)
        else None
    )
    dart_history = _load_history_by_input(
        dart_reuse_run,
        "fLET_DART_record",
        selected_inputs,
    )
    global_history = _load_global_history_by_input(global_reuse_run, selected_inputs)
    _append_log(
        log_path,
        f"Historical reuse: DART={len(dart_history)}/{len(manifest_rows)}, "
        f"global-lambda1={len(global_history)}/{len(manifest_rows)}",
    )

    for row in manifest_rows:
        job = base_jobs[row["input_key"]]
        if _load_valid_record(output_dir, config_hash, row["input_key"], "Default-LET", None):
            continue
        _write_record(output_dir, _make_default_record(job))
    _write_aggregates(output_dir, "preparing-dart", expected_count, 0)

    dart_jobs = []
    for row in manifest_rows:
        input_id = row["input_key"]
        job = dict(base_jobs[input_id], method=METHOD_DART, lambda_value=None)
        if _load_valid_record(output_dir, config_hash, input_id, METHOD_DART, None):
            continue
        reused = dart_history.get(input_id)
        if reused is not None:
            record = _record_from_flet_solution(
                job,
                METHOD_DART,
                None,
                reused,
                "reused-historical",
                0.0,
            )
            record["reuse_source"] = reused.get("reuse_source")
            _write_record(output_dir, record)
        else:
            dart_jobs.append(job)
    _write_aggregates(output_dir, "running-dart", expected_count, 0)

    if dart_jobs and not stop_requested():
        _run_lane(
            dart_jobs,
            _run_dart_worker,
            args.task_workers,
            args,
            output_dir,
            config_hash,
            expected_count,
            stop_requested,
            log_path,
        )
    if stop_requested():
        _write_aggregates(output_dir, "interrupted", expected_count, 0)
        return 130

    task_jobs = []
    layered_jobs = []
    for row in manifest_rows:
        input_id = row["input_key"]
        default_record = _load_valid_record(
            output_dir, config_hash, input_id, "Default-LET", None
        )
        dart_record = _load_valid_record(
            output_dir, config_hash, input_id, METHOD_DART, None
        )
        if default_record is None or dart_record is None:
            continue
        try:
            start_name, start_solution, a_dart, dart_start_td = _selected_start(
                default_record,
                dart_record,
            )
        except ValueError as exc:
            _append_log(log_path, f"Skip tradeoff cases for {row['relative_yaml']}: {exc}")
            continue
        a_let = float(default_record["actual_mda"])
        for lambda_value in args.lambdas:
            mda_bound = a_dart + lambda_value * (a_let - a_dart)
            common = {
                **base_jobs[input_id],
                "lambda": lambda_value,
                "mda_bound": mda_bound,
                "a_dart": a_dart,
                "a_let": a_let,
                "dart_start_td": dart_start_td,
                "start_name": start_name,
                "start_solution": start_solution,
            }
            if not args.skip_global and not _load_valid_record(
                output_dir, config_hash, input_id, METHOD_GLOBAL, lambda_value
            ):
                reused_global = global_history.get(input_id) if math.isclose(lambda_value, 1.0) else None
                if reused_global is not None:
                    record = _record_from_flet_solution(
                        common,
                        METHOD_GLOBAL,
                        lambda_value,
                        reused_global,
                        "reused-historical",
                        0.0,
                    )
                    record["reuse_source"] = reused_global.get("reuse_source")
                    _attach_budget_validation(record, common)
                    if record.get("mda_bound_violation"):
                        task_jobs.append(dict(common, method=METHOD_GLOBAL))
                    else:
                        _write_record(output_dir, record)
                else:
                    task_jobs.append(dict(common, method=METHOD_GLOBAL))
            for method, kind in ((METHOD_EDGE, "perEdge"), (METHOD_EDGE_JOB, "perEdgeJob")):
                if _load_valid_record(
                    output_dir, config_hash, input_id, method, lambda_value
                ):
                    continue
                layered_jobs.append(dict(common, method=method, layered_kind=kind))

    _write_aggregates(output_dir, "running-tradeoff", expected_count, 0)
    _append_log(
        log_path,
        f"Pending tradeoff jobs: task-level={len(task_jobs)}, layered={len(layered_jobs)}",
    )
    _run_two_lanes(
        task_jobs,
        layered_jobs,
        args,
        output_dir,
        expected_count,
        stop_requested,
        log_path,
    )
    state = "interrupted" if stop_requested() else "completed"
    _write_aggregates(output_dir, state, expected_count, 0)
    _append_log(log_path, f"Runner state: {state}")
    return 130 if stop_requested() else 0


if __name__ == "__main__":
    raise SystemExit(main())
