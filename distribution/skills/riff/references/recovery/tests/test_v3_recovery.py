"""Scoped source/contract applicability, including revocation and interruption."""
import copy
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'planning'),str(ROOT/'planning/tests'),str(ROOT/'recovery')]
from riff_core import records
from riff_core.evaluation import inventory,revision,evaluate
from riff_core.reconciliation import reconcile,contract_changes
from state import checkpoint
from v3_fixture import fixture,evidence,candidate,reapprove


class ScopedRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.plan,self.run,self.ctx=fixture(self.root)
        candidate(self.plan,self.run,self.ctx,'B','integrated')
        self.saved=checkpoint(self.plan,self.run,inventory(self.plan,self.ctx))
        self.saved.update(authored_digest=self.plan['authored_digest'],config_digest=self.plan['config_digest'])

    def assessment(self, changed=None):
        observed=inventory(self.plan,self.ctx)
        return dict(id='AP1',revision=revision(observed),coverage=['applicability'],reviewer='reviewer',independent=True,
            verdict='pass',before_manifest_digest=records.digest(self.saved['manifest']),after_manifest_digest=records.digest(observed),
            changed_files=changed or ['a.py'],affected_task_ids=['A'],plan_digest=records.plan_digest(self.plan),
            rationale='Inspected both isolated contracts and unchanged B inputs',**evidence(self.ctx['task_dir']))

    def test_unknown_drift_blocks_broadly_and_preserves_old_evidence(self):
        (self.root/'a.py').write_text('a=2\n')
        result=reconcile(self.saved,self.plan,inventory(self.plan,self.ctx),self.ctx)
        self.assertEqual(['A','B'],result['recovery']['affected_tasks'])
        self.assertEqual('review',result['run']['tasks']['B']['state'])
        self.assertEqual(self.run['tasks']['B']['reviews'],result['run']['tasks']['B']['reviews'])

    def test_qualified_local_drift_preserves_unaffected_integrated_work(self):
        (self.root/'a.py').write_text('a=2\n')
        self.saved['run']['applicability_reviews']=[self.assessment()]
        result=reconcile(self.saved,self.plan,inventory(self.plan,self.ctx),self.ctx)
        self.assertEqual(['A'],result['recovery']['affected_tasks'])
        self.assertEqual('integrated',result['run']['tasks']['B']['state'])

    def test_revoked_assessment_does_not_fall_back_to_pass(self):
        (self.root/'a.py').write_text('a=2\n')
        passed=self.assessment()
        self.saved['run']['applicability_reviews']=[passed,dict(passed,id='AP2',verdict='revoked')]
        result=reconcile(self.saved,self.plan,inventory(self.plan,self.ctx),self.ctx)
        self.assertFalse(result['recovery']['applicability_qualified'])
        self.assertEqual(['A','B'],result['recovery']['affected_tasks'])

    def test_review_metadata_is_not_contract_drift(self):
        self.plan['reviews'].append(dict(self.plan['reviews'][0],id='ANOTHER'))
        result=reconcile(self.saved,self.plan,inventory(self.plan,self.ctx),self.ctx)
        self.assertFalse(result['recovery']['plan_changed'])
        self.assertEqual('integrated',result['run']['tasks']['B']['state'])
        self.plan['reviews'][-1]['verdict']='revoked'
        self.assertTrue(evaluate(self.plan,self.run,self.ctx)['plan_errors'])

    def test_contract_assessment_preserves_unaffected_task(self):
        self.plan['tasks'][0]['objective']='Fix A behavior'
        self.plan['revision']=2
        reapprove(self.plan,self.ctx)
        observed=inventory(self.plan,self.ctx)
        ids,_=contract_changes(self.saved['plan'],self.plan)
        review=self.assessment([])
        review.update(assessment_kind='contract',before_plan_digest=records.plan_digest(self.saved['plan']),
                      before_authored_digest=self.saved['authored_digest'],after_authored_digest=self.plan['authored_digest'],
                      changed_contract_ids=ids)
        self.saved['run']['applicability_reviews']=[review]
        result=reconcile(self.saved,self.plan,observed,self.ctx)
        self.assertTrue(result['recovery']['applicability_qualified'])
        self.assertEqual(['A'],result['recovery']['affected_tasks'])
        self.assertEqual('integrated',result['run']['tasks']['B']['state'])

    def test_new_file_is_discovered_under_scoped_directory(self):
        (self.root/'feature').mkdir()
        self.plan['tasks'][0].update(read_paths=['feature'],write_paths=['feature'])
        reapprove(self.plan,self.ctx)
        (self.root/'feature/new.py').write_text('pass')
        self.assertIn('feature/new.py',inventory(self.plan,self.ctx))

    def test_dependency_closure_cannot_be_omitted(self):
        self.plan['tasks'][1]['dependencies']=['A']
        reapprove(self.plan,self.ctx)
        self.saved=checkpoint(self.plan,self.run,inventory(self.plan,self.ctx))
        (self.root/'a.py').write_text('a=2\n')
        self.saved['run']['applicability_reviews']=[self.assessment()]
        result=reconcile(self.saved,self.plan,inventory(self.plan,self.ctx),self.ctx)
        self.assertEqual(['A','B'],result['recovery']['affected_tasks'])

    def test_stale_narrow_contract_assessment_cannot_borrow_broad_coverage(self):
        self.plan['tasks'][0]['objective']='Fix only A'
        self.plan['revision']=2
        reapprove(self.plan,self.ctx)
        observed=inventory(self.plan,self.ctx)
        ids,_=contract_changes(self.saved['plan'],self.plan)
        narrow=self.assessment([])
        narrow.update(assessment_kind='contract',before_plan_digest=records.plan_digest(self.saved['plan']),
                      before_authored_digest=self.saved['authored_digest'],after_authored_digest=self.plan['authored_digest'],changed_contract_ids=ids,
                      **evidence(self.ctx['task_dir'],'narrow.txt'))
        broad=dict(narrow,id='BROAD',affected_task_ids=['A','B'],**evidence(self.ctx['task_dir'],'broad.txt'))
        self.saved['run']['applicability_reviews']=[narrow,broad]
        (self.ctx['task_dir']/'narrow.txt').write_text('tampered')
        result=reconcile(self.saved,self.plan,observed,self.ctx)
        self.assertEqual(['A','B'],result['recovery']['affected_tasks'])


if __name__=='__main__':
    unittest.main()
