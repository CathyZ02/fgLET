#!/usr/bin/env python3
"""Read-only audit of a matched LET or fgLET run, or both. No hardware needed."""
import csv
import gzip
import sys
from collections import Counter, defaultdict
from functools import lru_cache
from hashlib import sha256
from os import SCHED_FIFO
from pathlib import Path

HERE = Path(__file__).resolve().parent
H = 13_200_000                       # microseconds, timestamps in the trace are ns
IDS = range(9)
CORES = range(6)
CORE = (5, 4, 1, 0, 3, 5, 0, 2, 1)
PRIO = (18, 17, 11, 13, 14, 16, 10, 12, 15)
T = (33000, 400000, 10000, 15000, 33000, 66000, 200000, 15000, 5000)
C = (10868, 294808, 632, 5011, 31055, 42238, 4958, 13939, 1958)
A = []
S = (0, 0, 0, 0, 0, 0, 116000, 0, 0)
OUT = (2000000, 3000, 1000, 5000, 24000, 256, 750000, 2000, 0)
PARENTS = ((), (0, 2), (), (1, 2), (), (), (), (0, 2, 3, 4, 5, 6), (7,))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def size(p, i):
    # The LiDAR output consists of two disjoint payloads.
    return {(0, 1): 1500000, (0, 7): 500000}.get((p, i), OUT[p])


def profiles():
    table = [list(map(int, r.split())) for r in (HERE / "tasks.txt").read_text().splitlines()]
    require(len(table) == 9 and all(len(row) == 8 for row in table), "Task count")
    A[:] = [row[4] for row in table]
    require(all(0 <= A[i] < T[i] and table[i] == [i, CORE[i], PRIO[i], T[i], A[i],
                                                     T[i], C[i], S[i]] for i in IDS), "Task model")
    lines = iter((HERE / "profiles.txt").read_text().splitlines())
    streams = {}
    for i in IDS:
        require(next(lines).split() == [str(i),str(len(PARENTS[i]))], f"Header {i}")
        for p in (*PARENTS[i], i):
            b, period, deadline, nr, ns, *data = map(int, next(lines).split())
            require(b == size(p, i) and period == deadline == T[p] and len(data) == nr + ns,
                    f"Stream {p}->{i}")
            streams[p, i] = data[:nr], tuple(data[nr:])
    require(next(lines, None) is None, "Additional streams")
    for i in IDS:
        for p in PARENTS[i]:
            require(CORE[p] != CORE[i] and streams[p, i][1] == streams[p, p][1],
                    f"Reader/writer mapping {p}->{i}")
    return streams


@lru_cache(maxsize=None)
def discard_slot(slots):
    return 1 + max(k for k in slots if k != 255)


def slot_for(streams, mode, p, j):
    if mode == "let":
        return 0
    slots = streams[p, p][1]
    slot = slots[j % len(slots)]
    if slot == 255:
        return discard_slot(slots)
    return slot


def demand(streams, mode, i, j, p):
    release = j*T[i] + A[i]
    latest = release // T[p] - 1
    if mode == "let":
        return latest, latest, 0
    offsets, slots = streams[p, i]
    logical = j*T[i] + offsets[j % len(offsets)]
    want = logical // T[p] - 1
    slot = slots[want % len(slots)]
    require(logical <= release and want <= latest and slot != 255, f"Invalid request {i},{j},{p}")
    return latest, want, slot


def verify_files(manifest, root):
    for line in manifest.read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        path = (root / name).resolve()
        require(root in path.parents and path.is_file() and sha256(path.read_bytes()).hexdigest() == digest,
                f"Checksum {manifest.name}: {name}")


def table(path, fields, key):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", newline="") as f:
        rows = csv.DictReader(f)
        fields = fields.split()
        require(rows.fieldnames and set(fields) <= set(rows.fieldnames)
                and len(rows.fieldnames) == len(set(rows.fieldnames)), f"Header {path}")
        result = {}
        for row in rows:
            values = {k: row[k] if k == "role" else int(row[k]) for k in fields}
            idx = tuple(values[k] for k in key.split())
            require(None not in row and idx not in result, f"Duplicate or malformed {path.name} {idx}")
            result[idx] = values
        return result


