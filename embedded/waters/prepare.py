"""Prepare a WATERS run or check both access modes on a Linux host."""
import argparse
from bisect import bisect_right
import json
from math import gcd
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT/'experiments/waters2019_verified'))
import run as model

H = 13_200_000
IDS = range(9)


def allocate(period, phase, ends):
    """Reserve each live version until the deadline of its last consumer."""
    count = len(ends)
    if not count:
        return [0]
    active = sorted(ends)
    starts = [j*period+phase for j in active]
    slots = max(count*(ends[j]//H) + bisect_right(starts, ends[j]%H) - rank
                for rank, j in enumerate(active))
    if not 0 < slots < 255:
        raise ValueError("Slot count exceeds the one-byte map")
    cycles = slots//gcd(slots, count)
    n = H//period
    labels = [255]*(n*cycles)
    for cycle in range(cycles):
        for rank, j in enumerate(active):
            serial = cycle*count+rank
            labels[cycle*n+j] = serial%slots
            q, k = divmod(serial+slots, count)
            if q*H+starts[k] <= cycle*H+ends[j]:
                raise ValueError("Overlapping version lifetimes")
    return labels


def prepare(out, record):
    fg, data, _ = model.validate_input()
    if record:
        result = json.loads(record.read_text())
        if result.get("id") != "fgLET-Lyr-EdgeJob" or not result.get("valid"):
            raise ValueError("Expected a valid WATERS fgLET-Lyr-EdgeJob record")
        fg = model.restore(model.INPUT, result["configuration"])
    nodes = {n["id"]:n for n in data["nodes"]}
    tasks = [fg.get_task(f"t_{i}") for i in IDS]
    bundles = json.loads((ROOT/'waters/memory/bundles.json').read_text())
    parents = [sorted(e["source"] for e in data["links"] if e["target"] == i) for i in IDS]
    reads = {(p,i):[t.getR(tasks[p].name,j) for j in range(H//t.T)]
             for i,t in enumerate(tasks) for p in parents[i]}
    phase = [max([0]+[max(reads[p,i]) for p in parents[i]]) for i in IDS]
    ends = [{} for i in IDS]
    for (p,i), offsets in reads.items():
        producer, consumer = tasks[p], tasks[i]
        for j,offset in enumerate(offsets):
            version = (j*consumer.T+offset-producer.T)//producer.T
            cycle, local = divmod(version,H//producer.T)
            end = (j+1)*consumer.T-cycle*H
            ends[p][local] = max(ends[p].get(local,0), end)
    maps = [allocate(t.T, phase[i], ends[i]) for i,t in enumerate(tasks)]
    out.mkdir(parents=True,exist_ok=False)
    with (out/'tasks.txt').open('w') as tasks_out, (out/'profiles.txt').open('w') as profiles:
        for i,t in enumerate(tasks):
            node = nodes[i]
            if t.phi or t.D != t.T or phase[i]+fg.fixed_wcrt_values()[t.name] > t.T:
                raise ValueError("Expected original timing with sufficient computation windows")
            print(i,node["core"],10+node["priority"],t.T,phase[i],t.T,t.C,
                  int(node.get("suspension_time",0)*1000),file=tasks_out)
            print(i,len(parents[i]),file=profiles)
            for p in parents[i]+[i]:
                if p == i:
                    size = bundles["sizes"].get(t.name,0)
                    offsets = [0]
                else:
                    size = bundles["slices"][f"t_{p}->t_{i}"][1]
                    offsets = reads[p,i]
                print(size,tasks[p].T,tasks[p].T,len(offsets),len(maps[p]),
                      *offsets,*maps[p],file=profiles)
    for name in ('runtime.cpp','check.py','run.sh'):
        shutil.copy2(HERE/name,out/name)
    print("Prepared",out,"using",record or "zero read offsets (functional test only)",flush=True)


def check_access_modes(out, binary):
    """Build and run functional tests without recording host timing data."""
    subprocess.run(["g++", "-O3", "-std=c++17", "-Wall", "-Wextra", "-pthread",
                    "runtime.cpp", "-o", binary], cwd=out, check=True)
    for mode in ("let", "fg"):
        subprocess.run([binary, mode, "test"], cwd=out, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, help="New directory for board inputs")
    parser.add_argument("--check", action="store_true",
                        help="Compile and test LET and fgLET on Linux. Omit output for a temporary run.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--record", type=Path, help="fgLET-Lyr-EdgeJob.json from the WATERS run")
    mode.add_argument("--zero-offsets", action="store_true",help="use the model alone to test the runtime")
    args = parser.parse_args()
    if args.output is None and not args.check:
        parser.error("Specify a new output directory or use --check.")
    if args.output is not None and args.output.exists():
        parser.error(f"{args.output} already exists. Choose a new output directory.")
    if args.record is not None and not args.record.is_file():
        parser.error(f"Missing {args.record}. Run the WATERS optimization or use --zero-offsets --check.")
    if args.check:
        if not shutil.which("g++"):
            parser.error("--check requires g++ with C++17 support.")
        with tempfile.TemporaryDirectory(prefix="waters-") as tmp:
            out = args.output or Path(tmp) / "pair"
            prepare(out, args.record)
            check_access_modes(out, Path(tmp).resolve() / "replay")
    else:
        prepare(args.output, args.record)
