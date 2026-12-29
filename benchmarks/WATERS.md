# WATERS 2019 input

The [task model](waters2019_time_triggered_dag_wcrt_verified.yaml) describes nine periodic tasks, eleven edges and eight chains ending at DASM. It uses milliseconds and a 15 ms Planner period. The six-core deployment uses fixed priorities. CPU execution time and response time are separate inputs. Detection also has a GPU suspension.

See the [WATERS Industrial Challenge](https://www.ecrts.org/forum/download/WATERS_Industrial_Challenge_2019.pdf) for the application and [Casini et al.](https://retis.santannapisa.it/~a.biondi/papers/JSA22-opt.pdf) for the deployment model.

Run the following from the project root with the Python dependencies installed. The first command checks the graph and recomputes the response-time bounds. The second writes the checked configuration to a new directory. Both work without a solver.

~~~sh
python3 experiments/waters2019_verified/run.py validate
python3 experiments/waters2019_verified/run.py prepare --run-dir runs/waters-input
~~~

## Run the optimization

Set up [the fLET baseline](../baselines/README.md) and CPLEX first. Preparation builds native executables in a new run directory. Starting the batch launches the optimizations in the background. The controller writes records, figures and CSV files under that directory.

~~~sh
python3 experiments/waters2019_verified/run.py prepare-run --run-dir runs/waters --jobs 4 --threads 1 --workers 1
python3 experiments/waters2019_verified/run.py start --run-dir runs/waters
python3 experiments/waters2019_verified/run.py status --run-dir runs/waters
~~~

The batch covers default LET, three fLET baselines, four fgLET variants, two guard sweeps and Joint. Check each solver status before comparing metrics. To validate a warm start for the optional large Joint model, use the Lyr-EdgeJob record from your run.

~~~sh
python3 experiments/waters_joint/prepare.py --seed runs/waters/records/fgLET-Lyr-EdgeJob.json
~~~

Add `--build runs/joint` to generate the sparse model. This step can require substantial memory.
