#!/usr/bin/env python3
"""Generate periodic DAGs for fgLET experiments.

The generator keeps the YAML format compatible with FgLET.py:
- nodes contain id, period, deadline, execution_time
- links contain source/target
- ECs contains all source-to-sink simple paths

Task execution times are sampled via UUniFast and rounded up to 0.01 time
units before the RM schedulability filter. This matches the fLET adapter's
default WCET tick scale closely enough for experiments.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import tempfile
from pathlib import Path
from dataclasses import dataclass
from typing import Iterable

import networkx as nx
import yaml


DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "benchmarks" / "exp_bench_more"
PERIODS = [1, 2, 5, 10, 20, 50, 100, 200]
PERIOD_WEIGHTS = [0.03, 0.02, 0.02, 0.25, 0.25, 0.03, 0.20, 0.01]


@dataclass(frozen=True)
class Config:
    n_tasks: int
    n_sources: int
    max_in_out: int


def uunifast(n_tasks: int, total_util: float, rng: random.Random) -> list[float]:
    """UUniFast with per-task utilization bounded by 1."""
    while True:
        sum_u = total_util
        utils = []
        for i in range(1, n_tasks):
            next_sum_u = sum_u * (rng.random() ** (1.0 / (n_tasks - i)))
            util = sum_u - next_sum_u
            utils.append(util)
            sum_u = next_sum_u
        utils.append(sum_u)
        if all(0 < util <= 1.0 for util in utils):
            return utils


def sample_periods(n_tasks: int, rng: random.Random) -> list[int]:
    return rng.choices(PERIODS, weights=PERIOD_WEIGHTS, k=n_tasks)


def round_execution_time(value: float, tick: float) -> float:
    return max(tick, math.ceil(value / tick - 1e-12) * tick)


def rm_schedulable(periods: list[int], executions: list[float]) -> bool:
    """Single-core fixed-priority RTA under RM, with larger task id breaking ties.

    LET_OPT's RM priority is 1 / period + id / 1e6, so equal-period tasks with
    larger ids have slightly higher priority.
    """
    total_util = sum(c / t for c, t in zip(executions, periods))
    if total_util > 1.0 + 1e-9:
        return False

    n_tasks = len(periods)
    for task_id in range(n_tasks):
        c_i = executions[task_id]
        t_i = periods[task_id]
        hp = [
            h
            for h in range(n_tasks)
            if periods[h] < t_i or (periods[h] == t_i and h > task_id)
        ]
        if sum(executions[h] / periods[h] for h in hp) + c_i / t_i > 1.0 + 1e-9:
            return False

        response_prev = c_i
        for _ in range(1500):
            response = c_i + sum(
                math.ceil(response_prev / periods[h] - 1e-12) * executions[h]
                for h in hp
            )
            if response > t_i + 1e-9:
                return False
            if abs(response - response_prev) <= 1e-9:
                break
            response_prev = response
        else:
            return False
    return True


def sample_schedulable_task_params(
    n_tasks: int,
    rng: random.Random,
    util_min: float,
    util_max: float,
    wcet_tick: float,
    max_attempts: int,
) -> tuple[list[int], list[float], float]:
    for _ in range(max_attempts):
        target_util = rng.uniform(util_min, util_max)
        periods = sample_periods(n_tasks, rng)
        utils = uunifast(n_tasks, target_util, rng)
        executions = [
            round_execution_time(period * util, wcet_tick)
            for period, util in zip(periods, utils)
        ]
        if any(c > t + 1e-9 for c, t in zip(executions, periods)):
            continue
        actual_util = sum(c / t for c, t in zip(executions, periods))
        if not (util_min <= actual_util <= util_max):
            continue
        if rm_schedulable(periods, executions):
            return periods, executions, actual_util
    raise RuntimeError(f"Failed to sample schedulable task set for n={n_tasks}")


def _add_edge_if_possible(
    graph: nx.DiGraph,
    source: int,
    target: int,
    indegree: list[int],
    outdegree: list[int],
    max_in_out: int,
) -> bool:
    if source >= target or graph.has_edge(source, target):
        return False
    if outdegree[source] >= max_in_out or indegree[target] >= max_in_out:
        return False
    graph.add_edge(source, target)
    outdegree[source] += 1
    indegree[target] += 1
    return True


def enumerate_effect_chains(graph: nx.DiGraph, sources: Iterable[int], sink: int, max_paths: int):
    chains = []
    for source in sources:
        for path in nx.all_simple_paths(graph, source=source, target=sink):
            chains.append([int(node) for node in path])
            if len(chains) > max_paths:
                return None
    return chains


def validate_graph(graph: nx.DiGraph, n_tasks: int, n_sources: int, max_in_out: int, max_paths: int) -> bool:
    source_nodes = set(range(n_sources))
    sink = n_tasks - 1
    actual_sources = {node for node in graph.nodes if graph.in_degree(node) == 0}
    actual_sinks = {node for node in graph.nodes if graph.out_degree(node) == 0}
    if actual_sources != source_nodes or actual_sinks != {sink}:
        return False
    if any(graph.in_degree(node) > max_in_out for node in graph.nodes):
        return False
    if any(graph.out_degree(node) > max_in_out for node in graph.nodes):
        return False
    if not nx.is_directed_acyclic_graph(graph):
        return False
    if any(not nx.has_path(graph, source, sink) for source in source_nodes):
        return False
    return enumerate_effect_chains(graph, source_nodes, sink, max_paths) is not None


def generate_bounded_dag(
    n_tasks: int,
    n_sources: int,
    max_in_out: int,
    rng: random.Random,
    max_paths: int,
    extra_edge_probability: float,
    max_attempts: int,
    parent_cap: int = 2,
) -> nx.DiGraph:
    sink = n_tasks - 1
    source_nodes = list(range(n_sources))

    for _ in range(max_attempts):
        graph = nx.DiGraph()
        graph.add_nodes_from(range(n_tasks))
        indegree = [0] * n_tasks
        outdegree = [0] * n_tasks

        failed = False

        # Give every intermediate node at least one predecessor.
        for node in range(n_sources, sink):
            candidates = [
                prev
                for prev in range(node)
                if outdegree[prev] < max_in_out
            ]
            if not candidates:
                failed = True
                break
            parent_count = rng.randint(1, min(max_in_out, len(candidates), parent_cap))
            for parent in rng.sample(candidates, parent_count):
                _add_edge_if_possible(graph, parent, node, indegree, outdegree, max_in_out)
        if failed:
            continue

        # Reverse pass: ensure every non-sink node can reach the unique sink.
        reachable = {sink}
        for node in range(sink - 1, -1, -1):
            if any(successor in reachable for successor in graph.successors(node)):
                reachable.add(node)
                continue
            candidates = [
                target
                for target in range(node + 1, n_tasks)
                if target in reachable
                and outdegree[node] < max_in_out
                and indegree[target] < max_in_out
            ]
            if not candidates:
                failed = True
                break
            target = rng.choice(candidates)
            if not _add_edge_if_possible(graph, node, target, indegree, outdegree, max_in_out):
                failed = True
                break
            reachable.add(node)
        if failed:
            continue

        # Add optional extra edges while respecting the degree caps.
        possible_edges = [
            (source, target)
            for source in range(sink)
            for target in range(max(n_sources, source + 1), n_tasks)
            if source < target and not graph.has_edge(source, target)
        ]
        rng.shuffle(possible_edges)
        for source, target in possible_edges:
            if rng.random() > extra_edge_probability:
                continue
            if not _add_edge_if_possible(graph, source, target, indegree, outdegree, max_in_out):
                continue
            if enumerate_effect_chains(graph, source_nodes, sink, max_paths) is None:
                graph.remove_edge(source, target)
                outdegree[source] -= 1
                indegree[target] -= 1

        if validate_graph(graph, n_tasks, n_sources, max_in_out, max_paths):
            return graph

    raise RuntimeError(
        f"Failed to generate DAG n={n_tasks}, sources={n_sources}, max_io={max_in_out}"
    )


def dag_to_yaml_data(
    graph: nx.DiGraph,
    periods: list[int],
    executions: list[float],
    max_paths: int,
) -> dict:
    nodes = [
        {
            "period": int(periods[node]),
            "deadline": int(periods[node]),
            "execution_time": float(executions[node]),
            "id": int(node),
        }
        for node in sorted(graph.nodes)
    ]
    links = [
        {"source": int(source), "target": int(target)}
        for source, target in sorted(graph.edges)
    ]
    sink = graph.number_of_nodes() - 1
    sources = [node for node in sorted(graph.nodes) if graph.in_degree(node) == 0]
    ecs = enumerate_effect_chains(graph, sources, sink, max_paths)
    if ecs is None:
        raise RuntimeError("path cap violated while exporting")
    return {
        "directed": True,
        "multigraph": False,
        "graph": {},
        "nodes": nodes,
        "links": links,
        "ECs": ecs,
    }


def generate_exp_bench(
    output_dir: str,
    samples_per_config: int,
    seed: int,
    max_paths: int,
    task_counts: Iterable[int] = (10, 20, 30, 40),
    max_in_out_values: Iterable[int] = (2, 3, 4, 5),
):
    rng = random.Random(seed)
    task_counts = tuple(int(value) for value in task_counts)
    max_in_out_values = tuple(int(value) for value in max_in_out_values)
    configs = [
        Config(n_tasks=n_tasks, n_sources=4, max_in_out=max_in_out)
        for n_tasks in task_counts
        for max_in_out in max_in_out_values
    ]

    if os.path.exists(output_dir) and os.listdir(output_dir):
        raise ValueError(f"Output directory is not empty: {output_dir}")
    os.makedirs(output_dir, exist_ok=True)

    global_dag_id = 0
    total_dag_count = 0
    summary = {
        "seed": seed,
        "samples_per_config": samples_per_config,
        "max_paths": max_paths,
        "periods": PERIODS,
        "period_weights": PERIOD_WEIGHTS,
        "utilization_range": [0.5, 0.9],
        "wcet_tick": 0.01,
        "task_counts": list(task_counts),
        "max_in_out_values": list(max_in_out_values),
        "configs": [],
    }

    for config in configs:
        subdir = os.path.join(
            output_dir,
            f"NN_{config.n_tasks}-NEN_{config.n_sources}-ID_{config.max_in_out}-OD_{config.max_in_out}",
        )
        os.makedirs(subdir, exist_ok=True)
        subdir_name = os.path.basename(subdir)
        generated = 0
        attempts = 0
        graph_attempts = 0
        task_attempts = 0
        util_values = []
        path_counts = []
        extra_edge_probability = {
            2: 0.12,
            3: 0.18,
            4: 0.16,
            5: 0.12,
        }.get(config.max_in_out, 0.25)

        while generated < samples_per_config:
            attempts += 1
            graph = generate_bounded_dag(
                config.n_tasks,
                config.n_sources,
                config.max_in_out,
                rng,
                max_paths=max_paths,
                extra_edge_probability=extra_edge_probability,
                max_attempts=2000,
            )
            graph_attempts += 1
            periods, executions, actual_util = sample_schedulable_task_params(
                config.n_tasks,
                rng,
                util_min=0.5,
                util_max=0.9,
                wcet_tick=0.01,
                max_attempts=10000,
            )
            task_attempts += 1

            data = dag_to_yaml_data(graph, periods, executions, max_paths=max_paths)
            path_counts.append(len(data["ECs"]))
            util_values.append(actual_util)
            yaml_path = os.path.join(subdir, f"dag_{global_dag_id}.yaml")
            with open(yaml_path, "x", encoding="utf-8") as f:
                yaml.safe_dump(data, f, sort_keys=False)

            generated += 1
            global_dag_id += 1
            total_dag_count += 1

        config_summary = {
            "n_tasks": config.n_tasks,
            "n_sources": config.n_sources,
            "n_sinks": 1,
            "max_in_out": config.max_in_out,
            "generated": generated,
            "attempts": attempts,
            "graph_attempts": graph_attempts,
            "task_attempts": task_attempts,
            "util_min": min(util_values),
            "util_avg": sum(util_values) / len(util_values),
            "util_max": max(util_values),
            "path_count_min": min(path_counts),
            "path_count_avg": sum(path_counts) / len(path_counts),
            "path_count_max": max(path_counts),
        }
        summary["configs"].append(config_summary)
        print(
            f"{subdir_name}: generated={generated}, "
            f"util=[{config_summary['util_min']:.3f}, {config_summary['util_avg']:.3f}, "
            f"{config_summary['util_max']:.3f}], "
            f"paths=[{config_summary['path_count_min']}, "
            f"{config_summary['path_count_avg']:.1f}, {config_summary['path_count_max']}]",
            flush=True,
        )

    summary["total_dags"] = total_dag_count
    with open(os.path.join(output_dir, "generation_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    print(f"Generated {total_dag_count} DAGs under {output_dir}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Generate a synthetic DAG set for fgLET.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT, help="benchmark directory")
    parser.add_argument("--samples-per-config", type=int, default=100, help="DAGs per group")
    parser.add_argument("--seed", type=int, default=20261229, help="generator seed")
    parser.add_argument("--max-paths", type=int, default=100)
    parser.add_argument("--task-counts", type=int, nargs="+", default=[10, 20, 30, 40], help="tasks per DAG")
    parser.add_argument("--max-in-outs", type=int, nargs="+", default=[2, 3, 4, 5], help="degree limits")
    parser.add_argument("--dry-run", action="store_true", help="show the target and settings without writing files")
    parser.add_argument("--backup-to", type=Path, help="move the current default inputs here after successful generation")
    args = parser.parse_args(argv)
    dest = args.output_dir.absolute()
    if min(args.task_counts) < 5 or min(args.max_in_outs) < 2 or args.max_paths < 4:
        parser.error("Four sources require at least five tasks, a degree limit of two and four paths")
    if (args.samples_per_config <= 0 or len(set(args.task_counts)) != len(args.task_counts)
            or len(set(args.max_in_outs)) != len(args.max_in_outs)):
        parser.error("Choose a positive sample count and distinct parameter values")
    groups = len(args.task_counts) * len(args.max_in_outs)
    if args.dry_run:
        print(f"Output directory: {dest}")
        print(f"Task counts: {args.task_counts}, degree limits: {args.max_in_outs}, seed: {args.seed}")
        print(f"{groups} groups x {args.samples_per_config} = {groups * args.samples_per_config} DAGs")
        if dest.is_dir() and any(dest.iterdir()):
            print("The target contains files. Use --backup-to for the default target or choose an empty directory.")
        return

    def generate(directory):
        generate_exp_bench(
            output_dir=str(directory), samples_per_config=args.samples_per_config,
            seed=args.seed, max_paths=args.max_paths,
            task_counts=args.task_counts, max_in_out_values=args.max_in_outs,
        )

    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        parser.error(f"Expected a directory, not a file or symlink: {dest}")
    if not dest.exists() or not any(dest.iterdir()):
        generate(dest)
        return
    if not args.backup_to or dest != DEFAULT_OUTPUT:
        parser.error(f"Directory is not empty: {dest}. Use --backup-to for the default target or choose an empty --output-dir.")
    backup = args.backup_to.resolve()
    if (args.backup_to.is_symlink() or backup.exists() or not backup.parent.is_dir()
            or backup.is_relative_to(dest.resolve()) or backup.parent.stat().st_dev != dest.stat().st_dev):
        parser.error("Choose an unused backup name outside the input directory on the same filesystem")
    # Leave the original inputs in place until the new batch has finished.
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".generate-") as work:
        new = Path(work) / dest.name
        generate(new)
        if backup.exists() or backup.is_symlink():
            parser.error(f"Backup path already exists: {backup}")
        dest.rename(backup)
        try:
            new.rename(dest)
        except BaseException:
            backup.rename(dest)
            raise
    print(f"New inputs: {dest}")
    print(f"Previous inputs: {backup}")


if __name__ == "__main__":
    main()
