# PX4-RT T1 flight control

The [nine-task model](t1.yaml) follows the KDBench T1 configuration. Its twelve forward dependencies form five paths from Sensors to MulticopterRateControl. The [source mapping](dependencies.md) links the task periods, uORB topics and PX4-RT source locations. One 150 ms hyperperiod contains 89 jobs and 110 input reads.

## Generate a read table

Run these commands from the project root with the Python dependencies and CPLEX installed. The [read-table generator](methods/board.py) solves the logical reads for defLET, 1L-EdgeJob and Lyr-EdgeJob with nonpositive read offsets. It needs only the graph and the solver.

~~~sh
python3 embedded/px4rt9/methods/board.py runs/px4/reads.csv
~~~

## Prepare the device inputs

The [public scenario](https://gitlab.inria.fr/kdbench/singlecore/data/-/tree/4cf8b08d3f38c14c9f68789a14bbdc7026ed33bc/short_mission/scenario1) supplies task execution samples and topic payloads. The following command downloads the [pinned files](public.sha256) into a local working directory and prepares a new board directory. Omit `--fetch` if you already have these files in `runs/px4/raw`.

~~~sh
python3 embedded/px4rt9/prepare.py runs/px4/raw runs/px4/board --reads runs/px4/reads.csv --fetch
~~~

Transfer the board directory to an NVIDIA Jetson Orin NX with g++ and run `bash run.sh 3` inside it. The argument selects a CPU core. The [driver](main.cpp) uses a single worker, applies writes before reads at a common event time and simulates execution demands with the thread CPU clock. The workload uses recorded payloads and does not run the flight controller. It tests periodic publication and publication conditioned on fresh data, with and without simulated CPU work.

Return the resulting `result` directory to `runs/px4/result` on the host. Use the read table from the same run to check each job and input read against an independent version history.

~~~sh
python3 embedded/px4rt9/verify.py runs/px4/result runs/px4/analysis --reads runs/px4/reads.csv
python3 embedded/px4rt9/export.py runs/px4/result runs/px4/analysis
~~~

## Compare all eleven configurations offline

The [comparison](methods/compare.py) also needs the [native baselines](../../baselines/README.md) and the scenario's `Execution_times.csv`. It uses the maximum observed time for each task to obtain fixed-priority response-time bounds, then rounds each bound up to a whole millisecond. These estimates depend on the input trace.

~~~sh
python3 embedded/px4rt9/methods/compare.py runs/px4/raw/Execution_times.csv runs/px4/comparison --limit 1000
~~~

The output includes solver statuses, task timings, read assignments, sink metrics and a `board_reads.csv` table for the three device methods. You can pass that table to both `prepare.py` and `verify.py` with `--reads`.
