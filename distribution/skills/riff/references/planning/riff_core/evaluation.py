"""Authoritative schema-3 readiness. Evidence is checked, never manufactured.

Legacy validation is intentionally separate. A partial run is useful: local
blockers never become global errors merely because another task can proceed.
"""
import copy
import hashlib
import os
from pathlib import Path, PurePosixPath

from . import records

STAGES = ('plan', 'implementation', 'integration', 'activation')
STATES = {'pending', 'running', 'review', 'blocked', 'integrated'}
COVERAGE = {'plan', 'spec', 'quality', 'invariants', 'integration', 'applicability'}
REJECTED = {'fail', 'changes_required', 'changes_requested', 'changes-required', 'reject', 'revoked'}
IGNORED = {'.git', '__pycache__', 'node_modules', '.venv', 'bin', 'obj', 'build', 'dist'}


def scope_paths(values):
    if not isinstance(values, list) or not values or len(values) != len(set(values)):
        raise ValueError('Paths must be a nonempty unique array of literal relative prefixes')
    for value in values:
        if not isinstance(value, str) or not value or '\\' in value or ':' in value or any(c in value for c in '*?['):
            raise ValueError('Use literal relative path prefixes')
        if value != '.' and (PurePosixPath(value).is_absolute() or any(p in ('', '.', '..') for p in value.split('/'))):
            raise ValueError('Unsafe scope path: ' + value)
    return values


def matches(name, paths):
    return any(p == '.' or name == p or name.startswith(p + '/') for p in paths)


def descendants(plan, seeds):
    affected = set(seeds)
    while True:
        more = {t['id'] for t in plan['tasks'] if affected.intersection(t.get('dependencies', []))}
        if more <= affected:
            return affected
        affected |= more


