# fLET baseline build

The author extensions implement the DART and TD drivers, GlobalTD objective, fixed-WCRT interface, and the changes used with the upstream C++ project. [changes.json](changes.json) stores the changed lines for 30 files with before/after digests. [extensions](extensions/) contains the added source files. No upstream distribution or proprietary solver library is included.

Download the source archive from [zephyr06/LET_OPT](https://github.com/zephyr06/LET_OPT) and extract it outside this project. The preparation script checks the exact source hashes of all edited files from the main branch, refuses mismatches and never changes the supplied directory. Use Linux x86-64, CMake, g++, Boost, Eigen3, yaml-cpp and IBM ILOG CPLEX Studio 22.1.1 with Concert and static libraries. Set FGLET_CPLEX_HOME to the directory containing cplex/ and concert/. Set LET_SOURCE to the extracted directory containing CMakeLists.txt.

From the fgLET root, run

~~~sh
python3 baselines/prepare.py "$LET_SOURCE" "$FGLET_CPLEX_HOME"
cmake -S LET_OPT -B LET_OPT/build -DCMAKE_BUILD_TYPE=Release -DCPLEX_ROOT_DIR="$FGLET_CPLEX_HOME"
cmake --build LET_OPT/build --parallel 4 --target RunFLETDART.run RunFLETGlobalTD.run
python3 solve.py --input 'benchmarks/RTSS 21_rounded.yaml' --methods LocalTD GlobalTD --out runs/baselines
~~~

The script creates a new LET_OPT directory with a local SDK symlink. Keep that generated directory private. For existing builds, set FLET_DART_BIN and FLET_GLOBAL_TD_BIN to their executable paths. The Python adapters write integer-tick input tables and parse the resulting task phases and deadlines. LocalTD optimizes local fusion objectives. The solver also evaluates the resulting timestamps at the sink. Use a model with integer periods in milliseconds for these two drivers.
