#!/usr/bin/env python3
"""Re-run selected fLET-localTD cases with a larger timeout.

The script is meant to validate whether negative system-level TD reductions
observed under a short fLET timeout are caused by the local-TD objective itself
or by returning an incomplete search result.

"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from FgLET import run_benchmark_and_plot


def _debug_stats(debug_jsonl: Path) -> dict[str, dict[str, object]]:
    stats: dict[str, dict[str, object]] = {}
    if not debug_jsonl.exists():
        return stats
    with debug_jsonl.open(encoding="utf-8") as f:
        for line in f:
            record = json.loads(line)
            yaml_file = record.get("yaml_file")
            flet_record = record.get("fLET_localTD_record", {}) or {}
            stdout = flet_record.get("stdout") or ""
            pair_counts = [
                int(x) for x in re.findall(r"Pair permutation #:\s*(\d+)", stdout)
            ]
            stats[yaml_file] = {
                "old_internal_timeouts": stdout.count(
                    "Time out when running OptimizeOrder"
                ),
                "old_pair_line_count": len(pair_counts),
                "old_pair_count_sum": sum(pair_counts),
                "old_solver_time_sec": flet_record.get("solver_time_sec"),
            }
    return stats


def _select_cases(
    df: pd.DataFrame,
    max_negative: int,
    max_python_timeout: int,
) -> pd.DataFrame:
    selected_parts = []

    if max_negative > 0 and "decRate_fLET_localTD" in df.columns:
        negative = df[df["decRate_fLET_localTD"] < 0].copy()
        negative = negative.sort_values("decRate_fLET_localTD")
        negative["selection_reason"] = "negative-globalTD-under-short-timeout"
        selected_parts.append(negative.head(max_negative))

    if max_python_timeout > 0 and "fLET_localTD_status" in df.columns:
        timeout = df[df["fLET_localTD_status"] == "python-timeout"].copy()
        timeout = timeout.sort_values(["n_tasks", "max_in_out", "yaml_file"])
        timeout["selection_reason"] = "python-timeout-under-short-timeout"
        selected_parts.append(timeout.head(max_python_timeout))

    if not selected_parts:
        return pd.DataFrame()

    selected = pd.concat(selected_parts, ignore_index=True)
    selected = selected.drop_duplicates(subset=["yaml_file"], keep="first")
    return selected.reset_index(drop=True)


def _read_single_result(run_dir: Path) -> dict[str, object]:
    result_csv = run_dir / "benchmark_results.csv"
    debug_jsonl = run_dir / "benchmark_debug_records.jsonl"
    row: dict[str, object] = {}
    if result_csv.exists():
        df = pd.read_csv(result_csv)
        if not df.empty:
            row.update(df.iloc[0].to_dict())

    if debug_jsonl.exists():
        with debug_jsonl.open(encoding="utf-8") as f:
            for line in f:
                record = json.loads(line)
                flet_record = record.get("fLET_localTD_record", {}) or {}
                stdout = flet_record.get("stdout") or ""
                pair_counts = [
                    int(x)
                    for x in re.findall(r"Pair permutation #:\s*(\d+)", stdout)
                ]
                row.update(
                    {
                        "new_internal_timeouts": stdout.count(
                            "Time out when running OptimizeOrder"
                        ),
                        "new_pair_line_count": len(pair_counts),
                        "new_pair_count_sum": sum(pair_counts),
                        "new_cpp_solver_time_sec": flet_record.get("solver_time_sec"),
                        "new_objective_name": flet_record.get("objective_name"),
                    }
                )
                break
    return row


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-run", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--timeout", type=int, default=1000)
    parser.add_argument("--threads", type=int, default=64)
    parser.add_argument("--max-negative", type=int, default=4)
    parser.add_argument("--max-python-timeout", type=int, default=0)
    args = parser.parse_args()

    source_csv = args.source_run / "benchmark_results.csv"
    source_debug = args.source_run / "benchmark_debug_records.jsonl"
    df = pd.read_csv(source_csv)
    debug_stats = _debug_stats(source_debug)
    selected = _select_cases(df, args.max_negative, args.max_python_timeout)
    args.output_root.mkdir(parents=True, exist_ok=True)

    selected_csv = args.output_root / "selected_cases.csv"
    selected.to_csv(selected_csv, index=False)
    print(f"Selected {len(selected)} cases -> {selected_csv}")

    summary_rows: list[dict[str, object]] = []
    for idx, case in selected.iterrows():
        yaml_file = str(case["yaml_file"])
        input_path = REPO_ROOT / yaml_file
        case_name = f"case_{idx:02d}_" + Path(yaml_file).stem
        run_dir = args.output_root / case_name
        print(f"\n[{idx + 1}/{len(selected)}] {yaml_file}")
        print(f"  reason={case['selection_reason']}")
        print(
            "  old: "
            f"origTD={case.get('orig_maxTD')} "
            f"optTD={case.get('opt_maxTD_fLET_localTD')} "
            f"dec={case.get('decRate_fLET_localTD')} "
            f"status={case.get('fLET_localTD_status')} "
            f"time={case.get('time_sec_opt_fLET_localTD')}"
        )

        run_benchmark_and_plot(
            base_dir=str(input_path),
            benchmark_percent=100,
            max_dags_per_folder=None,
            output_dir=str(run_dir),
            enabled_optimizers=["fLET_localTD"],
            milp_timeout_sec=args.timeout,
            milp_solver="cplex",
            milp_threads=args.threads,
            milp_sink_da_constraint=True,
            milp_sink_da_bound_factor=1,
            milp_fork_round_global_da_constraint=True,
            milp_allow_positive_read_offset=True,
        )

        new_row = _read_single_result(run_dir)
        old_debug = debug_stats.get(yaml_file, {})
        summary_row = {
            "yaml_file": yaml_file,
            "selection_reason": case["selection_reason"],
            "old_orig_maxTD": case.get("orig_maxTD"),
            "old_opt_maxTD_fLET_localTD": case.get("opt_maxTD_fLET_localTD"),
            "old_decRate_fLET_localTD": case.get("decRate_fLET_localTD"),
            "old_status": case.get("fLET_localTD_status"),
            "old_time_sec": case.get("time_sec_opt_fLET_localTD"),
            **old_debug,
            "new_orig_maxTD": new_row.get("orig_maxTD"),
            "new_opt_maxTD_fLET_localTD": new_row.get("opt_maxTD_fLET_localTD"),
            "new_decRate_fLET_localTD": new_row.get("decRate_fLET_localTD"),
            "new_status": new_row.get("fLET_localTD_status"),
            "new_time_sec": new_row.get("time_sec_opt_fLET_localTD"),
            "new_sink_chain_maxDA": new_row.get("opt_sink_chain_maxDA_fLET_localTD"),
            "new_sink_chain_maxDA_change": new_row.get(
                "changeRate_sink_chain_maxDA_fLET_localTD"
            ),
            "case_run_dir": str(run_dir),
            "timeout_sec": args.timeout,
        }
        for key in (
            "new_internal_timeouts",
            "new_pair_line_count",
            "new_pair_count_sum",
            "new_cpp_solver_time_sec",
            "new_objective_name",
        ):
            summary_row[key] = new_row.get(key)
        summary_rows.append(summary_row)

        summary_csv = args.output_root / "validation_summary.csv"
        pd.DataFrame(summary_rows).to_csv(summary_csv, index=False)
        print(f"  wrote/update {summary_csv}")

    summary_csv = args.output_root / "validation_summary.csv"
    print(f"\nDone. Summary: {summary_csv}")


if __name__ == "__main__":
    main()
