---
name: ideate
disable-model-invocation: true
description: Generate and critique evidence-backed ideas across independent perspectives for a product, architecture, or workflow.
---

# Ideate

Generate and critically evaluate grounded Infiquetra ideas. The engine generates many
candidates across parallel frames, critiques all of them, and explains only the survivors —
with their rejection reasons preserved and revivable.

`/ideate` sits in the Think phase, before `/brainstorm` and `/plan`:

- `strategy` answers: "Where is this repository pointed?"
- `/ideate` answers: "What are the strongest ideas worth exploring?"
- `/brainstorm` answers: "What exactly should one chosen idea mean?"
- `/plan` answers: "How should it be built?"

This skill produces a ranked ideation artifact under `docs/ideation/`. It does **not** produce
requirements, plans, or code.

## Core principles

1. **Ground before ideating.** Scan the actual repo, journal, and relevant context-libraries
   first. Do not generate abstract advice detached from the infiquetra world.
2. **Generate many → critique all → explain survivors only.** The quality mechanism is explicit
   rejection with reasons, not optimistic ranking. Extra process must not obscure this.
3. **Two-way partnership.** AI-generated and user-supplied ideas enter the **same** pool and face
   the **same** critique. User seeds are fed **into** the frame agents to build on / challenge /
   combine — never just judged at the end, never rubber-stamped, never silently dropped.
4. **Rejection is first-class and revivable.** Cut ideas keep stable IDs and can be revived — but
   only by re-entering the filter with new evidence (see the convergence reference).
5. **Durable source material only — never issue creation.** Ideate produces durable source material
   (the ranked ideation artifact under `docs/ideation/`) and creates or mutates no GitHub issue: it
   never runs `gh issue create`. Mission Control owns issue creation; route there.

## Interaction method

Use the platform's blocking question tool: `AskUserQuestion` in Claude Code (call `ToolSearch`
with `select:AskUserQuestion` first if its schema isn't loaded). Fall back to numbered options in
chat only when no blocking tool exists or the call errors. In a channel session, inline the
choices in the reply text. Never silently skip a gate question. Ask one question at a time.

