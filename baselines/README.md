# Build the fLET baselines

Choose your target before building. Use a Linux x86-64 host with CMake, g++ supporting C++17, Boost, Eigen3, yaml-cpp and IBM ILOG CPLEX Studio with Concert and static libraries. The tested CPLEX version is 22.1.1.

| Target | Preparation |
|---|---|
| Figures 6–7 | Use [fgLET with CPLEX](../README.md#run-the-optimizer) directly. |
| Figures 5, 9–10 or PX4-RT offline comparison | Complete steps 1 and 2. To use an existing build, see below. |
| WATERS optimization | Complete step 1. The [WATERS runner](../benchmarks/WATERS.md#run-the-optimization) builds its own executables. |

## 1. Prepare the sources

Download the [tested LET_OPT source archive](https://github.com/zephyr06/LET_OPT/archive/9a2f3308e37a7b6752e0c7cd59c942a646ed6900.zip) and extract it outside this project. The example assumes you extracted it under `$HOME`. Adjust both paths to your installation. Run the commands from the fgLET root.

~~~sh
export LET_SOURCE="$HOME/LET_OPT-9a2f3308e37a7b6752e0c7cd59c942a646ed6900"
export FGLET_CPLEX_HOME="$HOME/cplex"
python3 baselines/prepare.py "$LET_SOURCE" "$FGLET_CPLEX_HOME"
~~~

`LET_SOURCE` must contain `CMakeLists.txt`. The script applies [the recorded changes](changes.json) to a private copy and adds [the C++ drivers](extensions/). It checks the contents of the 30 edited files before and after the changes. A mismatch usually means the upstream revision differs. The prepared `LET_OPT/` directory includes a local link to CPLEX. Keep it private and skip this step when it already exists.

## 2. Compile and test the drivers

~~~sh
cmake -S LET_OPT -B LET_OPT/build -DCMAKE_BUILD_TYPE=Release -DCPLEX_ROOT_DIR="$FGLET_CPLEX_HOME"
cmake --build LET_OPT/build --parallel 4 --target RunFLETDART.run RunFLETGlobalTD.run
python3 solve.py --input 'benchmarks/RTSS 21_rounded.yaml' --methods LocalTD GlobalTD --timeout 4 --out runs/baselines
~~~

Both drivers should return a schedule with `window pass`. They use integer-period inputs. Check the printed sink TD and MDA alongside the raw objective. The [synthetic experiments](../plots/README.md#synthetic-experiments) now have all their dependencies.

## Use an existing build

The scripts discover both executables in `LET_OPT/build/RunSingleFile/`. For a build elsewhere, keep the build tree intact and export absolute paths in the current shell.

~~~sh
export FLET_DART_BIN="$HOME/LET_OPT/build/RunSingleFile/RunFLETDART.run"
export FLET_GLOBAL_TD_BIN="$HOME/LET_OPT/build/RunSingleFile/RunFLETGlobalTD.run"
~~~

Use drivers built with the extensions above. LocalTD and the first stage of two-stage optimization use the DART executable. GlobalTD uses the second executable.
