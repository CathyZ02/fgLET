# fgLET

Fine-grained Logical Execution Time (fgLET) chooses which producer version each input reads. It reduces **time disparity (TD)** across source timestamps while bounding **maximum data age (MDA)**.

[Quick start](#start-with-a-small-example) · [Run by figure number](#run-by-figure-number) · [All experimental plots](plots/README.md) · [C/C++ API](#call-fglet-from-c-or-c) · [WATERS 2019](benchmarks/WATERS.md) · [Jetson Orin NX](#embedded-implementation-on-nvidia-jetson-orin-nx) · [Solver guide](docs/RUNNING.md)

This repository includes the optimizers, workload generator, case studies, plotting scripts and **two C++ implementations for the NVIDIA Jetson Orin NX**. Synthetic DAGs and experimental results are generated locally. A short run checks the workflow. The values in the paper depend on the original inputs, solver limits and hardware.

## Start with a small example

Run the commands from the project root. The first example uses only the Python standard library.

~~~sh
python3 studies/small/enumerate.py --summary
~~~

This enumerates the feasible read assignments on [four small graphs](studies/small/inputs/). Check the first two rows. On `cascade`, restricting the candidate edges costs 3 ms of TD at the tighter MDA limit. Both methods reach zero TD when the limit is relaxed.

| Graph | MDA limit (ms) | Joint TD (ms) | AllJoint TD (ms) |
|---|---:|---:|---:|
| cascade | 13 | 3 | 0 |
| cascade | 16 | 0 | 0 |

## Set up Python

Use an **x86-64 Linux** host with glibc 2.34 or later and **CPython 3.13** with the GIL enabled. Create the environment once. The local checks need no CPLEX installation, Jetson or downloaded task data.

~~~sh
python3.13 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 verify.py
~~~

Look for `Local checks passed.` In a new shell, activate the same environment with `. .venv/bin/activate`.

## Choose an experiment

| Goal | Start here | Extra requirements |
|---|---|---|
| Check memory limits on a three-task graph | `python3 waters/capacity/optimizer.py --age-us 27000 --bytes 18000` | None |
| Recompute WATERS response times | `python3 experiments/waters2019_verified/run.py validate` | None |
| Plot scalability and storage (Figs. 6–7) | [Set up CPLEX](#run-the-optimizer), then [run by figure number](#run-by-figure-number) | CPLEX and g++ |
| Compare fLET and fgLET and vary the MDA guard (Figs. 5, 9–10) | [Build fLET](baselines/README.md), then [choose the figure numbers](#run-by-figure-number) | CPLEX and fLET drivers |
| Plot verified TD losses (Fig. 8) | [Read the required columns](plots/README.md#figure-8) | Joint and AllJoint bounds CSV |
| Run the WATERS optimization and capacity sweep (Figs. 12–14) | [Run WATERS](benchmarks/WATERS.md#run-the-optimization) | CPLEX and prepared LET_OPT sources |
| Measure communication on hardware | [Jetson instructions](#embedded-implementation-on-nvidia-jetson-orin-nx) | See each case study |

## Run the optimizer

Use a Linux x86-64 host with g++ and IBM ILOG CPLEX Studio including Concert. Set `FGLET_CPLEX_HOME` to the directory containing `cplex/` and `concert/`. Adjust the first line for your installation.

~~~sh
export FGLET_CPLEX_HOME="$HOME/cplex"
~~~

### Run by figure number

**Each number after [`reproduce.py`](reproduce.py) is a figure number in the paper.** Choose one command below. The script generates the inputs, runs the required optimizations, checks the results and saves each requested plot as **PDF and PNG**.

~~~sh
python3 reproduce.py 6            # Figure 6 only
python3 reproduce.py 6 7          # Figures 6 and 7
python3 reproduce.py 5 6 7 9 10   # All five synthetic plots, requires fLET
~~~

**Open `runs/synthetic/figures/` after the first run.** The script prints the output directory and uses a new one on each subsequent run, such as `runs/synthetic-2/figures/`.

| Paper figure | What the plot shows | PDF file (PNG also saved) |
|---|---|---|
| 5 | Comparison of six optimization methods | `eval_results_2x2_jsa.pdf` |
| 6 | Lyr-EdgeJob scalability | `fair_scale.pdf` |
| 7 | Static buffer memory overhead | `m4d_sbp_memory_overhead_2x2.pdf` |
| 9 | Two-stage optimization at λ = 0 | `m4b_two_stage_td_mda.pdf` |
| 10 | TD and MDA as the guard is relaxed | `m4b_td_vs_lambda_dual_axis.pdf` |

**Quick run.** The examples use four ten-task DAGs, one solver thread and a four-second time limit. The runner processes one optimization at a time.

**Timing comparisons.** The paper used up to 64 CPLEX threads per solve. The number of simultaneous optimizations varied by experiment. Hardware and concurrent workloads can affect runtime and the best solution found before timeout. See [solver settings by figure](docs/RUNNING.md#solver-settings-by-figure) for the limits used in the paper.

To preview Figure 5 with a uniform 1,000-second limit per solver call, run

~~~sh
python3 reproduce.py 5 --threads 64 --timeout 1000 --dry-run
~~~

Remove `--dry-run` to start the experiment. This still uses four DAGs. To run on a [full generated set](docs/RUNNING.md#use-an-existing-generated-set), add `--inputs benchmarks/exp_bench_more` after generating it.

The script builds the CPLEX adapter on first use. Figures 5, 9 and 10 also need the [fLET drivers](baselines/README.md). Request multiple figures together to share inputs and solver results. Each run records the commands in `commands.txt`.

Figure 8 and Figures 12–14 use separate data and commands. See the [figure guide](plots/README.md) for those plots and for redrawing existing results.

## Call fgLET from C or C++

The [C API](include/fglet.h) embeds Python in the process and requires a shared libpython3.13. Keep the distribution together in a writable directory for the Python helpers and the locally compiled CPLEX adapter.

After setting up Python and CPLEX as described above, build and run the [example](examples/example.c).

~~~sh
make -C examples PYTHON=python3
export FGLET_PYTHON="$(command -v python3)"
./examples/example 'benchmarks/RTSS 21.yaml' Lyr-EdgeJob
~~~

Include `fglet.h` and link with `-lfglet -lpython3.13`. The [Makefile](examples/Makefile) sets the library paths. The public function `fglet_solve` accepts a YAML path, method name, per-optimization timeout in seconds, thread count and output pointer. It supports 1L-Edge, 1L-EdgeJob, Lyr-Edge and Lyr-EdgeJob on single-sink RM task models. Use the Python drivers for Joint, two-stage search and the case studies.

A successful call returns 0 and a UTF-8 JSON record. Read `status`, `paper_td_ms`, `paper_mda_ms`, `window_check` and `solution`. On failure the output may be diagnostic text or a result with flags. Release it with `fglet_free` in both cases. Use serial calls and keep the Python interpreter alive for the process lifetime.

## Generate synthetic workloads

The short runs above keep inputs in their own directories. To generate the full default set separately, preview the settings, generate the files and validate them.

~~~sh
python3 scripts/generate_exp_bench.py --dry-run
python3 scripts/generate_exp_bench.py
python3 solve.py --check-inputs --all
~~~

Expect 16 parameter groups of 100 DAGs in `benchmarks/exp_bench_more/`. These commands do not start a solver. See [batch runs and custom seeds](docs/RUNNING.md#generate-inputs) before launching a large experiment.

## Embedded Implementation on NVIDIA Jetson Orin NX

Both programs execute the communication operations on the board and simulate application computation. Prepare the inputs on an x86-64 Linux host. Transfer the generated directory to the Jetson and build the C++17 program there with `g++`. Only the host needs CPLEX.

| Program | Measurements | Step-by-step instructions |
|---|---|---|
| [WATERS 2019 · C++](embedded/waters/runtime.cpp) | LET and fgLET I/O time and deadline misses with one high-priority I/O thread per core across six cores | [Build, measure and check](embedded/waters/README.md) |
| [PX4-RT T1 · C++](embedded/px4rt9/main.cpp) | Input reads and output publication for defLET, 1L-EdgeJob and Lyr-EdgeJob on a nine-task flight-control graph | [Prepare traces, measure and check](embedded/px4rt9/README.md) |

To check the WATERS communication code on a Linux host with g++ and Python, run

~~~sh
python3 embedded/waters/prepare.py --zero-offsets --check
~~~

Expect `tag_errors=0` for both `let` and `fg`. The host test uses zero read offsets and checks version ordering. Timing and deadline measurements require the board procedure.

[Solver CLI](solve.py) · [Joint MILP](docs/RUNNING.md#joint-and-two-stage-experiments) · [Two-stage search](scripts/run_jsa_td_mda_tradeoff.py) · [RTSS 2021 and solver output](docs/RUNNING.md#solve-and-interpret-the-output) · [Input generator](scripts/generate_exp_bench.py)
