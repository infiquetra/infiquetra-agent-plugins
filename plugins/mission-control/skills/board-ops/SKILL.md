---
name: board-ops
description: Triage existing issues and operate Infiquetra GitHub project boards. Review work in progress, move cards, prepare standup, update fields, and manage sub-issue links.
---

# Board operations

Run the commands from the Mission Control package root with an authenticated
GitHub command-line client.

## Resolve the board and fields

```bash
python3 scripts/sdlc_manager.py config show
python3 scripts/sdlc_manager.py flow discover-project --repo <repo>
python3 scripts/sdlc_manager.py board discover-fields --project <board>
python3 scripts/sdlc_manager.py flow field-options --project <board> --field Objective
```

`config show` lists keys, display names, and project numbers from the current
mapping. Use it to turn a repository discovery result, board title, or board
number into the key for `--project`. For example, the AI Research Lab
display name resolves to the key `cognitive-ai-research`. Galdris uses the
key `galdris`. Read the current mapping for every invocation, and ask which
board to use when the request leaves multiple boards possible.

Discover fields and their options before writes. Option IDs can change on
rename or recreation. Objective is a project field associated with a
scorecard. Native parent links represent real decomposition.

## Review and update a board

To triage an existing issue, read the card, recommend a type and defect priority,
and discover the mapped board's fields. Claude exposes this as `/triage repo#number`.
For advisory label suggestions, `labels auto-label --repo <repo> --number <N> --suggest`
can send issue text to the advisory model. It prints recommendations without
applying them. Confirm the proposed labels and field values before writing.
Use `board add` to place the issue, then verify its membership and fields.

```bash
python3 scripts/sdlc_manager.py board view --project <board>
python3 scripts/sdlc_manager.py board view --project <board> --six-state
python3 scripts/sdlc_manager.py board wip --project <board>
python3 scripts/sdlc_manager.py board standup --project <board>
python3 scripts/sdlc_manager.py board add --project <board> --repo <repo> --number <N>
python3 scripts/sdlc_manager.py board archive --project <board> --dry-run
```

`board view --six-state` is a read-only six-state operator projection into `Shaping`,
`Ready`, `In Progress`, `In Review`, `Awaiting Validation`, and `Done` with
condition flags (`blocked`, `needs_jeff`, `not_picked_up`,
`evidence_out_of_date`), owner, next action, and sub-issue progress. It never
mutates stored GitHub Project fields or status options. In the read-only six-state
view, `In Review` starts when the reviewer label is applied and stays continuous
through builder fixes (one review round). Close verified sub-issues immediately
while keeping the parent open, even at 10/10 children complete, through review
and validation.

Summarize the status of active work, aging items, and blockers. Preview
terminal items before archiving and confirm the archive with the operator.

```bash
python3 scripts/sdlc_manager.py board move --project <board> --repo <repo> --number <N> --status <status>
python3 scripts/sdlc_manager.py flow set-field --project <board> --repo <repo> --number <N> \
  --field Stage --option <stage> --field Status --option <status>
```

`board move` writes Status. When changing both the Stage column and its
in-stage Status, use the paired field update. Stage and Status writes cover
every board carrying the issue, and `--project` identifies a board to
validate. A failed write compensates prior updates. A compensation failure
reports divergence and stops. Do not retry blindly. Read the affected boards
before deciding how to recover.

Move a card to `Ready for Planning` only when `audit-check` says `valid`. Check
all selected issues in a goal up front with `audit-check --goal-readiness` before starting work:

```bash
python3 scripts/sdlc_manager.py issue audit-check --issue <repo>#<N>
python3 scripts/sdlc_manager.py issue audit-check --goal-readiness --issue <repo>#<N> <repo>#<M>
```

If asked to move an issue that is not `valid`, say so and offer the audit. Any
agent (including the authoring or working session) may audit an issue,
regardless of its current board status. Formal Active Plan and staffing-roster
prerequisites are retired. `issue audit-list` lists cards in `Ready for
Planning` without a valid audit by default; pass `--all-statuses` to scan all
board statuses. The [issues skill](../issues/SKILL.md) describes the audit.

The Gemini app cannot run these commands yet: there, ask Daily Operations to run
the audit. Then read the result from the issue, where it is posted as a comment.

See the [board workflow](references/kanban-workflow.md) for status semantics,
[flow commands](references/flow-commands.md) for bulk updates, sub-issue
links, card validation, label verification, and repair windows, and the
[GitHub query reference](references/graphql-queries.md) for implementation
details.
