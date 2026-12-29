"""Generate the nine-task firmware read table for the three board methods."""
from pathlib import Path
import argparse
import csv
import io
import os
import sys
import tempfile

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0,str(ROOT))
graph = HERE.parent / "t1.yaml"
data = yaml.safe_load(graph.read_text())
assert data["graph"]["target_sink_id"] == 5 and len(data["ECs"]) == 5 and len(data["links"]) == 12
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('output', type=Path, help='new CSV file for the read table')
target = parser.parse_args().output.resolve()
if target.exists():
    parser.error(f"{target} already exists. Reuse it or choose a new read table.")
target.parent.mkdir(parents=True,exist_ok=True)
# Commit the table only after all three methods have succeeded.
with tempfile.TemporaryDirectory(dir=target.parent) as work, io.StringIO() as f:
    os.chdir(work)
    os.environ["MPLCONFIGDIR"] = work
    import FgLET as F
    out = csv.writer(f, lineterminator="\n")
    out.writerow("method producer reader reader_job offset_ms read_ms producer_job".split())
    for mode in ("defLET", "1L-EdgeJob", "Lyr-EdgeJob"):
        fg = F.load_dag_from_yaml(graph)
        if mode != "defLET":
            extra = dict(fork_round_global_da_constraint=True) if mode.startswith("Lyr") else {}
            fn = F.optDAG_MILP_forkLayered_perEdgeJob_continuous if extra else F.optDAG_MILP_perEdgeJob_continuous
            r = fn(fg, str(graph), milp_timeout_sec=1000, milp_solver="cplex", milp_threads=1,
                   enable_sink_da_constraint=True, allow_positive_read_offset=False, **extra)
            if r["status"] != "optimal":
                hint = " Check g++ and FGLET_CPLEX_HOME." if r["status"] == "solver-error" else ""
                parser.error(f"{mode} ended with status {r['status']}.{hint}")
        for edge in data["links"]:
            a,b = edge["source"],edge["target"]
            p,i = fg.tasks[f"t_{a}"],fg.tasks[f"t_{b}"]
            for j in range(150//i.T):
                offset = i.getR(p.name,j)
                read = j*i.T+offset
                assert offset<=0
                out.writerow([mode,a,b,j,offset,read,read//p.T-1])
        print(mode, fg.TD_summary("t_5"), F._sink_max_da_over_chains(fg,"t_5")+15)
    with target.open("x") as table:
        table.write(f.getvalue())
    print("Wrote", target)
