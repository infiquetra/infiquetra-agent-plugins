---
name: plan
description: Break a change into decisions, files, ordered units, and verification steps.
metadata:
  compatibility: python>=3.12
---

# Plan

Use this skill when someone asks for a plan, a breakdown, an implementation sequence, or a design for how to build a change. Start from the request. A saved plan is for work that has to last, not a ritual before every edit.

## Read the code first

Read the code the change touches before proposing a design. Cite each load-bearing fact as `path:line`. Name the exact file count (`4 files`). When the repository has them, read `AGENTS.md`, `STRATEGY.md`, and `docs/engineering-journal/` and follow decisions already recorded there.

Read in this order: the repository instruction file, the strategy note, the journal decisions that name the area, then the code and tests the change will touch. Stop when the next file would not change a decision or a file list.

A phrase such as "several files" is not a count. Name the paths.

## What to record

Record choices and boundaries. Leave the implementation to the session that builds it.

- **Key technical decisions.** Each entry is a choice plus one line of rationale, including the tradeoff that made it the choice.
- **Out of scope / non-goals.** Name what this work will not do, in concrete terms.
- **Units.** When the work is more than one edit, list ordered units. Each unit is independently verifiable and names three things: the repo-relative files it changes, the fail-first test scenarios (input, action, expected outcome), and the command that verifies it. A later unit may depend on an earlier one; say so by name. A unit that cannot be checked on its own is still one edit, not a unit.
- **Origin coverage.** Give every upstream requirement and every acceptance criterion of the issue its own row in `## Origin Coverage`. See the next section.
- **Boundaries.** Name the failure modes that match the risk. Cover empty or malformed input, partial failure, and idempotency or rollback when a failed step must leave the tree usable. A one-line typo does not need a rollback story. A checker, a migration, or a write to shared state does.

## Map every requirement to a unit

A plan can keep every heading and still ask for less than its source did. The `## Origin Coverage` table makes a dropped or thinned requirement visible. Each row holds one ID, one unit number, one proof type, and one anti-shortcut invariant.

| Proof type | What it proves |
| --- | --- |
| `real-app` | The behavior was seen in the running product or command. |
| `live-service` | The behavior was seen against the real service or database. |
| `ablation` | The check fails with the unit removed and passes with it in place. |
| `unit` | Tests alone. Use it for logic that no reader or live service sees. |

- Copy the source's IDs into `Origin requirements:` near the top of the plan. Write one row for each ID. Do not group IDs or units in one cell.
- Name acceptance criteria `AC1`, `AC2`, and so on, in the order their checkboxes appear in the issue. Write the ID alone or with the criterion quoted in full. In a plan for several issues, put the issue in front: `plugins#444:AC1`.
- The invariant names the cheapest substitute that would pass a weak check, and what would give it away. "The tests pass" is not an invariant.
- A claim about a screen, an interaction, or a live service needs `real-app`, `live-service`, or `ablation`. When unit tests really are enough, write `Justification: <reason>` in the invariant cell.
- A plan with no upstream requirements and no issue writes `Origin: _standalone_` on its own line and needs no table.

## Keep the whole scope

Do not record missing work as a "Known limit", and do not drop shared wiring to keep two units' files apart. When units need the same registry, schema, or router file, order them with `Depends on:`. When they should stay parallel, add a final `### N. Combine Integration` unit that depends on them and owns the shared file.

Only the operator can cut a requirement. Cite the ruling on its own line, with the ID it covers: `Operator-approved deferrals: R2 (operator ruling 2026-12-23)`. When the issue has its own `Operator-approved deferrals:` line, the ID must be listed there too. A request, a builder's own decision, or a ruling for another requirement approves nothing.

## Decisions stay short

A decision names the choice and the reason in one line. Put the rejected alternative in that same line when a later session would otherwise rediscover it. Do not paste the implementation under the decision. The session that builds the unit reads the code again and writes the change there.

An unresolved blocker is a decision still to make, with the facts already known. When nothing is unresolved, leave it out. A placeholder in a saved plan is a gap the checker reports.

## How big the plan is

Keep the plan inline in chat when the change touches at most two files (<= 2), uses one seat in one session, and changes neither a schema nor a foreign function interface (FFI). Give the decision, the paths, and the verification command. Skip the saved file.

