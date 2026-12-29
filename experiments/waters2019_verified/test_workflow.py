"""W-C dependency, interruption, isolation and artifact tests (no optimizers)."""
import json
import os
from pathlib import Path
import signal
import tempfile
import time
import unittest
from unittest.mock import patch
import workflow as f
import plot
w=f.w


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.out=Path(self.temp.name)
        (self.out/'records').mkdir();(self.out/'attempts').mkdir()
    def config(self,specs=None,files=None):
        cfg=dict(matrix=specs or f.matrix(),files=files or {},input_sha256=w.sha(w.INPUT),workers=2,
                 solver_hard_limit_sec=.2,build_limit_sec=.2,postprocess_limit_sec=.2,record_hard_limit_sec=3)
        cfg['config_hash']=f.digest(cfg);w.write_json(self.out/'run_config.json',cfg);return cfg
    def test_matrix_35_with_26_independent_dart_dependents(self):
        m=f.matrix();self.assertEqual(len(m),35);self.assertEqual(len({s['id'] for s in m}),35)
        deps=[s for s in m if s.get('dependency')];self.assertEqual(len(deps),26)
        self.assertEqual({s['dependency'] for s in deps},{'fLET-DART'})
        self.assertEqual(m[-1]['kind'],'joint');self.assertEqual(m[-1]['group'],'C')
    def test_paper_grid(self):
        matrix=f.matrix(paper_grid=True)
        self.assertEqual(len(matrix),51)
        self.assertEqual(len({s['id'] for s in matrix}),51)
        for granularity in ('Edge','EdgeJob'):
            rows=[s for s in matrix if s.get('dependency') and s['granularity']==granularity]
            self.assertEqual([float(s['lambda_value']) for s in rows],[k/20 for k in range(21)])
    def test_missing_sources_leave_destination_available(self):
        target=self.out/'new-run'
        with patch.object(w,'ROOT',self.out):
            with self.assertRaisesRegex(ValueError,'baselines/prepare.py'):
                f.prepare(target)
        self.assertFalse(target.exists())
    def test_start_wait_reports_finished_issues(self):
        cfg=self.config([dict(id='trial',kind='reference',method='trial',group='A')])
        record=f.envelope(cfg,cfg['matrix'][0])
        record['status']='no-incumbent'
        w.write_json(f.record_path(self.out,'trial'),record)
        entry=f.frozen_entry(self.out);entry.parent.mkdir(parents=True)
        entry.write_text('''import json,os,sys,time
from pathlib import Path
out=Path(sys.argv[-1])
(out/'controller.json').write_text(json.dumps(dict(pid=os.getpid())))
time.sleep(.2)
(out/'completion.json').write_text(json.dumps(dict(status='finished-with-issues',complete=True)))
''')
        f.start(self.out,wait=True)
        result=f.status(self.out)
        self.assertTrue(result['complete'])
        self.assertEqual(result['invalid_records'],{'trial':'no-incumbent'})
    def test_fractional_guard_preserves_integer_tick_feasible_set(self):
        for lam,expected in [('0',47),('0.3',62),('0.35',65),('1',100)]:
            effective,exact=f.guard_for({'mda_ticks':100},{'mda_ticks':47},lam)
            self.assertEqual(effective,expected)
            for mda in range(110):self.assertEqual(mda<=effective,mda<=f.Fraction(exact))
        with self.assertRaises(ValueError):f.guard_for({'mda_ticks':30},{'mda_ticks':40},'0.5')
    def test_frozen_file_changes_rejected(self):
        p=self.out/'source.py';p.write_text('original');cfg=self.config(files={'source.py':w.sha(p)})
        self.assertEqual(f.load_config(self.out),cfg)
        p.write_text('changed')
        with self.assertRaisesRegex(ValueError,'Frozen file'):f.load_config(self.out)
    def test_configuration_tampering_rejected(self):
        cfg=self.config();cfg['workers']=1;w.write_json(self.out/'run_config.json',cfg)
        with self.assertRaisesRegex(ValueError,'run_config'):f.load_config(self.out)
    def test_record_with_changed_dart_dependency_rejected(self):
        cfg=self.config();spec=next(s for s in cfg['matrix'] if s.get('dependency'))
        dep=f.record_path(self.out,'fLET-DART');w.write_json(dep,{'version':1})
        record=f.envelope(cfg,spec);record['first_stage_sha256']=w.sha(dep);w.write_json(f.record_path(self.out,spec['id']),record)
        self.assertEqual(f.read_record(self.out,cfg,spec),record)
        w.write_json(dep,{'version':2})
        with self.assertRaisesRegex(ValueError,'Stale'):f.read_record(self.out,cfg,spec)
    def test_dart_retry_archives_dependents_but_keeps_independent_results(self):
        cfg=self.config()
        for spec in cfg['matrix']:w.write_json(f.record_path(self.out,spec['id']),f.envelope(cfg,spec))
        f.retry(self.out,'fLET-DART')
        self.assertEqual(len(list((self.out/'record_history').glob('*/*.json'))),27)
        self.assertEqual(len(list((self.out/'records').glob('*.json'))),8)
        self.assertTrue(f.record_path(self.out,'fgLET-Lyr-Edge').exists())
    def test_memory_failure_preserves_only_valid_optimization_checkpoint(self):
        cfg=self.config();spec=cfg['matrix'][0];attempt=self.out/'attempt';attempt.mkdir()
        checkpoint=f.envelope(cfg,spec);checkpoint.update(valid=True,status='reference',metrics={'td_ms':3})
        w.write_json(attempt/'optimization_checkpoint.json',checkpoint)
        r=f.failure_record(cfg,spec,attempt,'memory-hard-timeout')
        self.assertTrue(r['valid']);self.assertEqual(r['metrics']['td_ms'],3);self.assertEqual(r['memory_status'],'memory-hard-timeout')
        (attempt/'optimization_checkpoint.json').unlink();r=f.failure_record(cfg,spec,attempt,'building-hard-timeout')
        self.assertFalse(r['valid']);self.assertNotIn('metrics',r)
    def test_controller_isolates_workers_kills_timeout_and_skips_terminal_records(self):
        specs=[dict(id='quick',kind='reference',method='quick',group='A'),dict(id='slow',kind='reference',method='slow',group='A')]
        cfg=self.config(specs);entry=f.frozen_entry(self.out);entry.parent.mkdir(parents=True)
        entry.write_text('''import argparse,json,time,os,subprocess,sys
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('action');p.add_argument('--run-dir');p.add_argument('--id');p.add_argument('--attempt');a=p.parse_args()
out=Path(a.run_dir);attempt=Path(a.attempt);cfg=json.loads((out/'run_config.json').read_text())
if a.id=='slow':
 child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])
 (attempt/'child.pid').write_text(str(child.pid))
 time.sleep(60)
else:
 r=dict(id=a.id,method=a.id,config_hash=cfg['config_hash'],complete=True,valid=False,status='fixture-no-incumbent')
 (attempt/'record.json').write_text(json.dumps(r))
''')
        handlers={s:signal.getsignal(s) for s in (signal.SIGTERM,signal.SIGINT)}
        def restore_handlers():
            for s,h in handlers.items():signal.signal(s,h)
        self.addCleanup(restore_handlers)
        with patch.object(f,'finalize',return_value={}):f.supervise(self.out)
        quick=f.read_record(self.out,cfg,specs[0]);slow=f.read_record(self.out,cfg,specs[1])
        self.assertEqual(quick['status'],'fixture-no-incumbent');self.assertEqual(slow['status'],'starting-hard-timeout')
        pid=int((self.out/'attempts/slow/001/child.pid').read_text())
        try:state=Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()[0];self.assertEqual(state,'Z')
        except FileNotFoundError:pass
        with patch.object(f,'finalize',return_value={}):f.supervise(self.out)
        self.assertEqual(len(list((self.out/'attempts/slow').iterdir())),1)
    def test_missing_results_remain_blank_and_plots_can_finalize(self):
        cfg=self.config();(self.out/'benchmark_input.yaml').write_bytes(w.INPUT.read_bytes())
        result=plot.finalize(self.out,cfg,[None]*35)
        self.assertEqual(result['valid'],0);self.assertEqual(result['terminal'],0)
        with (self.out/'all_results.csv').open() as stream:rows=list(__import__('csv').DictReader(stream))
        self.assertEqual(len(rows),35);self.assertTrue(all(r['td_ms']=='' for r in rows))
        self.assertTrue((self.out/'figures/waters2019_lambda_td_mda.pdf').exists())

if __name__=='__main__':unittest.main()
