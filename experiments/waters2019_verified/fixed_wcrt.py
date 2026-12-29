"""Opt-in fixed-WCRT model for the verified industrial experiment only."""
import copy
import hashlib
import math
from fractions import Fraction

from FgLET import FgLETSystem, FgTask


class FixedWCRTSystem(FgLETSystem):
    @property
    def wcrt_mode(self):
        return "fixed"

    def fixed_wcrt_values(self):
        return _fixed_wcrt_values(self)


def _exact_time_ticks(value, scale):
    value = Fraction(str(value)) * scale
    if value.denominator != 1:
        raise ValueError("Fixed-WCRT time is not exactly representable at this scale")
    return int(value)


def _fixed_wcrt_deployment(fg):
    """Parameters under which the imported bounds were derived; phases/D may change."""
    fields = ("T", "C", "processor_id", "original_core", "priority",
              "processor_type", "accelerated", "accelerator",
              "accelerator_execution_time", "suspension_time")
    return {"time_scale": fg.time_scale,
            "priority_order": list(fg.fixed_priority_order),
            "tasks": {name: {key: getattr(task, key) for key in fields}
                      for name, task in fg.tasks.items()}}


def _fixed_wcrt_values(fg):
    bounds = getattr(fg, "fixed_wcrt_by_task", None)
    if not isinstance(bounds, dict) or set(bounds) != set(fg.tasks):
        raise ValueError("Fixed WCRT must cover every task exactly once")
    if _fixed_wcrt_deployment(fg) != fg.fixed_wcrt_assumptions:
        raise ValueError("Fixed-WCRT deployment changed; recompute bounds first")
    for name, bound in bounds.items():
        if type(bound) is not int or not fg.tasks[name].C <= bound <= fg.tasks[name].T:
            raise ValueError(f"Invalid fixed WCRT for {name}")
    if bounds != fg.fixed_wcrt_source["bounds_ticks"]:
        raise ValueError("Fixed WCRT differs from the imported source")
    return dict(bounds)


def load_data(data, yaml_file):
    nodes = data["nodes"]
    if not nodes:
        raise ValueError("Fixed-WCRT task set is empty")
    required = ("id", "period", "execution_time", "wcrt_bound", "core", "priority")
    time_fields = ("period", "deadline", "phase", "execution_time", "wcrt_bound",
                   "accelerator_execution_time", "suspension_time")
    graph = data.get("graph") or {}
    if graph.get("priority_convention") != "larger numeric value = higher priority":
        raise ValueError("Fixed-WCRT priority convention must be explicit")
    ids, priorities = set(), set()
    scale = 1
    for node in nodes:
        if any(k not in node for k in required):
            raise ValueError(f"Incomplete fixed-WCRT task: {node.get('id')}")
        for key in ("id", "core", "priority"):
            if type(node[key]) is not int or node[key] < 0:
                raise ValueError(f"Invalid integer {key}")
        if node["id"] in ids or (node["core"], node["priority"]) in priorities:
            raise ValueError("Duplicate task id or same-core priority")
        ids.add(node["id"]); priorities.add((node["core"], node["priority"]))
        for key in time_fields:
            if key in node:
                if isinstance(node[key], bool):
                    raise ValueError(f"Invalid time: {key}")
                value = Fraction(str(node[key]))
                if value < 0 or (key not in ("phase", "accelerator_execution_time", "suspension_time") and value == 0):
                    raise ValueError(f"Invalid time: {key}")
                scale = math.lcm(scale, value.denominator)
        if type(node.get("accelerated", False)) is not bool:
            raise ValueError("accelerated must be boolean")
        if node.get("accelerated") and any(k not in node for k in ("accelerator", "accelerator_execution_time", "suspension_time")):
            raise ValueError("Accelerated task needs explicit execution/suspension parameters")
    fg = FixedWCRTSystem()
    fg.time_scale = scale
    fg.time_unit = graph.get("timing_unit", graph.get("time_unit"))
    fg.fixed_wcrt_by_task = {}
    for node in nodes:
        ticks = lambda key, default=0: _exact_time_ticks(node.get(key, default), scale)
        T, C, D, phi = ticks("period"), ticks("execution_time"), ticks("deadline", node["period"]), ticks("phase")
        L = ticks("wcrt_bound")
        if not (0 <= phi < T and 0 < C <= L <= D <= T):
            raise ValueError(f"Task {node['id']} violates C <= L <= D <= T or phase bounds")
        processor_id = node["core"] + 1
        if any(node[k] != processor_id for k in ("processor_id", "processorId") if k in node):
            raise ValueError("core and processor_id disagree")
        task = FgTask(f"t_{node['id']}", T, C, D, phi, processor_id)
        task.original_core = node["core"]
        task.priority = node["priority"]
        task.processor_type = node.get("processor_type")
        task.accelerated = node.get("accelerated", False)
        task.accelerator = node.get("accelerator")
        task.accelerator_execution_time = ticks("accelerator_execution_time")
        task.suspension_time = ticks("suspension_time")
        fg.add_task(task)
        fg.fixed_wcrt_by_task[task.name] = L
    fg.fixed_priority_order = [t.name for t in sorted(fg.tasks.values(), key=lambda t: (-t.priority, t.name))]
    fg.fixed_wcrt_assumptions = _fixed_wcrt_deployment(fg)
    with open(yaml_file, "rb") as handle:
        source_hash = hashlib.sha256(handle.read()).hexdigest()
    fg.fixed_wcrt_source = {"yaml_sha256": source_hash,
                            "bounds_ticks": dict(fg.fixed_wcrt_by_task),
                            "graph": copy.deepcopy(graph)}
    return fg

