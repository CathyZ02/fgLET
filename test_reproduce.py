"""Exercise the paper-figure workflow without a solver installation."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from reproduce import GUARDS, check_sweep, plan
from solve import result_status


class FigureWorkflowTests(unittest.TestCase):
    def test_only_the_requested_methods(self):
        for figures, methods in [
            ([6], {"Lyr-EdgeJob"}),
            ([6, 7], {"1L-Edge", "1L-EdgeJob", "Lyr-Edge", "Lyr-EdgeJob"}),
            ([9], {"GlobalTD", "Lyr-Edge", "Lyr-EdgeJob"}),
            ([10], set()),
        ]:
            with self.subTest(figures=figures):
                selected, steps = plan(figures, Path("runs/test"), None, 1, 4)
                self.assertEqual(set(selected), methods)
                self.assertEqual(steps[0][0], "scripts/generate_exp_bench.py")
                self.assertEqual("--check-inputs" in steps[1], not methods)
                if figures == [9]:
                    sweep = steps[2]
                    self.assertEqual(sweep[sweep.index("--lambdas")+1:sweep.index("--skip-global")], ["0"])

    def test_shared_inputs_and_limits(self):
        inputs = Path("runs/custom inputs")
        methods, steps = plan([5, 6, 7, 9, 10], Path("runs/test"), inputs, 3, 17)
        self.assertEqual(len(methods), 6)
        self.assertEqual(len(steps), 7)
        solve, sweep = [step for step in steps if "--base-dir" in step]
        for step in (solve, sweep):
            self.assertEqual(step[step.index("--base-dir")+1], str(inputs))
            self.assertEqual(step[step.index("--timeout")+1], "17")
        self.assertEqual(sweep[sweep.index("--samples-per-config")+1], "3")
        self.assertEqual(sweep[sweep.index("--lambdas")+1:sweep.index("--skip-global")], list(GUARDS))

    def test_incomplete_sweep_stops_before_plotting(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "progress.json"
            progress = dict(state="completed", expected_records=4, completed_records=4, valid_records=3)
            path.write_text(json.dumps(progress))
            with self.assertRaises(ValueError):
                check_sweep(path.parent, 4)
            progress["valid_records"] = 4
            path.write_text(json.dumps(progress))
            check_sweep(path.parent, 4)
            with self.assertRaises(ValueError):
                check_sweep(path.parent, 8)

    def test_flet_status(self):
        solution = {"solver_time_sec": 4.01}
        self.assertEqual(result_status("fLET_localTD", solution, "optimal", 4), "budget-limited-feasible")
        self.assertEqual(result_status("fLET_globalTD", solution, "optimal", 6), "feasible")
        self.assertEqual(result_status("fLET_localTD", solution, "solver-error", 4), "solver-error")
        self.assertEqual(result_status("MILP_perEdge_continuous", solution, "optimal", 4), "optimal")
