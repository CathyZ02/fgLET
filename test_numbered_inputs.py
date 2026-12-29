"""Exercise synthetic generation, input selection and standalone timing models."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import solve
from scripts import generate_exp_bench as generator
from scripts import run_jsa_candidate_global_ablation as joint
from scripts import run_jsa_td_mda_tradeoff as sweep
from scripts import run_real_flet_1000s_benchmark as flet
from scripts.numbered_inputs import BASE, ROOT, fresh_entries
from synthetic.solution_metrics import evaluate


def selection(**kw):
    return SimpleNamespace(**dict(dict(all=False, all_entries=False, case=1, dag_id=None), **kw))


class GeneratorTests(unittest.TestCase):
    def test_default_target_and_preview(self):
        self.assertEqual(generator.DEFAULT_OUTPUT, BASE)
        with patch.object(generator, 'generate_exp_bench') as generate, redirect_stdout(StringIO()) as out:
            generator.main(['--dry-run'])
            generate.assert_not_called()
        self.assertIn(str(BASE), out.getvalue())
        self.assertIn('16 groups x 100 = 1600 DAGs', out.getvalue())

    def test_backup_only_after_success(self):
        def simulated_batch(**kwargs):
            path = Path(kwargs['output_dir'])
            path.mkdir()
            (path/'generation_summary.json').write_text('{}')
        with TemporaryDirectory() as temp, redirect_stdout(StringIO()):
            dest = Path(temp)/'inputs'
            backup = Path(temp)/'saved'
            dest.mkdir()
            (dest/'summary.txt').write_text('saved settings')
            with patch.object(generator, 'DEFAULT_OUTPUT', dest):
                args = ['--backup-to',str(backup)]
                with patch.object(generator,'generate_exp_bench',side_effect=RuntimeError('interrupted')):
                    with self.assertRaises(RuntimeError):
                        generator.main(args)
                self.assertTrue((dest/'summary.txt').exists())
                self.assertFalse(backup.exists())
                with patch.object(generator,'generate_exp_bench',side_effect=simulated_batch):
                    generator.main(args)
                self.assertEqual((backup/'summary.txt').read_text(),'saved settings')
                self.assertTrue((dest/'generation_summary.json').is_file())
                self.assertFalse((dest/'summary.txt').exists())

    def test_file_selection_and_batch_samplers(self):
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            base = Path(directory)
            generator.main(['--output-dir', directory, '--samples-per-config', '1'])
            entries = fresh_entries(base)
            self.assertEqual(len(entries), 16)
            self.assertEqual(solve.select_inputs(selection(all=True), entries), entries)
            self.assertEqual(solve.select_inputs(selection(case=3), entries), [entries[2]])
            self.assertEqual(solve.select_inputs(selection(dag_id=2), entries), [entries[2]])
            with self.assertRaisesRegex(ValueError, '--case'):
                solve.select_inputs(selection(case=0), entries)
            with self.assertRaisesRegex(ValueError, '--dag-id'):
                solve.select_inputs(selection(dag_id=len(entries)), entries)
            expected = {Path(r['relative_yaml']).resolve() for r in entries}
            for rows in (sweep._discover_manifest_rows(base, 1, 1234, None),
                         joint._discover_manifest(base, 1, 1234, None, [10,20,30,40]),
                         flet._discover_cases(base, 100, 1, None)):
                self.assertEqual(len(rows), len(expected))
                self.assertEqual({Path(r['yaml_file']).resolve() for r in rows}, expected)
            with self.assertRaisesRegex(ValueError, 'Missing'):
                fresh_entries(base, 2)


class StandaloneTests(unittest.TestCase):
    def test_rtss_period_resolution(self):
        from math import lcm
        from synthetic.solution_metrics import _ticks
        import yaml

        for filename, jobs in [('RTSS 21.yaml', 34), ('RTSS 21_rounded.yaml', 1124)]:
            path = ROOT / 'benchmarks' / filename
            scale = solve.single_entry(path)['ticks_per_ms']
            nodes = yaml.safe_load(path.read_text())['nodes']
            periods = [_ticks(node['period'], scale) for node in nodes]
            hyperperiod = lcm(*periods)
            self.assertEqual(sum(hyperperiod // period for period in periods), jobs)
            with redirect_stdout(StringIO()):
                self.assertEqual(solve.main(['--input', str(path), '--check-inputs']), 0)

    def test_fractional_timestamps(self):
        # Two source periods of 1 and 1.5 ms feed one reader with a 3 ms period.
        import yaml
        model = dict(
            nodes=[dict(id=i, period=p, execution_time=0.1) for i,p in enumerate([1,1.5,3])],
            links=[dict(source=i,target=2) for i in [0,1]], ECs=[[0,2],[1,2]])
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'example.yaml'
            path.write_text(yaml.safe_dump(model))
            result = evaluate(path, 'Lyr-EdgeJob', {})
            self.assertEqual(result['paper_td_ms'], 0.5)
            self.assertEqual(result['paper_mda_ms'], 7.5)
            self.assertFalse(result['replay_flags'])

    def test_incomplete_paths(self):
        import yaml
        model = yaml.safe_load((ROOT / 'benchmarks/RTSS 21.yaml').read_text())
        model['ECs'].pop()
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'invalid.yaml'
            path.write_text(yaml.safe_dump(model))
            with self.assertRaisesRegex(ValueError, 'ECs'):
                solve.single_entry(path)


if __name__=='__main__':
    unittest.main()
