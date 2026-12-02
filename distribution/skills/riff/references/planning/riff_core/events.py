"""Preview/apply a fixed set of single-record operations with live-input CAS.

These operations validate recorded claims, not their truth or host independence.
They never run a command, launch an agent, or mutate application source.
"""
import copy
import hashlib
from pathlib import Path

from . import config, records, storage
from .evaluation import (bundle_errors, evaluate, evidence_errors, inventory, matches,
                         revision, review_structure, structure_errors, task_manifest, task_contract)

OPERATIONS = {'bind_plan', 'initialize_run', 'record_check', 'record_review',
              'resolve_prerequisite', 'transition_task', 'accept_reconciliation'}


def _fields(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or set(required) - set(value):
        raise ValueError('Unexpected or missing event fields; allowed: ' + ', '.join(sorted(allowed)))


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(name + ' must be nonempty text')
    return value


def record_delta(before, after, path=''):
    """Exact JSON-pointer deltas without echoing unchanged sibling histories."""
    if before == after:
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        result = []
        for key in sorted(set(before) | set(after)):
            child = path + '/' + key.replace('~', '~0').replace('/', '~1')
            if key not in before:
                result.append(dict(op='add', path=child, after=after[key]))
            elif key not in after:
                result.append(dict(op='remove', path=child, before=before[key]))
            else:
                result.extend(record_delta(before[key], after[key], child))
        return result
    if isinstance(before, list) and isinstance(after, list):
        if len(before) == len(after):
            return [change for index, (old, new) in enumerate(zip(before, after))
                    for change in record_delta(old, new, path + '/' + str(index))]
        prefix = 0
        while prefix < min(len(before), len(after)) and before[prefix] == after[prefix]:
            prefix += 1
        suffix = 0
        while (suffix < min(len(before)-prefix, len(after)-prefix) and
               before[len(before)-1-suffix] == after[len(after)-1-suffix]):
            suffix += 1
        return ([dict(op='remove', path=path+'/'+str(index), before=before[index])
                 for index in range(len(before)-suffix-1, prefix-1, -1)] +
                [dict(op='add', path=path+'/'+str(index), after=after[index])
                 for index in range(prefix, len(after)-suffix)])
    return [dict(op='replace', path=path, before=before, after=after)]


def fingerprint_evidence(item, context):
    value = item.get('evidence')
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, list) or not names or any(not isinstance(n, str) or not n for n in names):
        raise ValueError('Actual evidence file references required')
    result = copy.deepcopy(item)
    result['evidence_manifest'] = {}
    for name in names:
        file = records.relative_file(context['task_dir'], name)
        if not file.is_file() or not file.stat().st_size:
            raise ValueError('Evidence file missing or empty: ' + name)
        result['evidence_manifest'][name] = hashlib.sha256(file.read_bytes()).hexdigest()
    errors = evidence_errors(result, context)
    if errors:
        raise ValueError('; '.join(errors))
    return result


def _candidate(plan, run, context, tid, observed):
    if tid not in run.get('tasks', {}) or run['tasks'][tid].get('state') not in ('running', 'review'):
        raise ValueError('Checks and reviews require an active owned task')
    record = run['tasks'][tid]
    manifest = task_manifest(plan, observed, tid)
    subject = revision(manifest)
    contract = task_contract(plan, tid)
    if record.get('candidate_revision') != subject or record.get('contract_digest') != contract:
        if record.get('checks'):
            record.setdefault('check_history', []).extend(record['checks'])
        record['checks'] = []
        # Keep old review subjects and findings; a new pass must resolve them.
    record.update(candidate_manifest=manifest, candidate_revision=subject, contract_digest=contract)
    if tid in run.get('intent', {}).get('authorized_task_ids', []):
        record['authorization'] = dict(request_id=run['intent']['request_id'],
            authorization_reference=run['intent']['authorization_reference'], contract_digest=contract)
    report = evaluate(plan, run, context)
    if report['global_errors'] or not report['task_results'][tid]['can_continue']:
        raise ValueError('Candidate adoption blocked: ' + '; '.join(report['global_errors'] + report['task_results'][tid]['blockers']))
    return record, subject