def inventory(plan, context):
    """Re-discover scoped files, including additions; never read mutable task state."""
    root, task_dir = Path(context['project']).resolve(), Path(context['task_dir']).resolve()
    names = set(plan.get('source_manifest', {}))
    for task in plan.get('tasks', []):
        for prefix in task.get('read_paths', []) + task.get('write_paths', []):
            scope_paths([prefix])
            path = root if prefix == '.' else records.relative_file(root, prefix)
            if not path.is_dir():
                if not path.resolve().is_relative_to(task_dir):
                    names.add(prefix)
                continue
            for folder, directories, files in os.walk(path, followlinks=False):
                parent = Path(folder)
                kept = []
                for name in directories:
                    item = parent / name
                    if name in IGNORED or item.resolve().is_relative_to(task_dir):
                        continue
                    if item.is_symlink():
                        raise ValueError('Symlink in source inventory: ' + item.relative_to(root).as_posix())
                    kept.append(name)
                directories[:] = kept
                for name in files:
                    item = parent / name
                    if item.resolve().is_relative_to(task_dir) or item == task_dir.parent / 'project.md' or item.suffix in ('.pyc','.pyo'):
                        continue
                    # Legitimate source named project.md/handoff.md or in a
                    # conversations directory is not task-local mutable context.
                    names.add(item.relative_to(root).as_posix())
    result = {}
    for name in sorted(names):
        path = records.relative_file(root, name)
        if path.exists() and not path.is_file():
            raise ValueError('Source inventory entry is not a file: ' + name)
        result[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
    return result


def task_manifest(plan, manifest, tid):
    tasks = plan.get('tasks', [])
    task = next(t for t in tasks if t['id'] == tid)
    own = task.get('read_paths', []) + task.get('write_paths', [])
    mapped = [p for t in tasks for p in t.get('read_paths', []) + t.get('write_paths', [])]
    # Unmapped evidence is shared, never silently ignored.
    return {name: value for name, value in manifest.items() if matches(name, own) or not matches(name, mapped)}


def task_contract(plan, tid):
    """Bind execution evidence to behavior, not merely unchanged source bytes."""
    task = next(t for t in plan['tasks'] if t['id'] == tid)
    reqs = set(task.get('requirements', []))
    return records.digest(dict(task=task, route=plan.get('route'), scope=plan.get('scope'),
        authored_digest=plan.get('authored_digest'), behavior=plan.get('behavior_config'),
        requirements=[r for r in plan.get('requirement_details', []) if r['id'] in reqs],
        checks=[c for c in plan.get('acceptance_checks', []) if reqs.intersection(c.get('requirements', []))],
        decisions=[d for d in plan.get('decisions', []) if not d.get('requirements') or reqs.intersection(d['requirements'])],
        prerequisites=[p for p in plan.get('prerequisites', []) if p['task_ids'] == ['*'] or tid in p['task_ids']]))


def carried_contract(plan, run, observed, tid, record, context):
    from .reconciliation import assessed_contract
    for entry in run.get('contract_applicability', []):
        before, after = entry.get('before', {}), entry.get('after_manifest', {})
        if not before.get('plan') or tid not in {t['id'] for t in before['plan'].get('tasks', [])}:
            continue
        affected, valid = assessed_contract(plan, run, before, after, context)
        if (valid and tid not in affected and record.get('contract_digest') == task_contract(before['plan'], tid) and
                task_manifest(plan, after, tid) == task_manifest(plan, observed, tid)):
            return record['contract_digest']
    return task_contract(plan, tid)


def revision(manifest):
    return 'sha256:' + records.digest(manifest)


def evidence_errors(item, context):
    value = item.get('evidence')
    paths = [value] if isinstance(value, str) else value
    if not isinstance(paths, list) or not paths or any(not isinstance(p, str) or not p for p in paths):
        return ['Missing evidence file references']
    if len(paths) != len(set(paths)):
        return ['Duplicate evidence references']
    manifest = item.get('evidence_manifest')
    if not isinstance(manifest, dict) or set(manifest) != set(paths):
        return ['Evidence fingerprints missing or incomplete']
    if not context:
        return ['Live evidence inputs unavailable']
    errors = []
    for name in paths:
        try:
            path = records.relative_file(context['task_dir'], name)
            if not path.is_file() or not path.stat().st_size or hashlib.sha256(path.read_bytes()).hexdigest() != manifest[name]:
                errors.append('Evidence changed or unavailable: ' + name)
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
    return errors


def review_structure(reviews):
    errors, ids = [], set()
    if not isinstance(reviews, list):
        return ['Reviews must be an array']
    for review in reviews:
        if not isinstance(review, dict):
            errors.append('Review must be an object')
            continue
        rid = review.get('id')
        if not isinstance(rid, str) or not records.ID.fullmatch(rid) or rid in ids:
            errors.append('Review needs a unique stable id')
        ids.add(rid)
        coverage = review.get('coverage')
        if not isinstance(coverage, list) or not coverage or any(k not in COVERAGE for k in coverage) or len(coverage) != len(set(coverage)):
            errors.append('Review needs explicit unique coverage')
        if review.get('verdict') not in REJECTED | {'pass'}:
            errors.append('Invalid review verdict')
        for key in ('supersedes', 'resolved_findings'):
            values = review.get(key, [])
            if not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values) or len(values) != len(set(values)):
                errors.append('Invalid review ' + key)
        findings = review.get('findings', [])
        if not isinstance(findings, list):
            errors.append('Findings must be an array')
            continue
        for finding in findings:
            if not isinstance(finding, dict) or not all(isinstance(finding.get(k), str) and finding[k].strip() for k in ('id', 'severity', 'evidence', 'consequence', 'resolution_check')):
                errors.append('Finding needs id, severity, evidence, consequence and resolution_check')
    return errors


