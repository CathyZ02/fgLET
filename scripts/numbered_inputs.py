"""Input inventory, sampling order and cache checks for synthetic experiments."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "benchmarks/exp_bench_more"
GROUPS = [(n, d) for n in (10, 20, 30, 40) for d in (2, 3, 4, 5)]


def _inventory(base, per_group):
    """Numbering is global. Every ID belongs to exactly one parameter group."""
    summary = base / "generation_summary.json"
    groups = GROUPS
    if summary.is_file():
        spec = json.loads(summary.read_text(encoding="utf-8"))
        groups = [(n, d) for n in spec["task_counts"] for d in spec["max_in_out_values"]]
        if not groups or any(type(n) is not int or n < 5 or type(d) is not int or d < 2
                             for n, d in groups):
            raise ValueError(f"Invalid task counts or degree limits in {summary}")
        if per_group is None:
            per_group = int(spec["samples_per_config"])
    elif per_group is None:
        per_group = 100
    if per_group < 1:
        raise ValueError("Expected a positive number of files per group")
    expected = set()
    for group, (n, d) in enumerate(groups):
        folder = base / f"NN_{n}-NEN_4-ID_{d}-OD_{d}"
        for i in range(group * per_group, (group + 1) * per_group):
            path = folder / f"dag_{i}.yaml"
            if not path.is_file() or path.is_symlink() or folder.is_symlink():
                raise ValueError(f"Missing or linked input: {path}")
            expected.add(path)
            yield i, n, d, path
    extra = (set(base.rglob("*.yaml")) | set(base.rglob("*.yml"))) - expected
    if extra:
        raise ValueError(f"Unexpected input: {min(extra)}")


def _name(path):
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else str(path)


def fresh_entries(base, per_group=None):
    """Validate the generated task sets before allocating a solver."""
    import networkx as nx
    import yaml

    base = Path(base).resolve()
    if not base.is_dir():
        raise ValueError(f"No benchmark directory at {base}. Run python3 scripts/generate_exp_bench.py first.")
    rows = []
    for i, n, d, path in _inventory(base, per_group):
        raw = path.read_bytes()
        try:
            data = yaml.load(raw, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
            nodes = sorted(data["nodes"], key=lambda v: v["id"])
            edges = sorted((e["source"], e["target"]) for e in data["links"])
            graph = nx.DiGraph()
            graph.add_nodes_from(range(n))
            graph.add_edges_from(edges)
            sources = [v for v, k in graph.in_degree if not k]
            sinks = [v for v, k in graph.out_degree if not k]
            if (len(graph) != n or [t["id"] for t in nodes] != list(range(n))
                    or any(not 0 < t["execution_time"] <= t["deadline"] <= t["period"]
                           for t in nodes)
                    or len(edges) != graph.number_of_edges()
                    or len(sources) != 4 or len(sinks) != 1
                    or max(k for _, k in graph.in_degree) > d
                    or max(k for _, k in graph.out_degree) > d
                    or not nx.is_directed_acyclic_graph(graph)):
                raise ValueError("task or graph properties disagree with the parameter group")
            paths = sorted(chain for s in sources for chain in nx.all_simple_paths(graph,s,sinks[0]))
            if sorted(data["ECs"]) != paths:
                raise ValueError("ECs do not match the source-to-sink paths")
        except (KeyError, ValueError, TypeError, yaml.YAMLError) as exc:
            raise ValueError(f"Invalid input {path}: {exc}") from exc
        rows.append(dict(dag_id=str(i), case_index=str(i+1), n_tasks=str(n),
                         max_in_out=str(d), relative_yaml=_name(path),
                         dag_sha256=hashlib.sha256(raw).hexdigest()))
    return rows


def sampling_files(folder):
    """Return the available YAML filenames and paths for seeded sampling."""
    return {path.name: path for path in Path(folder).glob("*.yaml")}


def input_key(record):
    """Create a run key from the file path."""
    if isinstance(record, dict):
        value = record.get("relative_yaml") or record.get("yaml_file")
    else:
        value = record
    if not value:
        return None
    path = Path(value)
    path = (ROOT / path).resolve()
    name = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.as_posix()
    return hashlib.sha256(name.encode("utf-8")).hexdigest()
