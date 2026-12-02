"""Scoped v3 recovery proposals. No evidence is relabeled or action replayed."""
import copy

from . import records
from .evaluation import descendants, evidence_errors, matches, scope_paths, task_manifest, review_state, revision, carried_contract


def propose_impact(plan, changed):
    tasks = {t['id']: t for t in plan['tasks']}
    seeds, unknown = set(), False
    for task in tasks.values():
        try:
            scope_paths(task.get('read_paths'))
            scope_paths(task.get('write_paths'))
        except (ValueError, TypeError):
            unknown = True
    for name in changed:
        owners = {tid for tid, t in tasks.items() if matches(name, t.get('read_paths', []) + t.get('write_paths', []))}
        if not owners or name in ('AGENTS.md', 'CLAUDE.md', '.riff/project.json', '.engineering-workflow/project.json'):
            unknown = True
        seeds |= owners
    return (set(tasks) if unknown else descendants(plan, seeds)), not unknown


def assessed_impact(plan, run, before, after, changed, context):
    affected, known = propose_impact(plan, changed)
    tasks = {t['id']: t for t in plan['tasks']}
    if not known:
        return set(tasks), False
    bindings = dict(before_manifest_digest=records.digest(before), after_manifest_digest=records.digest(after),
                    changed_files=sorted(changed), plan_digest=records.plan_digest(plan))
    state = review_state(run.get('applicability_reviews', []), revision(after), ['applicability'],
                         run.get('integration_owner'), plan.get('route') != 'small', context, bindings)
    if state['errors']:
        return set(tasks), False
    for review in reversed(state['current']):
        ids = review.get('affected_task_ids', [])
        if not isinstance(ids, list) or len(ids) != len(set(ids)) or set(ids) - set(tasks) or not affected <= set(ids):
            continue
        if (review.get('before_manifest_digest') != records.digest(before) or
                review.get('after_manifest_digest') != records.digest(after) or
                review.get('changed_files') != sorted(changed) or review.get('plan_digest') != records.plan_digest(plan) or
                review.get('verdict') != 'pass' or not review.get('reviewer') or not review.get('rationale') or
                'applicability' not in review.get('coverage', []) or records.simulated(review) or evidence_errors(review, context)):
            continue
        authors = {run.get('integration_owner')} | {r.get('agent') for r in run.get('tasks', {}).values()}
        if plan.get('route') != 'small' and (review.get('independent') is not True or review['reviewer'] in authors):
            continue
        if any(task_manifest(plan, before, tid) != task_manifest(plan, after, tid) for tid in tasks if tid not in ids):
            continue
        return descendants(plan, set(ids)), True
    return set(tasks), False


def contract_changes(before, after):
    """Return stable changed IDs and a conservative minimum affected scope."""
    task_ids = {t['id'] for t in before.get('tasks', [])} | {t['id'] for t in after.get('tasks', [])}
    changed, seeds = [], set()
    ignored = {'revision', 'reviews', 'status', 'review_history', 'presentation', 'next_action', 'progress', 'updated_at', 'historical_reports', 'authored_digest',
               'config_digest', 'behavior_provenance', 'source_manifest', 'tasks', 'requirement_details',
               'acceptance_checks', 'decisions', 'reports', 'evidence'}
    for key in sorted(set(before) | set(after)):
        if key not in ignored and before.get(key) != after.get(key):
            changed.append('global:' + key)
            seeds |= task_ids
    tasks = before.get('tasks', []) + after.get('tasks', [])
    for key in ('tasks', 'requirement_details', 'acceptance_checks', 'decisions', 'reports', 'evidence'):
        old = {v['id']: v for v in before.get(key, [])}
        new = {v['id']: v for v in after.get(key, [])}
        for identity in sorted(set(old) | set(new)):
            if old.get(identity) == new.get(identity):
                continue
            changed.append(key + ':' + identity)
            if key == 'tasks':
                seeds.add(identity)
                continue
            items = [v for v in (old.get(identity), new.get(identity)) if v]
            requirements = {r for v in items for r in v.get('requirements', [])}
            if key == 'requirement_details':
                requirements.add(identity)
            if not requirements:
                seeds |= task_ids
            seeds |= {t['id'] for t in tasks if requirements.intersection(t.get('requirements', [])) or
                      (key == 'acceptance_checks' and identity in t.get('verification', []))}
    return sorted(changed), descendants(after, seeds)


