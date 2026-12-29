# Running fgLET

Use the standard CPython 3.13 interpreter on x86-64 Linux. Run these examples from the project root. The [README](../README.md) covers Python setup. Use a new output directory for each run. The generated input directory and the default run directories are excluded by [.gitignore](../.gitignore).

For a short run from start to finish, choose a [command by figure number](../plots/README.md#synthetic-experiments). This guide covers custom inputs, individual optimizations, output interpretation and larger runs.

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

### Use an existing generated set

Pass the generator's output directory to `reproduce.py`. It reads the group sizes from `generation_summary.json` and processes **all DAGs** in that set. Check the size and selected methods with `--dry-run` first. The following example uses the two inputs generated at the start of this section and requires CPLEX.

~~~sh
python3 reproduce.py 6 7 --inputs runs/demo-inputs --timeout 30 --dry-run
python3 reproduce.py 6 7 --inputs runs/demo-inputs --timeout 30 --out runs/custom
~~~

After generating the default set and installing fLET, preview a run on all generated DAGs. This example uses the paper's thread limit and sets a common time limit of 1,000 seconds for all methods.

~~~sh
python3 reproduce.py 5 6 7 9 10 --inputs benchmarks/exp_bench_more --threads 64 --timeout 1000 --out runs/full --dry-run
~~~

Remove `--dry-run` to execute the plan. This can take a long time. Choose a thread limit appropriate for the host. Newly generated DAGs can yield different results from the original inputs.

### Solver settings by figure

`--threads` caps the CPLEX threads **per solve**. A worker runs one optimization at a time. The figure runner uses one worker throughout, even with `--threads 64`. The original experiments ran on a Linux server with Intel Xeon Platinum 8488C CPUs and a limit of 64 CPLEX threads per solve.

| Paper results | Original timing and concurrency | How to interpret a new run |
|---|---|---|
| Figures 5 and 7 | Up to six concurrent optimizations across batches. Each fLET search had 1,000 s. For 1L and Lyr, each Edge MILP had 10 s and each EdgeJob MILP had 1,000 s. Figure 7 uses the four fgLET solutions. | `--timeout` applies to each fLET search and each fgLET MILP. The example above gives Edge 1,000 s per MILP, compared with 10 s in the paper. |
| Figure 6 and Table 7 | One optimization at a time, with 1,000 s of wall-clock time per run including model construction. | Figure 6 plots elapsed time from the Lyr-EdgeJob run. The runner limits individual MILPs and does not enforce the separate whole-run deadline or collect Table 7 checkpoints. |
| Figures 9 and 10 | The guard sweeps used three or six workers across batches. DART had 1,000 s per search. The layered stage had 1,000 s in total per guard setting and method. | Each stage gets the full `--timeout` value. Figure 9 reuses the single-stage Lyr-Edge baseline from Figure 5 and checks that all baselines and the sweep share the same time and thread limits. |

For timing comparisons, use the same inputs, thread limit and host load across methods. Record any changes to the limits. Inspect `commands.txt`, the per-method `timeout_s` and `threads` in `base/*.json`, and `stages/run_config.json` for the sweep. The individual [batch drivers](#joint-and-two-stage-experiments) also allow multiple workers.

## Solve and interpret the output

Install a licensed CPLEX Studio with the C++ Concert headers and the Linux x86-64 static libraries. The native adapters were tested with CPLEX Studio 22.1.1. The examples assume that `FGLET_CPLEX_HOME` points to the SDK directory. The solver compiles the adapters with g++ on first use.

~~~sh
python3 solve.py --input 'benchmarks/RTSS 21.yaml' --out runs/exact
python3 solve.py --input 'benchmarks/RTSS 21_rounded.yaml' --out runs/rounded
~~~

After generating the default set, solve its first graph with the four fgLET methods.

~~~sh
python3 solve.py --dag-id 0 --methods 1L-Edge 1L-EdgeJob Lyr-Edge Lyr-EdgeJob --threads 1 --timeout 30 --out runs/fglet
~~~

The default method is Lyr-EdgeJob. The `--dag-id` option uses the number in the filename. The equivalent one-based selector for the first graph is `--case 1`. Use `--all` for every graph in the specified input directory. Choose an unused `--out` directory.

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
| `solution` and `summary` | Native solver decisions and metrics. See the time units below. |

Use the reconstructed sink metrics for comparisons. A `window_check` of `pass` with empty `replay_flags` means that the independent check found no violation of the modeled schedule. The fLET drivers report feasibility. For these drivers `solve.py` reports `budget-limited-feasible` when the recorded solver time reaches the limit, and `feasible` for an earlier successful return. The original driver value remains in `raw_status`. Neither label certifies an optimum.

For generated DAGs, single-stage fgLET uses an integer millisecond grid and rounds execution times up to ticks when loading tasks. fLET and the two-stage workflow use finer timing for execution costs. The independent window check uses the execution times from the input YAML. Inspect `ticks_per_ms` for the input grid and `solution.time_scale` for native fLET decisions.

A method can optimize a local objective that differs from sink TD. Inspect the status before treating a feasible result as optimal. A failed solve or a flagged schedule returns a nonzero exit status and keeps the attempt record.

## Joint and two-stage experiments

The first command checks the Joint formulation on a small graph. The second compares Joint and layered optimization on a single input from the default generated set. Figure 8 additionally requires [certified AllJoint bounds](../plots/README.md#figure-8).

~~~sh
python3 scripts/check_jsa_candidate_global.py --timeout 5 --threads 1
python3 scripts/run_jsa_candidate_global_ablation.py --task-counts 10 --samples-per-config 1 --max-cases 1 --timeout 5 --threads 1 --workers 1 --min-available-memory-gib 2 --output-dir runs/joint
~~~

With the [fLET drivers](../baselines/README.md) installed, run the two-stage search with the initial MDA limit. To examine the TD–MDA tradeoff, pass several values such as `--lambdas 0 0.25 0.5 0.75 1` in a new run.

~~~sh
python3 scripts/run_jsa_td_mda_tradeoff.py --samples-per-config 1 --max-cases 1 --lambdas 0 --skip-global --timeout 5 --threads 1 --task-workers 1 --layered-workers 1 --min-available-memory-gib 2 --output-dir runs/sweep
~~~

Both runners check available memory, swap and load before dispatch. The batch drivers can pause until resources become available. The examples above use one worker at a time per stage, at least 2 GiB available memory and the batch defaults of at most 8 GiB of total swap in use and a one-minute load of 120. Choose limits appropriate for your host with `--min-available-memory-gib`, `--max-swap-used-gib` and `--max-load`. The two-stage driver also accepts `--max-swap-growth-gib` to measure growth since launch and `--fail-on-pause` to stop immediately.

Check that the expected, completed and valid record counts match in `progress.json` before plotting. To continue an interrupted run, pass `--resume` with the same files, settings and output directory. After changing an input in place, choose a new directory because checkpoints use file paths.

## Buffer sizes

The [Figure 7 commands](../plots/README.md#figures-57) reconstruct static storage from the four fgLET solutions. The output table `runs/figures/fig07.csv` includes the number of payload slots and the writer-slot table size for each graph and method.

For the three-task example, vary the age limit in microseconds and the communication storage cap in bytes. These examples use only the Python standard library.

~~~sh
python3 waters/capacity/optimizer.py --age-us 24000
python3 waters/capacity/optimizer.py --age-us 27000 --bytes 18000
~~~

## Case studies

- [WATERS](../benchmarks/WATERS.md) uses the six-core mapping and fixed response-time bounds. Its [communication test](../embedded/waters/README.md) supports a functional check on the host and a timed run on the device.
- [PX4-RT](../embedded/px4rt9/README.md) uses a dedicated nine-task model. The guide covers read-table generation, public input retrieval and device measurements.