def _current_plan_review(plan, run, context):
    report = evaluate(plan, run or None, context)
    if report['plan_errors']:
        raise ValueError('Current plan review required: ' + '; '.join(report['plan_errors']))
    return report


def _review(plan, run, context, payload, observed):
    _fields(payload, {'target', 'task_id', 'review'}, {'target', 'review'})
    review = copy.deepcopy(payload['review'])
    _fields(review, {'id', 'revision', 'source_revision', 'plan_digest', 'authored_digest', 'config_digest',
        'coverage', 'reviewer', 'independent', 'verdict', 'evidence', 'findings', 'supersedes', 'resolved_findings',
        'manifest_digest', 'integration_revision', 'assessment_kind', 'before_manifest_digest', 'after_manifest_digest',
        'changed_files', 'affected_task_ids', 'rationale', 'before_plan_digest', 'before_authored_digest',
        'after_authored_digest', 'changed_contract_ids', 'contract_digest'},
        {'id', 'revision', 'coverage', 'reviewer', 'independent', 'verdict', 'evidence'})
    if records.simulated(review):
        raise ValueError('Simulated reviews cannot be recorded as evidence')
    _text(review['reviewer'], 'Actual reviewer identity')
    review = fingerprint_evidence(review, context)
    errors = review_structure([review])
    if errors:
        raise ValueError('; '.join(errors))
    target = payload['target']
    if target == 'plan':
        if payload.get('task_id'):
            raise ValueError('Plan review cannot target a task')
        expected = dict(revision=plan['revision'], source_revision=plan.get('source_revision'),
                        plan_digest=records.plan_digest(plan), authored_digest=plan.get('authored_digest'), config_digest=plan.get('config_digest'))
        if any(review.get(k) != v or v is None for k, v in expected.items()):
            raise ValueError('Reviewer did not inspect the current plan bindings')
        if observed != plan.get('source_manifest'):
            raise ValueError('Plan source changed after binding; freeze and review the actual candidate')
        if not plan.get('author') or (plan['route'] != 'small' and (review['independent'] is not True or review['reviewer'] == plan['author'])):
            raise ValueError('Plan review must be independent of the known author')
        plan.setdefault('reviews', []).append(review)
        trial = dict(plan, status='READY')
        result = evaluate(trial, run or None, context)
        plan['status'] = 'READY' if not result['plan_errors'] else 'DRAFT'
        return 'plan.json'
    if not run:
        raise ValueError('Initialize execution before recording execution reviews')
    if target == 'task':
        tid = payload.get('task_id')
        if tid not in run['tasks']:
            raise ValueError('Unknown review task')
        record, subject = _candidate(plan, run, context, tid, observed)
        if review['revision'] != subject:
            raise ValueError('Review belongs to a different candidate')
        if review.get('contract_digest') != task_contract(plan, tid):
            raise ValueError('Reviewer did not inspect the current behavior contract')
        if plan['route'] != 'small' and (review['independent'] is not True or review['reviewer'] == record.get('agent')):
            raise ValueError('Task review must be independent of its implementer')
        if 'integration' in review['coverage'] and (review.get('manifest_digest') != records.digest(observed) or review.get('integration_revision') != revision(observed)):
            raise ValueError('Integration coverage must explicitly bind the combined tree')
        record.setdefault('reviews', []).append(review)
    elif target == 'final':
        if review['revision'] != revision(observed) or run.get('head_revision') != revision(observed):
            raise ValueError('Final review must inspect the exact integrated tree')
        if review.get('contract_digest') != records.plan_digest(plan):
            raise ValueError('Final review must bind the current accepted plan')
        authors = {run.get('integration_owner')} | {r.get('agent') for r in run['tasks'].values()}
        if not run.get('integration_owner') or (plan['route'] != 'small' and (review['independent'] is not True or review['reviewer'] in authors)):
            raise ValueError('Final reviewer must be independent of integration owner and implementers')
        final = run.setdefault('final', {})
        final.update(candidate_manifest=observed, contract_digest=records.plan_digest(plan), requirements=list(plan['requirements']))
        final.setdefault('reviews', []).append(review)
    elif target == 'applicability':
        if review['revision'] != revision(observed) or review.get('after_manifest_digest') != records.digest(observed):
            raise ValueError('Applicability must bind the current observed tree')
        if 'applicability' not in review['coverage']:
            raise ValueError('Explicit applicability coverage required')
        run.setdefault('applicability_reviews', []).append(review)
        from .reconciliation import assessed_impact, assessed_contract
        if review.get('assessment_kind') == 'contract':
            from_checkpoint = context.get('checkpoint')
            if not from_checkpoint:
                raise ValueError('Contract applicability requires an actual recovery checkpoint')
            valid = assessed_contract(plan, run, from_checkpoint, observed, context)[1]
        else:
            result = evaluate(plan, run, context)
            valid = assessed_impact(plan, run, result['accepted_manifest'], observed, result['unexpected_source_changes'], context)[1]
        if review['verdict'] == 'pass' and not valid:
            raise ValueError('Applicability does not justify the proposed preserved scope')
    else:
        raise ValueError('Review target must be plan, task, final or applicability')
    return 'run.json'


