---
name: doc-review
description: Review an implementation blueprint, spec, or issue for readiness using cited evidence, concrete revisions, and blocking decisions.
---

# Doc Review

Ask whether this document can drive implementation without invented decisions.

## Rubrics

Choose the phase by the decision the document supports. Use `idea` for a proposal or direction, `spec` for requirements or an implementation blueprint, and `issue` for a unit of work an assignee can pick up. For another document type, use the closest decision and state the choice.

The script is `scripts/lifecycle_review.py` at the package root, two directories above this skill. Run that file by its path. Do not resolve the script from the repository checkout you are editing: a standalone install is not that repository's working directory.

```bash
# SKILL_DIR is the directory that contains this SKILL.md.
# CLAUDE_PLUGIN_ROOT is the package root when the package is installed.
if [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  S="$CLAUDE_PLUGIN_ROOT/scripts/lifecycle_review.py"
else
  S="$SKILL_DIR/../../scripts/lifecycle_review.py"
fi
python3 "$S" rubrics list-cores --phase <idea|spec|issue> --json
python3 "$S" rubrics list-extras --phase <idea|spec|issue> --json
python3 "$S" rubrics read --phase <phase> --slug <slug>
```

Apply every core rubric. Apply an extra rubric when its applicability matches the document. This pass does not write a lifecycle record and does not continue into implementation.

## Readiness

Read the document and its cited sources. Apply the five idea lenses, six spec lenses or four
issue lenses for the selected phase, skipping conditional lenses whose trigger is absent.
For each applicable lens record one ruling and the evidence required by its rubric.

- **PASS** — Cite the passage or verified source that satisfies the criterion.
- **REVISE_WITH_QUOTE** — Quote the exact passage, identify the ambiguity or gap, and request
  a concrete edit. For an omission, quote the closest requirement that depends on the missing detail.
- **BLOCK** — Cite a contradiction or an unmet prerequisite that prevents implementation.
  Name the owner decision or evidence that would unblock it.

A preference without supporting evidence cannot justify a revision or a block. Report inaccessible
evidence as unverified. If that evidence is essential, name the specific dependency in the ruling.
A spec, plan or issue that weakens an upstream requirement is a BLOCK, not a preference: a visual
form flattened to text, a live service replaced by a mock or local file, an interactive action
reduced to a link, persistence or shared wiring dropped as a "Known limit", or an experiential
claim with no real-app or ablation proof. Read the upstream source before ruling. When the source
is unavailable, say so and do not pass fidelity on the document's own summary of it.
Deduplicate findings across lenses. Lead with a one-line readiness verdict using the most severe
supported ruling (BLOCK, then REVISE_WITH_QUOTE, then PASS). Retain any finding priorities
required by the repository. Give the citation and action beside each finding.

For a target under `docs/plans/`, run the installed plan skill's `scripts/check_plan.py` with
the target repository as its root. Pass `--issue` with the issue's Markdown or JSON when the plan
delivers one. Include the result or state when that checker is unavailable. A clean result covers
the shape of the plan and does not replace the fidelity rulings above.

Write under `docs/reviews/` only when the operator asks for a durable review or the document
is about to guide implementation. When a review record is requested, the helper accepts
`--verdict` on `log append-section` and `adr-review write`. Place the supporting evidence in
the headline or content file. Existing numeric records can still be written with `--score`.
