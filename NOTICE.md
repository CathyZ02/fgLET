# Source and input provenance

This code accompanies *A Fine-Grained Logical Execution Time Model for Time Disparity and Data Age Optimization*. This binary distribution does not grant a new license. Third-party software and datasets remain subject to their respective terms.

- The [generator](scripts/generate_exp_bench.py) samples periodic tasks and constructs directed acyclic graphs. It records the parameters and seed in the output directory.
- The two RTSS 2021 models use the original and rounded task periods. The [WATERS guide](benchmarks/WATERS.md) identifies the automotive application and deployment model. The [payload definitions](waters/memory/bundles.json) give producer sizes and the byte range for each edge.
- The [PX4-RT guide](embedded/px4rt9/dependencies.md) describes the KDBench T1 model and links to the upstream task and topic definitions. Flight recordings must be obtained separately.
- The [baseline extensions](baselines/README.md) target LET_OPT. Obtain the upstream source and IBM ILOG CPLEX Studio separately. No IBM libraries, solver executables or credentials are included.
