---
name: issues
description: Create, edit, or assign an Infiquetra GitHub issue. Select the issue type, prepare a draft from source material, check readiness, or send a covered issue to Team Mimir.
---

# Issues

Run the examples from the Mission Control package root with an authenticated
GitHub command-line client.

| Type | Use it for | Template labels |
|---|---|---|
| Capability | New end-to-end functionality | `capability`, `needs-plan` |
| Enhancement | Improvement to existing functionality | `enhancement`, `needs-plan` |
| Defect | Broken behavior with an actionable fix | `defect`, `needs-plan` |
| Exploration | A research question or investigation | `exploration`, `research` |
| Context update | Documentation or context library work | `context-update`, `documentation` |

Use the [5-type issue guide](references/issue-types.md) for borderline cases
and the [template reference](references/templates-reference.md) for required fields.
Actionable cards carry a complete implementation and verification contract.

```bash
python3 scripts/sdlc_manager.py flow discover-project --repo infiquetra-agent-plugins
python3 scripts/sdlc_manager.py config show
```

Use the repository mapping to find the project and the configuration output to
match its name or number to the project key. The delivery team and project
board are separate decisions. If team or project is ambiguous, ask.

## Verify against the real code before writing or editing

Never draft or edit an actionable issue from summaries, memory, or design docs alone.
Before writing or updating an issue, read the actual target repository files locally:

1. **Verify every named file, route, config key, and symbol** directly in the repo on the current default branch. Do not guess paths or assume endpoints exist.
2. **Check the real test runner and existing tests** for the area being changed (e.g., `unittest` vs `pytest`, existing assertions that will legitimately need updating when retiring behavior) so verification commands actually execute the new tests.
3. **Check adjacent runtime hooks and callers** (e.g., secondary webhooks, config fallbacks, or callers of changed routes) once up front so obvious misses do not leak into audit.
4. **Stay strictly within what the operator asked for.** Do not invent extra UI views, cross-system integrations, or speculative edge-case requirements the operator did not request.

## Keep the full requirement

Apply these four rules to every actionable issue before filing it.

1. **Origin traceability.** In Intent, write `Origin requirements:` with the
   source document at a commit and each requirement ID, and `Operator-approved deferrals:` with each
   cut ID and the operator's ruling, or `_none_`. Work with no upstream source
   writes `Origin requirements: _standalone_`.
2. **Cheapest-Defeat / Anti-Shortcut Bans.** For each acceptance criterion about
   a screen, an experience, or a live service, name the cheapest fake that would
   pass and ban it. Require a real-app run or a paired ablation, not unit tests
   alone.
3. **Zero "Known limit" custody cuts.** Never drop a requirement as a Known limit
   because parallel work owns the shared file. Order the work with a dependency
   or give the file to a final Combine unit.
4. **Frozen Base-Branch Judge.** The frozen base-branch copy of every rubric,
   verify skill, QA gate, and eval gate grades the change. List each one the
   issue changes under `### Files expected to change`. The receipt records
   `rubricFilesModified` truthfully, and the gate is
   `unauthorizedRubricFiles == []`.

