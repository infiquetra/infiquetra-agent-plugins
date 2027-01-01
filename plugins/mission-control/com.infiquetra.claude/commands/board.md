---
name: board
description: Quick board status view with WIP check for Infiquetra project boards
---

Show current status for an Infiquetra project board, including WIP counts, aging items,
and blockers.

## Usage

```
/board --project <board>
```

## Arguments

- `--project` (required) - Active project board key from `config show`.

## What This Does

1. Fetches items from the selected GitHub Project.
2. Groups items by schema-backed Status.
3. Shows WIP counts and violations where configured.
4. Flags aging and blocked items.
5. Keeps deployment state separate from workflow Status.

## Examples

```
/board --project agent-platform
/board --project home-lab
/board --project campps
```

## Script Commands

```bash
SCRIPT="$CLAUDE_PLUGIN_ROOT/scripts/sdlc_manager.py"

python3 "$SCRIPT" config show
python3 $SCRIPT board view --project agent-platform
python3 $SCRIPT board view --project agent-platform --six-state
python3 $SCRIPT board wip --project agent-platform
```

Replace `agent-platform` with any active per-project board key.

## Instructions

When the user invokes `/board --project <project>`:

1. Use `config show` to resolve the active project key. If `--project` is
   omitted, list the active boards and ask for a key.
2. Run `board view --project <project>` (add `--six-state` for the read-only
   six-state operator view without modifying stored GitHub fields).
3. Run `board wip --project <project>`.
4. Summarize items by status, WIP violations, blockers, and aging work.
5. Suggest concrete follow-up actions when useful: standup prep, move cards, or dry-run archive.

Use the `board-ops` skill for detailed board operations or the `sdlc-operator` agent for
multi-step workflows.
