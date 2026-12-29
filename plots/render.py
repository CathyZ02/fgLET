#!/usr/bin/env python3
"""Draw Figures 5, 7, 9 and 10 from local runs or their exported figure tables."""
import argparse
import json
from pathlib import Path
import sys

import common
import single_stage
import twostage
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml

sys.path.insert(0, str(common.ROOT / "scripts"))
FIGURES = {
    5: ("eval_results_2x2_jsa", single_stage.reductions),
    7: ("m4d_sbp_memory_overhead_2x2", single_stage.storage),
    9: ("m4b_two_stage_td_mda", twostage.plot_pipeline),
    10: ("m4b_td_vs_lambda_dual_axis", twostage.plot_lambda),
}
STAGES = {"DART+Layered-Edge": "dart_edge", "DART+Layered-EdgeJob": "dart_edgejob"}


def attempts(folder, methods):
    """Match solve.py attempts to inputs. The sink TD can differ from the objective."""
    inputs = pd.read_csv(folder / "inputs.csv").set_index("relative_yaml", verify_integrity=True)
    seen = set()
    for path in sorted(folder.glob("*.json")):
        if not any(path.name.endswith(f"-{m}.json") for m in methods):
            continue
        r = json.loads(path.read_text())
        key = r["input"], r["method"]
        if key in seen or key[1] not in methods:
            raise ValueError(f"Unexpected attempt {path}")
        meta = inputs.loc[key[0]]
        if r["sha256"] != meta.dag_sha256:
            raise ValueError(f"Input mismatch in {path}")
        if r.get("replay_flags"):
            print(f"Schedule check in {path.name}: {r['replay_flags']}", file=sys.stderr)
        seen.add(key)
        yield meta, r
    if len(seen) != len(inputs) * len(methods):
        raise ValueError(f"Missing solve.py results for {', '.join(methods)} in {folder}")


def reduction(value, default):
    if not np.isfinite([value, default]).all() or default <= 0:
        raise ValueError("A percentage needs a finite observation and positive defLET value")
    return 100 * (1 - value / default)


def performance(folder):
    methods = {short: key for key, _, short, _ in single_stage.METHODS}
    rows = {}
    for meta, r in attempts(folder, methods):
        row = rows.setdefault(r["input"], dict(yaml_file=r["input"], n_tasks=meta.n_tasks,
                                               max_in_out=meta.max_in_out))
        key = methods[r["method"]]
        td = r.get("paper_td_ms")
        if td is None and "timeout" not in r["status"]:
            raise ValueError(f"No sink TD for {r['input']} / {r['method']} ({r['status']})")
        row["decRate_" + key] = reduction(td, r["default_td"]) if td is not None else np.nan
        row["time_sec_" + key] = r["summary"]["time_sec_" + key]
        row["status_" + key] = r["status"]
    return pd.DataFrame(rows.values())


def storage(folder):
    import plot_fglet_sbp_memory_overhead as sbp
    methods = {short: key for key, _, short, _ in single_stage.METHODS[2:]}
    rows = []
    for meta, r in attempts(folder, methods):
        assignments, status = sbp.iter_effective_assignments(r["solution"])
        if status not in sbp.VALID_TOP_STATUS:
            raise ValueError(f"Cannot reconstruct {r['input']} / {r['method']} ({status})")
        dag = sbp.load_dag_model(common.ROOT / r["input"])
        for assignment in assignments:
            if not sbp.apply_assignment(dag, assignment):
                raise ValueError(f"Invalid assignment for {r['input']}")
        metrics = sbp.compute_sbp_memory(dag)
        rows.append(dict(yaml_file=r["input"], n_tasks=meta.n_tasks, max_in_out=meta.max_in_out,
                         method=methods[r["method"]], td_reduction_pct=reduction(
                             r["paper_td_ms"], r["default_td"]), **metrics))
    return pd.DataFrame(rows)


