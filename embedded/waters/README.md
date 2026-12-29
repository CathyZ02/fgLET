# Six-core WATERS communication test

The [runtime](runtime.cpp) uses one high-priority I/O thread per core. Both modes use the same task mapping, releases, cross-core ordering and payload sizes. The LET mode reads the latest shared value. The fgLET mode uses per-job read offsets and version slots. Workers simulate task execution with CPU time. Detection also suspends to model GPU execution.

## Check the implementation on a Linux host

Install the [Python dependencies](../../requirements.txt) and g++ with C++17 support. From the repository root, run the functional test. It needs no CPLEX installation, Jetson or real-time privileges.

~~~sh
python3 embedded/waters/prepare.py --zero-offsets --check
~~~

The command builds and runs both access modes in a temporary directory. Check for `tag_errors=0` on both the `let` and `fg` lines. The test uses default timing and zero read offsets. It checks version tags, read ordering and traffic without CPU pinning, simulated work or deadline measurements. You can repeat it at any time.

## Prepare the optimized pair on the host

First obtain a valid Lyr-EdgeJob record from [a WATERS solve](../../benchmarks/WATERS.md). Then prepare the device inputs from the repository root. The [preparation script](prepare.py) derives task releases and creates periodic slot maps using the [payload sizes](../../waters/memory/bundles.json).

~~~sh
python3 embedded/waters/prepare.py runs/pair --record runs/waters/records/fgLET-Lyr-EdgeJob.json
~~~

Append `--check` to test these specific inputs on the host during preparation. Use a new output directory for each pair. The command creates missing parent directories.

## Time a matched pair on the Jetson

Transfer the `runs/pair/` directory prepared with `--record` to an Orin NX with g++, Python 3, Bash, `taskset` and gzip. Run these commands **inside that directory on the Jetson**. The [runner](run.sh) requires exactly CPUs 0 through 5 online, a non-root user and an RT priority limit of at least 22. It applies SCHED_FIFO, measures one hyperperiod per mode and creates a new `records/` directory.

~~~sh
g++ -O3 -std=c++17 -Wall -Wextra -pthread runtime.cpp -o replay &&
bash run.sh &&
python3 -I -S -B check.py
~~~

The [checker](check.py) reports deadline misses for each mode and compares the same jobs across modes. Transfer `records/` back to `runs/pair/records/` on the host to retain the timings, input availability and thread information. Per-job timings are in `records/let/jobs.csv.gz` and `records/fg/jobs.csv.gz`. To repeat the measurement, use a fresh device directory without `records/`.
