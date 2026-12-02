---
name: board-admin
description: Run requested Mission Control administration for repository labels, board metrics, objective milestones, or rollout.
disable-model-invocation: true
---

# Board administration

Use when the operator explicitly requests label administration, a metrics
report, objective milestones, or rollout. For ordinary board operations use
[board operations](../board-ops/SKILL.md).

Run commands from the Mission Control package root. Use
`python3 scripts/sdlc_manager.py config show` to list active project keys and
`flow discover-project --repo <repo>` to resolve a repository's board.

## Labels and fields

```bash
python3 scripts/sdlc_manager.py labels audit --repo <repo>
python3 scripts/sdlc_manager.py labels deploy --repo <repo>
python3 scripts/sdlc_manager.py fields discover --project <board>
```

Review the proposed scope before deploying labels. Auto-label rules are
legacy fallback behavior. Current templates apply the standard labels.
See [label definitions and legacy fallback labels](references/labels-reference.md).

`fields create-option` inspects the field and reports how to add the option.
For an authorized bulk option change, use `fields set-options --options-file`
with the full ordered list, including existing option IDs, and preview using
`--dry-run`. Recheck the live options afterward.

## Metrics and milestones

```bash
python3 scripts/sdlc_manager.py metrics cycle-time --project <board> --days 30
python3 scripts/sdlc_manager.py metrics throughput --project <board> --weeks 4
python3 scripts/sdlc_manager.py metrics wip-age --project <board>
python3 scripts/sdlc_manager.py metrics column-time --project <board> --number <N>
python3 scripts/sdlc_manager.py milestones list --repo <repo>
python3 scripts/sdlc_manager.py milestones progress --repo <repo> --milestone <N>
```

Use the [definitions and targets](references/metrics-targets.md) to interpret
cycle time and aging against configured thresholds. Use `milestones create`
and `milestones link` when a requested reporting rollup needs a repository
milestone. Keep the Objective field as the board's work grouping and
confirm milestone changes. See the
[Objective workflow](references/objective-workflow.md) and
[work hierarchy](references/work-hierarchy.md).

For rollout status, gap analysis, and label or template deployment, see the
[rollout command reference](references/rollout.md).
