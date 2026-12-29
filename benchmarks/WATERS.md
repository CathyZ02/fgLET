# WATERS 2019 · Figures 12–14

The [task model](waters2019_time_triggered_dag_wcrt_verified.yaml) assigns nine periodic tasks to six cores under fixed priorities. Eleven edges form eight chains ending at DASM. The model uses milliseconds, a 15 ms Planner period and a GPU suspension for Detection. See the [WATERS Industrial Challenge](https://www.ecrts.org/forum/download/WATERS_Industrial_Challenge_2019.pdf) for the application and [Casini et al.](https://retis.santannapisa.it/~a.biondi/papers/JSA22-opt.pdf) for the deployment model.

Run the commands from the repository root after installing the [Python dependencies](../README.md). These offline experiments require no Jetson. The [board experiment](../embedded/waters/README.md) measures I/O overhead separately.

| Goal | Start here | Requirements |
|---|---|---|
| Check the graph and recompute response times | [Check the model](#check-the-model) | Python |
| Generate new results and figures | [Run the optimization](#run-the-optimization) | Python, LET_OPT sources and CPLEX |
| Plot results you already have | [Redraw the figures](#redraw-the-figures) | Python and the relevant CSV or DART record |

## Check the model

~~~sh
python3 experiments/waters2019_verified/run.py validate
~~~

Look for `"status": "validated"` and nine tasks. Each task lists its execution time, worst-case response time and deadline. To save the checked input without running a solver, use `python3 experiments/waters2019_verified/run.py prepare --run-dir runs/waters-input`. This optional snapshot is separate from the optimization directory.

## Run the optimization

### 1. Prepare the baseline sources once

Use Linux x86-64 with CMake, g++ supporting C++17, Boost, Eigen3, yaml-cpp and IBM ILOG CPLEX Studio 22.1.1. The build uses Concert, static C++ libraries and the `cplex` executable. Follow [step 1 of the baseline setup](../baselines/README.md#1-prepare-the-sources) to prepare the required LET_OPT revision.

Skip this step when the prepared `LET_OPT/` directory and its local `CPLEX` link already exist. The next step builds the WATERS executables directly from these sources.

### 2. Build and run the paper grid

Choose a new run directory. The commands below run one configuration at a time with one CPLEX thread. `--paper-grid` selects the guard values. To use the paper's solver thread limit, set `--threads 64`. The separate `--workers` option controls simultaneous configurations and `--jobs` controls compilation.

~~~sh
python3 experiments/waters2019_verified/run.py prepare-run --run-dir runs/waters --paper-grid --jobs 4 --threads 1 --workers 1 &&
python3 experiments/waters2019_verified/run.py start --run-dir runs/waters --wait
~~~

The batch includes defLET, three fLET baselines, four fgLET variants, Joint and two guard sweeps. The paper grid uses 21 values of λ per method from 0 to 1 in steps of 0.05, for 51 configurations overall. Omitting `--paper-grid` selects the shorter 13-point grid with 35 configurations.

### 3. Check the results

The controller automatically generates `runs/waters/all_results.csv` and the PDF and PNG files for Figures 12 and 13 under `runs/waters/figures/`. The `terminal` count includes failed attempts. Check `valid`, `invalid_records` and the solver and memory statuses in the CSV. A model-size limit can leave Joint without a point in Figure 12. A cross beside a method marks a missing result.

### 4. Generate Figure 14

The capacity experiment holds the fLET-DART windows fixed. For each MDA bound, it runs without a memory cap and with caps at 75%, 90% and 100% of the uncapped allocation. Use a valid DART record from step 2.

~~~sh
python3 plots/waters_capacity.py --dart runs/waters/records/fLET-DART.json --out-dir runs/figures
~~~

This writes `sweep.csv`, `waters-paired.pdf` and `waters-paired.png` in `runs/figures/`. Each segment connects the two MDA outcomes for one cap. The search reports feasible assignments. A different DART solution may change the results or violate the timing assumptions of the two-slot analysis.

## Monitor or resume a run

Omit `--wait` from `start` to run in the background. Check progress in a second terminal with

~~~sh
python3 experiments/waters2019_verified/run.py status --run-dir runs/waters
~~~

If the controller stops early, inspect `runs/waters/controller.log` and the relevant `runs/waters/attempts/<id>/<attempt>/worker.log`. To resume pending work while retaining finished records, run

~~~sh
python3 experiments/waters2019_verified/run.py start --run-dir runs/waters --wait
~~~

To rebuild the tables and figures from saved records after the controller stops, run

~~~sh
python3 experiments/waters2019_verified/run.py finalize --run-dir runs/waters
~~~

If the build fails, see `runs/waters/build_*.log`. After fixing the cause, use a new run directory and update the paths in subsequent commands.

## Redraw the figures

For Figures 12 and 13, use the directory containing `all_results.csv`. The outputs are `waters2019_main_td_mda` and `waters2019_lambda_td_mda`, each in PDF and PNG.

~~~sh
python3 experiments/waters2019_verified/redraw.py --data-dir runs/waters --out-dir runs/figures
~~~

If you have separate comparison and guard tables, use

~~~sh
python3 experiments/waters2019_verified/redraw.py --main-csv runs/waters/main_results.csv --lambda-csv runs/waters/lambda_results.csv --out-dir runs/figures
~~~

Figure 14 reads the eight WATERS capacity rows in `sweep.csv`. The required columns are `graph,A_us,percent,B_B,status,allocated_B,td_us,mda_us`.

~~~sh
python3 plots/waters_capacity.py --csv runs/figures/sweep.csv --out-dir runs/figures
~~~

## Optional Joint model

Check the Lyr-EdgeJob record as a warm start for the large Joint model with

~~~sh
python3 experiments/waters_joint/prepare.py --seed runs/waters/records/fgLET-Lyr-EdgeJob.json
~~~

The following high-memory step builds the sparse model and warm start in a new directory. It does not solve Joint.

~~~sh
python3 experiments/waters_joint/prepare.py --seed runs/waters/records/fgLET-Lyr-EdgeJob.json --build runs/joint
~~~
