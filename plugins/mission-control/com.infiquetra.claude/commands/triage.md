---
name: triage
description: Triage an existing GitHub issue with label recommendations, priority assessment, and project board placement
---

Triage an existing issue by analyzing its content, recommending appropriate labels and priority, adding it to the project board, and moving it to the correct status.

## Usage

```
/triage repo#number
```

## Arguments

- `repo#number` — Repository and issue number, e.g., `infiquetra-agent-plugins#42`

## What This Does

1. Reads the issue content (title, body, existing labels)
2. Recommends issue type label if missing
3. Recommends priority label for defects
4. Recommends Initiative/Objective project field values based on context
5. Applies auto-label rules
6. Adds to project board if not already there
7. Sets project fields when the target board exposes them
8. Recommends initial board status (`Ready for Planning` only when `issue audit-check` says
   `valid`, otherwise `Backlog` or `Discovering`)

## Examples

```
/triage infiquetra-agent-plugins#42
/triage galdris#15
/triage ai-research-lab#89
```

## Script Commands

```bash
SCRIPT="$CLAUDE_PLUGIN_ROOT/scripts/sdlc_manager.py"

# Auto-label based on content
python3 $SCRIPT labels auto-label --repo infiquetra-agent-plugins --number 42

# Resolve the repository's board and confirm the project key
python3 "$SCRIPT" flow discover-project --repo infiquetra-agent-plugins
python3 "$SCRIPT" config show
python3 $SCRIPT board add --project agent-platform --repo infiquetra-agent-plugins --number 42

# Check the audit before recommending Ready for Planning
python3 "$SCRIPT" issue audit-check --issue infiquetra-agent-plugins#42

# Set project fields directly when needed (this one only when audit-check says valid)
python3 $SCRIPT flow set-field --project agent-platform \
  --repo infiquetra-agent-plugins --number 42 \
  --field Status --option "Ready for Planning"
```

## Instructions

When the user invokes `/triage repo#number`:

1. Parse repo and number from the argument (format: `repo#number` or `repo #number`)
2. Fetch issue via `gh issue view <number> --repo infiquetra/<repo> --json title,body,labels`
3. Analyze content:
   - Is there already a type label? If not, recommend one using the decision tree
   - Is it a defect without a priority? Ask user for priority (critical/high/medium/low)
   - Does title/body mention an initiative or objective? Suggest project field values
4. Apply auto-label rules:
   - `python3 $SCRIPT labels auto-label --repo <repo> --number <N>`
5. Manually apply recommended labels when the template did not apply them:
   - `gh issue edit <N> --repo infiquetra/<repo> --add-label "capability,needs-plan"`
6. Resolve the mapped board with `flow discover-project --repo <repo>`. Use
   `config show` for the project key, and ask if the destination is ambiguous.
   - `python3 $SCRIPT board add --project <board> --repo <repo> --number <N>`
7. Set initiative/objective fields when applicable:
   - `python3 $SCRIPT flow set-field --project <board> --repo <repo> --number <N> --field Initiative --option <name>`
   - `python3 $SCRIPT flow set-field --project <board> --repo <repo> --number <N> --field Objective --option <name>`
8. Recommend status:
   The active project boards share the `stage_flow` vocabulary. `board move` writes **Status** only -- it never
   touches the Stage column -- so when the recommended Status belongs to a different Stage
   than the card currently sits in, write the Stage too, or the card is left out-of-Stage:
   `flow set-field --field Stage --option <Stage>`. The Stage each Status belongs to is in
   `skills/board-ops/references/kanban-workflow.md`.
   - Defect (critical/high): move to `Implementing`. This is the fast track: an urgent defect
     goes past `Ready for Planning` without waiting for an audit. It still needs a valid audit
     before a plan that includes it is approved.
   - `issue audit-check --issue <repo>#<N>` says `valid`: `Ready for Planning`
   - No valid audit: leave it where it is, say so, and offer the audit
     (`issue audit-run --issue <repo>#<N>`). Any agent (including this session)
     may audit an issue regardless of board status; use `issue audit-check --goal-readiness` to
     check all selected issues in a goal up front.
   - Needs more context: keep `needs-plan` on actionable cards, optionally add `needs-context`,
     and leave in `Backlog` or `Discovering`
9. Show summary of all actions taken

If the issue is a defect with `critical` label, flag urgency: "This is a critical defect with a 4-hour SLA. Moving to active ownership now."

Use the `sdlc-operator` agent for batch triage of multiple issues.
