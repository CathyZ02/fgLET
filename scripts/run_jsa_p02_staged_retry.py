#!/usr/bin/env python3
"""Run a resumable two-stage retry for cached P0-2 Global MILPs."""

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
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import FgLET
from scripts import jsa_candidate_global_model as global_model
from scripts import run_jsa_candidate_global_ablation as base


SCHEMA_VERSION = 1
STOP_REQUESTED = False


def _cache_paths(output_dir: Path, input_id: str) -> tuple[Path, Path]:
    stem = input_id
    return (
        output_dir / "model_cache" / f"{stem}.sparse",
        output_dir / "build_cache" / f"{stem}.json",
    )


def _write_cache(path: Path, value: dict[str, Any]) -> None:
    base._atomic_write_json(path, value)


def _load_cache(
    output_dir: Path, config_hash: str, input_id: str
) -> dict[str, Any] | None:
    model_path, metadata_path = _cache_paths(output_dir, input_id)
    candidates = ([metadata_path] if metadata_path.is_file()
                  else sorted((output_dir / "build_cache").glob("?" * 20 + ".json")))
    for candidate in candidates:
        try:
            cached = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        path = output_dir / cached.get("model_file", str(model_path))
        if (cached.get("complete") is True
                and cached.get("config_hash") == config_hash
                and base.input_key(cached) == input_id
                and cached.get("status") == "model-built"
                and path.is_file()
                and cached.get("model_sha256") == base._sha256_file(path)):
            cached["input_key"] = input_id
            return cached
    return None


def _import_model_caches(
    source_run: Path,
    output_dir: Path,
    manifest: list[dict[str, Any]],
    config_hash: str,
) -> int:
    source_config = json.loads(
        (source_run / "run_config.json").read_text(encoding="utf-8")
    )
    source_config_hash = source_config["config_hash"]
    current_dependencies = {
        "FgLET.py": base._sha256_file(REPO_ROOT / "FgLET.py"),
        "libfglet.so": base._sha256_file(REPO_ROOT / "libfglet.so"),
        "scripts/jsa_candidate_global_model.so": base._sha256_file(
            REPO_ROOT / "scripts/jsa_candidate_global_model.so"
        ),
    }
    source_dependencies = source_config.get("dependency_sha256", {})
    mismatches = [
        name
        for name, digest in current_dependencies.items()
        if source_dependencies.get(name) != digest
    ]
    if mismatches:
        raise RuntimeError(
            "cached model was built by different model-generation code: "
            + ", ".join(mismatches)
        )

    imported = 0
    for case in manifest:
        if _load_cache(output_dir, config_hash, case["input_key"]):
            continue
        source_cache = _load_cache(
            source_run, source_config_hash, case["input_key"]
        )
        if source_cache is None:
            continue
        source_model = source_run / source_cache["model_file"]
        target_model, target_metadata = _cache_paths(
            output_dir, case["input_key"]
        )
        target_model.parent.mkdir(parents=True, exist_ok=True)
        if target_model.exists():
            raise RuntimeError(f"refusing to replace existing model cache: {target_model}")
        try:
            os.link(source_model, target_model)
            reuse_mode = "hard-link"
        except OSError:
            shutil.copy2(source_model, target_model)
            reuse_mode = "copy"
        imported_cache = dict(source_cache)
        imported_cache.update({
            "config_hash": config_hash,
            "model_file": target_model.relative_to(output_dir).as_posix(),
            "reused_model_from": str(source_model),
            "reused_model_from_config_hash": source_config_hash,
            "model_reuse_mode": reuse_mode,
            "imported_at": base._now(),
        })
        _write_cache(target_metadata, imported_cache)
        imported += 1
    return imported


def _stage1_initializer() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[name] = "1"


def _stage2_initializer() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)


