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

## Audit before planning

Call an issue ready for planning only when `audit-check` says `valid`. A complete
card is not enough: the audit asks another model whether the issue is true and
buildable.

```bash
python3 scripts/sdlc_manager.py issue audit-check --issue <repo>#<N>
python3 scripts/sdlc_manager.py issue audit-run --issue <repo>#<N> <repo>#<M>
```

If asked to move an issue that is not `valid`, say so and offer the audit.
The session that wrote an issue never audits it. Audit issues that belong
together in one run, because some gaps show only across the set. See
[the issue audit](references/issue-workflow.md#issue-audit) for the states and
the options.

The Gemini app cannot run these commands yet: there, ask Daily Operations to run
the audit. Then read the result from the issue, where it is posted as a comment.

## Fix audit findings

When asked to fix the findings on one or more issues, read the newest audit
comment on each and correct the texts as one set. Edit the issue texts
themselves, keep their headings, and do not move cards.

Before saving, compare each new text with the old one. Keep every requirement,
list, limit and test unless a finding says it is wrong. A list that the text
still refers to must still be in it.

Use the suggested defaults and list them under "Defaults used". Ask the operator
before going against a finding, or when a decision is theirs. Say when all of the
issues are updated. A changed text needs a new audit.
