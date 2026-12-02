"""Public CLI boundaries against bundled v3 utilities, including legacy upgrades."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'planning/tests')]
from distribution import core
# Fixture imports must use the installed core already loaded by distribution.
from v3_fixture import fixture,reapprove


class ScopedCliTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.plan,self.run,self.ctx=fixture(self.root)
        self.directory=self.ctx['task_dir']
        self.save()

    def save(self):
        (self.directory/'plan.json').write_text(json.dumps(self.plan))
        (self.directory/'run.json').write_text(json.dumps(self.run))

    def cli(self,*args):
        return subprocess.run([sys.executable,'-B',str(ROOT/'riff.py'),*args,'--project',str(self.root)],
            capture_output=True,text=True,encoding='utf-8',timeout=30,env=dict(os.environ,PYTHONUTF8='1'))

    def test_activation_prerequisite_visible_without_blocking_plan_or_implementation(self):
        self.plan['prerequisites']=[dict(id='P1',kind='external',stage='activation',task_ids=['*'],owner='Operations',
             condition='Supply actual production identity',resolution_check='Verified identity evidence')]
        reapprove(self.plan,self.ctx)
        self.save()
        for args in [('check','example'),('check','example','--stage','implementation','--task-id','A')]:
            result=self.cli(*args)
            self.assertEqual(0,result.returncode,result.stdout+result.stderr)
        result=self.cli('check','example','--stage','activation')
        self.assertEqual(1,result.returncode)
        self.assertIn('Supply actual production identity',result.stdout)
        status=self.cli('status','example')
        self.assertEqual(0,status.returncode,status.stdout+status.stderr)
        self.assertIn('activation=blocked',status.stdout)

    def test_cli_context_is_read_only_and_scoped(self):
        before={p.name:p.read_bytes() for p in self.directory.iterdir() if p.is_file()}
        result=self.cli('context','example','--operation','review','--task-id','A','--json')
        self.assertEqual(0,result.returncode,result.stdout+result.stderr)
        packet=json.loads(result.stdout)
        self.assertEqual(['A'],[v['task']['id'] for v in packet['tasks']])
        self.assertNotIn('source_manifest',result.stdout)
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.directory.iterdir() if p.is_file()})

    def test_cli_record_preview_apply_and_stale_digest(self):
        event=self.root/'event.json'
        event.write_text(json.dumps(dict(schema_version=1,operation='transition_task',payload=dict(task_id='A',to='running',agent='author'))))
        preview=self.cli('record','example','--input',str(event))
        self.assertEqual(0,preview.returncode,preview.stdout+preview.stderr)
        value=json.loads(preview.stdout)
        self.assertEqual('pending',json.loads((self.directory/'run.json').read_text())['tasks']['A']['state'])
        applied=self.cli('record','example','--input',str(event),'--apply','--proposal-digest',value['proposal_digest'])
        self.assertEqual(0,applied.returncode,applied.stdout+applied.stderr)
        self.assertEqual('running',json.loads((self.directory/'run.json').read_text())['tasks']['A']['state'])
        self.assertNotEqual(0,self.cli('record','example','--input',str(event),'--apply','--proposal-digest',value['proposal_digest']).returncode)

    def test_explicit_v2_upgrade_preserves_authority_run_and_backup(self):
        legacy=copy.deepcopy(self.plan)
        legacy.update(schema_version=2,custom_extension={'keep':True},blockers=['Unclassified legacy requirement'])
        legacy.pop('prerequisites')
        (self.directory/'plan.json').write_text(json.dumps(legacy))
        (self.directory/'checkpoint.json').write_bytes(b'{"old":"preserve exactly"}')
        before={p.name:p.read_bytes() for p in self.directory.iterdir() if p.is_file()}
        preview=self.cli('migrate','example','--to','3')
        self.assertEqual(0,preview.returncode,preview.stdout+preview.stderr)
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.directory.iterdir() if p.is_file()})
        result=self.cli('migrate','example','--to','3','--apply')
        self.assertEqual(0,result.returncode,result.stdout+result.stderr)
        upgraded=json.loads((self.directory/'plan.json').read_text())
        self.assertEqual(3,upgraded['schema_version'])
        self.assertEqual('DRAFT',upgraded['status'])
        self.assertEqual([],upgraded['reviews'])
        self.assertEqual(['Unclassified legacy requirement'],upgraded['blockers'])
        self.assertEqual({'keep':True},upgraded['custom_extension'])
        self.assertEqual(before['run.json'],(self.directory/'run.json').read_bytes())
        self.assertEqual(before['checkpoint.json'],(self.directory/'checkpoint.json').read_bytes())
        self.assertEqual(before['plan.json'],Path(json.loads(result.stdout)['backup']).read_bytes())

    def test_existing_v2_is_not_implicitly_upgraded(self):
        self.plan['schema_version']=2
        self.plan.pop('prerequisites')
        self.save()
        before=(self.directory/'plan.json').read_bytes()
        result=self.cli('migrate','example')
        self.assertEqual(0,result.returncode,result.stdout+result.stderr)
        self.assertEqual(before,(self.directory/'plan.json').read_bytes())
        self.assertNotEqual(0,self.cli('check','example','--stage','activation').returncode)

    def test_qualified_new_tasks_default_to_v3(self):
        result=self.cli('new','fresh')
        self.assertEqual(0,result.returncode,result.stdout+result.stderr)
        plan=json.loads((self.root/'docs/riff/fresh/plan.json').read_text())
        self.assertEqual(3,plan['schema_version'])
        self.assertEqual([],plan['prerequisites'])
        self.assertEqual(0,self.cli('validate','fresh').returncode)


if __name__=='__main__':
    unittest.main()