def _build_worker(job: dict[str, Any]) -> dict[str, Any]:
    os.environ["TMPDIR"] = job["tmp_dir"]
    Path(job["tmp_dir"]).mkdir(parents=True, exist_ok=True)
    case = job["case"]
    model_path = Path(job["model_path"])
    model_path.unlink(missing_ok=True)
    started = time.perf_counter()
    try:
        fg = FgLET.load_dag_from_yaml(case["yaml_file"])
        sink = fg.chains[0][-1].name
        min_td, avg_td, max_td = fg.TD_summary(sink)
        mda_bound = FgLET._sink_max_da_over_chains(fg, sink)
        raw = global_model.solve_global(
            fg,
            case["yaml_file"],
            mda_bound=mda_bound,
            max_variables=job["max_variables"],
            max_constraints=job["max_constraints"],
            model_cache_path=str(model_path),
            build_only=True,
        )
        status = raw.get("status", "unknown")
        result = {
            "schema_version": SCHEMA_VERSION,
            "complete": True,
            "config_hash": job["config_hash"],
            "dag_sha256": case["dag_sha256"],
            "input_key": case["input_key"],
            "case_index": case["case_index"],
            "relative_yaml": case["relative_yaml"],
            "configuration": case["configuration"],
            "n_tasks": case["n_tasks"],
            "status": status,
            "build_time_sec": raw.get("build_time_sec", time.perf_counter() - started),
            "variable_count": raw.get("variable_count"),
            "constraint_count": raw.get("constraint_count"),
            "size_limit_dimension": raw.get("size_limit_dimension"),
            "size_limit": raw.get("size_limit"),
            "attempted_size": raw.get("attempted_size"),
            "baseline": {
                "sink_task": sink,
                "min_td": min_td,
                "avg_td": avg_td,
                "max_td": max_td,
                "max_mda": mda_bound,
            },
        }
        if status == "model-built":
            result.update({
                "model_file": model_path.relative_to(job["output_dir"]).as_posix(),
                "model_size_bytes": model_path.stat().st_size,
                "model_sha256": base._sha256_file(model_path),
                "model_metadata": raw["model_metadata"],
            })
        else:
            model_path.unlink(missing_ok=True)
            result["error"] = raw.get("error")
        return result
    except Exception as exc:
        model_path.unlink(missing_ok=True)
        return {
            "schema_version": SCHEMA_VERSION,
            "complete": True,
            "config_hash": job["config_hash"],
            "dag_sha256": case["dag_sha256"],
            "input_key": case["input_key"],
            "case_index": case["case_index"],
            "relative_yaml": case["relative_yaml"],
            "configuration": case["configuration"],
            "n_tasks": case["n_tasks"],
            "status": "build-exception",
            "build_time_sec": time.perf_counter() - started,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        }


