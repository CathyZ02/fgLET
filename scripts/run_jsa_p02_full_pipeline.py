#!/usr/bin/env python3
"""Complete the P0-2 ablation with concurrent model building and solving."""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import shlex
import shutil
import signal
import sys
import time
import traceback
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import jsa_candidate_global_model as global_model
from scripts import run_jsa_candidate_global_ablation as base
from scripts import run_jsa_p02_staged_retry as staged


SCHEMA_VERSION = 1
STOP_REQUESTED = False


def _signal_handler(_signum, _frame) -> None:
    global STOP_REQUESTED
    STOP_REQUESTED = True


def _source_record(source_run: Path, input_id: str, method: str) -> dict[str, Any] | None:
    record = base._read_record_by_input(source_run, input_id, method)
    return record if record and record.get("complete") is True else None


def _import_source_records(
    source_run: Path,
    output_dir: Path,
    manifest: list[dict[str, Any]],
    config_hash: str,
) -> Counter:
    imported: Counter = Counter()
    for case in manifest:
        for method in base.METHODS:
            if base._load_record(output_dir, config_hash, case["input_key"], method):
                continue
            record = _source_record(source_run, case["input_key"], method)
            if record is None:
                continue
            if method == base.METHOD_GLOBAL and record.get("status") == "skipped-model-too-large":
                continue
            original_config_hash = record.get("config_hash")
            record = dict(record)
            record.update({
                "schema_version": base.SCHEMA_VERSION,
                "config_hash": config_hash,
                "case_index": case["case_index"],
                "configuration": case["configuration"],
                "n_tasks": case["n_tasks"],
                "max_in_out": case["max_in_out"],
                "yaml_file": case["yaml_file"],
                "relative_yaml": case["relative_yaml"],
                "reused_from": str(source_run),
                "reused_from_config_hash": original_config_hash,
                "imported_at": base._now(),
            })
            base._write_record(output_dir, record)
            imported[method] += 1
    return imported


def _global_build_failure_record(
    result: dict[str, Any],
    case: dict[str, Any],
    config_hash: str,
    timeout_sec: int,
    threads: int,
) -> dict[str, Any]:
    baseline = result.get("baseline") or base._default_metrics(case["yaml_file"])
    record = base._base_record(
        {
            "case": case,
            "method": base.METHOD_GLOBAL,
            "config_hash": config_hash,
            "timeout_sec": timeout_sec,
            "threads": threads,
        },
        baseline,
    )
    status = result.get("status", "build-exception")
    record.update({
        "status": status,
        "raw_status": status,
        "valid": False,
        "validation_status": (
            "model-size-limit"
            if status == "skipped-model-too-large"
            else "build-failed"
        ),
        "solver_certified_optimal": False,
        "build_time_sec": result.get("build_time_sec"),
        "optimization_time_sec": result.get("build_time_sec"),
        "wall_time_sec": result.get("build_time_sec"),
        "size_limit_dimension": result.get("size_limit_dimension"),
        "size_limit": result.get("size_limit"),
        "attempted_size": result.get("attempted_size"),
        "model_size": {
            "variable_count": result.get("variable_count"),
            "constraint_count": result.get("constraint_count"),
        },
        "error": result.get("error"),
        "traceback": result.get("traceback"),
    })
    return record