<!-- gate-record: id=ideate-interaction absence=HALT transport=ask-user-question -->
**Operator-absence contract (#371).** Every known-set gate above declares what happens on
silence, and the declaration above this line is the contract. `HALT` here: stop and wait. A timeout,
a widget error, or a dropped session is never consent — do not proceed on a default and do not
invent an answer. Ask one question at a time and read the decision from the operator's actual
answer, never from a widget's raw return value.

## Advisory typed judgments

Six of the mechanical judgments around the critique can be asked as typed questions instead of
eyeballed, through the judgment script that ships in this skill's directory. Every one of them is **advisory**:
it informs a judgment this skill already makes, it is never a gate, it never promotes or cuts an
idea, and the operator can ignore it. Each **fails open** — when the call fails, times out, or the
key is absent, run the phase exactly as this skill describes it below, with a one-line
non-blocking note. Never block a phase on one.

| Judgment | Phase | What it informs | Fails open to |
|---|---|---|---|
| `dedupe` | 2 (merge and dedupe) | which candidates describe the same idea; it returns **groups** and never removes a candidate | merging by reading, as today |
| `axis` | 2 (axis-coverage check) | which axis a candidate most centrally targets, with a "none" option so a real gap is visible | assigning axes by reading |
| `grounding-fit` | 0.2 | which of the four outcomes the topic falls into | asking the operator, which the gate already requires |
| `tactical-scope` | 0.4 | whether the focus opts into tactical scope | the keyword list alone |
| `rubric` | 3 (survivor scoring) | per-survivor scores beside the critics' prose verdicts | the prose verdicts alone |
| `revival` | 6.3 (step 1) | whether new evidence addresses the recorded rejection reason | adjudicating novelty by reading |

Two rules bind all six. A confident answer **never suppresses a question this skill would
otherwise ask** — the Phase 0.2 rule "ASK when unsure, never silently auto-route" is unchanged, and
an answer is evidence, not permission to skip the gate. And the keyword floor at Phase 0.4 and the
revival gate at 6.3 step 2a are **floors**: a judgment may only widen what they catch, never narrow
it.

The script is `scripts/shaping_judgments.py` inside the directory that contains this `SKILL.md`.
Run that file by its path. Do not resolve `scripts/` from the repository you are editing: a
standalone install is not that repository's working directory.

```bash
# SKILL_DIR is the directory that contains this SKILL.md.
# CLAUDE_PLUGIN_ROOT is the package root when Claude installed the package.
if [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  S="$CLAUDE_PLUGIN_ROOT/skills/ideate/scripts/shaping_judgments.py"
else
  S="$SKILL_DIR/scripts/shaping_judgments.py"
fi
python3 "$S" dedupe --state '{"candidates": [...]}'
```

## Focus hint

<focus_hint> #$ARGUMENTS </focus_hint>

Treat any argument as optional context: a concept (`DX improvements`), a path
(`plugins/unifi/`), a constraint (`low-complexity quick wins`), a backlog phrasing
(`themes in our open issues`), or a volume hint (`top 3`, `100 ideas`, `raise the bar`). With no
argument, proceed open-ended.

---

## Phase 0: Scope, grounding-fit gate, and seed capture

### 0.1 Resume check

Look in `docs/ideation/` for ideation docs from the last 30 days. Treat one as relevant when the
topic matches, the path/subsystem overlaps, or the request is open-ended with one obvious recent
open doc. Keep issue-grounded and non-issue ideation as distinct topics — do not offer to resume
across that boundary. If a relevant doc exists, ask whether to **continue** (read it, summarize
what was explored, preserve prior idea statuses, update the file in place) or **start fresh**.

### 0.2 Grounding-fit gate — ASK when unsure, never silently auto-route

State the scope in a sentence when the current repo, named repos, or current context library
grounds the subject. Record the named repos and read a current context library in place.
For an unframed topic, first check for a matching filename or documented concept, then ask
which subject to explore. For a topic broader than the available evidence, ask the operator
to name repos, narrow the scope or accept the limits. Redirect a clearly unrelated topic.

### 0.3 Capture user seed ideas

Ask whether the operator already has ideas they want in the run. Capture each verbatim as a
`user-seed` candidate. These are **partnership inputs**: they will be passed *into* the Phase 2
frame agents to build on / challenge / combine, AND enter the merged pool, AND face the identical
Phase 3 critique. They are never rubber-stamped and never silently dropped. If the operator has
none, note "no user seeds" and proceed — generation does not depend on them.

### 0.4 Focus, volume, and adaptive frame count

Infer two things from the focus hint and intake:

- **Focus context** — concept, path, constraint, backlog phrasing, or open-ended.
- **Volume override** — honor clear hints: `top 3`, `100 ideas`, `go deep`, `raise the bar`.

**Tactical-scope detection.** Scan the focus for tactical signals: `polish`, `typo`, `typos`,
`quick wins`, `small improvements`, `cleanup`, `small fixes`, or a single narrow file/line. When
present, lower the Phase 2 ambition floor (the meeting-test is waived) — the operator has opted
into tactical scope.

**Adaptive frame count (1–6) by scope.** Frame agents run on the **inherited model — no
tier-down** (creative ideation needs full reasoning). Scale the count to scope:

- **Tactical / single narrow file or fix** → 1 frame (or a single pass in this session for a true
  one-liner).
- **Narrow — one flow, one stage, one plugin** → 2–3 frames.
- **Standard subsystem or component** → 4 frames.
- **Broad — whole repo, multi-repo, or a sweeping product/architecture question** → all 6 frames.

Default per-frame target is ~6–8 raw candidates; volume overrides adjust it.

Before dispatch, tell the operator the number of readers and frames, including optional public
research or backlog clustering. The count is informational.

## Phases 1 and 2 — Grounding and divergence

Create a run directory under `.ideate/runs/<run-id>/`. Confirm `.ideate/` is covered by
the repository's `.gitignore` before writing scratch. Keep checkpoints there for resumption.

Read [grounding and frame prompts](references/grounding-and-frames.md). Use the applicable
readers, keep citations, and derive three to five topic axes unless the subject is atomic.
Partition the evidence into a different slice per frame. Only the coordinator holds the full ledger.
Source 6 supplies sanitized public prior art for Frames 3 and 5. Give a web reader only a
fresh public query, with no private repo or context-library material. Honor “no web research”.

Run the title-first pass independently. Freeze titles before sharing seeds or elaborating candidates.
Each expanded idea needs a cited or reasoned basis and a `cheapest_falsification_spike`
with an observable disconfirming result.

## Convergence, persistence and handoff

Read [convergence and partnership](references/convergence-and-partnership.md) after the frames
return. Merge the pools, preserve operator seeds, inspect missing axes, then critique, rank,
and record the survivors and revivable cuts. Preserve links to external sources in the
[ideation artifact](references/ideation-artifact.md) and use the
[formatting guide](references/formatting-style.md) for the handoff.