def _global_record_from_cache(job: dict[str, Any]) -> dict[str, Any]:
    case = job["case"]
    cache = job["cache"]
    baseline = base._default_metrics(case["yaml_file"])
    record = base._base_record(
        {
            "case": case,
            "method": base.METHOD_GLOBAL,
            "config_hash": job["config_hash"],
            "timeout_sec": job["timeout_sec"],
            "threads": job["threads"],
        },
        baseline,
    )
    started = time.perf_counter()
    try:
        model_path = Path(job["output_dir"]) / cache["model_file"]
        if base._sha256_file(model_path) != cache["model_sha256"]:
            raise RuntimeError("cached sparse model checksum mismatch")
        fg = FgLET.load_dag_from_yaml(case["yaml_file"])
        expected_edges = sorted(global_model.candidate_edges(fg, case["yaml_file"]))
        expected_text = sorted("->".join(edge) for edge in expected_edges)
        raw = global_model.solve_global_cached(
            fg,
            str(model_path),
            cache["model_metadata"],
            timeout_sec=job["timeout_sec"],
            threads=job["threads"],
        )
        sink = baseline["sink_task"]
        min_td, avg_td, max_td = fg.TD_summary(sink)
        max_mda = FgLET._sink_max_da_over_chains(fg, sink)
        read_order = global_model.read_order_violations(fg, expected_edges)
        mda_violation = max_mda is None or max_mda > baseline["max_mda"] + 1e-12
        objective_mismatch = (
            raw.get("status") == "optimal"
            and not raw.get("objective_z_matches_real_maxTD", False)
        )
        valid = bool(
            raw.get("valid", True)
            and max_td is not None
            and max_mda is not None
            and not mda_violation
            and not read_order
            and not objective_mismatch
        )
        model_size = {
            key: raw.get(key)
            for key in (
                "q_variable_count", "binary_variable_count", "variable_count",
                "constraint_count", "source_tuple_count", "read_option_event_count",
            )
        }
        optimization_time = float(raw["optimization_time_sec"])
        record.update({
            "status": raw.get("status", "unknown"),
            "raw_status": raw.get("status"),
            "valid": valid,
            "validation_status": "ok" if valid else "independent-evaluation-failed",
            "solver_certified_optimal": raw.get("status") == "optimal",
            "build_time_sec": raw.get("build_time_sec"),
            "stage2_time_sec": raw.get("stage2_time_sec"),
            "solver_time_sec": raw.get("solver_time_sec"),
            "model_import_overhead_sec": max(
                0.0,
                float(raw.get("stage2_time_sec") or 0)
                - float(raw.get("solver_time_sec") or 0),
            ),
            "postprocess_time_sec": raw.get("postprocess_time_sec"),
            "optimization_time_sec": optimization_time,
            "wall_time_sec": optimization_time,
            "pipeline_worker_time_sec": time.perf_counter() - started,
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
            "optimized_edges_reported": sorted(raw.get("optimized_edges", [])),
            "solver_objective": raw.get("solver_objective"),
            "solver_best_bound": raw.get("solver_best_bound"),
            "solver_mip_gap": raw.get("solver_mip_gap"),
            "solver_td_lower_bound": raw.get("solver_td_lower_bound"),
            "solver_td_absolute_gap": raw.get("solver_td_absolute_gap"),
            "incumbent_td": max_td,
            "model_size": model_size,
            "model_cache_sha256": cache["model_sha256"],
            "raw_solution": raw,
        })
    except Exception as exc:
        record.update({
            "status": "solver-error",
            "valid": False,
            "validation_status": "exception",
            "build_time_sec": cache.get("build_time_sec"),
            "pipeline_worker_time_sec": time.perf_counter() - started,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        })
    return record


def _run_pool(
    jobs: list[dict[str, Any]],
    workers: int,
    worker: Callable[[dict[str, Any]], dict[str, Any]],
    initializer: Callable[[], None],
    on_result: Callable[[dict[str, Any]], None],
    log_path: Path,
    stage_name: str,
) -> bool:
    job_iter = iter(jobs)
    futures: dict[Any, dict[str, Any]] = {}
    exhausted = False
    executor = ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=initializer,
    )
    try:
        while True:
            if not STOP_REQUESTED and not exhausted:
                while len(futures) < workers:
                    try:
                        job = next(job_iter)
                    except StopIteration:
                        exhausted = True
                        break
                    future = executor.submit(worker, job)
                    futures[future] = job
                    base._append_log(
                        log_path,
                        f"Start {stage_name} case={job['case']['case_index']} "
                        f"{job['case']['relative_yaml']}",
                    )
            if not futures:
                break
            completed, _ = wait(futures, timeout=5, return_when=FIRST_COMPLETED)
            for future in completed:
                job = futures.pop(future)
                try:
                    result = future.result()
                except Exception as exc:
                    result = {
                        "status": "worker-exception",
                        "case_index": job["case"]["case_index"],
                        "dag_sha256": job["case"]["dag_sha256"],
                        "input_key": job["case"]["input_key"],
                        "error": str(exc),
                        "traceback": traceback.format_exc(),
                    }
                on_result(result)
                base._append_log(
                    log_path,
                    f"Finish {stage_name} case={job['case']['case_index']} "
                    f"status={result.get('status')}",
                )
        return not STOP_REQUESTED
    finally:
        executor.shutdown(wait=True, cancel_futures=True)


def _import_layered_records(
    source_run: Path,
    output_dir: Path,
    manifest: list[dict[str, Any]],
    config_hash: str,
) -> int:
    source_config = json.loads(
        (source_run / "run_config.json").read_text(encoding="utf-8")
    )
    imported = 0
    for case in manifest:
        if base._load_record(
            output_dir, config_hash, case["input_key"], base.METHOD_LAYERED
        ):
            continue
        source_record = base._load_record(
            source_run,
            source_config["config_hash"],
            case["input_key"],
            base.METHOD_LAYERED,
        )
        if source_record is None:
            raise RuntimeError(
                f"missing source Layered record for {case['relative_yaml']}"
            )
        record = dict(source_record)
        record.update({
            "config_hash": config_hash,
            "case_index": case["case_index"],
            "configuration": case["configuration"],
            "n_tasks": case["n_tasks"],
            "max_in_out": case["max_in_out"],
            "yaml_file": case["yaml_file"],
            "relative_yaml": case["relative_yaml"],
            "reused_from": str(source_run),
            "reused_from_config_hash": source_config["config_hash"],
            "imported_at": base._now(),
        })
        base._write_record(output_dir, record)
        imported += 1
    return imported


