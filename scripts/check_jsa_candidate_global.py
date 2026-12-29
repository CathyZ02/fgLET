#!/usr/bin/env python3
"""Semantic gate for the P0-2 Candidate-Global EdgeJob model."""

from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
import tempfile
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import FgLET
from scripts import jsa_candidate_global_model as global_model


TINY_DAG = {
    "directed": True,
    "multigraph": False,
    "graph": {},
    "nodes": [
        {"id": 0, "period": 4, "deadline": 4, "execution_time": 1, "processor_id": 1},
        {"id": 1, "period": 4, "deadline": 4, "execution_time": 1, "processor_id": 2},
        {"id": 2, "period": 4, "deadline": 4, "execution_time": 1, "processor_id": 3},
        {
            "id": 3,
            "period": 4,
            "deadline": 2,
            "phase": 3,
            "execution_time": 1,
            "processor_id": 4,
        },
        {"id": 4, "period": 4, "deadline": 4, "execution_time": 1, "processor_id": 5},
    ],
    "links": [
        {"source": 0, "target": 1},
        {"source": 1, "target": 2},
        {"source": 1, "target": 3},
        {"source": 2, "target": 4},
        {"source": 3, "target": 4},
    ],
    "ECs": [[0, 1, 2, 4], [0, 1, 3, 4]],
}


def _q_specs(graph: dict) -> list[dict]:
    specs = {}
    for option_info in graph["read_options"].values():
        if not option_info["optimized"]:
            continue
        key = global_model._q_key(graph, option_info)
        specs.setdefault(key, {
            "key": key,
            "lower": graph["q_lower_by_task"][option_info["reader_task"]],
            "upper": graph["q_upper"],
        })
    return [specs[key] for key in sorted(specs)]


def _apply_q_assignment(fg, graph: dict, q_assignment: dict[tuple, int]) -> None:
    edge_offsets = {}
    for key, q_value in q_assignment.items():
        pred, reader, job_mod_n, residue = key
        edge_offsets.setdefault((pred, reader, job_mod_n), {})[residue] = -q_value
    for (pred, reader, job_mod_n), critical in edge_offsets.items():
        completed = FgLET._periodic_linear_offset_completion(critical, job_mod_n)
        task = fg.get_task(reader)
        for residue, offset in completed.items():
            task.setPredR(
                pred,
                offset,
                job_mod=residue,
                job_mod_n=job_mod_n,
                allow_positive=True,
            )
        FgLET._update_job_mod_coverage(task, pred, job_mod_n)


def _brute_force(yaml_file: str, graph: dict, mda_bound: float) -> dict:
    fg = FgLET.load_dag_from_yaml(yaml_file)
    snapshot = FgLET._snapshot_all_task_r(fg)
    specs = _q_specs(graph)
    ranges = [range(spec["lower"], spec["upper"] + 1) for spec in specs]
    best = None
    feasible_count = 0
    checked_count = 0
    edges = [tuple(edge) for edge in graph["optimized_edges"]]

    for values in itertools.product(*ranges):
        checked_count += 1
        FgLET._restore_all_task_r(fg, snapshot)
        assignment = {spec["key"]: value for spec, value in zip(specs, values)}
        _apply_q_assignment(fg, graph, assignment)
        if global_model.read_order_violations(fg, edges):
            continue
        sink = graph["sink_task_name"]
        mda = FgLET._sink_max_da_over_chains(fg, sink)
        if mda is None or mda > mda_bound + 1e-12:
            continue
        feasible_count += 1
        td = fg.TD_summary(sink)[2]
        score = (td, sum(abs(value) for value in values))
        if best is None or score < best["score"]:
            best = {
                "score": score,
                "max_td": td,
                "max_mda": mda,
                "q_assignment": {
                    "|".join(map(str, key)): value for key, value in assignment.items()
                },
            }
    if best is None:
        raise RuntimeError("Tiny-DAG brute force found no feasible assignment")
    return {
        "checked_count": checked_count,
        "feasible_count": feasible_count,
        **best,
    }


def run_check(timeout_sec: int, threads: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="fglet_p02_gate_") as temp_dir:
        yaml_file = Path(temp_dir) / "tiny_joint_candidate.yaml"
        yaml_file.write_text(yaml.safe_dump(TINY_DAG, sort_keys=False), encoding="utf-8")

        fg_default = FgLET.load_dag_from_yaml(str(yaml_file))
        sink = fg_default.chains[0][-1].name
        default_mda = FgLET._sink_max_da_over_chains(fg_default, sink)
        default_td = fg_default.TD_summary(sink)[2]
        graph = global_model.build_graph(fg_default, str(yaml_file))
        expected_edges = {("t_0", "t_1"), ("t_1", "t_2"), ("t_1", "t_3")}
        actual_edges = {tuple(edge) for edge in graph["optimized_edges"]}
        if actual_edges != expected_edges:
            raise AssertionError(
                f"candidate-edge mismatch: expected={expected_edges}, actual={actual_edges}"
            )

        brute = _brute_force(str(yaml_file), graph, default_mda)
        fg_global = FgLET.load_dag_from_yaml(str(yaml_file))
        global_result = global_model.solve_global(
            fg_global,
            str(yaml_file),
            mda_bound=default_mda,
            timeout_sec=timeout_sec,
            threads=threads,
        )
        global_read_order = global_model.read_order_violations(
            fg_global, sorted(actual_edges)
        )
        td_matches = (
            global_result.get("maxTD_after") is not None
            and math.isclose(
                float(global_result["maxTD_after"]),
                float(brute["max_td"]),
                abs_tol=1e-9,
            )
        )

        fg_layered = FgLET.load_dag_from_yaml(str(yaml_file))
        layered_result = FgLET.optDAG_MILP_forkLayered_perEdgeJob_continuous(
            fg_layered,
            str(yaml_file),
            milp_timeout_sec=timeout_sec,
            milp_solver="cplex",
            milp_threads=threads,
            enable_sink_da_constraint=True,
            sink_da_bound=default_mda,
            milp_total_timeout_sec=timeout_sec,
            fork_round_global_da_constraint=True,
            allow_positive_read_offset=True,
        )
        layered_mda = FgLET._sink_max_da_over_chains(fg_layered, sink)
        layered_read_order = global_model.read_order_violations(
            fg_layered, sorted(actual_edges)
        )
        passed = bool(
            global_result.get("valid")
            and global_result.get("status") == "optimal"
            and td_matches
            and not global_read_order
            and layered_mda is not None
            and layered_mda <= default_mda + 1e-12
            and not layered_read_order
        )
        return {
            "passed": passed,
            "tiny_dag": {
                "default_td": default_td,
                "default_mda": default_mda,
                "candidate_edges": sorted("->".join(edge) for edge in actual_edges),
                "q_variable_count": len(_q_specs(graph)),
            },
            "brute_force": brute,
            "global": global_result,
            "global_td_matches_brute_force": td_matches,
            "global_read_order_violations": global_read_order,
            "layered": {
                "status": layered_result.get("status"),
                "max_td": fg_layered.TD_summary(sink)[2],
                "max_mda": layered_mda,
                "read_order_violations": layered_read_order,
            },
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = run_check(args.timeout, args.threads)
    text = json.dumps(result, indent=2, sort_keys=True)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
