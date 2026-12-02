"""Routing consumes shared scoped eligibility while preserving capability floors."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'planning'),str(ROOT/'planning/tests'),str(ROOT/'routing')]
from v3_fixture import fixture,reapprove
from router import propose


class ScopedRoutingTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.plan,self.run,self.ctx=fixture(Path(tmp.name),route='critical')
        self.config=dict(max_parallel=2,token_budget=100,task_token_budget=40,max_attempts=2,
                         profiles=dict(fast='f',coding='c',deep_reasoning='d'))
        self.host=dict(parallel_agents=True,isolated_workspaces=True,available_slots=2,
                       models={'f':['fast'],'c':['coding'],'d':['deep_reasoning']})

    def test_local_blocker_does_not_suppress_other_assignment_or_floor(self):
        self.plan['prerequisites']=[dict(id='P1',kind='decision',stage='implementation',task_ids=['A'],owner='user',
                                     condition='Choose behavior',resolution_check='Recorded answer')]
        reapprove(self.plan,self.ctx)
        result=propose(self.plan,self.run,self.config,self.host,self.ctx)
        self.assertEqual([],result['errors'])
        self.assertEqual(['B'],[a['task'] for a in result['assignments']])
        self.assertEqual('d',result['assignments'][0]['proposed_model'])

    def test_blocked_run_and_unavailable_critical_model_never_dispatch(self):
        self.run['status']='blocked'
        self.assertFalse(propose(self.plan,self.run,self.config,self.host,self.ctx)['assignments'])
        self.run['status']='running'
        del self.host['models']['d']
        self.assertFalse(propose(self.plan,self.run,self.config,self.host,self.ctx)['assignments'])


if __name__=='__main__':
    unittest.main()