def check_threads(threads, jobs):
    require(set(threads) == {("io", c) for c in CORES} | {("worker", i) for i in IDS}, "Thread keys")
    cpu = Counter()
    for (role, index), row in threads.items():
        io = role == "io"
        core, priority = (index, 22) if io else (CORE[index], PRIO[index])
        for prefix in ("", "end_"):
            sample = tuple(row[prefix + col] for col in ("core", "policy", "priority"))
            require(sample == (core, SCHED_FIFO, priority), f"{role} {index} {prefix}policy")
        if io:
            partial = sum(z["read_cpu"] + z["notify_cpu"] + z["write_cpu"]
                          for (i, j), z in jobs.items() if CORE[i] == core)
        else:
            partial = sum(jobs[index, j]["compute_cpu"] for j in range(H//T[index]))
        require(row["cpu_ns"] >= partial > 0, f"{role} {index} thread accounting")
        cpu[role] += row["cpu_ns"]
    return cpu


def check_jobs(mode, streams, jobs):
    require(set(jobs) == {(i, j) for i in IDS for j in range(H//T[i])}, "Unexpected job set")
    by_frame = defaultdict(lambda: ([], []))
    late = set()
    for i in IDS:
        prev = 0
        for j in range(H//T[i]):
            z = jobs[i, j]
            a, d = (j*T[i]+A[i])*1000, (j+1)*T[i]*1000
            require((z["release"], z["deadline"]) == (a, d), f"Window {i},{j}")
            require(a <= z["read_start"] <= z["read_end"] <= z["signal"] <= z["start"] <= z["done"]
                    and z["start"] >= prev, f"Worker order {i},{j}")
            require(z["compute_cpu"] >= 1000*C[i] and z["done"]-z["start"] >= 1000*S[i],
                    f"Worker demand or suspension {i},{j}")
            require(min(z["read_cpu"], z["notify_cpu"], z["write_cpu"]) >= 0, f"CPU clock {i},{j}")
            require(z["read_bytes"] == sum(size(p, i) for p in PARENTS[i]) and
                    z["write_bytes"] == OUT[i], f"Payload {i},{j}")
            by_frame[CORE[i], a][1].append(z)
            prev = z["done"]
            if prev > d:
                late.add((i, j))
            if OUT[i]:
                by_frame[CORE[i], d][0].append(z)
                require(d <= z["write_start"] <= z["write_end"] and
                        z["slot"] == slot_for(streams, mode, i, j), f"Output {i},{j}")
                require(z["stored"] in (1, -1) and (z["stored"] == -1 or prev <= d),
                        f"Output status {i},{j}")
            else:
                require(z["slot"] == 255 and
                        z["write_start"] == z["write_end"] == z["write_cpu"] == z["stored"] == 0,
                        f"Unexpected sink publication {i},{j}")
    return by_frame, late


def check_frames(by_frame, frames):
    require(set(by_frame) == set(frames), "Unexpected frame set")
    previous_end = Counter()
    for key in sorted(by_frame):
        c, t = key
        f = frames[key]
        writes, releases = by_frame[key]
        require((f["nwrite"], f["nread"]) == (len(writes), len(releases)), f"Frame counts {key}")
        require(max(t, previous_end[c]) <= f["wake"] <= f["writes_done"] <= f["reads_done"] <= f["end"]
                and 0 <= f["prewrite_ns"] <= f["writes_done"]-f["wake"]
                and 0 <= f["preread_ns"] <= f["reads_done"]-f["writes_done"], f"Frame phases {key}")
        previous_end[c] = f["end"]
        for group, stage, low, high in (
                (writes, "write", f["wake"]+f["prewrite_ns"], f["writes_done"]),
                (releases, "read", f["writes_done"]+f["preread_ns"], f["reads_done"])):
            for z in sorted(group, key=lambda row: (row[stage+"_start"], row[stage+"_end"])):
                require(low <= z[stage+"_start"] <= z[stage+"_end"] <= high, f"{stage} order {key}")
                low = z[stage+"_end"]
        require(all(f["reads_done"] <= z["signal"] <= f["end"] for z in releases),
                f"Notification before all local inputs complete {key}")


def check_reads(mode, streams, jobs, reads, frames):
    require(len(reads) == 9746, "Read count")
    counts = Counter()
    # Replay the logical stream independently of the observed version tags.
    # At any release, all writes with D <= release must have been processed.
    # Check that no later *logical* write could already have reused a slot.
    history = {}
    for p in IDS:
        if OUT[p]:
            for j in range(-(H//T[p]), 0):
                history[p, slot_for(streams, mode, p, j)] = j
    for (i, j), z in jobs.items():
        begin = z["read_start"]
        invalid = 0
        for p in PARENTS[i]:
            idx = (i, j, p)
            r = reads[idx]
            latest, want, slot = demand(streams, mode, i, j, p)
            require(begin <= r["begin"] <= r["end"] <= z["read_end"] and
                    r["bytes"] == size(p, i), f"Read timing/size {idx}")
            begin = r["end"]
            require((r["want"], r["slot"], r["actual"], r["marker"]) == (want, slot, want, want),
                    f"Wrong selection, slot or tag {idx}")
            if latest >= 0:
                dependency = frames[CORE[p], (latest+1)*T[p]*1000]
                require(dependency["writes_done"] <= z["read_start"], f"Read before writes {idx}")
            if latest+1 < H//T[p]:
                local = frames[CORE[i], z["release"]]
                require(local["reads_done"] <= jobs[p, latest+1]["write_start"],
                        f"Next write before reads {idx}")
            if want < 0:
                require(history[p, slot] == want, f"Prehistory {idx}")
            else:
                writer = jobs[p, want]
                require(writer["slot"] == slot and writer["write_end"] <= r["begin"], f"Writer {idx}")
            for k in range(max(0, want+1), latest+1):
                require(jobs[p, k]["slot"] != slot, f"Premature logical re-use {idx}")
            valid = int(want < 0 or jobs[p, want]["stored"] == 1)
            require(r["valid"] == valid, f"Missing or spurious failure flag {idx}")
            invalid += 1-valid
            counts["prehistory"] += want < 0
            counts["historical"] += want < latest
            counts["coincident"] += z["release"] == (want+1)*T[p]*1000
        require(z["invalid"] == invalid, f"Invalid inputs {i},{j}")
        counts["invalid_reads"] += invalid
        counts["affected_jobs"] += invalid > 0
    return counts


def audit(mode, streams):
    root = HERE / "records" / mode
    for manifest, base in (("SHA256SUMS", root), ("inputs.sha256", HERE)):
        if (root / manifest).exists():
            verify_files(root / manifest, base)
    jobs = table(root/"jobs.csv.gz",
                 "i j release deadline read_start read_end read_cpu notify_cpu start compute_cpu done "
                 "slot stored write_start write_end write_cpu read_bytes write_bytes invalid signal", "i j")
    reads = table(root/"reads.csv.gz", "i j p want slot actual marker valid bytes begin end", "i j p")
    threads = table(root/"threads.csv", "i role core policy priority end_core end_policy end_priority cpu_ns",
                    "role i")
    frames = table(root/"frames.csv.gz",
                   "core time wake writes_done reads_done end nwrite nread prewrite_ns preread_ns", "core time")
    by_frame, late = check_jobs(mode, streams, jobs)
    check_frames(by_frame, frames)
    cpu = check_threads(threads, jobs)
    counts = check_reads(mode, streams, jobs, reads, frames)
    sums = Counter()
    for (i, j), z in jobs.items():
        sums["output_attempts"] += z["stored"] != 0
        sums["unavailable"] += z["stored"] == -1
        # The worker samples its completion before the release-store. A miss
        # at publication and a worker finishing past D are separate events.
        sums["unavailable_with_done_by_deadline"] += z["stored"] == -1 and (i, j) not in late
        if mode == "fg" and OUT[i]:
            slots = streams[i, i][1]
            sums["discard_writes"] += slots[j % len(slots)] == 255
        sums["read_bytes"] += z["read_bytes"]
        sums["write_bytes"] += z["write_bytes"]
    require((sums["output_attempts"], sums["read_bytes"], sums["write_bytes"]) ==
            (4179, 1_184_958_280, 866_730_200), f"Traffic {mode}")
    print(f"{mode}: threads={len(threads)} frames={len(frames)} jobs={len(jobs)} reads={len(reads)} "
          f"late={len(late)} io_cpu_ns={cpu['io']} worker_cpu_ns={cpu['worker']}")
    print("  " + " ".join(f"{k}={n}" for k, n in [*sums.items(), *counts.items()]))
    print("  late by task", dict(sorted(Counter(i for i, j in late).items())))
    return late


if __name__ == "__main__":
    modes = sys.argv[1:] or ["let", "fg"]
    if modes not in (["let"], ["fg"], ["let", "fg"]):
        raise SystemExit("usage: python3 -I -S -B check.py [let|fg]")
    config = profiles()
    late_sets = {mode: audit(mode, config) for mode in modes}
    if len(modes) == 2:
        let, fg = late_sets["let"], late_sets["fg"]
        print(f"Matched deadlines: both_late={len(let & fg)} fg_only={len(fg-let)} "
              f"let_only={len(let-fg)} net={len(fg)-len(let)}")
