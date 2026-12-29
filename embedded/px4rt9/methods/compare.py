"""Solve eleven configurations for the PX4-RT T1 nine-task model."""
import argparse
import csv
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
from xml.etree import ElementTree as ET

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
NINE = HERE.parent
GRAPH = NINE / "t1.yaml"
EXEC_SHA = "e6093b488491c4f2eaefc18aebae5d2418f8312ce4a881fdfcb44839483e1e80"
# In the experiment's node order. The CSV column order is the priority order.
NAMES = ("snsr", "ekf2", "navr", "fmgr", "pctl", "rctl", "actl", "hte", "cmdr")
SOLVER = ROOT / "cp_milp_cplex_solver"
BUILD = Path(os.environ.get("FGLET_FLET_BUILD", ROOT / "LET_OPT/build")).resolve()
FLET = {f: str(BUILD / "RunSingleFile" / f) for f in ("RunFLETDART.run", "RunFLETGlobalTD.run")}
LIMIT = 10
H = 150
CHAINS = [[0, 1, 4, 6, 5], [0, 1, 3, 4, 6, 5], [0, 1, 2, 3, 4, 6, 5],
          [0, 1, 8, 2, 3, 4, 6, 5], [0, 1, 7, 4, 6, 5]]
CANDIDATES = {(0, 1), (1, 2), (1, 3), (1, 4), (1, 7), (1, 8)}
ON_BOARD = {"defLET", "1L-EdgeJob", "Lyr-EdgeJob"}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save_csv(path, records):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, list(records[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


def bounds(data, samples):
    """Use the nine measured maxima as conditional CPU demands. No IO is added."""
    assert digest(samples) == EXEC_SHA
    with samples.open() as f:
        grid = list(csv.DictReader(f))
    tasks = sorted(data["nodes"], key=lambda n: -n["original_priority_offset"])
    assert [NAMES[t["id"]] for t in tasks] == list(grid[0])
    assert math.lcm(*(t["period"] for t in tasks)) == H and data["ECs"] == CHAINS
    hp = []
    for i, task in enumerate(tasks):
        name = NAMES[task["id"]]
        series = [float(r[name]) for r in grid if r[name].strip()]
        assert all(t == int(t) and t >= 0 for t in series)
        c = int(max(series))
        response = c
        while True:
            new = c + sum(math.ceil(response / p["period_us"]) * p["peak_us"] for p in hp)
            assert response <= new <= task["period"] * 1000
            if new == response:
                break
            response = new
        # Solve in integer ms. Fixed-WCRT mode imports ceil(L), so the
        # rounded-up C field cannot change any higher-priority interference.
        task.update(core=0, priority=9-i, execution_time=math.ceil(c/1000),
                    wcrt_bound=math.ceil(response/1000))
        hp.append(dict(task=task["id"], column=name, samples=len(series), peak_us=c,
                       period_us=1000*task["period"], priority=task["priority"],
                       response_us=response, min_window_ms=task["wcrt_bound"]))
    return hp


def solve_layered(B, fg, graph, work, label):
    mode = label.split("-")[-1]
    layered = not label.startswith("1L")
    name = "optDAG_MILP_" + ("forkLayered_" if layered else "") + "per" + mode + "_continuous"
    fn = getattr(B.FgLET, name)
    # Use the same settings as board preparation for standalone EdgeJob.
    extra = dict(fork_round_global_da_constraint=True) if layered else {}
    if layered:
        extra.update(milp_total_timeout_sec=LIMIT)
    before = B.evaluate(fg)
    start = time.perf_counter()
    raw = fn(fg, str(graph), enable_sink_da_constraint=True, allow_positive_read_offset=False,
             sink_da_bound_factor=1.0, milp_timeout_sec=LIMIT, milp_solver="cplex", milp_threads=1,
             **extra)
    elapsed = time.perf_counter()-start
    assert raw["status"] == "optimal", raw["status"]
    assert raw["sink_default_maxDA_bound"] == before["publication_mda_ticks"]
    assert B.evaluate(fg)["mda_ticks"] <= before["mda_ticks"]
    rounds = raw["round_records"]+[raw["source_round_record"]] if layered else [raw]
    return elapsed, "subproblems-optimal", dict(rounds=[dict(
        layer=r.get("fork_task", "source"), status=r["status"],
        controls=r.get("optimized_edges", r.get("allowed_edges"))) for r in rounds])


def solve_joint(B, fg, graph, work, warm):
    """Use the same six candidate edges and R <= 0 as Lyr. Seed q from Lyr."""
    J = B.joint
    msm = work / "joint.sparse"
    assert fg.time_scale == 1
    begin = time.perf_counter()
    edges = {(f"t_{p}", f"t_{i}") for p, i in CANDIDATES}
    assert J.candidate_edges(fg, str(graph)) == edges
    with patch.object(B.FgLET, "_q_lower_for_reader_task", return_value=0):
        model = J.solve_global(fg, str(graph), B.evaluate(fg)["publication_mda_ticks"],
                               model_cache_path=str(msm), build_only=True)
    assert model["status"] == "model-built"
    details = model["model_metadata"]
    start = ET.Element("CPLEXSolutions", version="1.2")
    sol = ET.SubElement(start, "CPLEXSolution", version="1.2")
    ET.SubElement(sol, "header", problemName="T1", solutionName="Lyr", MIPStartEffortLevel="3")
    entries = ET.SubElement(sol, "variables")
    for q in details["q_infos"]:
        v = -warm.tasks[q["task_name"]].getR(q["pred_name"], q["job_key"])
        assert q["q_lower"] == 0 <= v <= q["q_upper"]
        ET.SubElement(entries, "variable", name=q["name"], index=str(q["var_idx"]), value=str(v))
    seed = work / "lyr.mst"
    ET.ElementTree(start).write(seed, encoding="utf-8", xml_declaration=True)
    logfile = work / "joint.log"
    proc = subprocess.run([SOLVER, msm, str(LIMIT), "1", "--lex-td", "--mip-start", seed],
                          text=True, capture_output=True, check=True, timeout=LIMIT+20,
                          env={**os.environ, "FGLET_CPLEX_LOG_PATH": str(logfile)})
    raw = json.loads(proc.stdout)
    assert raw["solved"] and raw["mip_start_count"] >= 1
    assert raw["status"] == "Optimal", raw["status"]
    solution = dict(solver="CPLEX", status="optimal", timed_out=False, values=raw["values"],
                    solution_status=raw["status"], solution_status_value=raw["cplex_status"],
                    solver_time_sec=raw["solve_time_sec"], solver_best_bound=None, solver_objective=None)
    assignment = J._apply_global_solution(fg, solution, details)
    elapsed = time.perf_counter()-begin
    assert assignment["valid"] and B.evaluate(fg)["td_ms"] == 0
    return elapsed, "optimal", dict(variables=details["variable_count"], constraints=details["constraint_count"],
        warm_start_q=len(details["q_infos"]), mip_start_count=raw["mip_start_count"],
        stages=raw.get("multi_objective_stages"), mip_start_feedback=[
            line.strip() for line in logfile.read_text().splitlines() if "mip start" in line.lower()])


def record(fg, data, B, label, tables):
    """Export every read, including those outside the target chains. Audit TD/MDA."""
    B.w.check_configuration(fg)
    assert fg.time_scale == 1
    tasks = {i: fg.tasks[f"t_{i}"] for i in range(9)}
    delta = {i:t.phi+t.D for i, t in tasks.items()}
    for i, t in tasks.items():
        assert t.phi >= 0 and t.phi+fg.fixed_wcrt_values()[t.name] <= delta[i] <= t.T
        tables["timing"].append(dict(method=label, task=i, period_us=1000*t.T,
                                     phase_us=1000*t.phi, deadline_us=1000*delta[i]))
    rows = {}
    for e in data["links"]:
        p, i = e["source"], e["target"]
        t = tasks[i]
        order = []
        for j in range(H//t.T):
            r = t.getR(tasks[p].name, j)
            assert r <= 0 and (r == 0 or (p, i) in CANDIDATES)
            read = t.phi+j*t.T+r
            k = (read-delta[p])//tasks[p].T
            rows[p,i,j] = k
            order.append(read)
            tables["reads"].append(dict(method=label, producer=p, reader=i, reader_job=j,
                offset_us=r*1000, read_us=read*1000, producer_job=k))
        assert order == sorted(order) and order[-1] <= H+order[0]
    assert len(rows) == 110
    scores = []
    for j in range(H//tasks[5].T):
        stamps = []
        for chain in CHAINS:
            k = j
            for p, i in reversed(list(zip(chain, chain[1:]))):
                shift, local = divmod(k, H//tasks[i].T)
                k = rows[p,i,local]+shift*(H//tasks[p].T)
            stamps.append(tasks[0].phi+k*tasks[0].T)
        end = (j+1)*tasks[5].T+delta[5]
        scores.append(dict(method=label, job=j, direct_ms=stamps[0], mode_ms=stamps[1],
                           nav_ms=stamps[2], commander_ms=stamps[3], hover_ms=stamps[4],
                           TD_ms=max(stamps)-min(stamps),
                           age_ms=end-min(stamps), visibility_end_ms=end))
    tables["sink"].extend(scores)
    metrics = B.evaluate(fg)
    assert metrics["td_ms"] == max(s["TD_ms"] for s in scores)
    assert metrics["mda_ms"] == max(s["age_ms"] for s in scores)
    return metrics


def run(tmp, dest, samples):
    sys.path.insert(0, str(ROOT/"experiments/waters2019_verified"))
    os.chdir(tmp)
    os.environ.update(MPLCONFIGDIR=str(tmp), LD_LIBRARY_PATH=str(BUILD), TMPDIR=str(tmp))
    tempfile.tempdir = str(tmp)
    import bridge as B
    data = yaml.safe_load(GRAPH.read_text())
    hp = bounds(data, samples)
    graph = tmp / "input.yaml"
    graph.write_text(yaml.safe_dump(data, sort_keys=False))
    save_csv(dest/"bounds.csv", hp)
    tables = {k:[] for k in ("summary", "timing", "reads", "sink")}
    proof = {}
    duration = {}
    methods = ("defLET", "fLET-DART", "fLET-LocalTD", "fLET-GlobalTD", "1L-Edge", "1L-EdgeJob",
               "Lyr-Edge", "Lyr-EdgeJob", "Two-stage-Edge", "Two-stage-EdgeJob", "Joint-EdgeJob")
    for label in methods:
        fg, d = B.w.load_fg(graph)
        directory = tmp / label
        directory.mkdir()
        guard = B.evaluate(fg)["mda_ms"]
        if label == "defLET":
            seconds, status, evidence = None, "baseline", {}
        elif label.startswith("fLET-"):
            r = B.run_flet(fg, d, directory, FLET, label.split("-")[1], timeout=LIMIT, threads=1)
            assert r["valid"] and not r["pattern_mismatches"], r
            seconds, status, evidence = r["wall_time_sec"], r["status"], r["native"]
            if label == "fLET-DART":
                dart = deepcopy(fg)
            if label != "fLET-GlobalTD":
                guard = ""
        elif label == "Joint-EdgeJob":
            seconds, status, evidence = solve_joint(B, fg, graph, directory, warm)
            evidence["build_and_solve_s"] = seconds
            seconds += duration["Lyr-EdgeJob"]
        else:
            if label.startswith("Two-stage-"):
                fg = deepcopy(dart)
                guard = B.evaluate(fg)["mda_ms"]
            seconds, status, evidence = solve_layered(B, fg, graph, directory, label)
            if label == "Lyr-EdgeJob":
                warm = deepcopy(fg)
        metrics = record(fg, d, B, label, tables)
        td, mda = int(metrics["td_ms"]), int(metrics["mda_ms"])
        assert not guard or mda <= guard
        proof[label] = evidence
        duration[label] = seconds
        row = dict(method=label, TD_ms=td, MDA_ms=mda,
                   time_s="" if seconds is None else round(seconds,6), guard_ms=guard,
                   solver_status=status, board_config=label in ON_BOARD)
        tables["summary"].append(row)
        print(label, row, flush=True)
    board = []
    for r in tables["reads"]:
        if r["method"] in ON_BOARD:
            assert r["offset_us"] % 1000 == r["read_us"] % 1000 == 0
            board.append(dict(method=r["method"], producer=r["producer"], reader=r["reader"],
                              reader_job=r["reader_job"], offset_ms=r["offset_us"]//1000,
                              read_ms=r["read_us"]//1000, producer_job=r["producer_job"]))
    assert len(board) == 330
    save_csv(dest / "board_reads.csv",board)
    for table, records in tables.items():
        save_csv(dest/(table+".csv"),records)
    files = [GRAPH, Path(__file__).resolve(), SOLVER, *FLET.values(), BUILD/"libLET_OPT.so",
             B.FgLET.__file__, B.__file__, B.w.__file__, B.w.fixed_wcrt.__file__, B.joint.__file__]
    info = dict(solver_threads=1, timeout_s=LIMIT, grid_ms=1, board_reads=len(board),
                files={os.path.relpath(f, ROOT):digest(f) for f in files},
                Execution_times_csv=EXEC_SHA, details=proof)
    (dest/"evidence.json").write_text(json.dumps(info,indent=2,allow_nan=False)+"\n")


if __name__ == "__main__":
    if not __debug__:
        raise ValueError("Enable assertions")
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--limit",type=int,default=LIMIT)
    cli.add_argument("samples", type=Path)
    cli.add_argument("output", type=Path)
    arg = cli.parse_args()
    LIMIT = arg.limit
    output, source = arg.output.resolve(), arg.samples.resolve()
    if output.exists():
        cli.error(f"{output} already exists. Choose a new comparison directory.")
    if not source.is_file() or digest(source) != EXEC_SHA:
        cli.error("Provide the pinned Execution_times.csv from short_mission/scenario1.")
    if not all(Path(path).is_file() for path in [*FLET.values(), BUILD / "libLET_OPT.so"]):
        cli.error(f"Missing fLET drivers or library under {BUILD}. See baselines/README.md or set FGLET_FLET_BUILD.")
    output.mkdir(parents=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        run(Path(tmp), output, source)