def _transition(plan, run, context, payload, observed):
    _fields(payload, {'task_id', 'to', 'agent', 'evidence', 'resolution'}, {'task_id', 'to'})
    tid, target = payload['task_id'], payload['to']
    if tid == '*' and target == 'complete':
        report = evaluate(plan, run, context)
        if report.get('final_errors'):
            raise ValueError('; '.join(report['final_errors']))
        run['status'] = 'complete'
        run['intent']['phase'] = 'complete'
        return
    if tid not in run.get('tasks', {}):
        raise ValueError('Unknown transition task')
    record = run['tasks'][tid]
    current = record.get('state')
    allowed = {'pending': {'running'}, 'running': {'review', 'blocked'}, 'review': {'running', 'blocked', 'integrated'},
               'blocked': {'pending', 'review'}, 'integrated': set()}
    if target not in allowed.get(current, set()):
        raise ValueError('Invalid task transition: ' + str(current) + ' -> ' + str(target))
    report = evaluate(plan, run, context)
    if target == 'blocked':
        resolution = _text(payload.get('resolution'), 'Block reason')
        record.update(state='blocked', reason=resolution)
        return
    if current == 'blocked' or (record.get('reason') and payload.get('resolution')):
        proof = fingerprint_evidence(dict(evidence=payload.get('evidence')), context)
        _text(payload.get('resolution'), 'Workspace/agent/side-effect resolution')
        record.setdefault('resolution_history', []).append(dict(proof, reason=record.get('reason'), resolution=payload['resolution']))
        record.pop('reason', None)
        record['blockers'] = []
        record['state'] = 'pending' if target == 'pending' else 'review'
        if target in ('running', 'review'):
            manifest = task_manifest(plan, observed, tid)
            if record.get('contract_digest') != task_contract(plan,tid) or record.get('candidate_revision') != revision(manifest):
                record.setdefault('check_history', []).extend(record.get('checks', []))
                record['checks'] = []
            record.update(candidate_manifest=manifest, candidate_revision=revision(manifest), contract_digest=task_contract(plan, tid))
        report = evaluate(plan, run, context)
    if current == 'pending' and target == 'running':
        if tid not in report['eligible_tasks']:
            raise ValueError('Task is not eligible under current scoped gates')
        record.update(state='running', agent=_text(payload.get('agent'), 'Actual implementer identity'))
        manifest = task_manifest(plan, observed, tid)
        record.update(candidate_manifest=manifest, candidate_revision=revision(manifest), contract_digest=task_contract(plan, tid))
        record['authorization'] = dict(request_id=run['intent']['request_id'],
            authorization_reference=run['intent']['authorization_reference'],contract_digest=record['contract_digest'])
        return
    if target == 'integrated':
        if not report['task_results'][tid]['can_integrate']:
            raise ValueError('Integration blocked: ' + '; '.join(report['global_errors'] + report['task_results'][tid]['integration_errors']))
        head = revision(observed)
        reviews = report['task_results'][tid]['reviews']['current']
        review = next((r for r in reviews if r.get('verdict') == 'pass' and 'integration' in r['coverage'] and
                       r.get('integration_revision') == head and r.get('manifest_digest') == records.digest(observed)), None)
        if not review:
            raise ValueError('Source advancement requires explicit independent combined-tree coverage')
        record.update(state='integrated', integration_revision=head)
        run.update(head_revision=head, source_manifest=observed,
            source_manifest_review=dict(review_id=review['id'], revision=head, candidate_revision=record['candidate_revision'],
                manifest_digest=records.digest(observed), verdict='pass', reviewer=review['reviewer'], independent=review['independent'],
                evidence=review['evidence'], evidence_manifest=review['evidence_manifest'], coverage=review['coverage']))
        return
    if target in ('running', 'review', 'pending'):
        if report['global_errors'] or report['task_results'][tid]['blockers'] or report['task_results'][tid]['waiting_for']:
            raise ValueError('Task continuation is blocked by current gates')
        record['state'] = target


