# PX4-RT T1 flight control

The [nine-task model](t1.yaml) follows the KDBench T1 configuration. Its twelve forward dependencies form five paths from Sensors to MulticopterRateControl. The [source mapping](dependencies.md) links the task periods, uORB topics and PX4-RT source locations. One 150 ms hyperperiod contains 89 jobs and 110 input reads.

Run the host commands from the repository root on Linux x86-64 with the [Python dependencies](../../requirements.txt), g++ and CPLEX with Concert. Set `FGLET_CPLEX_HOME` to the directory containing `cplex/` and `concert/`. Only the device measurements require an Orin NX. For the [offline comparison](#compare-all-eleven-configurations-offline-on-the-host), you can skip the device steps.

## Generate a read table on the host

The [read-table generator](methods/board.py) solves the logical reads for defLET, 1L-EdgeJob and Lyr-EdgeJob with nonpositive read offsets. It uses the bundled graph and builds the solver adapter on first use.

~~~sh
python3 embedded/px4rt9/methods/board.py runs/px4/reads.csv
~~~

Expect 330 read assignments plus a header. Reuse this file for both preparation and verification. For a new experiment, use a fresh run directory in place of `runs/px4` throughout the commands below.

## Prepare the device inputs on the host

The [public scenario](https://gitlab.inria.fr/kdbench/singlecore/data/-/tree/4cf8b08d3f38c14c9f68789a14bbdc7026ed33bc/short_mission/scenario1) supplies task execution samples and topic payloads. The following command downloads the [pinned files](public.sha256) into a local working directory and prepares a new board directory. Omit `--fetch` if you already have these files in `runs/px4/raw`.

~~~sh
python3 embedded/px4rt9/prepare.py runs/px4/raw runs/px4/board --reads runs/px4/reads.csv --fetch
~~~

## Run the experiment on the Jetson

Transfer `runs/px4/board/` to an NVIDIA Jetson Orin NX with g++, Bash, `taskset` and gzip. Run the following command **inside that directory on the Jetson**. It compiles the driver and pins it to CPU 3. For a repeat measurement, use a fresh board directory without `result/`.

~~~sh
bash run.sh 3
~~~

The [driver](main.cpp) uses a single worker, applies writes before reads at a common event time and simulates execution demands with the thread CPU clock. The workload uses recorded payloads and does not run the flight controller. It tests periodic publication and publication conditioned on fresh data, with and without simulated CPU work.

## Verify and export the measurements on the host

Return the resulting `result/` directory to `runs/px4/result/` on the host. From the repository root, use the read table from the same run to check each job and input read against an independent version history. Choose a new analysis directory each time.

~~~sh
python3 embedded/px4rt9/verify.py runs/px4/result runs/px4/analysis --reads runs/px4/reads.csv
python3 embedded/px4rt9/export.py runs/px4/result runs/px4/analysis
~~~

The verifier writes `runs/px4/analysis/summary.csv` with maximum logical TD and preparation deadline misses for each method, publication rule and computation setting. The export preserves job timings in `runs/px4/analysis/trace.csv`.

## Compare all eleven configurations offline on the host

Build the [native fLET baselines](../../baselines/README.md) in `LET_OPT/build/` or set `FGLET_FLET_BUILD` to the build directory containing `RunSingleFile/` and `libLET_OPT.so`. The [comparison](methods/compare.py) needs only `Execution_times.csv` from the [public scenario](https://gitlab.inria.fr/kdbench/singlecore/data/-/tree/4cf8b08d3f38c14c9f68789a14bbdc7026ed33bc/short_mission/scenario1). Use the file downloaded during preparation or pass its local path directly. Supply a new output directory.

~~~sh
python3 embedded/px4rt9/methods/compare.py runs/px4/raw/Execution_times.csv runs/px4/comparison --limit 1000
~~~

The comparison uses the maximum observed time for each task to obtain fixed-priority response-time bounds, then rounds each bound up to a whole millisecond. These estimates depend on the input trace. See `runs/px4/comparison/summary.csv` for TD, MDA and solver statuses. The comparison also outputs task timings, read assignments, sink metrics and a `board_reads.csv` table for the three device methods. You can pass that table to both `prepare.py` and `verify.py` with `--reads`.