def assessed_contract(plan, run, saved, observed, context):
    before = saved['plan']
    changed_ids, minimum = contract_changes(before, plan)
    before_authored = saved.get('authored_digest', before.get('authored_digest'))
    after_authored = records.authored_digest(context['task_dir'], plan)
    if before_authored != after_authored:
        changed_ids.append('authored')
    bindings = dict(assessment_kind='contract', before_plan_digest=records.plan_digest(before),
        plan_digest=records.plan_digest(plan), before_authored_digest=before_authored,
        after_authored_digest=after_authored, before_manifest_digest=records.digest(saved['manifest']),
        after_manifest_digest=records.digest(observed), changed_contract_ids=sorted(changed_ids))
    state = review_state(run.get('applicability_reviews', []), revision(observed), ['applicability'],
                         run.get('integration_owner'), plan.get('route') != 'small', context, bindings)
    all_ids = {t['id'] for t in plan['tasks']} | set(run.get('tasks', {}))
    if state['errors']:
        return all_ids, False
    source_changes = sorted(n for n in set(saved['manifest']) | set(observed)
                            if n not in saved['manifest'] or n not in observed or saved['manifest'][n] != observed[n])
    source_minimum, known = propose_impact(plan, source_changes)
    if not known:
        return all_ids, False
    minimum |= source_minimum
    authors = {run.get('integration_owner')} | {r.get('agent') for r in run.get('tasks', {}).values()}
    for review in state['current']:
        if review.get('verdict') != 'pass' or records.simulated(review) or evidence_errors(review, context) or 'applicability' not in review.get('coverage', []):
            continue
        targets = review.get('affected_task_ids')
        if not isinstance(targets, list) or set(targets) - all_ids or not minimum <= set(targets) or not review.get('rationale'):
            continue
        if plan.get('route') != 'small' and (review.get('independent') is not True or review.get('reviewer') in authors):
            continue
        untouched = all_ids - set(targets)
        # A reviewed prose assessment is mandatory; unchanged files alone cannot
        # establish that new behavior still satisfies an old specification.
        if any(task_manifest(before, saved['manifest'], tid) != task_manifest(plan, observed, tid) for tid in untouched):
            continue
        return descendants(plan, set(targets)), True
    return all_ids, False