def review_state(reviews, subject, required, author, independent, context, binding=None):
    """Only a current, evidenced pass may close findings or supersede rejection."""
    errors = review_structure(reviews)
    if errors:
        return dict(errors=errors, current=[], historical=[], open_findings=[], passed_kinds=[], missing_kinds=list(required))
    def current(r):
        return r.get('revision') == subject and all(r.get(k) == v for k, v in (binding or {}).items())
    def valid(r):
        return (current(r) and r.get('verdict') == 'pass' and r.get('reviewer') and
                not records.simulated(r) and not evidence_errors(r, context) and
                (not independent or (isinstance(author, str) and bool(author.strip()) and
                                     r.get('independent') is True and r['reviewer'] != author)))
    passing = [r for r in reviews if valid(r)]
    by_id = {r['id']: r for r in reviews}
    resolved, superseded = set(), set()
    for r in passing:
        for previous in r.get('supersedes', []):
            old = by_id.get(previous)
            if not old or old is r or not set(old['coverage']) <= set(r['coverage']):
                errors.append('Invalid review supersession: ' + previous)
                continue
            needed = {f['id'] for f in old.get('findings', []) if f.get('blocking', True)}
            if not needed <= set(r.get('resolved_findings', [])):
                errors.append('Supersession leaves unresolved findings: ' + previous)
                continue
            superseded.add(previous)
            resolved |= needed
    opened = {}
    rounds = {}
    for r in reviews:
        for f in r.get('findings', []):
            if f.get('blocking', True) and f['id'] not in resolved:
                opened[f['id']] = f
                if r.get('verdict') in REJECTED:
                    rounds.setdefault(f['id'], set()).add(r['id'])
    active = [r for r in reviews if current(r) and r['id'] not in superseded]
    rejected = [r for r in active if r.get('verdict') in REJECTED]
    passed = [kind for kind in required if any(kind in r['coverage'] for r in passing if r['id'] not in superseded)]
    if rejected:
        errors.append('Current review rejected or revoked: ' + ', '.join(r['id'] for r in rejected))
    if opened:
        errors.append('Unresolved findings: ' + ', '.join(sorted(opened)))
    missing = [k for k in required if k not in passed]
    if missing:
        errors.append('Missing current qualifying review: ' + ', '.join(missing))
    escalations = [dict(finding=fid, rounds=len(ids), evidence=opened[fid]['evidence'],
                        resolution_check=opened[fid]['resolution_check']) for fid, ids in rounds.items() if len(ids) >= 2]
    return dict(errors=errors, current=active, historical=[r for r in reviews if r not in active],
                open_findings=list(opened.values()), passed_kinds=passed, missing_kinds=missing, escalations=escalations)


def structure_errors(plan):
    if not isinstance(plan, dict) or type(plan.get('schema_version')) is not int or plan['schema_version'] != 3:
        return ['Unsupported schema_version']
    legacy = dict(plan, schema_version=2, status='DRAFT')
    errors = records._validate(legacy)
    tasks = {t['id']: t for t in plan.get('tasks', []) if isinstance(t, dict) and isinstance(t.get('id'), str)}
    # Reuse structured requirement/acceptance checks, without legacy review gates.
    if plan.get('status') == 'READY' and not errors:
        if not isinstance(plan.get('author'), str) or not plan['author'].strip():
            errors.append('Ready v3 plan needs its actual author identity')
        records._validate_v2(dict(plan, schema_version=2), tasks, plan.get('requirements', []), errors)
        if not tasks or not plan.get('requirements'):
            errors.append('Ready plan needs requirements and tasks')
        covered = {r for t in tasks.values() for r in t.get('requirements', [])}
        if set(plan.get('requirements', [])) - covered:
            errors.append('Uncovered requirements')
        for tid, task in tasks.items():
            for field in ('objective', 'inputs', 'scope', 'outputs', 'owner', 'capability', 'reviewer', 'verification'):
                if not task.get(field):
                    errors.append(tid + ': missing ' + field)
            if task.get('capability') not in ('fast', 'coding', 'deep_reasoning'):
                errors.append(tid + ': invalid capability')
    for tid, task in tasks.items():
        for key in ('read_paths', 'write_paths'):
            try:
                if plan.get('status') == 'READY' or key in task:
                    scope_paths(task.get(key))
            except (ValueError, TypeError) as exc:
                errors.append(tid + '.' + key + ': ' + str(exc))
    prerequisites = records._objects(plan.get('prerequisites', []), 'prerequisites', errors)
    for pid, item in prerequisites.items():
        if item.get('kind') not in ('decision', 'external', 'verification'):
            errors.append(pid + ': invalid prerequisite kind')
        if item.get('stage') not in STAGES[1:]:
            errors.append(pid + ': invalid prerequisite stage')
        targets = records._strings(item.get('task_ids', []), pid + '.task_ids', errors)
        if not targets or (targets != ['*'] and set(targets) - set(tasks)):
            errors.append(pid + ': unknown or missing task scope')
        for key in ('owner', 'condition', 'resolution_check'):
            if not isinstance(item.get(key), str) or not item[key].strip():
                errors.append(pid + ': missing ' + key)
    errors.extend(review_structure(plan.get('reviews', [])))
    return list(dict.fromkeys(errors))


