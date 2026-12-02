"""Compact v3 progress; the evaluator owns every readiness decision."""
from collections import Counter


def summarize(directory, plan, run, evaluation, project=None):
    from .progress import _command
    items = []
    for task in plan.get('tasks', []):
        tid = task['id']
        result = evaluation.get('task_results', {}).get(tid, {})
        record = run.get('tasks', {}).get(tid, {})
        reviews = result.get('reviews', {})
        checks = record.get('checks', [])
        current = [c for c in checks if c.get('revision') == record.get('candidate_revision')]
        passed = sum(c.get('exit_code') == 0 and bool(c.get('evidence_manifest')) for c in current)
        blockers, waiting = result.get('blockers', []), result.get('waiting_for', [])
        action = ('Resolve: ' + '; '.join(blockers) if blockers else
                  'Wait for integration of ' + ', '.join(waiting) if waiting else
                  'Eligible for implementation.' if result.get('eligible') else
                  'Preserve integrated evidence.' if record.get('state') == 'integrated' else
                  'Continue verification and independent review.' if result.get('can_continue') else
                  'Resolve current gates before continuing.')
        items.append(dict(id=tid, objective=task.get('objective', ''), state=record.get('state', 'not started'),
            eligible=result.get('eligible', False), candidate_revision=record.get('candidate_revision'),
            integration_revision=record.get('integration_revision'), dependencies=task.get('dependencies', []),
            waiting_for=waiting, blockers=blockers, next_action=action,
            checks=dict(passed=passed, failed=len(current)-passed, unknown=0, current=current,
                        historical=[c for c in checks if c not in current], unbound=[]),
            reviews=dict(current=reviews.get('current', []), historical=reviews.get('historical', []), unbound=[],
                         missing_kinds=reviews.get('missing_kinds', []), verdicts_by_kind={k: [r.get('verdict') for r in reviews.get('current', []) if k in r.get('coverage', [])] for k in ('spec', 'quality', 'invariants')})))
    counts = Counter(i['state'] for i in items)
    phase = evaluation.get('phase', 'repair')
    if phase == 'complete':
        argv = []
    elif phase == 'authorization':
        argv = ['riff', 'execute', directory.name]
    elif phase == 'planning':
        argv = ['riff', 'plan', '--task', directory.name]
    else:
        argv = ['riff', 'resume', directory.name]
    if argv and project is not None:
        argv += ['--project', str(project)]
    focus = next((i for i in items if i['eligible']), next((i for i in items if i['state'] in ('running', 'review')), None))
    plan_reviews = evaluation.get('plan_review', {})
    current = plan_reviews.get('current', [])
    result = dict(task=directory.name, title=plan.get('title', directory.name), schema_version=3,
        plan_status=plan.get('status'), plan_revision=plan.get('revision'), source_revision=plan.get('source_revision'),
        route=plan.get('route'), execution_status=run.get('status', 'not started'), authorized=run.get('authorized') is True,
        phase=phase, stages=evaluation.get('stages', {}), blockers=evaluation.get('global_errors', []),
        recorded_next_action=plan.get('next_action'), parent=plan.get('parent'),
        external_prerequisites=plan.get('prerequisites', []), tasks=items,
        progress=dict({k: counts.get(k, 0) for k in ('integrated', 'running', 'review', 'blocked', 'pending', 'not started')}, total=len(items)),
        reviews=dict(plan=dict(current=current, historical=plan_reviews.get('historical', []), unbound=[],
                              verdicts=dict(Counter(r.get('verdict') for r in current)))),
        next_action=evaluation.get('next_action'), next_command=_command(argv), next_command_argv=argv,
        current_work=dict(task=focus['id'], next_action=focus['next_action']) if focus else None,
        records_directory=str(directory))
    result['evaluation'] = {k: v for k, v in evaluation.items() if k not in ('observed_manifest', 'accepted_manifest', 'progress')}
    return result