def reconcile(saved, plan, observed, context=None):
    changed_run = False
    if context and isinstance(context.get('run'), dict):
        changed_run = records.digest(context['run']) != records.digest(saved['run'])
        # A checkpoint is the before contract/source, never an instruction to
        # discard newer actual task progress or newly recorded assessments.
        saved = dict(saved, run=context['run'])
    result = copy.deepcopy(saved)
    run = result['run']
    original = saved['plan']
    changed = sorted(n for n in set(saved['manifest']) | set(observed)
                     if n not in saved['manifest'] or n not in observed or saved['manifest'][n] != observed[n])
    contract_changed = records.plan_digest(original) != records.plan_digest(plan)
    authored_changed, config_changed = False, False
    if context:
        authored_changed = records.authored_digest(context['task_dir'], plan) != saved.get('authored_digest', plan.get('authored_digest'))
        config_changed = records.digest(context['effective_behavior']) != saved.get('config_digest', plan.get('config_digest'))
    else:
        authored_changed = True
    tasks = {t['id']: t for t in plan.get('tasks', [])}
    all_ids = set(run.get('tasks', {}))
    owned = set()
    for tid, record in run.get('tasks', {}).items():
        if tid not in tasks or record.get('state') not in ('running', 'review'):
            continue
        candidate = task_manifest(plan, observed, tid)
        if record.get('candidate_manifest') == candidate and record.get('candidate_revision') == 'sha256:' + records.digest(candidate):
            owned |= {n for n in changed if matches(n, tasks[tid].get('write_paths', []))}
    unexplained = sorted(set(changed) - owned)
    affected, qualified = assessed_impact(plan, run, saved['manifest'], observed, unexplained, context) if unexplained else (set(), True)
    if contract_changed or authored_changed or config_changed:
        if context and not config_changed:
            affected, qualified = assessed_contract(plan, run, saved, observed, context)
        else:
            affected, qualified = all_ids, False
    if qualified and (contract_changed or authored_changed):
        # The newly assessed before/after contract is already part of this
        # proposal; use it when checking untouched tasks, then persist it on
        # explicit acceptance. Old checks/reviews retain their original digest.
        run.setdefault('contract_applicability', []).append(dict(before={k: copy.deepcopy(saved[k]) for k in
            ('plan','manifest','authored_digest','config_digest') if k in saved}, after_manifest=observed))
    stale_contracts = {tid for tid, r in run.get('tasks', {}).items() if tid in tasks and r.get('state') in ('review','integrated') and
                      r.get('contract_digest') != carried_contract(plan, run, observed, tid, r, context)}
    affected |= descendants(plan, stale_contracts)
    reasons = {}
    for tid, record in run.get('tasks', {}).items():
        if tid in affected:
            reasons[tid] = ('Plan/authored/configuration contract changed; review and reconcile affected work'
                            if contract_changed or authored_changed or config_changed or tid in stale_contracts else
                            'Source drift requires candidate verification and review')
        elif record.get('state') == 'running':
            reasons[tid] = 'Interrupted task; inspect workspace, agent and side effects before continuing'
    history = result.setdefault('history', [])
    for tid, reason in reasons.items():
        record = run['tasks'][tid]
        history.append(dict(task=tid, reason=reason, previous=copy.deepcopy(record)))
        record.setdefault('evidence_history', []).append(dict(candidate_revision=record.get('candidate_revision'),
                  checks=copy.deepcopy(record.get('checks', [])), reviews=copy.deepcopy(record.get('reviews', []))))
        record.update(state='review' if record.get('state') == 'integrated' else 'blocked', reason=reason,
                      blockers=list(dict.fromkeys(record.get('blockers', []) + [reason])))
    if reasons or changed or contract_changed or authored_changed or config_changed:
        history.append(dict(final=copy.deepcopy(run.get('final', {})), previous_plan=copy.deepcopy(original)))
        run.setdefault('final_history', []).append(copy.deepcopy(run.get('final', {})))
        run['final'] = {'requirements': [], 'checks': [], 'reviews': []}
    global_block = ((contract_changed or authored_changed or config_changed or bool(unexplained)) and not qualified)
    if global_block:
        run['status'] = 'blocked'
        run['blockers'] = list(dict.fromkeys(run.get('blockers', []) + ['Recovery reconciliation required; inspect proposal before resuming']))
    result['recovery'] = dict(changed_files=changed, expected_candidate_files=sorted(owned), plan_changed=contract_changed,
        run_changed_since_checkpoint=changed_run,
        authored_changed=authored_changed, config_changed=config_changed, applicability_qualified=qualified,
        affected_tasks=sorted(affected), blocked_tasks=sorted(reasons), preserved_tasks=sorted(all_ids - set(reasons)),
        added_tasks=sorted(set(tasks) - all_ids), removed_tasks=sorted(all_ids - set(tasks)),
        before_manifest_digest=records.digest(saved['manifest']), after_manifest_digest=records.digest(observed),
        next_action='Inspect affected work and record resolution evidence; preserve unchanged evidence references.' if reasons or global_block else 'Continue from evaluated state.')
    return result
