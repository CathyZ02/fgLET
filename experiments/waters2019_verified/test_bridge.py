"""W-B bridge regression checks; real solves are in smoke.py."""
import copy
from fractions import Fraction
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import bridge as b
from smoke import tiny_input
w=b.w


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.tmp=Path(self.temp.name)
    def small(self):
        path=self.tmp/'small.yaml';path.write_text(w.yaml.safe_dump(tiny_input(),sort_keys=False));fg,data=w.load_fg(path)
        return path,fg,data
    def test_export_preserves_C_L_and_core_priority(self):
        fg,data=w.load_fg();csv,side=b.export_flet(fg,data,self.tmp)
        self.assertIn('6,200000,4958,200000,1',csv.read_text())
        self.assertIn('6 200000 4958 1 0 186101',side.read_text())
        self.assertIn('@Fork_sink:7',csv.read_text())
    def test_export_does_not_drop_job_specific_offsets(self):
        fg,data=w.load_fg()
        fg.tasks['t_7'].setPredR('t_6',100,job_mod=1,job_mod_n=880,allow_positive=True)
        with self.assertRaisesRegex(ValueError,'initial configuration'):b.export_flet(fg,data,self.tmp)
    def test_invalid_flet_assignment_does_not_mutate_input(self):
        fg,_=w.load_fg();before=w.configuration(fg)
        values={n:(t.phi,t.phi+t.D) for n,t in fg.tasks.items()};values['t_6']=(0,100000)
        with self.assertRaisesRegex(ValueError,'fixed WCRT'):b.apply_od(fg,values)
        self.assertEqual(w.configuration(fg),before)
    def test_flet_phase_and_deadline_preserve_fixed_deployment(self):
        fg,_=w.load_fg();before=fg.fixed_wcrt_values()
        values={n:(t.phi,t.phi+t.D) for n,t in fg.tasks.items()};values['t_6']=(13899,200000)
        b.apply_od(fg,values);self.assertEqual(fg.tasks['t_6'].D,186101)
        self.assertEqual(fg.fixed_wcrt_values(),before);self.assertEqual(fg.tasks['t_6'].C,4958)
    def test_evaluation_read_timestamp_and_visibility(self):
        _,fg,_=self.small();m=b.evaluate(fg)
        self.assertEqual(m['td_ms'],10);self.assertEqual(m['mda_ms'],60)
        self.assertEqual(m['mda_ticks']-m['publication_mda_ticks'],20000)
        fg.tasks['t_0'].phi=100;fg.tasks['t_0'].D-=100
        self.assertEqual(b.evaluate(fg)['td_ms'],10.1)
    def test_joint_waters_preflight_uses_all_nine_bounds(self):
        fg,_=w.load_fg();report=b.joint_preflight(fg,w.INPUT)
        self.assertEqual(report['q_lower_by_task']['t_6'],-13899)
        self.assertEqual(report['q_lower_by_task']['t_7'],-1061)
        self.assertEqual(len(report['q_lower_by_task']),9)
        self.assertEqual(len(report['candidate_edges']),8)
    def test_joint_fixed_read_bounds(self):
        path,fg,_=self.small();graph=b.joint.build_graph(fg,str(path))
        self.assertEqual(graph['q_lower_by_task']['t_2'],-13000)
        fg.tasks['t_2'].D=6000
        with self.assertRaises(ValueError):b.joint.build_graph(fg,str(path))
    def test_exact_sparse_substitution_no_integer_coarsening(self):
        src=self.tmp/'a';dst=self.tmp/'b'
        src.write_text('FGLET_SPARSE_MILP_V1\nvars 3\n-13000 20000 I q_0 0\n0 20000 C - 1\n0 80000 C z 20001\nconstraints 2\nL 0 2 0 1 1 -1\nL 13000 1 0 -1\n')
        b.normalize_sparse(src,dst,1000);lines=dst.read_text().splitlines()
        self.assertEqual(lines[2],'-13000 20000 I q_0 0');self.assertEqual(lines[3],'0 20 C - 1')
        self.assertIn('0 0.001',lines);self.assertIn('L 13 1',lines)
    def test_periodic_buffer_safety(self):
        _,fg,data=self.small();fg.tasks['t_2'].setPredR('t_0',-40000)
        result=b.memory_of(fg,data)
        self.assertTrue(result['periodic_slot_safety_checked']);self.assertGreater(result['max_mapping_period_hyperperiods'],1)
    def test_callbacks_restore_after_exception(self):
        path,fg,_=self.small();original=b.FgLET._solve_cp_milp_model
        with patch.object(b.FgLET,'optDAG_MILP_forkLayered_perEdge_continuous',side_effect=RuntimeError('stop')):
            with self.assertRaises(RuntimeError):b.run_fglet(fg,path,self.tmp/'out','unused')
        self.assertIs(b.FgLET._solve_cp_milp_model,original)

if __name__=='__main__':unittest.main()
