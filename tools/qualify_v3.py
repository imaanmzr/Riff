"""Paired, isolated record-workflow replays; never masquerades as model trials.

Synthetic reviewer/check metadata exercises gates, not real review independence.
An actual independent source/integration review is recorded separately. Bytes are
a context-size proxy; provider tokens and agent calls remain unmeasured.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'planning'), str(ROOT/'planning/tests'), str(ROOT/'execution'), str(ROOT/'recovery')]
from riff_core import records
from riff_core.context_packet import create
from riff_core.evaluation import evaluate, inventory, revision
from riff_core.reconciliation import reconcile
from gates import ready as legacy_ready
from state import checkpoint
from v3_fixture import fixture, evidence, reapprove


def legacy(plan):
    result = copy.deepcopy(plan)
    result['schema_version'] = 2
    result.pop('prerequisites', None)
    result['reviews'] = [dict(revision=result['revision'], source_revision=result['source_revision'],
        verdict='pass', reviewer='synthetic-reviewer', independent=True, authored_digest=result['authored_digest'],
        config_digest=result['config_digest'], plan_digest=records.plan_digest(result))]
    return result


def run_scenario(root, name, version):
    plan, run, ctx = fixture(root, 'critical' if name == 'critical-financial' else 'small' if name == 'small-local' else 'standard')
    if name == 'standard-api':
        plan['prerequisites'] = [dict(id='OWNER',kind='external',stage='activation',task_ids=['*'],owner='Operations',
                                     condition='Production owner supplied',resolution_check='Verify environment identity')]
    elif name == 'critical-financial':
        plan['prerequisites'] = [dict(id='ROUNDING',kind='decision',stage='implementation',task_ids=['A'],owner='Finance',
                                     condition='Confirm rounding semantics',resolution_check='Approved examples')]
    elif name == 'complex-shared':
        plan['tasks'][1]['dependencies'] = ['A']
    reapprove(plan, ctx)
    if version == 2:
        conditions = [p['condition'] for p in plan['prerequisites']]
        plan = legacy(plan)
        if conditions:
            # Replay the observed v2 convention: outstanding inputs are global
            # unresolved_questions, because v2 has no stage-enforced contract.
            plan['unresolved_questions'] = conditions
            plan = legacy(plan)
    saved = checkpoint(plan, run, inventory(plan,ctx))
    saved.update(authored_digest=plan['authored_digest'],config_digest=plan['config_digest'])
    # Accumulated real-shaped history, identical for both sides of the pair.
    # Keep the small case genuinely small; no artificial large history there.
    if name != 'small-local':
        saved['history'] = [dict(previous_plan=copy.deepcopy(plan),previous_run=copy.deepcopy(run),previous_manifest=copy.deepcopy(saved['manifest'])) for _ in range(4)]
    if name == 'corrective-replan':
        run['intent']['phase'] = 'replan'
    elif name == 'resume-drift':
        (root/'a.py').write_text('a = 2\n')
        if version == 3:
            observed=inventory(plan,ctx)
            assessment=dict(id='AP1',revision=revision(observed),coverage=['applicability'],reviewer='synthetic-reviewer',independent=True,
                verdict='pass',before_manifest_digest=records.digest(saved['manifest']),after_manifest_digest=records.digest(observed),
                changed_files=['a.py'],affected_task_ids=['A'],plan_digest=records.plan_digest(plan),
                rationale='Fixture assumes independently established isolation; real review is separate',**evidence(ctx['task_dir']))
            run['applicability_reviews']=[assessment]
            saved['run']=copy.deepcopy(run)
            proposal=reconcile(saved,plan,observed,ctx)
            run=proposal['run']
        else:
            import state
            proposal=state.reconcile(saved,plan,inventory(plan,ctx),ctx)
            run=proposal['run']
    (ctx['task_dir']/'plan.json').write_text(json.dumps(plan))
    (ctx['task_dir']/'run.json').write_text(json.dumps(run))
    if version == 3:
        result=evaluate(plan,run,ctx)
        eligible=result['eligible_tasks']
        packet=create(ctx['task_dir'],root,'resume' if name=='resume-drift' else 'implement')
        payload_bytes=len(json.dumps(packet,ensure_ascii=False).encode())
        stages=result['stages']
    else:
        eligible=legacy_ready(plan,run,ctx)
        payload_bytes=len(json.dumps(dict(plan=plan,run=run,checkpoint=saved),ensure_ascii=False).encode())
        stages=None
    expected={'small-local':['A','B'],'standard-api':[] if version==2 else ['A','B'],
              'complex-shared':['A'],'critical-financial':[] if version==2 else ['B'],
              'corrective-replan':['A','B'],'resume-drift':[] if version==2 else ['B']}[name]
    assert eligible==expected,(name,version,eligible,expected)
    return dict(schema_version=version,eligible_tasks=eligible,expected=expected,acceptance_passed=True,
                stage_readiness=stages,context_payload_bytes=payload_bytes,provider_tokens=None,model_calls=None,
                model_invocations='not performed by this record replay',fixture_scope='synthetic records, actual evaluator/context execution')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT/'build/v3-qualification.json')
    args=parser.parse_args()
    results=[]
    for name in ('small-local','standard-api','complex-shared','critical-financial','corrective-replan','resume-drift'):
        for repetition in (1,2):
            pair={}
            for version in (2,3):
                began=time.monotonic()
                with tempfile.TemporaryDirectory(prefix='riff-v3-replay-') as temp:
                    record=run_scenario(Path(temp),name,version)
                record['elapsed_seconds']=time.monotonic()-began
                pair[str(version)]=record
            results.append(dict(scenario=name,repetition=repetition,baseline=pair['2'],revised=pair['3']))
    output=dict(kind='controlled paired record replays',runs=24,pairs=12,status='passed',results=results,
        acceptance='All expected scoped eligibility and conservative legacy outcomes matched.',
        limitations=['Synthetic fixture review metadata is not real independent review.',
            'No provider/model calls or actual tokens measured; context bytes are a proxy.',
            'The v2 prerequisite cases replay the observed global-question convention, not every possible v2 authoring strategy.',
            'Agent reasoning quality and real host end-to-end token savings require separate live qualification.'],
        cleanup='All temporary directories closed; no servers or persistent processes started.')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(output,indent=2)+'\n',encoding='utf-8')
    print('Passed 24 controlled record replays; context-size proxy recorded, no token savings claimed: '+str(args.output))


if __name__=='__main__':
    main()
