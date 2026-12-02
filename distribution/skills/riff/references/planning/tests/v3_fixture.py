"""Synthetic record fixtures, not evidence of real reviews or model launches."""
import hashlib
import json

from riff_core import config, records
from riff_core.evaluation import inventory, revision, task_manifest, task_contract


def evidence(directory, name='evidence.txt'):
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text('Synthetic fixture evidence.\n', encoding='utf-8')
    return dict(evidence=name, evidence_manifest={name: hashlib.sha256(path.read_bytes()).hexdigest()})


def fixture(root, route='standard'):
    task_dir = root / 'docs/riff/example'
    task_dir.mkdir(parents=True)
    (root / '.riff').mkdir()
    (root / '.riff/project.json').write_text('{"required_checks": []}')
    (root / 'a.py').write_text('a = 1\n')
    (root / 'b.py').write_text('b = 1\n')
    (task_dir / 'plan.md').write_text('# Observable result\nPreserve both isolated contracts.\n')
    plan = dict(records.new_fields(3), author='author', title='Example', scope='Two isolated contracts',
                outcome='Both contracts work', route=route, status='READY', revision=1,
                source_revision='baseline', unresolved_questions=[], requirements=['R1'],
                requirement_details=[dict(id='R1', description='Preserve contracts', acceptance_checks=['C1'])],
                acceptance_checks=[dict(id='C1', requirements=['R1'], procedure='Check outputs', expected='Correct outputs')],
                tasks=[dict(id=tid, objective='Preserve '+path, dependencies=[], requirements=['R1'],
                            read_paths=[path], write_paths=[path], inputs='Existing contract', scope=path,
                            outputs='Working contract', owner='author', capability='coding', reviewer='reviewer',
                            verification=['C1']) for tid, path in [('A', 'a.py'), ('B', 'b.py')]], reviews=[])
    ctx = dict(task_dir=task_dir, project=root, effective_behavior=config.resolve(root, plan)['behavior'])
    bind(plan, ctx)
    review = dict(id='PLAN1', revision=plan['revision'], source_revision=plan['source_revision'],
                  plan_digest=records.plan_digest(plan), authored_digest=plan['authored_digest'],
                  config_digest=plan['config_digest'], coverage=['plan']+(['invariants'] if route=='critical' else []),
                  reviewer='reviewer', independent=True, verdict='pass', **evidence(task_dir))
    plan['reviews'] = [review]
    run = dict(authorized=True, plan_revision=1, base_revision='baseline', status='running',
               integration_owner='author', blockers=[], tasks={t['id']: dict(state='pending', checks=[], reviews=[]) for t in plan['tasks']},
               intent=dict(request_id='REQUEST1', requested_action='execute', authorized_task_ids=['A','B'],
                           authorization_reference='Synthetic test request', phase='implementation', continuation_target='execute'))
    (task_dir / 'plan.json').write_text(json.dumps(plan))
    return plan, run, ctx


def bind(plan, ctx):
    plan['source_manifest'] = inventory(plan, ctx)
    plan['behavior_config'] = ctx['effective_behavior']
    plan['config_digest'] = records.digest(plan['behavior_config'])
    plan['authored_digest'] = records.authored_digest(ctx['task_dir'], plan)


def reapprove(plan, ctx):
    bind(plan, ctx)
    plan['reviews'] = [dict(id='PLAN'+str(plan['revision']), revision=plan['revision'],
        source_revision=plan['source_revision'], plan_digest=records.plan_digest(plan),
        authored_digest=plan['authored_digest'], config_digest=plan['config_digest'],
        coverage=['plan']+(['invariants'] if plan['route']=='critical' else []),
        reviewer='reviewer', independent=True, verdict='pass', **evidence(ctx['task_dir']))]


def candidate(plan, run, ctx, tid, state='review'):
    manifest = task_manifest(plan, inventory(plan, ctx), tid)
    subject = revision(manifest)
    contract = task_contract(plan, tid)
    record = run['tasks'][tid]
    record.update(state=state, agent='author', candidate_manifest=manifest, candidate_revision=subject, contract_digest=contract,
        authorization=dict(request_id=run['intent']['request_id'],authorization_reference=run['intent']['authorization_reference'],contract_digest=contract),
        checks=[dict(id='CHECK'+tid, revision=subject, contract_digest=contract, command='Synthetic fixture check', exit_code=0, obligations=[], **evidence(ctx['task_dir']))],
        reviews=[dict(id='REVIEW'+tid, revision=subject, contract_digest=contract, reviewer='reviewer', independent=True, verdict='pass',
                      coverage=['spec','quality']+(['invariants'] if plan['route']=='critical' else []), **evidence(ctx['task_dir']))])
    if state == 'integrated':
        record['integration_revision'] = revision(inventory(plan, ctx))
    return record