def _write_stage_progress(
    output_dir: Path,
    state: str,
    manifest: list[dict[str, Any]],
    config_hash: str,
    active_jobs: int = 0,
) -> None:
    built = sum(
        _load_cache(output_dir, config_hash, case["input_key"]) is not None
        for case in manifest
    )
    solved = sum(
        base._load_record(
            output_dir, config_hash, case["input_key"], base.METHOD_GLOBAL
        ) is not None
        for case in manifest
    )
    base._atomic_write_json(output_dir / "staged_progress.json", {
        "updated_at": base._now(),
        "state": state,
        "total_cases": len(manifest),
        "stage1_cached_models": built,
        "stage1_remaining": len(manifest) - built,
        "stage2_completed_models": solved,
        "stage2_remaining": len(manifest) - solved,
        "active_jobs": active_jobs,
    })


def _signal_handler(_signum, _frame) -> None:
    global STOP_REQUESTED
    STOP_REQUESTED = True


def _config(
    args: argparse.Namespace, manifest: list[dict[str, Any]]
) -> tuple[dict[str, Any], str]:
    dependencies = (
        REPO_ROOT / "FgLET.py",
        REPO_ROOT / "libfglet.so",
        REPO_ROOT / "scripts/jsa_candidate_global_model.so",
        REPO_ROOT / "scripts/jsa_p02_cplex_solver.cpp",
        REPO_ROOT / "scripts/numbered_inputs.py",
        REPO_ROOT / "scripts/run_jsa_candidate_global_ablation.py",
        Path(__file__).resolve(),
    )
    payload = {
        "schema_version": SCHEMA_VERSION,
        "experiment": "jsa_p0_2_near_threshold_staged_retry",
        "source_run": str(args.source_run),
        "model_cache_source_run": (
            str(args.model_cache_source_run)
            if args.model_cache_source_run is not None
            else None
        ),
        "manifest_hash": base._manifest_hash(manifest),
        "timeout_sec": args.timeout,
        "threads": args.threads,
        "stage1_workers": args.build_workers,
        "stage1_threads_per_worker": 1,
        "stage2_workers": args.solve_workers,
        "max_variables": args.max_variables,
        "max_constraints": args.max_constraints,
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


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-run", type=Path, required=True)
    parser.add_argument(
        "--model-cache-source-run",
        type=Path,
        help="reuse compatible stage-one sparse models from this P0-2 run",
    )
    parser.add_argument("--timeout", type=int, default=1000)
    parser.add_argument("--threads", type=int, default=64)
    parser.add_argument("--build-workers", type=int, default=6)
    parser.add_argument("--solve-workers", type=int, default=3)
    parser.add_argument("--max-variables", type=int, default=1_000_000)
    parser.add_argument("--max-constraints", type=int, default=2_000_000)
    parser.add_argument("--resume", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    args.output_dir = args.output_dir.resolve()
    args.source_run = args.source_run.resolve()
    if args.model_cache_source_run is not None:
        args.model_cache_source_run = args.model_cache_source_run.resolve()
    if not 1 <= args.build_workers <= 6:
        raise SystemExit("--build-workers must lie in [1,6]")
    if not 1 <= args.solve_workers <= 3:
        raise SystemExit("--solve-workers must lie in [1,3]")
    manifest_path = args.output_dir / "manifest.csv"
    if not manifest_path.is_file():
        raise SystemExit(f"missing prepared manifest: {manifest_path}")
    manifest = base._read_manifest(manifest_path)
    config, config_hash = _config(args, manifest)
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

    for name in ("records", "model_cache", "build_cache", "tmp", "code_snapshot"):
        (args.output_dir / name).mkdir(parents=True, exist_ok=True)
    for relative in (
        "FgLET.py",
        "libfglet.so",
        "scripts/jsa_candidate_global_model.so",
        "scripts/jsa_p02_cplex_solver.cpp",
        "scripts/numbered_inputs.py",
        "scripts/run_jsa_candidate_global_ablation.py",
        "scripts/run_jsa_p02_staged_retry.py",
    ):
        source = REPO_ROOT / relative
        target = args.output_dir / "code_snapshot" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copy2(source, target)

    global_model.compile_p02_cplex_solver()
    imported_models = 0
    if args.model_cache_source_run is not None:
        imported_models = _import_model_caches(
            args.model_cache_source_run,
            args.output_dir,
            manifest,
            config_hash,
        )
    imported = _import_layered_records(
        args.source_run, args.output_dir, manifest, config_hash
    )
    base._append_log(
        args.output_dir / "runner.log",
        f"Imported {imported_models} model caches and {imported} Layered records; "
        f"staged retry cases={len(manifest)}",
    )
    signal.signal(signal.SIGINT, _signal_handler)
    signal.signal(signal.SIGTERM, _signal_handler)

    build_jobs = []
    for case in manifest:
        if _load_cache(args.output_dir, config_hash, case["input_key"]):
            continue
        model_path, _ = _cache_paths(args.output_dir, case["input_key"])
        build_jobs.append({
            "case": case,
            "config_hash": config_hash,
            "output_dir": str(args.output_dir),
            "model_path": str(model_path),
            "tmp_dir": str(args.output_dir / "tmp"),
            "max_variables": args.max_variables,
            "max_constraints": args.max_constraints,
        })

    def on_build(result: dict[str, Any]) -> None:
        _, metadata_path = _cache_paths(args.output_dir, result["input_key"])
        _write_cache(metadata_path, result)
        _write_stage_progress(
            args.output_dir, "building", manifest, config_hash
        )

    _write_stage_progress(args.output_dir, "building", manifest, config_hash)
    if build_jobs and not _run_pool(
        build_jobs,
        args.build_workers,
        _build_worker,
        _stage1_initializer,
        on_build,
        args.output_dir / "runner.log",
        "stage1-build",
    ):
        _write_stage_progress(args.output_dir, "interrupted-stage1", manifest, config_hash)
        return 130

    failed_builds = [
        case for case in manifest
        if _load_cache(args.output_dir, config_hash, case["input_key"]) is None
    ]
    if failed_builds:
        _write_stage_progress(args.output_dir, "stage1-failed", manifest, config_hash)
        raise SystemExit(f"stage one failed for {len(failed_builds)} cases")

    solve_jobs = []
    for case in manifest:
        if base._load_record(
            args.output_dir, config_hash, case["input_key"], base.METHOD_GLOBAL
        ):
            continue
        solve_jobs.append({
            "case": case,
            "cache": _load_cache(args.output_dir, config_hash, case["input_key"]),
            "config_hash": config_hash,
            "output_dir": str(args.output_dir),
            "timeout_sec": args.timeout,
            "threads": args.threads,
        })

    expected_records = len(manifest) * len(base.METHODS)

    def on_solve(record: dict[str, Any]) -> None:
        base._write_record(args.output_dir, record)
        base._write_aggregates(
            args.output_dir, "solving", expected_records, 0
        )
        _write_stage_progress(
            args.output_dir, "solving", manifest, config_hash
        )

    _write_stage_progress(args.output_dir, "solving", manifest, config_hash)
    if solve_jobs and not _run_pool(
        solve_jobs,
        args.solve_workers,
        _global_record_from_cache,
        _stage2_initializer,
        on_solve,
        args.output_dir / "runner.log",
        "stage2-solve",
    ):
        base._write_aggregates(args.output_dir, "interrupted", expected_records, 0)
        _write_stage_progress(args.output_dir, "interrupted-stage2", manifest, config_hash)
        return 130

    base._write_aggregates(args.output_dir, "complete", expected_records, 0)
    _write_stage_progress(args.output_dir, "complete", manifest, config_hash)
    base._append_log(args.output_dir / "runner.log", "Staged retry state=complete")
    print(args.output_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
