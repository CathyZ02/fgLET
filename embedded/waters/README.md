# Six-core WATERS communication test

The [runtime](runtime.cpp) uses one high-priority I/O thread per core. Both modes use the same task mapping, releases, cross-core ordering and payload sizes. The LET mode reads the latest shared value. The fgLET mode uses per-job read offsets and version slots. Workers simulate task execution with CPU time. Detection also suspends to model GPU execution.

## Prepare a new run

From the repository root, use a valid Lyr-EdgeJob record from [a WATERS solve](../../benchmarks/WATERS.md). The [preparation script](prepare.py) derives task releases and creates periodic slot maps using the [payload sizes](../../waters/memory/bundles.json).

~~~sh
python3 embedded/waters/prepare.py runs/pair --record runs/waters/records/fgLET-Lyr-EdgeJob.json
~~~

For a functional check without a solver, run `python3 embedded/waters/prepare.py runs/pair --zero-offsets` instead. This uses the default timing and zero offsets on every edge. It exercises both access modes without testing the optimized schedule.

## Build and check

On Linux, compile in the generated directory. Test mode checks version tags, read ordering and traffic without CPU pinning, real-time scheduling or simulated computation.

~~~sh
cd runs/pair
g++ -O3 -std=c++17 -Wall -Wextra -pthread runtime.cpp -o replay
./replay let test
./replay fg test
~~~

## Time a matched pair

Transfer the prepared directory to an Orin NX and build there. The [runner](run.sh) requires CPUs 0 through 5 online, a non-root user and an RT priority limit of at least 22. From this directory run `bash run.sh`, then `python3 -I -S -B check.py`. The runner applies SCHED_FIFO and measures one hyperperiod per mode. It saves deadline misses, missing inputs, timing and thread information under `records/`. A functional check alone gives no timing or schedulability evidence.
