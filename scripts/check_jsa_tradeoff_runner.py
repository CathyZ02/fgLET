#!/usr/bin/env python3
"""Fast integrity checks for the JSA tradeoff runner and fLET import."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import FgLET
from scripts import run_jsa_td_mda_tradeoff as runner
from scripts.numbered_inputs import input_key


SHARED_YAML = REPO_ROOT / "benchmarks/RTSS 21_rounded.yaml"


def _check_atomic_record() -> dict:
    with tempfile.TemporaryDirectory(prefix="fglet_jsa_record_check_") as tmp:
        output_dir = Path(tmp)
        n_tasks, max_in_out = FgLET._dag_size_summary_from_yaml(SHARED_YAML)
        case = {
            "dag_sha256": runner._sha256_file(SHARED_YAML),
            "yaml_file": str(SHARED_YAML),
            "relative_yaml": SHARED_YAML.relative_to(REPO_ROOT).as_posix(),
            "case_index": 1,
            "n_tasks": n_tasks,
            "max_in_out": max_in_out,
            "configuration": "check",
        }
        job = {
            "case": case,
            "config_hash": "test-config",
            "timeout_sec": 1,
            "threads": 1,
        }
        record = runner._base_record(job, "check-method", 0.25)
        record.update({"status": "ok", "valid": True})
        path = runner._write_record(output_dir, record)
        loaded = runner._load_valid_record(
            output_dir,
            "test-config",
            input_key(case),
            "check-method",
            0.25,
        )
        wrong_config = runner._load_valid_record(
            output_dir,
            "wrong-config",
            input_key(case),
            "check-method",
            0.25,
        )
        assert path.exists() and loaded is not None and wrong_config is None
        return {"status": "pass", "input": case["relative_yaml"]}


def _check_flet_import() -> dict:
    # Round-trip a default assignment through the fLET result format.
    yaml_file = str(SHARED_YAML)
    assignment, expected = runner._default_assignment(yaml_file)
    assert expected["valid"] and assignment["chain_perm"] and assignment["variable_od"]
    n_tasks, max_in_out = FgLET._dag_size_summary_from_yaml(yaml_file)
    _, record = FgLET._split_benchmark_result(
        {"fLET_DART_record": assignment}, n_tasks, max_in_out, yaml_file
    )
    with tempfile.TemporaryDirectory(prefix="fglet-dart-import-") as tmp:
        path = Path(tmp) / "benchmark_debug_records.jsonl"
        path.write_text(json.dumps(FgLET._json_safe_debug_record(record)) + "\n", encoding="utf-8")
        cache = FgLET._load_flet_dart_reuse_records(tmp)
        raw = FgLET._lookup_flet_dart_reuse_record(cache, yaml_file)
        assert raw is not None
        assert FgLET._lookup_flet_dart_reuse_record(cache, str(REPO_ROOT / "benchmarks/RTSS 21.yaml")) is None
    actual = runner._evaluate_flet_assignment(yaml_file, raw)
    assert actual["valid"]
    for field in ("time_scale", "max_td_ticks", "actual_mda_ticks", "normalized_variable_od", "normalized_chain_perm"):
        assert actual[field] == expected[field], field
    return {"status": "pass", "max_td": actual["max_td"], "mda_at_current_write": actual["actual_mda"]}


def main() -> int:
    report = {
        "atomic_record_and_config_guard": _check_atomic_record(),
        "flet_timing_and_dataflow_import": _check_flet_import(),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