See [the four rules in full](references/issue-workflow.md#anti-dilution-rules).

## Prepare and file an issue

`/issue` is the primary user-facing command in Claude. Use `issue prepare`
when asked to create an issue from source material or to preview the proposed
issue. "Create an issue from the brainstorm" searches saved brainstorms.
"Create a CAMPPS issue from this text" and "Create an Asgard issue from these
notes" name the team. Resolve the destination board from the repository.

```bash
python3 scripts/sdlc_manager.py issue prepare \
  --repo infiquetra-agent-plugins --type enhancement \
  --team asgard --project agent-platform --risk medium \
  --title "Record the reviewed change" --from docs/plans/example.md
python3 scripts/sdlc_manager.py issue create-prepared docs/sdlc-issue-drafts/<draft>.md
```

Review the local draft and its JSON sidecar with the operator. The sidecar
records `handoff_maturity` and the readiness outcome. Resolve blocking
findings before filing. Confirm the proposed GitHub changes, which can
include repairing prerequisites or opening a mapping pull request.
Status defaults to the entry option of the declared Stage. Never auto-move a
prepared issue to `Ready for Planning`.

An Objective is an `Objective` project-field option associated with a
scorecard. Add a native parent only for real work decomposition. See the
[prepared issue workflow](references/issue-workflow.md) for the full card
contract, source resolution, approval, advisory suggestions, and intent
envelopes. The interactive alternative for an issue without source material
is `issue create --repo <repo> --type <type>`.

## Check readiness and assign an issue

```bash
python3 scripts/sdlc_manager.py flow validate-card --repo <repo> --number <N>
python3 scripts/sdlc_manager.py flow assign-mimir --repo <repo> --number <N>
```

Assign to Team Mimir only on request. The assignment
helper verifies live repository coverage, permissions, issue state, and the
existing `intake:mimir` label before applying it.
Use [board operations](../board-ops/SKILL.md) to triage an existing issue.

## Audit readiness (any agent, any board status, whole goal up front)

Move an actionable card to `Ready for Planning` only when `issue audit-check`
says `valid`. After creating or editing an actionable issue headed to a goal,
offer the audit. Any agent (including the authoring or working session) may
audit an issue, regardless of its current board status. Formal Active Plan and
staffing-roster prerequisites are retired.

Before starting execution on any part of a goal, check the whole selected set of
goal issues up front with `issue audit-check --goal-readiness`. If 9 of 10 pass
and 1 is missing, changed, or not ready, resolve the 10th before starting the first:

```bash
python3 scripts/sdlc_manager.py issue audit-check --goal-readiness --issue <repo>#<N> <repo>#<M>
python3 scripts/sdlc_manager.py issue audit-check --issue <repo>#<N>
python3 scripts/sdlc_manager.py issue audit-run --issue <repo>#<N> <repo>#<M>
```

- **Cap at one audit and one follow-up.** The audit is an objective factual check: are required sections present, do the named files/routes/tests exist, how will the intended outcome be verified, and are there real contradictions or missing dependencies?
- **Filter findings ruthlessly before acting.** Fix genuine factual errors (wrong paths, missing live hooks, nonexistent endpoints) directly against the real code. Do not chase subjective opinions, hypothetical edge cases, or unrequested scope expansion — builders handle routine test and implementation details in code.
- **Leave a ready issue alone.** Any change to the title or text cancels the audit, so leave the notes of a `ready` audit to the builder.
- **Confirm fixes once, then stop.** A fix, or an answer from the operator, changes the text, so `audit-check` says `changed`. Run `audit-run` once more on the issues you changed. This follow-up checks only the stopping findings of the first audit and any new falsehood. If it says `not ready`, the open findings become questions: put them to the operator and offer another run with the answers. Never start a third run unless the operator explicitly asks for it.
- **Close verified sub-issues immediately; keep the parent open.** Close each sub-issue as soon as its own verification passes. Keep the parent open, even at 10/10 children complete, until the combined outcome passes its one independent review round and goal-defined validation. One formal review submission completes the code review; the builder fixes findings and re-runs checks in the same `In Review` operator phase (read-only six-state view) without restarting review.

The Gemini app cannot run these commands yet: there, ask Daily Operations to run
the audit. Then read the result from the issue, where it is posted as a comment.

## Fix audit findings

When asked to fix the findings from the newest audit comment on one set of
issues, verify each factual claim directly in the repository code and repair
real factual gaps in one pass. Edit the issue texts themselves, compare each
new text with the old one, and keep every requirement, heading, list, limit,
and test unless a finding proved it wrong. Do not move cards while fixing
findings.

Present only genuine operator decisions in plain English (never dumping
subjective nitpicks on the operator). After the edit, run the one follow-up
above, or offer it if this environment cannot run `audit-run`. Start no other
audit unless explicitly requested.
