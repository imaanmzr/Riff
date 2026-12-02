"""Record events reject forged status shortcuts and stale live inputs."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from riff_core import records
from riff_core.context_packet import create
from riff_core.evaluation import evaluate, inventory, revision, task_manifest, task_contract
from riff_core.events import process
from v3_fixture import fixture, evidence


class EventTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.plan, self.run, self.ctx = fixture(self.root)
        self.directory = self.ctx['task_dir']
        self.save()

    def save(self):
        (self.directory/'plan.json').write_text(json.dumps(self.plan))
        (self.directory/'run.json').write_text(json.dumps(self.run))

    def event(self, operation, payload, apply=True):
        event = dict(schema_version=1, operation=operation, payload=payload)
        preview = process(self.directory,self.root,event)
        if apply:
            result = process(self.directory,self.root,event,True,preview['proposal_digest'])
            self.plan=records.load(self.directory/'plan.json')
            self.run=records.load(self.directory/'run.json')
            return result
        return preview

    def start(self, tid='A'):
        self.event('transition_task',dict(task_id=tid,to='running',agent='author'))

    def check(self, tid='A', target='task'):
        manifest = inventory(self.plan,self.ctx)
        subject=revision(task_manifest(self.plan,manifest,tid)) if target=='task' else revision(manifest)
        self.event('record_check',dict(target=target,task_id=tid,id='CHECK'+tid+target,revision=subject,command='Fixture actual output check',exit_code=0,
                                       evidence='evidence.txt',obligations=[], contract_digest=task_contract(self.plan,tid) if target=='task' else records.plan_digest(self.plan)))

    def review(self, tid='A', final=False):
        manifest=inventory(self.plan,self.ctx)
        subject=revision(manifest) if final else revision(task_manifest(self.plan,manifest,tid))
        item=dict(id='FINAL' if final else 'REVIEW'+tid, revision=subject, coverage=['integration'] if final else ['spec','quality','integration'],
                  reviewer='reviewer',independent=True,verdict='pass',evidence='evidence.txt',
                  contract_digest=records.plan_digest(self.plan) if final else task_contract(self.plan,tid))
        if not final:
            item.update(integration_revision=revision(manifest),manifest_digest=records.digest(manifest))
        self.event('record_review',dict(target='final' if final else 'task',task_id=tid,review=item))

    def integrate(self, tid):
        self.start(tid)
        self.check(tid)
        self.review(tid)
        self.event('transition_task',dict(task_id=tid,to='review'))
        self.event('transition_task',dict(task_id=tid,to='integrated'))

    def test_preview_does_not_mutate(self):
        before={p.name:p.read_bytes() for p in self.directory.iterdir() if p.is_file()}
        result=self.event('transition_task',dict(task_id='A',to='running',agent='author'),False)
        self.assertFalse(result['applied'])
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.directory.iterdir() if p.is_file()})

    def test_unknown_payload_cannot_smuggle_integrated_or_ready(self):
        for op,payload in [('transition_task',dict(task_id='A',to='running',agent='author',state='integrated')),
                           ('bind_plan',dict(author='author',status='READY'))]:
            with self.assertRaises(ValueError):
                self.event(op,payload)

    def test_prerequisite_guards_transition(self):
        self.plan['prerequisites']=[dict(id='P1',kind='decision',stage='implementation',task_ids=['A'],owner='user',condition='Choose behavior',resolution_check='Recorded answer')]
        from v3_fixture import reapprove
        reapprove(self.plan,self.ctx)
        self.save()
        with self.assertRaises(ValueError):
            self.start()
        self.start('B')

    def test_stale_preview_fails_after_source_change(self):
        event=dict(schema_version=1,operation='transition_task',payload=dict(task_id='A',to='running',agent='author'))
        preview=process(self.directory,self.root,event)
        (self.root/'a.py').write_text('a = 2\n')
        with self.assertRaises(ValueError):
            process(self.directory,self.root,event,True,preview['proposal_digest'])
        self.assertEqual('pending',records.load(self.directory/'run.json')['tasks']['A']['state'])

    def test_check_requires_actual_evidence_and_current_revision(self):
        self.start()
        with self.assertRaisesRegex(ValueError,'current candidate'):
            self.event('record_check',dict(target='task',task_id='A',id='OLD',revision='old',command='check',exit_code=0,evidence='evidence.txt',obligations=[],contract_digest=task_contract(self.plan,'A')))
        with self.assertRaisesRegex(ValueError,'missing or empty'):
            subject=revision(task_manifest(self.plan,inventory(self.plan,self.ctx),'A'))
            self.event('record_check',dict(target='task',task_id='A',id='ABSENT',revision=subject,command='check',exit_code=0,evidence='absent.log',obligations=[],contract_digest=task_contract(self.plan,'A')))

    def test_candidate_edit_check_review_integrate(self):
        self.start()
        (self.root/'a.py').write_text('a = 2\n')
        self.check()
        self.review()
        self.event('transition_task',dict(task_id='A',to='review'))
        self.event('transition_task',dict(task_id='A',to='integrated'))
        report=evaluate(self.plan,self.run,self.ctx)
        self.assertEqual([],report['global_errors'])
        self.assertEqual(['B'],report['eligible_tasks'])

    def test_complete_requires_final_independent_evidence(self):
        with self.assertRaises(ValueError):
            self.event('transition_task',dict(task_id='*',to='complete'))
        self.integrate('A')
        self.integrate('B')
        self.check(target='final')
        self.review(final=True)
        self.event('transition_task',dict(task_id='*',to='complete'))
        self.assertEqual('complete',self.run['status'])
        self.assertEqual('complete',evaluate(self.plan,self.run,self.ctx)['stages']['integration'])

    def test_independence_and_duplicate_ids(self):
        self.start()
        self.check()
        subject=revision(task_manifest(self.plan,inventory(self.plan,self.ctx),'A'))
        review=dict(id='R',revision=subject,coverage=['spec','quality'],reviewer='author',independent=True,verdict='pass',evidence='evidence.txt',contract_digest=task_contract(self.plan,'A'))
        with self.assertRaisesRegex(ValueError,'independent'):
            self.event('record_review',dict(target='task',task_id='A',review=review))
        self.review()
        with self.assertRaisesRegex(ValueError,'unique stable id'):
            self.review()

    def test_context_keeps_constraints_but_not_manifests_or_history(self):
        self.run['history']=[{'old_manifest':{'noise': 'x'*10000}}]
        self.save()
        packet=create(self.directory,self.root,'review',['A'])
        text=json.dumps(packet)
        self.assertNotIn('old_manifest',text)
        self.assertNotIn('source_manifest',text)
        self.assertIn('acceptance_checks',packet)
        self.assertEqual(['A'],[t['task']['id'] for t in packet['tasks']])
        self.assertIn('raw_references',packet)

    def checkpoint(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'recovery'))
        from state import checkpoint,save,load
        path=self.directory/'checkpoint.json'
        data=checkpoint(self.plan,self.run,inventory(self.plan,self.ctx))
        data.update(authored_digest=self.plan['authored_digest'],config_digest=self.plan['config_digest'])
        save(path,data,0)
        return load(path)

    def test_changed_contract_cannot_be_approved_by_checkpointing_old_code_evidence(self):
        self.integrate('A')
        self.integrate('B')
        self.plan['revision']=2
        self.plan['acceptance_checks'][0]['expected']='Materially different behavior'
        from v3_fixture import reapprove
        reapprove(self.plan,self.ctx)
        self.save()
        saved=self.checkpoint()
        self.event('accept_reconciliation',dict(checkpoint_digest=records.digest(saved),evidence='evidence.txt',resolution='Inspected actual workspace; no processes or external side effects'))
        report=evaluate(self.plan,self.run,self.ctx)
        self.assertFalse(report['task_results']['A']['can_integrate'])
        self.assertFalse(report['task_results']['B']['can_integrate'])
        self.assertEqual('review',self.run['tasks']['A']['state'])

    def test_public_assessment_then_acceptance_preserves_current_progress(self):
        self.integrate('B')
        saved=self.checkpoint()
        (self.root/'a.py').write_text('a = 2\n')
        observed=inventory(self.plan,self.ctx)
        assessment=dict(id='AP1',revision=revision(observed),coverage=['applicability'],reviewer='reviewer',independent=True,
            verdict='pass',evidence='evidence.txt',before_manifest_digest=records.digest(saved['manifest']),
            after_manifest_digest=records.digest(observed),changed_files=['a.py'],affected_task_ids=['A'],
            plan_digest=records.plan_digest(self.plan),rationale='Inspected isolated source and preserved B contract')
        self.event('record_review',dict(target='applicability',review=assessment))
        self.event('accept_reconciliation',dict(checkpoint_digest=records.digest(saved),evidence='evidence.txt',resolution='Inspected current work and no live processes/side effects'))
        self.assertEqual('integrated',self.run['tasks']['B']['state'])
        self.assertEqual(1,len(self.run['applicability_reviews']))

    def test_directory_scope_includes_nested_instructions(self):
        sub=self.root/'feature/sub'
        sub.mkdir(parents=True)
        (sub/'AGENTS.md').write_text('Keep the financial invariant.\n')
        self.plan['tasks'][0].update(read_paths=['feature'],write_paths=['feature'])
        from v3_fixture import reapprove
        reapprove(self.plan,self.ctx)
        self.save()
        packet=create(self.directory,self.root,'implement',['A'])
        self.assertIn('feature/sub/AGENTS.md',packet['instruction_paths'])

    def test_prose_delta_preserves_original_evidence_after_reviewed_applicability(self):
        self.integrate('B')
        saved=self.checkpoint()
        old_reviews=copy.deepcopy(self.run['tasks']['B']['reviews'])
        old_contract=self.run['tasks']['B']['contract_digest']
        self.plan['tasks'][0]['objective']='Clarify A behavior'
        self.plan['revision']=2
        (self.directory/'plan.md').write_text('# Observable result\nClarify A; B behavior is preserved.\n')
        from v3_fixture import reapprove
        from riff_core.reconciliation import contract_changes
        reapprove(self.plan,self.ctx)
        self.save()
        observed=inventory(self.plan,self.ctx)
        changed,_=contract_changes(saved['plan'],self.plan)
        assessment=dict(id='CONTRACTAP',revision=revision(observed),coverage=['applicability'],reviewer='reviewer',independent=True,
            verdict='pass',evidence='evidence.txt',assessment_kind='contract',before_plan_digest=records.plan_digest(saved['plan']),
            plan_digest=records.plan_digest(self.plan),before_authored_digest=saved['authored_digest'],after_authored_digest=self.plan['authored_digest'],
            before_manifest_digest=records.digest(saved['manifest']),after_manifest_digest=records.digest(observed),
            changed_contract_ids=sorted(changed+['authored']),affected_task_ids=['A'],rationale='Inspected authored delta, B contract and unchanged B inputs')
        self.event('record_review',dict(target='applicability',review=assessment))
        self.event('accept_reconciliation',dict(checkpoint_digest=records.digest(saved),evidence='evidence.txt',resolution='Inspected actual work and side effects'))
        self.assertEqual('integrated',self.run['tasks']['B']['state'])
        self.assertEqual(old_reviews,self.run['tasks']['B']['reviews'])
        self.assertEqual(old_contract,self.run['tasks']['B']['contract_digest'])
        self.assertFalse(evaluate(self.plan,self.run,self.ctx)['task_results']['B']['integration_errors'])

    def test_new_explicit_execution_request_preserves_progress(self):
        self.integrate('B')
        self.run['intent'].update(requested_action='replan',continuation_target='stop')
        self.save()
        old=copy.deepcopy(self.run['tasks']['B'])
        self.event('initialize_run',dict(authorization_reference='New explicit implement request',requested_action='execute',
                   authorized_task_ids=['A','B'],integration_owner='author',request_id='REQUEST2'))
        self.assertEqual(old,self.run['tasks']['B'])
        self.assertEqual(['A'],evaluate(self.plan,self.run,self.ctx)['eligible_tasks'])

    def test_narrower_request_retains_integrated_dependency_authority(self):
        self.plan['tasks'][0]['dependencies']=['B']
        from v3_fixture import reapprove
        reapprove(self.plan,self.ctx)
        self.save()
        self.integrate('B')
        self.event('initialize_run',dict(authorization_reference='Continue only A',requested_action='execute',
                   authorized_task_ids=['A'],integration_owner='author',request_id='NARROW'))
        report=evaluate(self.plan,self.run,self.ctx)
        self.assertEqual(['A'],report['eligible_tasks'])
        self.assertEqual([],report['task_results']['B']['blockers'])

    def test_narrower_request_does_not_authorize_pending_outside_scope(self):
        self.event('initialize_run',dict(authorization_reference='Continue only A',requested_action='execute',
                   authorized_task_ids=['A'],integration_owner='author',request_id='NARROW'))
        self.assertEqual(['A'],evaluate(self.plan,self.run,self.ctx)['eligible_tasks'])
        self.assertTrue(evaluate(self.plan,self.run,self.ctx)['task_results']['B']['blockers'])

    def test_standalone_recovery_preserves_newer_run_progress(self):
        self.checkpoint()
        self.integrate('B')
        manifest=self.root/'manifest.json'
        manifest.write_text(json.dumps(['a.py','b.py']))
        import subprocess
        utility=Path(__file__).resolve().parents[2]/'recovery/state.py'
        result=subprocess.run([sys.executable,'-B',str(utility),'resume','--state',str(self.directory/'checkpoint.json'),
             '--plan',str(self.directory/'plan.json'),'--root',str(self.root),'--manifest',str(manifest)],capture_output=True,text=True,timeout=30)
        self.assertEqual(0,result.returncode,result.stderr)
        proposed=json.loads(result.stdout)
        self.assertEqual('integrated',proposed['run']['tasks']['B']['state'])
        self.assertTrue(proposed['recovery']['run_changed_since_checkpoint'])

    def test_preview_omits_unchanged_sibling_history_but_digest_still_binds_it(self):
        self.run['tasks']['B']['evidence_history']=[dict(old='unrelated-history-'+'x'*100000)]
        self.save()
        payload=dict(task_id='A',to='running',agent='author')
        preview=self.event('transition_task',payload,False)
        self.assertLess(len(json.dumps(preview)),6000)
        self.assertNotIn('unrelated-history-',json.dumps(preview))
        self.assertTrue(all(c['path'].startswith('/tasks/A/') for c in preview['changes']))
        event=dict(schema_version=1,operation='transition_task',payload=payload)
        self.run['tasks']['B']['evidence_history'].append(dict(old='changed'))
        self.save()
        with self.assertRaisesRegex(ValueError,'Stale'):
            process(self.directory,self.root,event,True,preview['proposal_digest'])

    def test_failed_check_can_be_explicitly_superseded_by_resolved_same_candidate_rerun(self):
        self.start()
        base=dict(target='task',task_id='A',revision=revision(task_manifest(self.plan,inventory(self.plan,self.ctx),'A')),
                  command='fixture-check',evidence='evidence.txt',obligations=[],contract_digest=task_contract(self.plan,'A'))
        self.event('record_check',dict(base,id='FAIL',exit_code=1))
        self.event('record_check',dict(base,id='PASS',exit_code=0,supersedes=['FAIL'],resolution='Recovered isolated test dependency and reran exact command'))
        self.review()
        self.event('transition_task',dict(task_id='A',to='review'))
        self.assertTrue(evaluate(self.plan,self.run,self.ctx)['task_results']['A']['can_integrate'])
        archived=self.run['tasks']['A']['check_history'][0]
        self.assertEqual(1,archived['exit_code'])
        self.assertEqual('PASS',archived['superseded_by'])

    def test_unrelated_or_unresolved_failed_checks_remain_blocking(self):
        self.start()
        base=dict(target='task',task_id='A',revision=revision(task_manifest(self.plan,inventory(self.plan,self.ctx),'A')),
                  command='fixture-check',evidence='evidence.txt',obligations=[],contract_digest=task_contract(self.plan,'A'))
        self.event('record_check',dict(base,id='FAIL',exit_code=1))
        self.event('record_check',dict(base,id='OTHER',command='different-command',exit_code=0))
        self.review()
        self.assertFalse(evaluate(self.plan,self.run,self.ctx)['task_results']['A']['can_integrate'])
        for patch in [dict(command='different-command',resolution='Wrong command'),dict()]:
            with self.assertRaises(ValueError):
                self.event('record_check',dict(base,id='BAD',exit_code=0,supersedes=['FAIL'],**patch))


if __name__ == '__main__':
    unittest.main()
