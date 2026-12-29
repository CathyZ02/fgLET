# Running fgLET

Use the standard CPython 3.13 interpreter on x86-64 Linux. Run these examples from the project root. The [README](../README.md) covers Python setup. Use a new output directory for each run. The generated input directory and the default run directories are excluded by [.gitignore](../.gitignore).

## Generate inputs

This short example generates two ten-task graphs and validates them without a native solver.

~~~sh
python3 scripts/generate_exp_bench.py --task-counts 10 --max-in-outs 2 --samples-per-config 2 --seed 42 --output-dir runs/demo-inputs
python3 solve.py --base-dir runs/demo-inputs --check-inputs --all
~~~

For the default set, run the following commands.

~~~sh
python3 scripts/generate_exp_bench.py
python3 solve.py --check-inputs --all
~~~

The default directory is `benchmarks/exp_bench_more`, resolved from the project root. The default seed is 20261229. The generator visits task counts 10, 20, 30 and 40 in order. Within each task count, it visits degree limits 2, 3, 4 and 5. Each graph has four sources and one sink. UUniFast assigns task utilization, then the generator checks schedulability under rate-monotonic priorities.

The default batch has 16 groups of 100 files. The first group contains `dag_0.yaml` through `dag_99.yaml`. The next starts at `dag_100.yaml`. The solver reads group sizes and order from `generation_summary.json` and checks task timing, graph structure and source-to-sink paths. Use `--per-group` to require a particular group size.

The generator requires an empty or absent output directory. To replace the default set, pass `--backup-to ../previous-inputs` with an unused path on the same filesystem. The generator finishes the new set before moving the previous directory. To try a different seed in parallel, use `--output-dir` and pass the corresponding `--base-dir` to the solver.

## Solve and interpret the output

Install a licensed CPLEX Studio with the C++ Concert headers and the Linux x86-64 static libraries. The native adapters were tested with CPLEX Studio 22.1.1. The examples assume that `FGLET_CPLEX_HOME` points to the SDK directory. The solver compiles the adapters with g++ on first use.

~~~sh
python3 solve.py --input 'benchmarks/RTSS 21.yaml' --out runs/exact
python3 solve.py --input 'benchmarks/RTSS 21_rounded.yaml' --out runs/rounded
python3 solve.py --dag-id 0 --methods 1L-Edge 1L-EdgeJob Lyr-Edge Lyr-EdgeJob --threads 1 --timeout 30 --out runs/fglet
~~~

The default method is Lyr-EdgeJob. The `--dag-id` option uses the number in the filename. The equivalent one-based selector for the first graph is `--case 1`. Use `--all` for every graph in the specified input directory. The time limit applies to each optimization. A batch may take considerably longer.

The RTSS model with fractional periods uses three ticks per millisecond. Use the rounded model or generated integer-period DAGs for the [optional fLET baselines](../baselines/README.md).

~~~sh
python3 solve.py --case 1 --methods LocalTD GlobalTD Lyr-EdgeJob --out runs/comparison
~~~

Each output directory contains `inputs.csv` and one JSON file per attempt. Use the file path to match runs from different samplers.

| JSON field | Meaning |
|---|---|
| `status` and `wall_seconds` | Solver outcome and elapsed time before the independent schedule check |
| `default_td` and `reported_td` | Default and optimizer-reported TD in milliseconds |
| `paper_td_ms` and `paper_mda_ms` | TD and MDA reconstructed from the timestamps at the sink |
| `window_check` and `replay_flags` | Scheduling-window check and other issues found while following the selected versions |
| `solution` and `summary` | Native solver decisions and metrics. Use `ticks_per_ms` to interpret the model time axis. |

Use the reconstructed sink metrics for comparisons. A method can optimize a local objective that differs from sink TD. Inspect the status before treating a feasible result as optimal. A failed solve or a flagged schedule returns a nonzero exit status and keeps the attempt record.

## Joint and two-stage experiments

These commands use the default generated set. The first checks the Joint formulation on a small graph. The second compares Joint and layered optimization on a single input.

~~~sh
python3 scripts/check_jsa_candidate_global.py --timeout 5 --threads 1
python3 scripts/run_jsa_candidate_global_ablation.py --task-counts 10 --samples-per-config 1 --max-cases 1 --timeout 5 --threads 1 --workers 1 --min-available-memory-gib 2 --output-dir runs/joint
python3 scripts/plot_jsa_candidate_global_ablation.py --run-dir runs/joint
~~~

With the [fLET drivers](../baselines/README.md) installed, run the two-stage search with the initial MDA limit. To examine the TD–MDA tradeoff, pass several values such as `--lambdas 0 0.25 0.5 0.75 1` in a new run.

~~~sh
python3 scripts/run_jsa_td_mda_tradeoff.py --samples-per-config 1 --max-cases 1 --lambdas 0 --skip-global --timeout 5 --threads 1 --task-workers 1 --layered-workers 1 --min-available-memory-gib 2 --output-dir runs/sweep
python3 scripts/plot_jsa_extension_preliminary.py --run-dir runs/sweep
~~~

Both runners check available memory, swap and load before dispatch. The small examples use one worker at a time per stage. Set appropriate limits for larger runs. To continue an interrupted run, pass `--resume` with the same files, settings and output directory. After changing an input in place, choose a new directory because checkpoints use file paths.

## Buffer sizes and plots

The table and plotting API below produces a CSV summary and detailed JSONL assignments from one newly generated graph. The two memory tools read these assignments. The first counts ring-buffer slots. The second calculates static buffer allocation and writer maps.

~~~sh
python3 - <<'PY'
from FgLET import run_benchmark_and_plot
from solve import METHODS

run_benchmark_and_plot(
    base_dir="benchmarks/exp_bench_more/NN_10-NEN_4-ID_2-OD_2/dag_0.yaml",
    output_dir="runs/metrics",
    enabled_optimizers=[METHODS[m] for m in ("1L-Edge", "1L-EdgeJob", "Lyr-Edge", "Lyr-EdgeJob")],
    milp_threads=1, milp_timeout_sec=10, milp_sink_da_constraint=True,
    milp_fork_round_global_da_constraint=True, milp_allow_positive_read_offset=True)
PY
python3 scripts/plot_fglet_memory_overhead.py --run-dir runs/metrics
python3 scripts/plot_fglet_sbp_memory_overhead.py --run-dir runs/metrics
~~~

For the three-task example, vary the age limit in microseconds and the communication storage cap in bytes. These examples use only the Python standard library.

~~~sh
python3 waters/capacity/optimizer.py --age-us 24000
python3 waters/capacity/optimizer.py --age-us 27000 --bytes 18000
~~~

## Case studies

- [WATERS](../benchmarks/WATERS.md) uses the six-core mapping and fixed response-time bounds. Its [communication test](../embedded/waters/README.md) supports a functional check on the host and a timed run on the device.
- [PX4-RT](../embedded/px4rt9/README.md) uses a dedicated nine-task model. The guide covers read-table generation, public input retrieval and device measurements.