def prerequisite_errors(plan, run, manifest, context):
    result = {stage: {t['id']: [] for t in plan['tasks']} for stage in STAGES[1:]}
    resolutions = (run or {}).get('prerequisite_resolutions', {})
    for item in plan.get('prerequisites', []):
        resolved = resolutions.get(item['id'], {})
        targets = list(result['implementation']) if item['task_ids'] == ['*'] else item['task_ids']
        inputs = manifest if item['task_ids'] == ['*'] else {
            k: v for tid in targets for k, v in task_manifest(plan, manifest, tid).items()}
        valid = (resolved.get('prerequisite_digest') == records.digest(item) and
                 resolved.get('source_snapshot') == records.digest(inputs) and resolved.get('resolver') and
                 not records.simulated(resolved) and not evidence_errors(resolved, context))
        if not valid:
            for stage in STAGES[STAGES.index(item['stage']):]:
                for tid in targets:
                    result[stage][tid].append(item['id'] + ': ' + item['condition'])
    return result


def _summary(values, complete=False):
    if complete and values:
        return 'complete'
    return 'ready' if values and all(values) else 'partial' if any(values) else 'blocked'


def bundle_errors(plan, bundle, subject, author, required, context, manifest=None, contract=None):
    errors = []
    if not subject or records.simulated(bundle):
        errors.append('Missing real candidate revision')
    checks = bundle.get('checks', [])
    if not checks:
        errors.append('Missing current checks')
    attempt_ids = [c.get('id') for c in checks]
    if any(not isinstance(i, str) or not records.ID.fullmatch(i) for i in attempt_ids) or len(attempt_ids) != len(set(attempt_ids)):
        errors.append('Current checks need unique stable attempt ids')
    for check in checks:
        if (check.get('revision') != subject or type(check.get('exit_code')) is not int or
                check['exit_code'] != 0 or not check.get('command') or records.simulated(check)):
            errors.append('Failed, incomplete or stale check')
        errors.extend(evidence_errors(check, context))
        if not contract or check.get('contract_digest') != contract:
            errors.append('Check belongs to a different or unknown behavior contract')
    obligations = set(plan.get('behavior_config', {}).get('required_checks', []))
    covered = {o for c in checks for o in c.get('obligations', [])}
    if obligations - covered:
        errors.append('Required check obligations missing: ' + ', '.join(sorted(obligations - covered)))
    state = review_state(bundle.get('reviews', []), subject, required, author,
                         plan.get('route') != 'small', context, {'contract_digest': contract})
    errors.extend(state['errors'])
    if manifest is not None and (bundle.get('candidate_manifest') != manifest or subject != revision(manifest)):
        errors.append('Candidate inputs changed or fingerprints missing')
    if not contract or bundle.get('contract_digest') != contract:
        errors.append('Candidate behavior contract changed or binding missing')
    if bundle.get('blockers'):
        errors.append('Candidate has unresolved blockers')
    return list(dict.fromkeys(errors)), state


def evaluate(plan, run=None, context=None):
    """Pure projection; every v3 surface consumes this result."""
    try:
        return _evaluate(plan, run, context)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, StopIteration) as exc:
        return _empty(['Invalid workflow inputs: ' + str(exc)])