def _apply_event(plan, run, context, event, observed):
    operation, payload = event['operation'], event['payload']
    if operation == 'bind_plan':
        _fields(payload, {'author', 'manifest'}, {'author'})
        plan['author'] = _text(payload['author'], 'Actual planning author')
        if 'manifest' in payload:
            names = payload['manifest']
            if not isinstance(names, list) or not names or len(names) != len(set(names)):
                raise ValueError('Manifest must be a nonempty unique list')
            protected = {context['task_dir'] / n for n in ('plan.json', 'run.json', 'checkpoint.json')}
            for name in names:
                path = records.relative_file(context['project'], name)
                if path in protected:
                    raise ValueError('Cannot bind mutable plan/run/checkpoint to source')
            plan['source_manifest'] = {name: observed.get(name) if name in observed else
                hashlib.sha256(records.relative_file(context['project'], name).read_bytes()).hexdigest()
                if records.relative_file(context['project'], name).is_file() else None for name in names}
        plan['source_manifest'] = inventory(plan, context)
        plan['behavior_config'] = context['effective_behavior']
        resolved = config.resolve(context['project'], plan)
        plan['behavior_provenance'] = {k: resolved['provenance'][k] for k in resolved['behavior']}
        plan['config_digest'] = records.digest(plan['behavior_config'])
        plan['authored_digest'] = records.authored_digest(context['task_dir'], plan)
        if not plan.get('source_revision'):
            plan['source_revision'] = revision(plan['source_manifest'])
        plan.setdefault('review_history', []).extend(plan.get('reviews', []))
        plan['reviews'] = []
        plan['status'] = 'DRAFT'
        return 'plan.json'
    if operation == 'initialize_run':
        _fields(payload, {'authorization_reference', 'requested_action', 'authorized_task_ids', 'integration_owner', 'request_id'},
                {'authorization_reference', 'requested_action', 'authorized_task_ids', 'integration_owner', 'request_id'})
        _current_plan_review(plan, run or None, context)
        ids = payload['authorized_task_ids']
        if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)) or set(ids) - {t['id'] for t in plan['tasks']}:
            raise ValueError('Explicit authorized task scope required')
        action = payload['requested_action']
        if action not in ('execute', 'plan', 'replan'):
            raise ValueError('Invalid original requested action')
        for key in ('authorization_reference', 'integration_owner', 'request_id'):
            _text(payload[key], key)
        if run:
            if payload['request_id'] == run.get('intent', {}).get('request_id'):
                raise ValueError('A new explicit request needs a new request_id; never reset an existing run')
            if payload['integration_owner'] != run.get('integration_owner'):
                raise ValueError('Integration-owner handoff requires inspected recovery, not reinitialization')
            run.setdefault('intent_history', []).append(copy.deepcopy(run.get('intent', {})))
            run['intent'] = dict(request_id=payload['request_id'], requested_action=action, authorized_task_ids=ids,
                authorization_reference=payload['authorization_reference'], phase='implementation' if action == 'execute' else action,
                continuation_target='execute' if action == 'execute' else 'stop')
            run['authorized'] = action == 'execute'
            if action == 'execute' and not run.get('blockers') and run.get('plan_revision') == plan['revision'] and run.get('base_revision') == plan['source_revision']:
                run['status'] = 'running'
            return 'run.json'
        run.update(authorized=action == 'execute', status='running' if action == 'execute' else 'blocked',
            plan_revision=plan['revision'], base_revision=plan['source_revision'], integration_owner=payload['integration_owner'],
            blockers=[], tasks={t['id']: dict(state='pending', checks=[], reviews=[]) for t in plan['tasks']},
            intent=dict(request_id=payload['request_id'], requested_action=action, authorized_task_ids=ids,
                        authorization_reference=payload['authorization_reference'], phase='implementation' if action == 'execute' else action,
                        continuation_target='execute' if action == 'execute' else 'stop'))
        return 'run.json'
    if operation == 'record_review':
        return _review(plan, run, context, payload, observed)
    if not run:
        raise ValueError('Initialize execution first')
    if operation == 'record_check':
        _fields(payload, {'target', 'task_id', 'id', 'revision', 'command', 'exit_code', 'evidence', 'obligations', 'contract_digest', 'supersedes', 'resolution'},
                {'target', 'id', 'revision', 'command', 'exit_code', 'evidence', 'obligations', 'contract_digest'})
        command = payload['command']
        valid_command = ((isinstance(command, str) and bool(command.strip())) or
                         (isinstance(command, list) and bool(command) and all(isinstance(a, str) and a for a in command)))
        if type(payload['exit_code']) is not int or not valid_command:
            raise ValueError('Actual command and integer exit code required')
        if not isinstance(payload['id'], str) or not records.ID.fullmatch(payload['id']):
            raise ValueError('Check attempt needs a stable id')
        obligations = payload['obligations']
        if not isinstance(obligations, list) or any(not isinstance(o, str) or not o for o in obligations):
            raise ValueError('Check obligations must be explicit text IDs')
        if payload['target'] == 'task':
            record, subject = _candidate(plan, run, context, payload.get('task_id'), observed)
        elif payload['target'] == 'final':
            subject = revision(observed)
            if run.get('head_revision') != subject or any(r.get('state') != 'integrated' for r in run['tasks'].values()):
                raise ValueError('Final checks require the actual integrated tree')
            record = run.setdefault('final', {})
            record.update(candidate_manifest=observed, contract_digest=records.plan_digest(plan), requirements=list(plan['requirements']))
        else:
            raise ValueError('Check target must be task or final')
        if payload['revision'] != subject:
            raise ValueError('Check did not run on the current candidate')
        if payload['contract_digest'] != record['contract_digest']:
            raise ValueError('Check belongs to another behavior contract')
        attempts = record.get('checks', []) + record.get('check_history', [])
        if any(c.get('id') == payload['id'] for c in attempts):
            raise ValueError('Check attempt id already recorded')
        supersedes = payload.get('supersedes', [])
        if not isinstance(supersedes, list) or any(not isinstance(i, str) for i in supersedes) or len(supersedes) != len(set(supersedes)):
            raise ValueError('Check supersedes must be a unique array of attempt ids')
        prior = {c.get('id'): c for c in record.get('checks', [])}
        if supersedes:
            if payload['exit_code'] != 0:
                raise ValueError('Only a successful evidenced rerun can supersede an attempt')
            _text(payload.get('resolution'), 'Check failure/retry resolution')
            for identity in supersedes:
                old = prior.get(identity)
                if not old or any(old.get(k) != payload[k] for k in ('revision', 'contract_digest', 'command')) or set(old.get('obligations', [])) != set(obligations):
                    raise ValueError('Check supersession must match the same command, snapshot, contract and obligations')
        check = fingerprint_evidence({k: copy.deepcopy(payload[k]) for k in ('id', 'revision', 'command', 'exit_code', 'evidence', 'obligations', 'contract_digest')}, context)
        if supersedes:
            check.update(supersedes=supersedes, resolution=payload['resolution'])
            record.setdefault('check_history', []).extend(dict(prior[i], superseded_by=check['id'],
                resolution=payload['resolution'], resolution_evidence=check['evidence_manifest']) for i in supersedes)
            record['checks'] = [c for c in record.get('checks', []) if c.get('id') not in supersedes]
        record.setdefault('checks', []).append(check)
    elif operation == 'resolve_prerequisite':
        _fields(payload, {'id', 'prerequisite_digest', 'source_snapshot', 'resolver', 'evidence'},
                {'id', 'prerequisite_digest', 'source_snapshot', 'resolver', 'evidence'})
        item = next((p for p in plan['prerequisites'] if p['id'] == payload['id']), None)
        if not item or payload['prerequisite_digest'] != records.digest(item):
            raise ValueError('Prerequisite definition changed or id unknown')
        targets = [t['id'] for t in plan['tasks']] if item['task_ids'] == ['*'] else item['task_ids']
        inputs = observed if item['task_ids'] == ['*'] else {k: v for tid in targets for k, v in task_manifest(plan, observed, tid).items()}
        if payload['source_snapshot'] != records.digest(inputs):
            raise ValueError('Prerequisite resolution belongs to another source snapshot')
        _text(payload['resolver'], 'Resolver')
        run.setdefault('prerequisite_resolutions', {})[item['id']] = fingerprint_evidence(payload, context)
    elif operation == 'transition_task':
        _transition(plan, run, context, payload, observed)
    elif operation == 'accept_reconciliation':
        _fields(payload, {'checkpoint_digest', 'evidence', 'resolution'}, {'checkpoint_digest', 'evidence', 'resolution'})
        saved = context.get('checkpoint')
        if not saved or payload['checkpoint_digest'] != records.digest(saved):
            raise ValueError('Recovery checkpoint changed or unavailable')
        proof = fingerprint_evidence(dict(evidence=payload['evidence']), context)
        _text(payload['resolution'], 'Reconciliation inspection and side-effect resolution')
        _current_plan_review(plan, run, context)
        from .reconciliation import reconcile
        # Preserve the checkpoint's before contract/source while reconciling
        # actual current progress and newly recorded applicability assessments.
        basis = dict(saved, run=copy.deepcopy(run))
        proposal = reconcile(basis, plan, observed, context)
        if proposal['recovery']['removed_tasks'] or proposal['recovery']['added_tasks']:
            raise ValueError('Task-set changes require explicit scope reconciliation before acceptance')
        adopted = proposal['run']
        adopted.update(plan_revision=plan['revision'], base_revision=plan['source_revision'])
        adopted['blockers'] = [b for b in adopted.get('blockers', []) if b != 'Recovery reconciliation required; inspect proposal before resuming']
        adopted['status'] = 'running' if adopted.get('authorized') is True and not adopted['blockers'] else 'blocked'
        adopted.setdefault('reconciliation_history', []).append(dict(proof, resolution=payload['resolution'], recovery=proposal['recovery']))
        run.clear()
        run.update(adopted)
    else:
        raise ValueError('Unknown record operation')
    return 'run.json'