def stages(folder, baselines):
    """Convert publication ages to sink data ages by adding one sink period."""
    raw = pd.read_csv(folder / "results_long.csv")
    required = raw[raw.method.isin(["Default-LET", "fLET-DART", *STAGES])]
    if required.empty or not (required.valid & required.complete).all():
        raise ValueError("The sweep contains missing or invalid results")
    if required.duplicated(["relative_yaml", "method", "lambda"]).any():
        raise ValueError("Expected one result per input, method and guard")
    manifest = pd.read_csv(folder / "manifest.csv").set_index("relative_yaml", verify_integrity=True)
    if set(required.relative_yaml) != set(manifest.index):
        raise ValueError("The sweep does not cover its manifest")
    baseline = {}
    if baselines:
        for _, r in attempts(baselines, ("GlobalTD", "Lyr-Edge", "Lyr-EdgeJob")):
            baseline[r["input"], r["method"]] = r
    rows = []
    guards = set(required["lambda"].dropna())
    for name, batch in required.groupby("relative_yaml"):
        if not batch.dag_sha256.eq(manifest.at[name, "dag_sha256"]).all():
            raise ValueError(f"Input mismatch for {name}")
        start = len(rows)
        model = yaml.safe_load((common.ROOT / name).read_text())
        sink = model["ECs"][0][-1]
        period = next(n["period"] for n in model["nodes"] if n["id"] == sink)
        default = batch[batch.method == "Default-LET"].iloc[0]
        dart = batch[batch.method == "fLET-DART"].iloc[0]
        if not (batch.timeout_sec.eq(dart.timeout_sec) & batch.threads.eq(dart.threads)).all():
            raise ValueError(f"Inconsistent sweep limits or solver threads for {name}")
        def point(method, td, mda, guard=None):
            return {"relative_yaml": name, "method": method, "lambda": guard,
                    "td_reduction_pct": reduction(td, default.max_td),
                    "mda_reduction_pct": reduction(mda, default.actual_mda + period)}

        for source, method in STAGES.items():
            subset = batch[batch.method == source]
            if not guards or set(subset["lambda"]) != guards:
                raise ValueError(f"Unpaired guard results for {name}")
            for _, r in subset.iterrows():
                if not baselines or r["lambda"] == 0:
                    rows.append(point(method, r.max_td, r.actual_mda + period, r["lambda"]))
        if baselines:
            if 0 not in guards:
                raise ValueError("Figure 9 requires lambda = 0")
            rows.append(point("flet_dart", dart.max_td, dart.actual_mda + period))
            for source, method in (("GlobalTD", "flet_global"), ("Lyr-Edge", "default_edge"),
                                   ("Lyr-EdgeJob", "default_edgejob")):
                r = baseline[name, source]
                if r["sha256"] != default.dag_sha256 or r["threads"] != dart.threads:
                    raise ValueError(f"Use matching inputs and solver threads for {name} / {source}")
                if r["timeout_s"] != dart.timeout_sec:
                    raise ValueError(f"Expected {dart.timeout_sec} s for {name} / {source}, got {r['timeout_s']} s")
                rows.append(point(method, r["paper_td_ms"], r["paper_mda_ms"]))
            global_run = baseline[name, "GlobalTD"]
            on_time = (global_run["summary"]["time_sec_opt_fLET_globalTD"] < global_run["timeout_s"]
                       and dart.status == "optimal"
                       and str(dart.budget_limited).lower() in {"false", "0"})
            for row in rows[start:]:
                row["flet_nontimeout"] = on_time
    frame = pd.DataFrame(rows)
    if baselines:
        return frame
    return frame.groupby(["method", "lambda"], as_index=False).agg(
        paired_dags=("relative_yaml", "size"),
        mean_td_reduction_from_default_pct=("td_reduction_pct", "mean"),
        mean_mda_reduction_from_default_pct=("mda_reduction_pct", "mean"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("figure", type=int, choices=FIGURES)
    data = parser.add_mutually_exclusive_group(required=True)
    data.add_argument("--run-dir", type=Path, help="solve.py (5, 7) or two-stage run (9, 10)")
    data.add_argument("--csv", type=Path, help="previously exported figNN.csv")
    parser.add_argument("--baseline-dir", type=Path, help="matching solve.py run for Figure 9")
    parser.add_argument("--out-dir", type=Path, default=Path("runs/figures"))
    args = parser.parse_args()
    n = args.figure
    if bool(args.baseline_dir) != (n == 9 and args.csv is None):
        parser.error("Supply --baseline-dir only for Figure 9 from a two-stage run")
    try:
        if args.csv:
            frame = pd.read_csv(args.csv)
        elif n in (5, 7):
            frame = (performance if n == 5 else storage)(args.run_dir)
        else:
            frame = stages(args.run_dir, args.baseline_dir)
        common.configure()
        name, draw = FIGURES[n]
        fig = draw(frame)
        common.save(fig, args.out_dir / name)
        plt.close(fig)
        if not args.csv:
            frame.to_csv(args.out_dir / f"fig{n:02}.csv", index=False)
        print(f"Figure {n} written to {args.out_dir / name}.pdf and .png")
    except (KeyError, IndexError, OSError, ValueError) as exc:
        parser.error(f"Figure {n}: check the run inputs ({exc})")


if __name__ == "__main__":
    main()