Write `docs/plans/YYYY-MM-DD-<slug>-plan.md` for larger changes, schema or interface changes, or work that crosses seats or sessions. Copy the section order from [the plan template](references/plan-template.md):

- Summary
- Non-Goals or Scope
- Key Decisions
- Origin Coverage
- Units or Steps
- Verification or Tests

Use repo-relative paths. Mark a file that does not exist yet with `(new)` on the same line. An existing top-level directory anchors nested additions. For a new top-level directory, mark the directory itself with `(new)`. Leave no `TBD`, no `TODO`, and no vague file count in the saved file.

## Check a saved plan

The checker is standard-library Python and lives in this skill directory, so a harness that installs the skill still has it. From this directory:

```bash
python3 scripts/check_plan.py --root <repository-root> <repository-root>/docs/plans/YYYY-MM-DD-<slug>-plan.md
```

From the repository root, when the whole package is present:

```bash
python3 plugins/plan/skills/plan/scripts/check_plan.py --help
python3 plugins/plan/skills/plan/scripts/check_plan.py docs/plans/YYYY-MM-DD-<slug>-plan.md
```

When the plan delivers an issue, save the issue and pass it with `--issue`. The file can be Markdown or the JSON from `gh issue view <N> --json number,title,url,body`:

```bash
python3 scripts/check_plan.py --root <repository-root> --issue <issue.json> <plan.md>
```

Every checkbox under the issue's `### Acceptance criteria` then needs its own row. The checker prints each missing criterion in full.

`--root` defaults to the current directory. Exit 0 means the required sections are present, every origin row names a real unit and a valid proof type, no scope cut lacks an operator ruling, every unmarked path exists, every `(new)` or `create` path stays inside the repository with an existing ancestor or a planned parent, and no placeholder remains. Any other exit prints one gap per line. The checker reads the file and does not edit it. It cannot tell whether a row's claim is true. Fix every line it prints, then run it again.

For work split across seats, run `check_plan.py --check-lanes <plan>` as a second check. Use numbered headings such as `### 2. Writer`. List each unit's write targets under `Files:` and its prerequisites under `Depends on:` (for example, `Unit 1` or `Units 1 and 3`). List read-only inputs and verification commands separately. A dependency chain orders shared writes. Units without such a chain must write disjoint files. Fix a collision with `Depends on:` or a Combine unit. Never fix it by dropping the shared work.

After the implementation merges, run `check_plan.py --archive docs/plans/<name>.md` from the repository root using the installed checker path. It moves the plan into `docs/plans/completed/`, creating that directory on demand, and does not check the plan again. Plans already in that directory keep the format they merged with. Git tracks the move for indexed files. A destination with the same name stops the move.

On Claude Code, writing a markdown file directly under `docs/plans/` runs the same check, without `--issue`, and returns the gaps as advisory context. The write is kept. Other harnesses do not run that hook, so run the command above before treating the file as done.

## A unit, filled in

```text
### 1. Reader

- Depends on: none
- Files: `pkg/reader.py`, `pkg/widget.py` (new)
- Tests: empty input returns an empty list; a missing parent path is reported and the destination is left unchanged.
- Verify: `python3 -m unittest pkg/test_reader.py`
```

Its rows in `## Origin Coverage`:

```text
| Origin ID / Issue AC | Unit # | Proof Type | Anti-Shortcut Invariant |
| --- | --- | --- | --- |
| R1 | 1 | ablation | With the reader removed, the import test fails; a hard-coded list also fails it. |
| AC1 | 1 | real-app | `widget list` prints the rows of a file created after the build, so canned output fails. |
```

That is the whole shape: files, a fail-first scenario, a command, and what each requirement must show. Repeat it once per unit, in the order a later session should build them.

## When a unit is done

A passing verify command is the first check, not the finish. A unit is done when all of these hold:

1. Its unit tests pass, and they failed before the unit landed.
2. Each of its Origin Coverage rows has the proof it names. Run the repository's own `/verify` skill for the area when it has one. Otherwise exercise the behavior in the real app or runtime, or run a differential check that fails without the unit and passes with it.
3. Nothing its rows promise was left out, stubbed, or recorded as a Known limit without the operator's ruling.

When the host cannot run the named proof, report the unit as blocked and name what is missing. Do not swap in unit tests.
