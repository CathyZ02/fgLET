# fgLET binary SDK

This repository implements fine-grained Logical Execution Time (fgLET) for periodic task graphs. The optimizer chooses which producer version each input reads. The goal is to reduce time disparity (TD) across source timestamps while bounding maximum data age (MDA).

## Embedded Implementation on NVIDIA Jetson Orin NX

The [embedded](embedded/) directory contains two C++ programs for measuring fgLET on the Jetson Orin NX. Both execute the communication operations on the board and simulate the application workload.

| Case study | What the program measures | C++ source | Run on Jetson |
|---|---|---|---|
| **WATERS 2019** | I/O time and deadline misses for LET and fgLET across six cores, with one high-priority I/O thread per core under `SCHED_FIFO`. | [runtime.cpp](embedded/waters/runtime.cpp) | [Build and run](embedded/waters/README.md) |
| **PX4-RT T1** | Input reads and output publication for defLET, 1L-EdgeJob and Lyr-EdgeJob on a nine-task flight-control graph using KDBench traces. | [main.cpp](embedded/px4rt9/main.cpp) | [Prepare traces and run](embedded/px4rt9/README.md) |

Prepare the inputs on an x86-64 Linux host. Transfer the generated directory to the Jetson and build the C++17 program there with `g++`. The board programs require neither CPLEX nor the x86-64 shared libraries. Each guide includes instructions for checking the recorded measurements.

## Start with a small example

Run the commands from the project root on x86-64 Linux with glibc 2.34 or later and standard CPython 3.13 with the GIL. The four graphs in [studies/small/inputs](studies/small/inputs/) can be solved by exhaustive search with Python 3.13 and the standard library.

~~~sh
python3 studies/small/enumerate.py
~~~

Install the [dependencies](requirements.txt) for the generator and the main solver. Check the installation and a bundled task model without a CPLEX license.

~~~sh
python3.13 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 verify.py
python3 solve.py --input 'benchmarks/RTSS 21.yaml' --check-inputs
~~~

## Run the optimizer

This SDK distributes the 1L and layered optimizers in `libfglet.so` and the Joint model in `scripts/jsa_candidate_global_model.so`. The optimizer source code and CPLEX are not included.

For the MILP methods, install IBM ILOG CPLEX Studio with Concert and a C++ compiler on Linux x86-64. Set `FGLET_CPLEX_HOME` to the directory containing `cplex/` and `concert/`. The first solve builds the native adapter.

~~~sh
export FGLET_CPLEX_HOME="$HOME/cplex"
python3 solve.py --input 'benchmarks/RTSS 21.yaml' --methods 1L-EdgeJob Lyr-EdgeJob --out runs/rtss
~~~

Each run writes an input list and a JSON file per method and graph. Check the solver status and scheduling window before comparing TD and MDA. [Running the experiments](docs/RUNNING.md) explains the output fields, baseline setup, batch runs and plots.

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

The repository includes the generator. Pre-generated synthetic workloads and experimental results are not included.

~~~sh
python3 scripts/generate_exp_bench.py --dry-run
python3 scripts/generate_exp_bench.py
python3 solve.py --check-inputs --all
python3 solve.py --dag-id 0 --out runs/example
~~~

By default the [generator](scripts/generate_exp_bench.py) writes 100 DAGs in each of 16 parameter groups under `benchmarks/exp_bench_more/`. The first three commands require only Python and the dependencies above. [Smaller runs and custom seeds](docs/RUNNING.md#generate-inputs) are supported.

## Benchmark guide

| Model | What to run |
|---|---|
| RTSS 2021, [original](<benchmarks/RTSS 21.yaml>) and [rounded](<benchmarks/RTSS 21_rounded.yaml>) periods | Compare the effect of period resolution on the number of jobs per hyperperiod with [solve.py](solve.py). |
| [WATERS 2019](benchmarks/WATERS.md) | Check response times on six cores, run the optimizers or prepare the [embedded communication test](embedded/waters/README.md). |
| [PX4-RT T1](embedded/px4rt9/README.md) | Generate read tables for the nine-task flight-control graph. Device measurements use the public scenario linked in the guide. |
| [Small graphs](studies/small/inputs/) | Compare Joint and AllJoint by enumeration. The [four-task example](studies/small/check_proposition.py) checks the candidate-edge restriction. |
| [Three-task memory example](waters/capacity/optimizer.py) | Minimize TD subject to age and communication storage limits. |

[Core library](libfglet.so) · [Joint MILP](scripts/jsa_candidate_global_model.so) · [Two-stage search](scripts/run_jsa_td_mda_tradeoff.py) · [fLET drivers](baselines/README.md) · [Source and input provenance](NOTICE.md)
