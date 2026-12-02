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
