"""Read-only scoped context. Raw evidence remains the source of verification."""
import json
from pathlib import Path

from . import config, records
from .evaluation import evaluate, matches, task_contract

OPERATIONS = ('plan', 'implement', 'review', 'integrate', 'resume')


def create(directory, project, operation, task_ids=None):
    if operation not in OPERATIONS:
        raise ValueError('Unknown context operation')
    directory, project = Path(directory).resolve(), Path(project).resolve()
    plan = records.load(directory / 'plan.json')
    if plan.get('schema_version') != 3:
        raise ValueError('Scoped context requires explicit migration to schema 3')
    run_path = directory / 'run.json'
    run = records.load(run_path) if run_path.exists() else None
    resolved = config.resolve(project, plan)
    ctx = dict(task_dir=directory, project=project, effective_behavior=resolved['behavior'])
    report = evaluate(plan, run, ctx)
    tasks = {t['id']: t for t in plan.get('tasks', [])}
    selected = task_ids or list(tasks)
    if len(selected) != len(set(selected)) or set(selected) - set(tasks):
        raise ValueError('Unknown or duplicate context task id')
    requirement_ids = {r for tid in selected for r in tasks[tid].get('requirements', [])}
    checks = [c for c in plan.get('acceptance_checks', []) if requirement_ids.intersection(c.get('requirements', []))]
    decisions = [d for d in plan.get('decisions', []) if not d.get('requirements') or requirement_ids.intersection(d['requirements'])]
    prerequisites = [p for p in plan.get('prerequisites', []) if p['task_ids'] == ['*'] or set(selected).intersection(p['task_ids'])]
    paths = [p for tid in selected for p in tasks[tid].get('read_paths', []) + tasks[tid].get('write_paths', [])]
    instructions = set()
    for name in ('AGENTS.md','CLAUDE.md','SKILL.md'):
        if (project/name).is_file():
            records.relative_file(project,name)
            instructions.add(name)
    for tid in selected:
        for prefix in tasks[tid].get('read_paths', []) + tasks[tid].get('write_paths', []):
            target = project if prefix == '.' else records.relative_file(project, prefix)
            current = target if target.is_dir() else target.parent
            if target.is_dir():
                for name in report.get('observed_manifest', {}):
                    if Path(name).name in ('AGENTS.md','CLAUDE.md','SKILL.md') and matches(name,[prefix]):
                        records.relative_file(project,name)
                        instructions.add(name)
            while current == project or current.is_relative_to(project):
                for name in ('AGENTS.md', 'CLAUDE.md', 'SKILL.md'):
                    file = current / name
                    if file.is_file():
                        instructions.add(file.relative_to(project).as_posix())
                if current == project:
                    break
                current = current.parent
    rules = project / '.cursor/rules'
    if rules.is_dir():
        instructions.update(p.relative_to(project).as_posix() for p in rules.rglob('*') if p.is_file())
    if (project / '.github/copilot-instructions.md').is_file():
        instructions.add('.github/copilot-instructions.md')
    current = []
    evidence_refs = set()
    for tid in selected:
        state = report.get('task_results', {}).get(tid, {})
        record = (run or {}).get('tasks', {}).get(tid, {})
        for item in record.get('checks', []) + record.get('reviews', []):
            refs = item.get('evidence', [])
            evidence_refs.update([refs] if isinstance(refs, str) else refs)
        current.append(dict(task=tasks[tid], state=state.get('state', 'pending'), blockers=state.get('blockers', []),
            contract_digest=task_contract(plan,tid),
            waiting_for=state.get('waiting_for', []), eligible=state.get('eligible', False),
            candidate_revision=record.get('candidate_revision'),
            findings=state.get('reviews', {}).get('open_findings', []),
            missing_review_coverage=state.get('reviews', {}).get('missing_kinds', []),
            checks=[{k: c.get(k) for k in ('revision', 'command', 'exit_code', 'obligations', 'evidence')}
                    for c in record.get('checks', []) if c.get('revision') == record.get('candidate_revision')]))
    for review in report.get('plan_review', {}).get('current', []):
        refs = review.get('evidence', [])
        evidence_refs.update([refs] if isinstance(refs, str) else refs)
    packet = dict(schema_version=1, operation=operation, task=directory.name,
        outcome=plan.get('outcome'), scope=plan.get('scope'), plan_revision=plan.get('revision'),
        route=plan.get('route'), stages=report['stages'], instruction_paths=sorted(instructions),
        constraints={k: resolved['behavior'][k] for k in ('architecture_constraints', 'domain_invariants', 'required_checks')},
        unresolved_questions=plan.get('unresolved_questions', []), global_errors=report['global_errors'],
        requirements=[r for r in plan.get('requirement_details', []) if r['id'] in requirement_ids],
        acceptance_checks=checks, decisions=decisions, prerequisites=prerequisites, tasks=current,
        prerequisite_resolutions={p['id']: (run or {}).get('prerequisite_resolutions', {}).get(p['id']) for p in prerequisites},
        plan_findings=report.get('plan_review', {}).get('open_findings', []), escalations=report.get('escalations', []),
        changed_source=[n for n in report.get('source_changes', []) if matches(n, paths)],
        bindings=dict(plan_digest=records.plan_digest(plan), authored_digest=plan.get('authored_digest'),
                      config_digest=plan.get('config_digest'), source_snapshot=report.get('source_snapshot'),
                      source_baseline=plan.get('source_revision')),
        raw_references=dict(plan='plan.json', run='run.json' if run else None,
                            authored_artifacts=plan.get('reviewed_artifacts', []), evidence_files=sorted(evidence_refs),
                            checkpoint='checkpoint.json' if (directory / 'checkpoint.json').exists() else None),
        next_action=report['next_action'], limitations='Inspect applicable instructions, raw source/diff and actual evidence. This packet neither approves work nor executes commands.')
    if operation == 'review':
        packet['review_instruction'] = 'Use a separate author-independent session. Inspect the relevant raw specification, diff and evidence; report explicit coverage and stable findings.'
    return packet


def render(packet):
    return json.dumps(packet, indent=2, ensure_ascii=False)
