# Scoped workflow v3

User-authorized implementation of the detailed proposal in the current chat,
2026-11-30. Route: critical, because readiness and evidence reuse control work
across downstream projects. Baseline: 4b9256bcf45022d53031b543a4b89ce1ea130d2a.
The checkout was clean. Wira and other target projects are read-only/out of scope.

## Contract

R1: Schema 3 separates reviewed planning, implementation, integration and
activation readiness. Typed prerequisites have id, kind, stage, task_ids, owner,
condition and resolution_check. Runtime resolutions bind the prerequisite digest,
source snapshot, resolver and evidence. Global unknown design remains blocking.

R2: One v3 evaluator supplies gates, routing, diagnostics, status and exports.
Task-local blockers and dependency waits cannot suppress unrelated eligible work;
unknown global inputs block conservatively. v1/v2 behavior remains unchanged.

R3: Recovery distinguishes substantive plan drift, review metadata, expected
candidate edits and unexplained source drift. Read/write scopes and dependency
closure propose impact, but preserving evidence for non-small work requires
independent applicability evidence. Unknown impact blocks broadly. Original
checks/reviews remain bound to their original candidates. No blind redispatch.

R4: Execution intent preserves action, scope, authorization reference, phase and
continuation target. Corrective replans return to authorized execution after
current gates pass. Explicit plan/replan stops at its boundary. Stable review and
finding IDs, supersession, coverage and persisted rounds bound repeated failures;
two failed rounds on the same issue require concrete escalation, not retries.

R5: Read-only context packets omit raw manifests/history but retain constraints,
requirements, acceptance, findings, prerequisites and raw evidence references.
Record helpers preview and apply fixed operations with source/config/plan/run
compare-and-swap. They calculate hashes but cannot invent evidence, authorization,
review independence or execute commands. Each event updates one record only.

R6: Explicit --to 3 migration preserves bytes, extensions, baseline and authority,
archives approval and leaves DRAFT. No implicit task upgrades. New-task default
switches only after qualification. Canonical and bundled references match.

R7: Keep independent plan/code/integration review and critical invariants. One
actual reviewer may explicitly cover several passes for one exact snapshot.
Preserve capability floors/budgets. No provider API, scheduler, storage rewrite or
model downgrade. Authoring ties architecture to requirements and defers optional
frameworks; guides and packets are selective rather than full history dumps.

R8: All five regression directories, parity, installs, archives and browser tests
pass (document platform limitations). Six paired scenarios, each repeated twice,
report actual observations and only available usage, with proxy metrics labeled.
No measured token savings without real counters. Stop every process we start.

## Delivery

T1 scoped readiness/evaluator/status/check/router; T2 recovery/candidates;
T3 continuation/review cycles; T4 context/record helpers; T5 migration/docs/install;
T6 qualification and final independent combined-tree review. One integration owner
(/root), sequential implementation in this checkout, one independent reviewer
(/root/workflow_reviewer). Each slice uses focused checks; final checks inspect
the exact candidate. Review evidence and command logs live beside this file;
mutable handoff/logs are excluded from reviewed source inventories.

## Acceptance scenarios

Activation-only prerequisite; task-local calculation decision; normal dependency
wait; metadata-only review change; rejected/revoked approval; in-progress owned
candidate; shared-contract drift; unknown impact; stale candidate evidence;
corrective versus explicit replan; persistent failed rounds; combined required
review coverage; stale writer/corrupt checkpoint; compact complete context;
non-mutating migration preview and exact backups; parity across all entrypoints.

## Independent review

Proposal review is pending in a separate session before source implementation.
Existing baseline targeted checks: 83 run, 82 passed, one Windows symlink skipped.
