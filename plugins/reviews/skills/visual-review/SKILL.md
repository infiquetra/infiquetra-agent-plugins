---
name: visual-review
disable-model-invocation: true
description: Judge a user interface screenshot against its design reference and guard iterative UI repair against regressions. Use when someone asks to review a screen visually, check a UI against a mockup, score a screenshot, or decide whether a UI change made things better. Works for any rendering engine that can save a PNG. Suggest code-review for a diff or pull request and review-setup when review tools are missing.
---

# Visual Review

Judge one screen against its design reference. The packet directory is the record.

The command computes the scores, the verdict and the compare decision. The agent captures the screenshots, reads the packet, and repairs the UI. This skill does not start a second reviewer.

It works the same for any engine that can save a PNG of one window or view: a browser page driven by Playwright, an `egui` or `wgpu` app, Flutter, SwiftUI or Tauri. Capture the app's own window or view, never the whole desktop. The command refuses a capture whose metadata shows a full desktop or other windows.

## Resolve the script

The script is `scripts/visual_review.py` at the package root, two directories above this skill. Run that file by its path, not from the repository you are editing.

```bash
# SKILL_DIR is the directory that contains this SKILL.md.
# CLAUDE_PLUGIN_ROOT is the package root when the package is installed.
if [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  S="$CLAUDE_PLUGIN_ROOT/scripts/visual_review.py"
else
  S="$SKILL_DIR/../../scripts/visual_review.py"
fi
```

## Index the reference once

```bash
python3 "$S" index-ref --reference <reference-png> --tokens <tokens-json> --out <design-twin-json>
```

`--tokens` is the design token palette. Add `--bounds` with DOM or accessibility-tree element bounds when the engine can export them. The twin records the palette, region proportions and panel edges that hygiene checks compare against.

## Evaluate

```bash
python3 "$S" evaluate --view <view-name> \
  --reference <reference-png> --candidate <candidate-png> --twin <design-twin-json>
```

Evaluate runs the deterministic hygiene checks, then makes two System-1 calls with the questions in `references/visual-rubric.json`:

1. Reference and candidate together, for the defect (`noul`) and `score` questions.
2. The candidate alone, for the `boxes` questions that locate defects. Liquid accepts exactly one image with a box question. Each located region is cut out, zoomed and asked about once more, up to the rubric's crop limit.

The packet is `.reviews/visual/<view-name>/` (`--out-root` moves it). Read `visual-run.json`, then `report.md`, then look at `contact-sheet.png`. The annotated panel outlines each located region and carries 0 to 10 rulers on its edges, so a region can be named by its coordinates. Each verdict is appended to `visual-verdicts.jsonl` as image digests and answers, never image bytes.

The rubric decides the verdict. By default a view passes when its weighted composite is at least 3.8 out of 5, no defect question reaches 0.70, and no zoomed region is confirmed. A critical hygiene finding (text contrast, palette drift or a collapsed canvas), or a failing alignment or text-density check, caps the composite at 2.0. Calibration changes go in `visual-rubric.json`, never in code. `references/visual-rubric.md` explains each field.

Exit codes: `0` pass, `1` fail, `2` degraded. Exit 2 is never a pass.

## Credentials and offline runs

`evaluate` and `compare` read `LIQUID_API_KEY` from the environment (`TYPESAFE_API_KEY` with `--provider typesafe`). Never print, log or paste the key. Without the key the command exits 2 with status `degraded`. Do not treat that as a pass, and do not retry it as one.

When no key is available on purpose, run `evaluate --offline-hygiene-only`. It runs the deterministic hygiene checks alone and marks the run `mode: offline_hygiene_only`. Say so in any report: hygiene alone does not judge hierarchy, fidelity or defects that need a model to see.

TypeSafe turns images off by default. With `--provider typesafe`, pass `--allow-typesafe-images` only when the operator has agreed that screenshots may leave the machine. TypeSafe has no `boxes` question type, so the localization call is skipped and the run says so.

## Repair loop

Iterate on a failing view for at most three rounds. Each round is one checkpoint, one repair, one `evaluate` and one `compare`. The checkpoint is what makes a rollback safe: never undo work you cannot restore, and never discard the operator's uncommitted work or a round that was already promoted.

1. **Checkpoint before the round.** Run `git status --porcelain`.
   - If the tree is clean, or holds only your own earlier promoted rounds, commit it on your work branch (`git commit -am "visual-review: checkpoint <view> round <n>"`). HEAD is now the last promoted version.
   - If it holds uncommitted changes you did not make, do not commit them. Take a snapshot that leaves the tree untouched: `SNAP=$(git stash create)` (empty when nothing tracked has changed; then use `SNAP=HEAD`). Write the value of `SNAP` down; it is the round's starting point.
   - List the files you are about to change, and note any you will create.
2. Save the current screenshot as `before.png`. Make one focused repair, then capture `after.png` the same way.
3. Run `evaluate` on `after.png`.
4. Run `compare`:

   ```bash
   python3 "$S" compare --view <view-name> --before before.png --after after.png \
     --reference <reference-png> --twin <design-twin-json>
   ```

   Compare asks which version is better twice, once in each order, because vision models favour one slot position. It returns `PROMOTE` (exit 0) only when After wins in both orders, or ties in both with a hygiene gain. Anything else is `REVERT` (exit 1). `compare-run.json` gives the reasons: `position_bias`, `regressed`, `hygiene_regressed`, or a tie without a hygiene gain. Exit 2 is degraded: fix the cause before judging the round.
5. **On `PROMOTE`, checkpoint again** before anything else, exactly as in step 1: commit the round on your work branch, or, with the operator's changes present, take a new `SNAP=$(git stash create)`. The after screenshot becomes the next round's before.
6. **On `REVERT`, undo only this round's repair.**
   - With a commit checkpoint and nothing else uncommitted, `git checkout -- <files you changed this round>` restores the last promoted version.
   - With a snapshot, restore each file you changed from it: `git restore --source="$SNAP" --worktree -- <files you changed this round>`. That puts back the file as it was when the round started, the operator's edits included, and leaves the index alone. Delete files you created this round.
   - Never run `git checkout -- <file>` against HEAD when the file held uncommitted work before the round started, and never on files you did not change. Check `git status` and `git diff` afterwards: the operator's changes must still be there.

Stop after three rounds, or earlier when two rounds in a row fail to promote. Then give the operator the packet: the path to `.reviews/visual/<view-name>/`, the `contact-sheet.png`, the composite and the failing questions from `report.md`. Do not keep polishing past that point.

## Operator overrides

When the operator disagrees with a verdict, record it against the verdict's hash from `visual-run.json`:

```bash
python3 "$S" override --verdict-hash <verdict-hash> --verdict pass|fail --rationale "<why>"
```

The override is appended to the same `visual-verdicts.jsonl`. The command refuses a hash that is not in the ledger, and refuses image data in the rationale.

## Route

- A pass with no failing questions is done. Report the packet path.
- A degraded run is a missing input, a missing key, a provider failure, or a ledger or disk write that failed. Fix the cause or say plainly that the view was not judged.
- Suggest `code-review` for the diff that carries the UI change and `review-setup` when a tool pin is missing.