def _config(args: argparse.Namespace, manifest: list[dict[str, Any]]) -> tuple[dict, str]:
    dependencies = (
        REPO_ROOT / "FgLET.py",
        REPO_ROOT / "libfglet.so",
        REPO_ROOT / "scripts/jsa_candidate_global_model.so",
        REPO_ROOT / "scripts/jsa_p02_cplex_solver.cpp",
        REPO_ROOT / "scripts/numbered_inputs.py",
        REPO_ROOT / "scripts/run_jsa_candidate_global_ablation.py",
        REPO_ROOT / "scripts/run_jsa_p02_staged_retry.py",
        Path(__file__).resolve(),
    )
    payload = {
        "schema_version": SCHEMA_VERSION,
        "experiment": "jsa_p0_2_pipelined_global_vs_layered",
        "source_run": str(args.source_run),
        "manifest_hash": base._manifest_hash(manifest),
        "timeout_sec": args.timeout,
        "threads": args.threads,
        "build_workers": args.build_workers,
        "build_threads_per_worker": 1,
        "solve_workers": args.solve_workers,
        "pipeline": "build-and-solve-concurrently",
        "max_variables": args.max_variables,
        "max_constraints": args.max_constraints,
        "size_limit_policy": "abort-during-construction-at-first-crossing",
        "optimization_time_definition": "stage1_build_time_sec + stage2_time_sec",
        "candidate_edges": "source+fork-outgoing-and-sink-reaching",
        "granularity": "EdgeJob",
        "initial_assignment": "default-LET",
        "mda_bound": "default-LET-MDA",
        "signed_offsets": True,
        "completion": "periodic-linear-interpolation",
        "full_dag_mda_guard": True,
        "methods": list(base.METHODS),
        "dependency_sha256": {
            path.relative_to(REPO_ROOT).as_posix(): base._sha256_file(path)
            for path in dependencies
        },
    }
    config_hash = base._canonical_hash(payload)
    return {"config_hash": config_hash, **payload}, config_hash