def process(directory, project, event, apply=False, proposal_digest=None):
    """No writes on preview; apply revalidates all source/config/evidence inputs."""
    _fields(event, {'schema_version', 'operation', 'payload'}, {'schema_version', 'operation', 'payload'})
    if type(event['schema_version']) is not int or event['schema_version'] != 1 or event['operation'] not in OPERATIONS:
        raise ValueError('Unsupported record event')
    directory, project = Path(directory).resolve(), Path(project).resolve()
    for name in ('plan.json', 'run.json', 'checkpoint.json'):
        records.relative_file(project, (directory / name).relative_to(project).as_posix())
    plan_path, run_path = directory / 'plan.json', directory / 'run.json'
    plan_bytes, run_bytes = plan_path.read_bytes(), run_path.read_bytes() if run_path.exists() else None
    plan, run = records.load(plan_path), records.load(run_path) if run_bytes is not None else {}
    if plan.get('schema_version') != 3:
        raise ValueError('Record helpers require explicit migration to schema 3')
    context = dict(task_dir=directory, project=project, effective_behavior=config.resolve(project, plan)['behavior'])
    checkpoint_path = directory / 'checkpoint.json'
    checkpoint_bytes = checkpoint_path.read_bytes() if checkpoint_path.exists() else None
    if checkpoint_bytes is not None:
        # Same checksum envelope and generation protocol as the existing utility.
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'recovery'))
        from state import load
        context['checkpoint'] = load(checkpoint_path)
    observed = inventory(plan, context)
    before_plan, before_run = copy.deepcopy(plan), copy.deepcopy(run)
    target_name = _apply_event(plan, run, context, event, observed)
    proposed = plan if target_name == 'plan.json' else run
    original = plan_bytes if target_name == 'plan.json' else run_bytes
    if target_name == 'plan.json':
        errors = structure_errors(plan)
        if errors:
            raise ValueError('; '.join(errors))
    if target_name == 'run.json':
        # Check newly recorded review IDs across each collection, not just the
        # incoming entry, so duplicate IDs cannot overwrite historical failures.
        collections = [run.get('applicability_reviews', []), run.get('final', {}).get('reviews', [])]
        collections += [r.get('reviews', []) for r in run.get('tasks', {}).values()]
        errors = [error for items in collections for error in review_structure(items)]
        if errors:
            raise ValueError('; '.join(errors))
    inputs = dict(plan_bytes=hashlib.sha256(plan_bytes).hexdigest(), run_bytes=hashlib.sha256(run_bytes).hexdigest() if run_bytes is not None else None,
                  checkpoint_bytes=hashlib.sha256(checkpoint_bytes).hexdigest() if checkpoint_bytes is not None else None,
                  behavior=context['effective_behavior'], source=observed, event=event, proposed=proposed,
                  authored=records.authored_digest(directory, before_plan))
    digest = records.digest(inputs)
    before = before_plan if target_name == 'plan.json' else before_run
    changed = record_delta(before, proposed)
    if apply:
        if not isinstance(proposal_digest, str) or proposal_digest != digest:
            raise ValueError('Stale or missing proposal digest; inspect a fresh preview, never silently retry')
        # Re-read the non-target input immediately before the single-file CAS.
        other = run_path if target_name == 'plan.json' else plan_path
        expected_other = run_bytes if target_name == 'plan.json' else plan_bytes
        if (other.read_bytes() if other.exists() else None) != expected_other:
            raise ValueError('Concurrent workflow input changed')
        if inventory(before_plan, context) != observed or config.resolve(project, before_plan)['behavior'] != context['effective_behavior']:
            raise ValueError('Source or configuration changed during record update')
        storage.atomic_json(directory / target_name, proposed, original)
    return dict(operation=event['operation'], target=target_name, applied=bool(apply), proposal_digest=digest,
                changes=changed, next_action='Checkpoint meaningful transitions using the observed generation.' if apply else 'Inspect the preview; apply only within existing authorization.')
