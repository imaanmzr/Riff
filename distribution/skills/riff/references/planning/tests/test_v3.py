"""Stage-aware v3 contracts and safety regressions."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from riff_core import records
from riff_core.evaluation import evaluate, check_errors, inventory, revision, review_state
from v3_fixture import fixture, candidate, evidence, reapprove


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plan, self.run, self.ctx = fixture(self.root)

    def report(self):
        return evaluate(self.plan, self.run, self.ctx)

    def prerequisite(self, stage='activation', targets=None):
        item = dict(id='P1', kind='external', stage=stage, task_ids=targets or ['A'],
                    owner='Finance', condition='Real owner supplied', resolution_check='Inspect verified owner evidence')
        self.plan['prerequisites'] = [item]
        reapprove(self.plan, self.ctx)
        return item

    def test_activation_does_not_block_implementation(self):
        self.prerequisite()
        report = self.report()
        self.assertEqual([], report['global_errors'])
        self.assertEqual(['A','B'], report['eligible_tasks'])
        self.assertEqual('blocked', report['stages']['activation'])
        self.assertEqual([], check_errors(report))
        self.assertTrue(check_errors(report, 'activation'))

    def test_local_decision_blocks_descendants_only(self):
        self.plan['tasks'].append(dict(self.plan['tasks'][1], id='C', dependencies=['A']))
        self.run['tasks']['C'] = dict(state='pending')
        self.run['intent']['authorized_task_ids'].append('C')
        self.prerequisite('implementation')
        report = self.report()
        self.assertEqual(['B'], report['eligible_tasks'])
        self.assertTrue(report['task_results']['C']['blockers'])
        self.assertEqual('pending', self.run['tasks']['C']['state'])

    def test_dependency_wait_then_integration(self):
        self.plan['tasks'][1]['dependencies'] = ['A']
        reapprove(self.plan, self.ctx)
        self.assertEqual(['A'], self.report()['eligible_tasks'])
        candidate(self.plan, self.run, self.ctx, 'A', 'integrated')
        self.assertEqual(['B'], self.report()['eligible_tasks'])

    def test_global_question_blocks_plan(self):
        self.plan['unresolved_questions'] = ['Undefined whole feature behavior']
        reapprove(self.plan, self.ctx)
        self.assertTrue(self.report()['plan_errors'])
        self.assertEqual([], self.report()['eligible_tasks'])

    def test_unknown_live_context_cannot_dispatch(self):
        report = evaluate(self.plan, self.run)
        self.assertTrue(report['global_errors'])
        self.assertFalse(report['eligible_tasks'])

    def test_owned_candidate_changes_are_reviewable(self):
        (self.root / 'a.py').write_text('a = 2\n')
        candidate(self.plan, self.run, self.ctx, 'A')
        report = self.report()
        self.assertEqual([], report['global_errors'])
        self.assertTrue(report['task_results']['A']['can_integrate'])
        self.assertEqual(['B'], report['eligible_tasks'])

    def test_candidate_change_invalidates_checks(self):
        candidate(self.plan, self.run, self.ctx, 'A')
        (self.root / 'a.py').write_text('a = 2\n')
        report = self.report()
        self.assertFalse(report['task_results']['A']['can_integrate'])
        self.assertTrue(report['global_errors'])

    def test_integration_prerequisite_enforced(self):
        self.prerequisite('integration')
        candidate(self.plan, self.run, self.ctx, 'A')
        report = self.report()
        self.assertTrue(report['task_results']['A']['can_continue'])
        self.assertFalse(report['task_results']['A']['can_integrate'])

    def test_explicit_stop_boundary(self):
        self.run['intent'].update(requested_action='replan', continuation_target='stop', phase='replan')
        self.assertEqual([], self.report()['eligible_tasks'])
        self.assertIn('stop', self.report()['next_action'])
        self.assertTrue(check_errors(self.report(), 'implementation', ['A']))

    def test_corrective_replan_preserves_execution(self):
        self.run['intent'].update(phase='replan')
        self.assertEqual(['A','B'], self.report()['eligible_tasks'])

    def test_explicit_replan_cannot_claim_execute_continuation(self):
        self.run['intent'].update(requested_action='replan', continuation_target='execute')
        self.assertEqual([], self.report()['eligible_tasks'])
        self.assertTrue(self.report()['global_errors'])

    def test_blocked_run_never_advertises_eligible_work(self):
        self.run['status'] = 'blocked'
        self.assertEqual([], self.report()['eligible_tasks'])
        self.assertEqual('reconciliation', self.report()['phase'])

    def test_stage_checks_reject_unknown_scope(self):
        with self.assertRaises(ValueError):
            check_errors(self.report(), 'implementation')
        with self.assertRaises(ValueError):
            check_errors(self.report(), 'integration', ['unknown'])

    def test_review_rejection_not_hidden_by_old_pass(self):
        rejected = dict(self.plan['reviews'][0], id='REJECT', verdict='revoked')
        self.plan['reviews'].append(rejected)
        self.assertTrue(self.report()['plan_errors'])

    def test_findings_survive_revision_and_two_rounds_escalate(self):
        reviews = []
        finding = dict(id='F1', severity='P1', evidence='a.py:1', consequence='Wrong result', resolution_check='Literal output assertion')
        for num in (1,2):
            reviews.append(dict(id='FAIL'+str(num), revision=num, verdict='fail', reviewer='reviewer', independent=True,
                                coverage=['plan'], findings=[finding], **evidence(self.ctx['task_dir'])))
        result = review_state(reviews, 3, ['plan'], 'author', True, self.ctx)
        self.assertEqual('F1', result['open_findings'][0]['id'])
        self.assertEqual(2, result['escalations'][0]['rounds'])

    def test_supersession_requires_resolution_and_actual_evidence(self):
        failure = dict(id='FAIL1', revision=1, coverage=['plan'], verdict='fail', reviewer='reviewer', independent=True,
            findings=[dict(id='F1', severity='P1', evidence='a.py:1', consequence='Wrong', resolution_check='Assert result')], **evidence(self.ctx['task_dir']))
        approval = dict(id='PASS1', revision=2, coverage=['plan'], verdict='pass', reviewer='reviewer', independent=True,
                        supersedes=['FAIL1'], resolved_findings=[], **evidence(self.ctx['task_dir']))
        self.assertTrue(review_state([failure,approval],2,['plan'],'author',True,self.ctx)['errors'])
        approval['resolved_findings'] = ['F1']
        self.assertFalse(review_state([failure,approval],2,['plan'],'author',True,self.ctx)['errors'])
        (self.ctx['task_dir'] / 'evidence.txt').write_text('tampered')
        self.assertTrue(review_state([failure,approval],2,['plan'],'author',True,self.ctx)['errors'])

    def test_no_mutation(self):
        before = copy.deepcopy((self.plan,self.run))
        self.report()
        self.assertEqual(before,(self.plan,self.run))

    def test_missing_author_and_integration_owner_never_establish_independence(self):
        self.plan.pop('author')
        reapprove(self.plan, self.ctx)
        self.plan['reviews'][0]['reviewer'] = 'author'
        self.assertTrue(self.report()['plan_errors'])
        self.plan['author'] = 'author'
        reapprove(self.plan, self.ctx)
        self.run.pop('integration_owner')
        self.assertIn('Execution integration owner missing', self.report()['global_errors'])

    def test_critical_missing_invariant_review_never_integrates(self):
        self.plan['route']='critical'
        reapprove(self.plan,self.ctx)
        record=candidate(self.plan,self.run,self.ctx,'A')
        record['reviews'][0]['coverage']=['spec','quality']
        self.assertFalse(self.report()['task_results']['A']['can_integrate'])
        self.assertIn('invariants',self.report()['task_results']['A']['reviews']['missing_kinds'])

    def test_inventory_does_not_omit_legitimate_source_named_like_context(self):
        for name in ('source/handoff.md','source/project.md','source/conversations/flow.py'):
            file=self.root/name
            file.parent.mkdir(parents=True,exist_ok=True)
            file.write_text('actual source\n')
        self.plan['tasks'][0].update(read_paths=['source'],write_paths=['source'])
        observed=inventory(self.plan,self.ctx)
        self.assertIn('source/handoff.md',observed)
        self.assertIn('source/project.md',observed)
        self.assertIn('source/conversations/flow.py',observed)


if __name__ == '__main__':
    unittest.main()