def _write_pipeline_progress(
    output_dir: Path,
    state: str,
    manifest: list[dict[str, Any]],
    config_hash: str,
    build_queued: int,
    build_active: int,
    global_solve_queued: int,
    layered_queued: int,
    solve_active: int,
) -> None:
    records = base._all_records(output_dir)
    method_counts = Counter(record.get("method") for record in records)
    status_counts = Counter(record.get("status") for record in records)
    built = 0
    for path in (output_dir / "build_cache").glob("*.json"):
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        built += int(
            cached.get("complete") is True
            and cached.get("config_hash") == config_hash
            and cached.get("status") == "model-built"
        )
    base._atomic_write_json(output_dir / "pipeline_progress.json", {
        "updated_at": base._now(),
        "state": state,
        "total_cases": len(manifest),
        "expected_records": len(manifest) * len(base.METHODS),
        "completed_records": len(records),
        "global_records": method_counts.get(base.METHOD_GLOBAL, 0),
        "layered_records": method_counts.get(base.METHOD_LAYERED, 0),
        "cached_global_models": built,
        "build_queued": build_queued,
        "build_active": build_active,
        "global_solve_queued": global_solve_queued,
        "layered_queued": layered_queued,
        "solve_active": solve_active,
        "status_counts": dict(status_counts),
    })


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-run", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=1000)
    parser.add_argument("--threads", type=int, default=64)
    parser.add_argument("--build-workers", type=int, default=6)
    parser.add_argument("--solve-workers", type=int, default=3)
    parser.add_argument("--max-variables", type=int, default=1_000_000)
    parser.add_argument("--max-constraints", type=int, default=2_000_000)
    parser.add_argument("--checkpoint-sec", type=int, default=60)
    parser.add_argument("--resume", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    args.output_dir = args.output_dir.resolve()
    args.source_run = args.source_run.resolve()
    if not 1 <= args.build_workers <= 6:
        raise SystemExit("--build-workers must lie in [1,6]")
    if not 1 <= args.solve_workers <= 3:
        raise SystemExit("--solve-workers must lie in [1,3]")

    manifest_path = args.output_dir / "manifest.csv"
    if not manifest_path.is_file():
        raise SystemExit(f"missing manifest: {manifest_path}")
    manifest = base._read_manifest(manifest_path)
    config, config_hash = _config(args, manifest)

    for name in ("records", "model_cache", "build_cache", "tmp", "code_snapshot"):
        (args.output_dir / name).mkdir(parents=True, exist_ok=True)
    config_path = args.output_dir / "run_config.json"
    if config_path.exists():
        existing = json.loads(config_path.read_text(encoding="utf-8"))
        if existing.get("config_hash") != config_hash:
            raise SystemExit("resume configuration or code differs from run_config.json")
    else:
        config.update({
            "created_at": base._now(),
            "command": shlex.join(sys.argv),
            "cwd": str(Path.cwd()),
        })
        base._atomic_write_json(config_path, config)

    for relative in (
        "FgLET.py",
        "libfglet.so",
        "scripts/jsa_candidate_global_model.so",
        "scripts/jsa_p02_cplex_solver.cpp",
        "scripts/run_jsa_candidate_global_ablation.py",
        "scripts/numbered_inputs.py",
        "scripts/run_jsa_p02_staged_retry.py",
        "scripts/run_jsa_p02_full_pipeline.py",
        "scripts/plot_jsa_candidate_global_ablation.py",
    ):
        source = REPO_ROOT / relative
        target = args.output_dir / "code_snapshot" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copy2(source, target)

    global_model.compile_p02_cplex_solver()
    imported = _import_source_records(
        args.source_run, args.output_dir, manifest, config_hash
    )
    log_path = args.output_dir / "runner.log"
    base._append_log(log_path, f"Imported source records: {dict(imported)}")

    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    build_queue: deque[dict[str, Any]] = deque()
    global_solve_queue: deque[dict[str, Any]] = deque()
    layered_queue: deque[dict[str, Any]] = deque()
    for case in manifest:
        if not base._load_record(
            args.output_dir, config_hash, case["input_key"], base.METHOD_LAYERED
        ):
            layered_queue.append({
                "case": case,
                "method": base.METHOD_LAYERED,
                "config_hash": config_hash,
                "timeout_sec": args.timeout,
                "threads": args.threads,
                "tmp_dir": str(args.output_dir / "tmp"),
                "max_variables": args.max_variables,
                "max_constraints": args.max_constraints,
            })

        if base._load_record(
            args.output_dir, config_hash, case["input_key"], base.METHOD_GLOBAL
        ):
            continue
        cache = staged._load_cache(args.output_dir, config_hash, case["input_key"])
        if cache is not None:
            global_solve_queue.append({
                "case": case,
                "cache": cache,
                "config_hash": config_hash,
                "output_dir": str(args.output_dir),
                "timeout_sec": args.timeout,
                "threads": args.threads,
            })
            continue
        model_path, _ = staged._cache_paths(args.output_dir, case["input_key"])
        build_queue.append({
            "case": case,
            "config_hash": config_hash,
            "output_dir": str(args.output_dir),
            "model_path": str(model_path),
            "tmp_dir": str(args.output_dir / "tmp"),
            "max_variables": args.max_variables,
            "max_constraints": args.max_constraints,
        })

    expected_records = len(manifest) * len(base.METHODS)
    base._write_aggregates(args.output_dir, "pipelined", expected_records, 0)
    last_checkpoint = 0.0

    build_executor = ProcessPoolExecutor(
        max_workers=args.build_workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=staged._stage1_initializer,
    )
    solve_executor = ProcessPoolExecutor(
        max_workers=args.solve_workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=staged._stage2_initializer,
    )
    build_futures: dict[Any, dict[str, Any]] = {}
    solve_futures: dict[Any, tuple[str, dict[str, Any]]] = {}

    try:
        while build_queue or global_solve_queue or layered_queue or build_futures or solve_futures:
            if not STOP_REQUESTED:
                while build_queue and len(build_futures) < args.build_workers:
                    job = build_queue.popleft()
                    future = build_executor.submit(staged._build_worker, job)
                    build_futures[future] = job
                    base._append_log(
                        log_path,
                        f"Start build case={job['case']['case_index']} "
                        f"{job['case']['relative_yaml']}",
                    )

                while len(solve_futures) < args.solve_workers:
                    if global_solve_queue:
                        job = global_solve_queue.popleft()
                        future = solve_executor.submit(staged._global_record_from_cache, job)
                        kind = "global"
                    elif layered_queue:
                        job = layered_queue.popleft()
                        future = solve_executor.submit(base._run_job, job)
                        kind = "layered"
                    else:
                        break
                    solve_futures[future] = (kind, job)
                    base._append_log(
                        log_path,
                        f"Start {kind} case={job['case']['case_index']} "
                        f"{job['case']['relative_yaml']}",
                    )

            futures = list(build_futures) + list(solve_futures)
            if not futures:
                break
            completed, _ = wait(futures, timeout=5, return_when=FIRST_COMPLETED)
            for future in completed:
                if future in build_futures:
                    job = build_futures.pop(future)
                    try:
                        result = future.result()
                    except Exception as exc:
                        result = {
                            "complete": True,
                            "config_hash": config_hash,
                            "dag_sha256": job["case"]["dag_sha256"],
                            "input_key": job["case"]["input_key"],
                            "case_index": job["case"]["case_index"],
                            "status": "build-exception",
                            "error": str(exc),
                            "traceback": traceback.format_exc(),
                        }
                    _, metadata_path = staged._cache_paths(
                        args.output_dir, result["input_key"]
                    )
                    staged._write_cache(metadata_path, result)
                    if result.get("status") == "model-built":
                        global_solve_queue.append({
                            "case": job["case"],
                            "cache": result,
                            "config_hash": config_hash,
                            "output_dir": str(args.output_dir),
                            "timeout_sec": args.timeout,
                            "threads": args.threads,
                        })
                    else:
                        record = _global_build_failure_record(
                            result, job["case"], config_hash, args.timeout, args.threads
                        )
                        base._write_record(args.output_dir, record)
                    base._append_log(
                        log_path,
                        f"Finish build case={job['case']['case_index']} "
                        f"status={result.get('status')}",
                    )
                else:
                    kind, job = solve_futures.pop(future)
                    try:
                        record = future.result()
                    except Exception as exc:
                        record = _global_build_failure_record(
                            {
                                "status": f"{kind}-worker-exception",
                                "error": str(exc),
                                "traceback": traceback.format_exc(),
                            },
                            job["case"], config_hash, args.timeout, args.threads,
                        )
                        record["method"] = (
                            base.METHOD_GLOBAL if kind == "global" else base.METHOD_LAYERED
                        )
                    base._write_record(args.output_dir, record)
                    base._append_log(
                        log_path,
                        f"Finish {kind} case={job['case']['case_index']} "
                        f"status={record.get('status')}",
                    )

            now = time.monotonic()
            if now - last_checkpoint >= args.checkpoint_sec:
                base._write_aggregates(args.output_dir, "pipelined", expected_records, len(futures))
                _write_pipeline_progress(
                    args.output_dir,
                    "pipelined",
                    manifest,
                    config_hash,
                    len(build_queue),
                    len(build_futures),
                    len(global_solve_queue),
                    len(layered_queue),
                    len(solve_futures),
                )
                last_checkpoint = now

            if STOP_REQUESTED and not build_futures and not solve_futures:
                break
    finally:
        build_executor.shutdown(wait=True, cancel_futures=True)
        solve_executor.shutdown(wait=True, cancel_futures=True)

    complete = not any((
        STOP_REQUESTED,
        build_queue,
        global_solve_queue,
        layered_queue,
        build_futures,
        solve_futures,
    ))
    state = "complete" if complete else "interrupted"
    base._write_aggregates(args.output_dir, state, expected_records, 0)
    _write_pipeline_progress(
        args.output_dir,
        state,
        manifest,
        config_hash,
        len(build_queue),
        0,
        len(global_solve_queue),
        len(layered_queue),
        0,
    )
    base._append_log(log_path, f"Full pipeline state={state}")
    print(args.output_dir)
    return 0 if complete else 130


if __name__ == "__main__":
    raise SystemExit(main())
