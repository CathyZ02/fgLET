"""Solver-free W-A verification; all optimizers/subprocesses are forbidden."""
import copy
from contextlib import ExitStack, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('waters_verified_runner',HERE/'run.py')
r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
FgLET=r.FgLET


class VerifiedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blocked=ExitStack();cls.addClassCleanup(cls.blocked.close)
        for name in dir(FgLET):
            if name.startswith(('optDAG','run_flet_')) and callable(getattr(FgLET,name)):
                cls.blocked.enter_context(patch.object(FgLET,name,side_effect=AssertionError('No optimization in W-A')))
        for name in ('subprocess.run','subprocess.Popen'):
            cls.blocked.enter_context(patch(name,side_effect=AssertionError('No subprocess in W-A tests')))
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.tmp=Path(self.temp.name)
        self.data=r.yaml.safe_load(r.INPUT.read_text())
    def write(self,data):
        p=self.tmp/'input.yaml';p.write_text(r.yaml.safe_dump(data,sort_keys=False));return p
    def test_full_input_and_independent_fixed_points(self):
        fg,_,report=r.validate_input()
        self.assertEqual((report['nodes'],report['edges'],report['effect_chains'],report['hyperperiod_ms']),(9,11,8,13200))
        self.assertEqual(fg.time_scale,1000)
        self.assertEqual(report['non_source_forks'],[])
        self.assertEqual(len(report['candidate_edges']),8)
        self.assertEqual(report['tasks'][6]['fixed_point_ms'],[120.958,166.057,181.09,186.101])
        self.assertEqual(fg.tasks['t_6'].C,4958)
        self.assertEqual(FgLET._compute_rm_wcrt_by_task(fg)['t_6'],186101)
        self.assertEqual(fg.tasks['t_6'].suspension_time,116000)
    def test_mapping_priority_not_task_id_or_rm(self):
        fg,_=r.load_fg()
        self.assertEqual([fg.tasks[f't_{i}'].processor_id for i in range(9)],[6,5,2,1,4,6,1,3,2])
        self.assertEqual(fg.fixed_priority_order,['t_0','t_1','t_5','t_8','t_4','t_3','t_7','t_2','t_6'])
        self.assertEqual([fg.tasks[n].original_core for n in fg.fixed_priority_order],[5,4,5,1,3,0,2,1,0])
    def test_phase_deadline_changes_keep_bounds(self):
        fg,_=r.load_fg();bounds=FgLET._compute_rm_wcrt_by_task(fg)
        fg.tasks['t_6'].phi=1000;fg.tasks['t_6'].D-=1000
        fg.tasks['t_7'].phi=500;fg.tasks['t_7'].D-=500
        self.assertEqual(FgLET._compute_rm_wcrt_by_task(fg),bounds)
        self.assertEqual(FgLET._positive_read_offset_bound_for_task(fg,'t_7'),561)
        self.assertTrue(r.check_configuration(fg))
    def test_cpu_execution_is_not_detection_response_bound(self):
        fg,_=r.load_fg();fg.tasks['t_6'].D=100000
        self.assertLess(fg.tasks['t_6'].C,fg.tasks['t_6'].D)
        self.assertEqual(FgLET._compute_rm_wcrt_by_task(fg)['t_6'],186101)
        with self.assertRaisesRegex(ValueError,'fixed WCRT'):r.check_configuration(fg)
        with self.assertRaisesRegex(ValueError,'shorter'):FgLET._positive_read_offset_bound_for_task(fg,'t_6')
    def test_physical_release_delay_uses_fixed_bound(self):
        fg,_=r.load_fg()
        fg.tasks['t_7'].setPredR('t_6',1061,allow_positive=True)
        self.assertTrue(r.check_configuration(fg))
        fg.tasks['t_7'].setPredR('t_6',1062,allow_positive=True)
        with self.assertRaisesRegex(ValueError,'fixed WCRT'):r.check_configuration(fg)
    def test_deployment_changes_invalidate_imported_bounds(self):
        for attr,value in [('C',4959),('T',200001),('processor_id',2),('original_core',1),('priority',9),('accelerated',False),('suspension_time',0)]:
            with self.subTest(attr=attr):
                fg,_=r.load_fg();setattr(fg.tasks['t_6'],attr,value)
                with self.assertRaisesRegex(ValueError,'deployment'):FgLET._compute_rm_wcrt_by_task(fg)
        fg,_=r.load_fg();fg.fixed_priority_order.reverse()
        with self.assertRaises(ValueError):FgLET._compute_rm_wcrt_by_task(fg)
    def test_supplied_rta_cannot_override_fixed_bounds(self):
        fg,_=r.load_fg();wrong={n:t.C for n,t in fg.tasks.items()}
        with self.assertRaisesRegex(ValueError,'disagree'):FgLET._positive_read_offset_bound_for_task(fg,'t_7',wrong)
    def test_json_roundtrip_and_deepcopy(self):
        fg,_=r.load_fg()
        fg.tasks['t_7'].phi=500;fg.tasks['t_7'].D-=500
        fg.tasks['t_7'].setPredR('t_6',561,job_mod=0,job_mod_n=880,allow_positive=True)
        snapshot=json.loads(json.dumps(r.configuration(fg)))
        for clone in (r.restore(r.INPUT,snapshot),copy.deepcopy(fg)):
            self.assertEqual(FgLET._compute_rm_wcrt_by_task(clone),fg.fixed_wcrt_by_task)
            self.assertEqual(clone.tasks['t_7'].getR('t_6',0),561)
            self.assertEqual(clone.tasks['t_7'].getR('t_6',880),561)
            self.assertEqual(clone.tasks['t_7'].getR('t_6',1),0)
            self.assertEqual(json.loads(json.dumps(r.configuration(clone))),snapshot)
        clone.fixed_wcrt_by_task['t_6']=1
        self.assertEqual(fg.fixed_wcrt_by_task['t_6'],186101)
    def test_snapshot_rejects_wcrt_changes_and_missing_metadata(self):
        fg,_=r.load_fg();original=r.configuration(fg)
        for key in ('fixed_wcrt_by_task','fixed_wcrt_source','fixed_wcrt_assumptions','priority_order','time_scale'):
            snapshot=copy.deepcopy(original);snapshot.pop(key)
            with self.subTest(key=key),self.assertRaises(ValueError):r.restore(r.INPUT,snapshot)
        snapshot=copy.deepcopy(original);snapshot['fixed_wcrt_by_task']['t_6']=4958
        with self.assertRaises(ValueError):r.restore(r.INPUT,snapshot)
        snapshot=copy.deepcopy(original);snapshot['tasks']['t_6']['D']=100000
        with self.assertRaises(ValueError):r.restore(r.INPUT,snapshot)
    def test_missing_bounds_and_invalid_inputs_fail_before_analysis(self):
        for key,value in [('wcrt_bound',None),('wcrt_bound',float('nan')),('wcrt_bound',201),('wcrt_bound',0),('execution_time',300),('core',-1),('processor_id',99)]:
            d=copy.deepcopy(self.data)
            if value is None:d['nodes'][6].pop(key)
            else:d['nodes'][6][key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError):r.load_fg(self.write(d))
        d=copy.deepcopy(self.data)
        for n in d['nodes']:n.pop('wcrt_bound')
        with self.assertRaises(ValueError):r.load_fg(self.write(d))
    def test_wrong_topology_or_gpu_setup_rejected(self):
        for change in ('planner','ec','gpu','wcet'):
            d=copy.deepcopy(self.data)
            if change=='planner':d['nodes'][7]['period']=12;d['nodes'][7]['deadline']=12
            elif change=='ec':d['ECs'].pop()
            elif change=='gpu':d['nodes'][6]['suspension_time']=115
            else:d['nodes'][0]['execution_time']=10
            with self.subTest(change=change),self.assertRaises(ValueError):r.validate_input(self.write(d))
    def test_shared_continuous_models_use_fixed_L_and_original_secondary(self):
        d={'graph':{'priority_convention':'larger numeric value = higher priority','timing_unit':'ms'},
           'nodes':[{'id':i,'period':T,'deadline':T,'execution_time':1,'wcrt_bound':L,'core':i,'priority':i} for i,T,L in [(0,10,3),(1,20,4),(2,20,7)]],
           'links':[{'source':0,'target':2},{'source':1,'target':2}],'ECs':[[0,2],[1,2]]}
        path=self.write(d);fg,_=r.load_fg(path)
        graph=FgLET._build_cp_relation_graph_peredge_job(fg,str(path))
        for mode in ('perEdge_continuous','perEdgeJob_continuous'):
            lp,infos,_,_=FgLET._build_cp_milp_lp(graph,mode,fg,allow_positive_read_offset=True)
            self.assertTrue(infos)
            self.assertTrue(all(info['q_lower']==-13 and info['rm_wcrt']==7 for info in infos))
            self.assertIn('abs_m_',lp.splitlines()[0])
            self.assertNotIn(' - m_',lp.splitlines()[0])
    def test_ordinary_loader_and_cpu_rta_remain_unchanged(self):
        d={'graph':{},'nodes':[{'id':0,'period':5,'deadline':5,'execution_time':1},
                            {'id':1,'period':10,'deadline':10,'execution_time':2}],
           'links':[{'source':0,'target':1}],'ECs':[[0,1]]}
        path=self.write(d);fg=FgLET.load_dag_from_yaml(path)
        self.assertFalse(hasattr(fg,'wcrt_mode'))
        self.assertEqual(FgLET._compute_rm_wcrt_by_task(fg),{'t_0':1,'t_1':3})
        self.assertEqual(FgLET._positive_read_offset_bound_for_task(fg,'t_1'),7)
        self.assertEqual(fg.time_scale,1)
        # Historical clipping/rounding is unchanged for ordinary inputs.
        d['nodes'][0]['execution_time']=99.2;path=self.write(d)
        self.assertEqual(FgLET.load_dag_from_yaml(path).tasks['t_0'].C,5)
    def test_fixed_mode_cannot_be_disabled(self):
        fg,_=r.load_fg()
        with self.assertRaises(AttributeError):fg.wcrt_mode='rta'
        del fg.fixed_wcrt_by_task['t_6']
        with self.assertRaises(ValueError):FgLET._compute_rm_wcrt_by_task(fg)
    def test_snapshot_rejects_offsets_outside_repetition_period(self):
        fg,_=r.load_fg()
        fg.tasks['t_7'].setPredR('t_6',0,job_mod=0,job_mod_n=880)
        snapshot=json.loads(json.dumps(r.configuration(fg)))
        snapshot['tasks']['t_7']['R']['t_6'][1]['job_mod_R']['880']=100000
        with self.assertRaisesRegex(ValueError,'outside'):r.restore(r.INPUT,snapshot)
    def test_prepare_is_validation_only_and_archives_reproducible_config(self):
        out=self.tmp/'prepared'
        with redirect_stdout(io.StringIO()):r.prepare(r.INPUT,out)
        self.assertEqual(r.sha(out/'benchmark_input.yaml'),r.sha(r.INPUT))
        self.assertFalse((out/'records').exists())
        self.assertEqual(json.loads((out/'completion.json').read_text())['status'],'input-validated')
        snap=json.loads((out/'initial_configuration.json').read_text())
        self.assertTrue(r.check_configuration(r.restore(out/'benchmark_input.yaml',snap)))
        with self.assertRaises(ValueError):r.prepare(r.INPUT,out)

if __name__=='__main__':unittest.main()