def _empty(errors):
    return dict(plan_errors=errors, global_errors=errors, task_results={}, eligible_tasks=[],
                stages={s: 'unknown' for s in STAGES}, recorded_status='unknown', evaluated_status='BLOCKED',
                checks=dict(structure='fail', review='unknown', freshness='unknown', execution='unknown', readiness='fail'),
                issues=[dict(category='structure', state='fail', message=e, remedy='Repair the referenced workflow input.') for e in errors],
                next_action='Repair invalid workflow inputs before continuing.', phase='repair', escalations=[], source_changes=[])


def _evaluate(plan, run, context):
    structural = structure_errors(plan)
    if structural:
        return _empty(structural)
    plan_errors = []
    if plan.get('status') != 'READY':
        plan_errors.append('Plan is not READY')
    if plan.get('unresolved_questions') or plan.get('blockers'):
        plan_errors.append('Unresolved global design blockers or questions')
    if not plan.get('source_revision'):
        plan_errors.append('Missing source baseline')
    if records.simulated(plan):
        plan_errors.append('Simulated evidence cannot qualify a plan')
    observed, changes = {}, []
    if not context:
        plan_errors.append('Live review inputs unavailable')
    else:
        observed = inventory(plan, context)
        # Source is evaluated below against baseline, candidates and applicability.
        live = dict(context, source_manifest=observed)
        plan_errors.extend(records.live_errors(plan, live))
    binding = dict(source_revision=plan.get('source_revision'), plan_digest=records.plan_digest(plan),
                   authored_digest=plan.get('authored_digest'), config_digest=plan.get('config_digest'))
    history = [r for r in plan.get('review_history', []) if isinstance(r, dict) and 'id' in r and 'coverage' in r]
    plan_review = review_state(history + plan.get('reviews', []), plan.get('revision'),
                              ['plan'] + (['invariants'] if plan.get('route') == 'critical' else []),
                              plan.get('author'), plan.get('route') != 'small', context, binding)
    plan_errors.extend(plan_review['errors'])
    baseline = plan.get('source_manifest', {})
    if not baseline:
        plan_errors.append('Source freshness unknown: source_manifest missing or empty')
    global_errors = list(plan_errors)
    tasks = {t['id']: t for t in plan['tasks']}
    run = run or {}
    records_by_task = run.get('tasks', {})
    if not isinstance(records_by_task, dict):
        return _empty(['Execution tasks must be an object'])
    required = ['spec', 'quality'] + (['invariants'] if plan.get('route') == 'critical' else [])
    if run.get('source_manifest'):
        proposed = run['source_manifest']
        review = run.get('source_manifest_review', {})
        head = run.get('head_revision')
        valid = (isinstance(proposed, dict) and set(baseline) <= set(proposed) and
                 review.get('manifest_digest') == records.digest(proposed) and review.get('revision') == head and
                 head == revision(proposed) and review.get('verdict') == 'pass' and review.get('reviewer') and
                 'integration' in review.get('coverage', []) and
                 not records.simulated(review) and not evidence_errors(review, context) and
                 (plan.get('route') == 'small' or (review.get('independent') is True and review['reviewer'] != run.get('integration_owner'))) and
                 any(r.get('state') == 'integrated' and r.get('integration_revision') == head and
                     any(raw.get('id') == review.get('review_id') and raw.get('verdict') == 'pass' and
                         raw.get('integration_revision') == head and raw.get('manifest_digest') == records.digest(proposed) and
                         raw.get('reviewer') == review.get('reviewer') and 'integration' in raw.get('coverage', []) and
                         raw.get('evidence_manifest') == review.get('evidence_manifest') for raw in r.get('reviews', [])) and
                     not bundle_errors(plan, r, r.get('candidate_revision'), r.get('agent'), required, context,
                                       task_manifest(plan, proposed, tid), r.get('contract_digest'))[0] for tid, r in records_by_task.items() if tid in tasks))
        if valid:
            baseline = proposed
        else:
            global_errors.append('Execution manifest lacks qualifying current integration evidence')
    changes = [n for n in sorted(set(baseline) | set(observed)) if n not in baseline or n not in observed or baseline[n] != observed[n]]
    drift_blocks = set()
    expected = set()
    for tid, record in records_by_task.items():
        if tid in tasks and record.get('state') in ('running', 'review'):
            candidate = task_manifest(plan, observed, tid)
            if record.get('candidate_manifest') == candidate and record.get('candidate_revision') == revision(candidate):
                expected |= {n for n in changes if matches(n, tasks[tid].get('write_paths', []))}
    unexpected = sorted(set(changes) - expected)
    if unexpected:
        from .reconciliation import assessed_impact
        affected, valid = assessed_impact(plan, run, baseline, observed, unexpected, context)
        drift_blocks |= affected if valid else set(tasks)
        if not valid:
            plan_errors.append('Unassessed source drift; reconcile source changes')
            global_errors.append('Unassessed source drift; reconcile source changes')
    # An owned in-progress candidate cannot authorize dependents to consume it.
    for tid, task in tasks.items():
        if any(matches(n, task.get('read_paths', []) + task.get('write_paths', [])) for n in expected):
            if not (records_by_task.get(tid, {}).get('state') in ('running', 'review') and
                    all(not matches(n, task.get('read_paths', []) + task.get('write_paths', [])) or matches(n, task.get('write_paths', [])) for n in expected)):
                drift_blocks.add(tid)
    prerequisites = prerequisite_errors(plan, run, observed, context)
    authorized = run.get('authorized') is True
    intent = run.get('intent', {})
    intent_ok = (intent.get('requested_action') in ('execute', 'plan', 'replan') and intent.get('request_id') and
                 isinstance(intent.get('authorized_task_ids'), list) and intent.get('authorization_reference') and
                 intent.get('phase') in ('plan', 'replan', 'implementation', 'review', 'integration', 'complete') and
                 intent.get('continuation_target') in ('execute', 'stop') and
                 (intent.get('requested_action') == 'execute' or intent.get('continuation_target') == 'stop'))
    if run:
        if not isinstance(run.get('integration_owner'), str) or not run['integration_owner'].strip():
            global_errors.append('Execution integration owner missing')
        if set(records_by_task) != set(tasks):
            global_errors.append('Execution task set differs from plan')
        if run.get('plan_revision') != plan.get('revision') or run.get('base_revision') != plan.get('source_revision'):
            global_errors.append('Execution does not match reviewed plan baseline')
        if run.get('status') not in ('running', 'blocked', 'complete'):
            global_errors.append('Invalid execution status')
        if run.get('status') == 'blocked':
            global_errors.append('Execution is blocked; reconcile before continuing')
        if not authorized or not intent_ok:
            global_errors.append('Execution authorization and intent evidence missing')
        if run.get('blockers'):
            global_errors.append('Execution has unresolved global blockers')
    else:
        global_errors.append('Execution authorization and intent evidence missing')
    results, eligible, escalations = {}, [], list(plan_review.get('escalations', []))
    for tid, task in tasks.items():
        record = records_by_task.get(tid, {})
        state = record.get('state', 'pending')
        blockers = list(prerequisites['implementation'][tid])
        if state not in STATES:
            blockers.append('Invalid task state')
        if state == 'blocked':
            blockers.append(record.get('reason') or 'Task is blocked without resolution evidence')
        blockers.extend(str(b) for b in record.get('blockers', []))
        if authorized and tid not in intent.get('authorized_task_ids', []):
            prior = record.get('authorization', {})
            history = run.get('intent_history', [])
            retained_authority = (state == 'integrated' and prior.get('contract_digest') == record.get('contract_digest') and
                any(old.get('requested_action') == 'execute' and old.get('request_id') == prior.get('request_id') and
                    old.get('authorization_reference') == prior.get('authorization_reference') and
                    bool(prior.get('authorization_reference')) and tid in old.get('authorized_task_ids', []) for old in history))
            if not retained_authority:
                blockers.append('Task is outside recorded authorized scope')
        if tid in drift_blocks:
            blockers.append('Affected source drift requires verification and review')
        if state in ('running', 'review', 'integrated') and not record.get('agent'):
            blockers.append('Task agent missing')
        review = review_state(record.get('reviews', []), record.get('candidate_revision'), required,
                              record.get('agent'), plan.get('route') != 'small', context)
        escalations.extend(dict(e, task_id=tid) for e in review.get('escalations', []))
        integration = list(prerequisites['integration'][tid])
        checks, review = bundle_errors(plan, record, record.get('candidate_revision'), record.get('agent'), required,
                                        context, task_manifest(plan, observed, tid), carried_contract(plan, run, observed, tid, record, context))
        integration.extend(checks)
        integration.extend(blockers)
        if state == 'integrated' and (not record.get('integration_revision') or integration):
            blockers.append('Integrated task evidence is stale or incomplete')
        if review['open_findings']:
            integration.append('Resolve blocking review findings before integration')
        waiting = [d for d in task.get('dependencies', []) if records_by_task.get(d, {}).get('state') != 'integrated']
        results[tid] = dict(id=tid, state=state, blockers=list(dict.fromkeys(blockers)), waiting_for=waiting,
                            integration_errors=list(dict.fromkeys(integration)), reviews=review,
                            candidate_revision=record.get('candidate_revision'), integration_revision=record.get('integration_revision'))
    # Invalidated dependencies propagate even if their old recorded state is integrated.
    for tid in descendants(plan, {t for t, value in results.items() if value['blockers']}):
        if not results[tid]['blockers']:
            results[tid]['blockers'].append('Dependency has unresolved blockers')
        results[tid]['integration_errors'] += results[tid]['blockers']
    active_writes = [tasks[tid].get('write_paths', ['.']) for tid, r in records_by_task.items() if tid in tasks and r.get('state') in ('running', 'review')]
    for tid, value in results.items():
        overlaps = any(any(matches(a, other) or matches(b, [a]) for a in tasks[tid]['write_paths'] for b in other) for other in active_writes)
        if value['state'] == 'pending' and run.get('status') == 'running' and not value['blockers'] and not value['waiting_for'] and not global_errors and not overlaps:
            eligible.append(tid)
        value['eligible'] = tid in eligible
        value['can_continue'] = run.get('status') == 'running' and not global_errors and not value['blockers'] and not value['waiting_for']
        value['can_integrate'] = value['can_continue'] and not value['integration_errors']
    final_errors = []
    if not results or any(v['state'] != 'integrated' or v['integration_errors'] or v['waiting_for'] for v in results.values()):
        final_errors.append('Unfinished or unverified implementation tasks')
    final = run.get('final', {})
    final_errors.extend(bundle_errors(plan, final, run.get('head_revision'), run.get('integration_owner'), ['integration'], context, observed, records.plan_digest(plan))[0])
    if plan.get('route') != 'small':
        implementers = {r.get('agent') for r in records_by_task.values()}
        if any(r.get('reviewer') in implementers for r in final.get('reviews', []) if r.get('revision') == run.get('head_revision')):
            final_errors.append('Final integration reviewer must be independent of implementers')
    if set(plan.get('requirements', [])) - set(final.get('requirements', [])):
        final_errors.append('Final requirement coverage incomplete')
    final_errors.extend(global_errors)
    if run.get('status') == 'complete' and final_errors:
        global_errors.append('Execution marked complete without current final integration evidence')
        final_errors.append(global_errors[-1])
    activation_errors = final_errors + [e for values in prerequisites['activation'].values() for e in values]
    stages = dict(plan='ready' if not plan_errors else 'blocked',
                  implementation=_summary([v['can_continue'] for v in results.values()], complete=not final_errors),
                  integration='complete' if not final_errors else 'partial' if any(v['can_integrate'] for v in results.values()) else 'blocked',
                  activation='ready' if not activation_errors else 'blocked')
    phase, action = 'implementation', 'Continue eligible tasks: ' + ', '.join(eligible)
    if plan_errors:
        phase, action = 'planning', plan_errors[0]
    elif not authorized or not intent_ok:
        phase, action = 'authorization', 'Record actual execution authorization and intent before implementation.'
    elif global_errors:
        phase, action = 'reconciliation', global_errors[0]
    elif intent.get('continuation_target') == 'stop':
        phase, action = 'planning', 'Explicit plan/replan boundary reached; stop before implementation.'
        eligible = []
        for v in results.values():
            v.update(eligible=False, can_continue=False, can_integrate=False)
        stages['implementation'] = stages['integration'] = stages['activation'] = 'blocked'
    elif not final_errors:
        phase = 'complete'
        action = 'Local implementation complete.' + (' Activation blocked: ' + '; '.join(dict.fromkeys(activation_errors)) if activation_errors else ' Activation prerequisites satisfied; deployment still requires authority.')
    elif escalations:
        phase, action = 'escalation', 'Escalate repeated unresolved findings with evidence, disputed assumption, options and a bounded experiment: ' + ', '.join(e['finding'] for e in escalations)
    elif not eligible:
        focus = next((tid for tid, v in results.items() if v['state'] in ('running', 'review') and v['can_continue']), None)
        if focus:
            phase, action = 'review', focus + ': continue verification and current-candidate review.'
        elif all(v['state'] == 'integrated' for v in results.values()):
            phase, action = 'integration', 'Complete final combined-state verification and independent integration review.'
        else:
            phase, action = 'waiting', 'Resolve scoped blockers or dependency waits; preserve unaffected work.'
    issues = [dict(category='readiness', state='fail', message=e, remedy=action) for e in dict.fromkeys(global_errors)]
    for tid, value in results.items():
        issues.extend(dict(category='task', state='fail', message=tid + ': ' + e, remedy='Resolve only affected work with evidence.') for e in value['blockers'])
    issues.extend(dict(category='prerequisite', state='fail', message=e, remedy='Resolve before activation.') for e in dict.fromkeys(e for values in prerequisites['activation'].values() for e in values))
    return dict(plan_errors=list(dict.fromkeys(plan_errors)), global_errors=list(dict.fromkeys(global_errors)), task_results=results,
                eligible_tasks=eligible, stages=stages, final_errors=list(dict.fromkeys(final_errors)),
                activation_errors=list(dict.fromkeys(activation_errors)), prerequisite_errors=prerequisites,
                recorded_status=plan.get('status'), evaluated_status='READY' if not plan_errors else 'BLOCKED',
                checks=dict(structure='pass', review='fail' if plan_review['errors'] else 'pass',
                            freshness='fail' if any('drift' in e or 'changed' in e for e in plan_errors) else 'unknown' if not context else 'pass',
                            execution='fail' if global_errors else 'pass', readiness='pass' if not plan_errors else 'fail'),
                issues=issues, next_action=action, phase=phase, escalations=escalations, source_changes=changes,
                source_snapshot=records.digest(observed), observed_manifest=observed, accepted_manifest=baseline,
                expected_candidate_files=sorted(expected), unexpected_source_changes=unexpected, plan_review=plan_review)


