---
name: metrics
description: Show flow metrics for Infiquetra project boards
---

Display a flow metrics dashboard for an Infiquetra project board: cycle time,
throughput, WIP age, and bottleneck hints.

## Usage

```
/metrics --project <board> [--type metric-type]
```

## Arguments

- `--project` (required) - Active project board key from `config show`.
- `--type` - Optional metric type: `cycle-time`, `throughput`, `wip-age`, or `all` (default)

## What This Does

1. Shows cycle time percentiles against targets.
2. Shows terminal-status throughput.
3. Shows WIP age for current active items.
4. Flags metrics that are over target.
5. Separates workflow Status from deployment environment state.

## Examples

```
/metrics --project agent-platform
/metrics --project home-lab --type throughput
/metrics --project campps --type wip-age
```

## Script Commands

```bash
SCRIPT="$CLAUDE_PLUGIN_ROOT/scripts/sdlc_manager.py"

python3 "$SCRIPT" config show
python3 $SCRIPT metrics cycle-time --project agent-platform --days 30
python3 $SCRIPT metrics throughput --project home-lab --weeks 4
python3 $SCRIPT metrics wip-age --project campps
```

## Instructions

When the user invokes `/metrics --project <project> [--type metric-type]`:

1. Use `config show` to resolve the active project key. If `--project` is
   omitted, list the active boards and ask for a key.
2. Determine which metrics to show, defaulting to all.
3. Run the matching metric commands.
4. Summarize pass/fail signals, bottlenecks, and concrete next actions.

Use the `board-admin` metrics reference for detailed interpretation or the `sdlc-operator` agent for
multi-step SDLC health reports.
