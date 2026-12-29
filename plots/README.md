# Paper figures

This guide covers the experimental plots in Figures 5–10 and 12–14.

Run the commands from the repository root. The [Python setup](../README.md#set-up-python) covers the plotting dependencies. Rendering from prepared tables requires no solver. To generate new data, use the requirements in the table below. The input graphs and measurements determine the plotted values. The repository contains no experimental results.

## Synthetic experiments

Choose the figure numbers you need. The [runner](../reproduce.py) generates inputs, runs only the relevant methods, checks the results and draws the figures.

| Figure | Run from scratch | Required tools beyond Python |
|---|---|---|
| [5 · Six-method comparison](single_stage.py) | `python3 reproduce.py 5` | [CPLEX](../README.md#run-the-optimizer) and [both fLET drivers](../baselines/README.md) |
| [6 · Lyr-EdgeJob scalability](fair_scale.py) | `python3 reproduce.py 6` | CPLEX |
| [7 · Static buffers](single_stage.py) | `python3 reproduce.py 7` | CPLEX |
| [9 · Two-stage comparison at λ = 0](twostage.py) | `python3 reproduce.py 9` | CPLEX and both fLET drivers |
| [10 · Guard sweep](twostage.py) | `python3 reproduce.py 10` | CPLEX and the DART driver |

Combine figures in a single invocation to share one input set and run each method once per DAG and setting. The quick run uses one worker and one CPLEX thread. See [solver settings by figure](../docs/RUNNING.md#solver-settings-by-figure) before comparing runtimes with the paper.

~~~sh
python3 reproduce.py 5 6 7 9 10 --dry-run
python3 reproduce.py 5 6 7 9 10
~~~

On the first run, look in `runs/synthetic/figures/`. The runner prints the actual directory on completion. The run also contains `commands.txt`, generated `inputs/` and, as needed, `base/` and `stages/`. Pass `--out runs/my-study` to select a new directory. Existing results are preserved. Each completed step can be inspected separately.

## Run individual steps or redraw figures

Use these alternative commands to see the individual tools, change a parameter or redraw existing results. If you ran the combined command above, use its `base/` and `stages/` paths in place of `runs/base` and `runs/stages` in the plotting commands. Leave the corresponding input files in place.

### Generate and solve

The short run uses one ten-task DAG per degree limit and four seconds per solver call. For a uniform 1,000-second limit and up to 64 threads per solve, replace `--timeout 4 --threads 1` below with `--timeout 1000 --threads 64`. Choose new output directories.

~~~sh
python3 scripts/generate_exp_bench.py --task-counts 10 --samples-per-config 1 --output-dir runs/inputs
python3 solve.py --base-dir runs/inputs --all --methods LocalTD GlobalTD 1L-Edge 1L-EdgeJob Lyr-Edge Lyr-EdgeJob --timeout 4 --threads 1 --out runs/base
~~~

For Figures 6 and 7 alone, the four fgLET methods suffice. Omit `LocalTD GlobalTD` to run without fLET. Check the solver statuses and scheduling-window flags in the JSON files.

### Figures 5–7

~~~sh
python3 plots/render.py 5 --run-dir runs/base
python3 plots/fair_scale.py --input-dir runs/base
python3 plots/render.py 7 --run-dir runs/base
~~~

| Figure | PDF in `runs/figures/` | Input and calculation |
|---|---|---|
| 5 | `eval_results_2x2_jsa.pdf` | Six methods from [solve.py](../solve.py). TD comes from sink timestamps. Timed-out attempts without TD contribute only to runtime. |
| 6 | `fair_scale.pdf` | [Lyr-EdgeJob timing](fair_scale.py) against jobs, chains and local version choices. The same command also accepts a directory containing `scaling.csv` and `version_counts.csv`. |
| 7 | `m4d_sbp_memory_overhead_2x2.pdf` | [Static buffer allocation](../scripts/plot_fglet_sbp_memory_overhead.py) reconstructed from the four fgLET solutions. Error bars show one standard error where the group has multiple observations. |

### Figures 9–10

Use the same DAGs, `--threads` and `--timeout` as the baseline run. The figure runner passes these settings to both steps automatically. Figure 9 checks that they match before plotting.

The following command evaluates the two layered methods at all 13 guard settings. The short run uses one worker per stage. It stops if available memory drops below 2 GiB, swap usage grows by more than 2 GiB or one-minute load exceeds 120. See [resource limits](../docs/RUNNING.md#joint-and-two-stage-experiments) for longer runs.

~~~sh
python3 scripts/run_jsa_td_mda_tradeoff.py --base-dir runs/inputs --samples-per-config 1 --lambdas 0 0.05 0.1 0.15 0.2 0.25 0.3 0.35 0.4 0.45 0.5 0.75 1 --skip-global --timeout 4 --threads 1 --task-workers 1 --layered-workers 1 --min-available-memory-gib 2 --max-swap-growth-gib 2 --fail-on-pause --output-dir runs/stages
python3 plots/render.py 9 --run-dir runs/stages --baseline-dir runs/base
python3 plots/render.py 10 --run-dir runs/stages
~~~

Figure 9 writes `m4b_two_stage_td_mda.pdf`. It pairs the baseline solutions with the λ = 0 results. Panel (b) includes only DAGs on which GlobalTD and DART both finish before the time limit. A short run may leave this panel empty.

Figure 10 writes `m4b_td_vs_lambda_dual_axis.pdf`. Each point averages the per-DAG reductions relative to defLET. The [loader](render.py) adds one sink period to the publication ages in `results_long.csv` for both figures.

Each `render.py` command also saves its plotted table as `figNN.csv`. To redraw a figure from that table alone, use its number and CSV path.

~~~sh
python3 plots/render.py 9 --csv runs/figures/fig09.csv --out-dir runs/redrawn
~~~

## Figure 8

The [TD loss plot](td_loss_bounds.py) needs the initial bounds and certified optima of **both** Joint and AllJoint. A standard Joint run alone cannot supply the verified curves. Provide one row per case in `runs/optimality/per-instance.csv` with these columns.

~~~csv
case,td0,lyr,old_j_solver_lb,old_j_incumbent,old_all_lb,old_all_ub,joint_lb,joint_ub,all_lb,all_ub
~~~

Use integer milliseconds for TD. Leave both entries of an unavailable initial bound pair empty. Each final lower bound must equal its upper bound.

~~~sh
python3 plots/td_loss_bounds.py --input runs/optimality/per-instance.csv
~~~

This writes `runs/figures/td_loss_bounds.pdf` and a PNG. The paper uses Liberation Sans for this figure.

## Figures 12–14

Run the [WATERS experiment](../benchmarks/WATERS.md#run-the-optimization) with `--paper-grid`. The [comparison and guard plots](../experiments/waters2019_verified/plot.py) read `runs/waters/all_results.csv`. The [memory plot](waters_capacity.py) runs a separate capacity sweep from the fLET-DART record. To redraw it from the output table alone, replace `--dart runs/waters/records/fLET-DART.json` with `--csv runs/figures/sweep.csv`.

~~~sh
python3 experiments/waters2019_verified/redraw.py --data-dir runs/waters --out-dir runs/figures
python3 plots/waters_capacity.py --dart runs/waters/records/fLET-DART.json --out-dir runs/figures
~~~

The PDF names are `waters2019_main_td_mda.pdf`, `waters2019_lambda_td_mda.pdf` and `waters-paired.pdf`. See the [WATERS guide](../benchmarks/WATERS.md) for the separate table inputs and capacity experiment.
