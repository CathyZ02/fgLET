import os
import tempfile
import unittest
from unittest.mock import patch

import yaml

import FgLET
from FgLET import ETIOS, EffectChain, FgLETSystem, FgTask


class TestEffectChainDerivations(unittest.TestCase):
    def make_three_task_chain(self):
        source = FgTask("a", T=5, C=1, D=5, phi=0)
        middle = FgTask("b", T=10, C=1, D=10, phi=0)
        sink = FgTask("c", T=20, C=1, D=20, phi=0)
        middle.setPredR("a", 0)
        sink.setPredR("b", 0)
        return EffectChain([source, middle, sink])

    def test_build_ifjc_from_source_job(self):
        ec = self.make_three_task_chain()

        self.assertEqual(ec.build_IFJC(0), [("a", 0), ("b", 1), ("c", 1)])
        self.assertEqual(ec.build_IFJC(2), [("a", 2), ("b", 2), ("c", 2)])

    def test_drvdp_from_time(self):
        ec = self.make_three_task_chain()

        self.assertEqual(ec.drvDP(20), [("a", -3), ("b", -1), ("c", 0)])
        self.assertEqual(ec.drvDP(40), [("a", 1), ("b", 1), ("c", 1)])

    def test_drvetios_generates_causal_pairs(self):
        ec = self.make_three_task_chain()

        etios = ec.drvETIOS()

        self.assertIsInstance(etios, ETIOS)
        self.assertEqual(etios.HP, 20)
        self.assertEqual(etios.IT, 5)
        self.assertEqual(etios.OT, 20)
        self.assertEqual(len(etios), 1)
        self.assertEqual(etios[0].R(), 5)
        self.assertEqual(etios[0].W(), 40)
        self.assertEqual(repr(etios.base_cp(0)), "FgCausalPair(chain=a->b->c, inst=1, R=5, W=40)")

    def test_etios_index_beyond_hp_shifts_causal_pair(self):
        ec = self.make_three_task_chain()
        etios = ec.drvETIOS()

        self.assertEqual(etios[1].R(), 25)
        self.assertEqual(etios[1].W(), 60)
        self.assertEqual(repr(etios[1]), "FgCausalPair(chain=a->b->c, inst=1, R=25, W=60)")

    def test_drvetios_uses_job_specific_read_pattern_period(self):
        source = FgTask("a", T=2, C=1, D=2, phi=1)
        sink = FgTask("b", T=10, C=1, D=10, phi=0)
        sink.setPredR("a", -1, job_mod=0, job_mod_n=2)
        sink.setPredR("a", -10, job_mod=1, job_mod_n=2)

        etios = EffectChain([source, sink]).drvETIOS()

        self.assertEqual(etios.HP, 20)
        self.assertEqual(len(etios), 1)
        self.assertEqual(etios.base_cp(0).R(), 17)
        self.assertEqual(etios.base_cp(0).W(), 30)
        self.assertEqual(etios[-1].R(), -3)
        self.assertEqual(etios[-1].W(), 10)

        system = FgLETSystem()
        system.add_task(source)
        system.add_task(sink)
        self.assertEqual(EffectChain([source, sink]).DA_summary(system), (13, 18.0, 23))

    def test_job_specific_r_overrides_default_r(self):
        task = FgTask("reader", T=10, C=1, D=10, phi=0)

        task.setPredR("pred", -2)
        task.setPredR("pred", -5, job_mod=1, job_mod_n=3)
        task.setPredR("pred", -7, job_mod=4, job_mod_n=3)

        self.assertEqual(task.getR("pred", 0), -2)
        self.assertEqual(task.getR("pred", 1), -7)
        self.assertEqual(task.getR("pred", 4), -7)
        self.assertEqual(task.r(1, "pred"), 3)
        self.assertEqual(task.r(4, "pred"), 33)

    def test_periodic_linear_offset_completion(self):
        completed = FgLET._periodic_linear_offset_completion(
            {1: 2, 4: -1},
            job_mod_n=6,
        )

        self.assertEqual(completed, {0: 1, 1: 2, 2: 1, 3: 0, 4: -1, 5: 0})
        read_times = [job_key + completed[job_key] for job_key in range(6)]
        self.assertTrue(all(left <= right for left, right in zip(read_times, read_times[1:])))
        self.assertLessEqual(read_times[-1], read_times[0] + 6)

    def test_opt_per_job_r_midao_round_covers_all_job_keys(self):
        fg = FgLETSystem()

        pivot_tasks = [
            FgTask("p0", T=5, C=1, D=5, phi=0),
            FgTask("p1", T=10, C=1, D=10, phi=0),
            FgTask("sink", T=20, C=1, D=20, phi=0),
        ]
        follow_tasks = [
            FgTask("f0", T=4, C=1, D=4, phi=0),
            FgTask("f1", T=6, C=1, D=6, phi=0),
            pivot_tasks[-1],
        ]
        for task in pivot_tasks + follow_tasks[:-1]:
            fg.add_task(task)

        pivot_tasks[1].setPredR("p0", 0)
        pivot_tasks[2].setPredR("p1", 0)
        follow_tasks[1].setPredR("f0", 0)
        follow_tasks[2].setPredR("f1", 0)

        pivot_chain = EffectChain(pivot_tasks)
        follow_chain = EffectChain(follow_tasks)
        fg.add_chain(pivot_chain)
        fg.add_chain(follow_chain)

        fg.optPerJobR_midAORound(pivot_chain, follow_chain)

        coverage = follow_tasks[1].R["f0"][1]["job_mod_coverage"]
        self.assertEqual(coverage["job_mod_n"], 10)
        self.assertEqual(coverage["missing_keys"], [])
        self.assertTrue(coverage["is_full_coverage"])
        self.assertEqual(coverage["covered_keys"], list(range(coverage["job_mod_n"])))

    def test_milp_candidate_fallback_selects_best_score(self):
        candidates = [
            {"value": 0, "max_td": 8, "avg_td": 2},
            {"value": -3, "max_td": 6, "avg_td": 5},
            {"value": -2, "max_td": 6, "avg_td": 3},
        ]

        with patch("FgLET._run_milp_candidate_solver", side_effect=RuntimeError("helper unavailable")):
            old_disabled = FgLET._MILP_HELPER_DISABLED
            FgLET._MILP_HELPER_DISABLED = False
            try:
                best_idx, best_R, solver = FgLET._choose_milp_candidate(candidates)
            finally:
                FgLET._MILP_HELPER_DISABLED = old_disabled

        self.assertEqual(best_idx, 2)
        self.assertEqual(best_R, -2)
        self.assertEqual(solver, "python-fallback")

    def test_yaml_partition_is_used_by_rm_rta_and_flet_export(self):
        dag_data = {
            "directed": True,
            "multigraph": False,
            "graph": {
                "time_unit": "ms",
                "include_execution_time_in_scale": True,
            },
            "nodes": [
                {
                    "id": 0,
                    "period": 5,
                    "deadline": 5,
                    "execution_time": 0.2,
                    "processor_id": 1,
                },
                {
                    "id": 1,
                    "period": 10,
                    "deadline": 10,
                    "execution_time": 0.1,
                    "processor_id": 1,
                },
                {
                    "id": 2,
                    "period": 10,
                    "deadline": 10,
                    "execution_time": 0.1,
                    "processor_id": 2,
                },
            ],
            "links": [],
            "ECs": [],
        }

        with tempfile.TemporaryDirectory() as tmp_dir:
            yaml_path = os.path.join(tmp_dir, "dag.yaml")
            csv_path = os.path.join(tmp_dir, "dag.csv")
            with open(yaml_path, "w", encoding="utf-8") as yaml_file:
                yaml.safe_dump(dag_data, yaml_file)

            fg = FgLET.load_dag_from_yaml(yaml_path)
            wcrt = FgLET._compute_rm_wcrt_by_task(fg)
            FgLET._write_flet_global_td_csv_from_yaml(
                yaml_path,
                csv_path,
                wcet_scale=10,
            )
            with open(csv_path, encoding="utf-8") as csv_file:
                csv_text = csv_file.read()

        self.assertEqual(fg.time_scale, 10)
        self.assertEqual(fg.get_task("t_0").C, 2)
        self.assertEqual(fg.get_task("t_2").processor_id, 2)
        self.assertEqual(wcrt, {"t_0": 2, "t_1": 3, "t_2": 1})
        self.assertIn("0,50,2,50,1", csv_text)
        self.assertIn("2,100,1,100,2", csv_text)

    def test_optimize_and_report_dag_includes_milp_methods(self):
        dag_data = {
            "directed": True,
            "multigraph": False,
            "graph": {},
            "nodes": [
                {"id": 0, "period": 5, "execution_time": 1.0},
                {"id": 1, "period": 10, "execution_time": 1.0},
                {"id": 2, "period": 10, "execution_time": 1.0},
            ],
            "links": [
                {"source": 0, "target": 2},
                {"source": 1, "target": 2},
            ],
            "ECs": [
                [0, 2],
                [1, 2],
            ],
        }

        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as yaml_file:
            yaml.safe_dump(dag_data, yaml_file)
            yaml_file.flush()
            with patch("FgLET._run_milp_candidate_solver", side_effect=RuntimeError("helper unavailable")):
                old_disabled = FgLET._MILP_HELPER_DISABLED
                FgLET._MILP_HELPER_DISABLED = False
                try:
                    result = FgLET.optimize_and_report_DAG(yaml_file.name)
                finally:
                    FgLET._MILP_HELPER_DISABLED = old_disabled

        self.assertIn("opt_maxTD_MILP_pertask", result)
        self.assertIn("opt_maxTD_MILP_perjob", result)
        self.assertIn("decRate_MILP_pertask", result)
        self.assertIn("decRate_MILP_perjob", result)
        self.assertIn("MILP_pertask_records", result)
        self.assertIn("MILP_perjob_records", result)


if __name__ == "__main__":
    unittest.main()