def check_errors(report, stage='plan', task_ids=None):
    if stage not in STAGES:
        raise ValueError('Unknown check stage')
    task_ids = task_ids or []
    if len(task_ids) != len(set(task_ids)) or set(task_ids) - set(report['task_results']):
        raise ValueError('Unknown or duplicate task id')
    if stage == 'plan':
        if task_ids:
            raise ValueError('Plan checks apply to the whole reviewed contract')
        return report['plan_errors']
    if stage == 'activation':
        if task_ids:
            raise ValueError('Activation checks apply to the whole delivery')
        return report.get('activation_errors', report['global_errors'])
    if stage == 'implementation' and not task_ids:
        raise ValueError('Implementation checks require --task-id')
    if stage == 'integration' and not task_ids:
        return report.get('final_errors', report['global_errors'])
    errors = list(report['global_errors'])
    for tid in task_ids:
        task = report['task_results'][tid]
        errors.extend(tid + ': ' + e for e in task['blockers'])
        errors.extend(tid + ': waiting for ' + d for d in task['waiting_for'])
        if stage == 'integration':
            errors.extend(tid + ': ' + e for e in task['integration_errors'])
            if not task['can_integrate']:
                errors.append(tid + ': current action or evidence prevents integration')
        elif not task['can_continue']:
            errors.append(tid + ': action boundary prevents implementation')
    return list(dict.fromkeys(errors))
