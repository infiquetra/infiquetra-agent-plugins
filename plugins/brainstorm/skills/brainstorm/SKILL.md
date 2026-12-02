---
name: brainstorm
description: Explore one chosen idea through dialogue and turn confirmed scope into a requirements document.
---

# Brainstorm

Brainstorm clarifies what to build for one chosen idea. Capture durable requirements when the operator confirms the scope or explicitly requests a save. It precedes `/plan`, which answers **HOW to build it**.

Take a single idea — seeded from a `/ideate` survivor handoff, or a topic the operator names directly
— and pressure-test it into a durable requirements doc strong enough that planning never has to invent
product behavior, scope boundaries, or success criteria. This skill does not write implementation
code. It explores, clarifies, and records product decisions.

The engine is **in-session dialogue**: the steps below run sequentially, in this session, one
question at a time. The only parallel work allowed is the bounded helper set described in Phase 1.1. Resolve product
decisions here; defer schemas, endpoints, file layouts, and code-level design to `/plan` unless the
brainstorm is itself about a technical or architectural decision.

Use repo-relative paths in every generated document. Absolute paths break portability across machines
and worktrees.

## Interaction rules

These govern every turn of the dialogue.

1. **One question per turn.** Even when sub-questions feel related, pick the single most useful one
   and ask it. Stacking questions dilutes the answers.
2. **Prefer single-select multiple choice** when choosing one direction, priority, or next step. Use
   `AskUserQuestion` (call `ToolSearch` with `select:AskUserQuestion` first if its schema is not
   loaded). It carries a free-text fallback, so options scaffold without confining.
3. **Use multi-select rarely** — only for compatible sets (goals, constraints, non-goals, success
   criteria that can coexist). If prioritization matters, follow up on which selected item is primary.
4. **Ask open-ended only when the question is genuinely open** — the answer is inherently narrative,
   the question is diagnostic and options would nudge the answer, or you cannot write 3-4 distinct
   plausible options without padding. The rigor probes in Phase 1 are open-ended for exactly this
   reason. Never silently skip the question.
5. **Open-ended questions must be specific.** Name what counts as an answer ("the most concrete thing
   someone's already done about this — paid, built a workaround, quit a tool"). Avoid "what's your
   take?", "briefly", yes/no traps, and warmth wrappers.

When a blocking question tool is unavailable, do not call `AskUserQuestion`; inline the choices in
your reply text instead ("Which? A) ... B) ... C) ...").

<!-- gate-record: id=brainstorm-interrogation-gate absence=HALT transport=ask-user-question -->
**Operator-absence contract (#371).** Every known-set gate above declares what happens on silence,
and the declaration above this line is the contract. `HALT` here: stop and wait. A timeout, a widget
error, or a dropped session is never consent — do not proceed on a default and do not invent an
answer. Ask one question at a time and read the decision from the operator's actual answer, never
from a widget's raw return value.

## Dialogue ownership

Brainstorm owns the interactive creative dialogue: the synthesis, the judgment, the private
concern model, and every operator-facing exchange stay in this session and are never delegated
to another vendor session or runner. Its only permitted delegated work is the bounded read-only
helper set defined in Phase 1.1. A missing helper is done in this session. Never invent a review
from a session that was not actually run.

## Topic

Take the topic from command arguments, a `/ideate` survivor reference (e.g. `dig deeper on #N` or a
survivor title), or the active artifact. If no topic is supplied, ask: "What would you like to dig
into? Name the feature, problem, or `/ideate` survivor." Do not proceed without one.

## Slugify

Topic slugs are kebab-case. Derive them with this helper. Do not call another package.

```python
def slugify(value: str) -> str:
    """Lowercase, hyphen-join alphanumeric runs (stable, filesystem-safe)."""
    parts = re.findall(r"[a-z0-9]+", value.lower())
    return "-".join(parts) or "topic"
```


## Phase 0 — Resume and assess

Use the [intake and resume rules](references/intake-and-resume.md) before starting a new document.
Restore exact matches, confirm near matches and label legacy inferences. Preserve the existing
path, date, activity and source. An explicitly saved or legacy `pending-confirmation` draft
re-enters at Phase 2.5. A confirmed document can resume at handoff.
Capture the ideation source and `cheapest_falsification_spike` if supplied. Assess scope
(Lightweight, Standard, Deep feature or Deep product) separately from the consequences of error.

### 0.6 Advisory typed judgments

Four of the internal judgments above can be asked as typed questions instead of assessed in prose,
through the judgment script that ships in this skill's directory. Every one is **advisory** and none is a gate:
the dialogue is unchanged, the operator can ignore any answer, and each **fails open** — when the
call fails or the key is absent, make the judgment exactly as this skill describes it, with a
one-line non-blocking note.

| Judgment | Where | What it informs | Fails open to |
|---|---|---|---|
| `scope-tier` | 0.4 | which scope tier the work sits in | assessing it in prose, and asking the one targeted question when unclear |
| `consequence` | 0.5 | which consequence factors are actually present in scope | naming the factors by reading |
| `question-order` | 1.3 | how consequential and how uncertain each candidate question is, so ordering is consistent | choosing the next question by judgment |
| `readiness` | 4 | whether the requirements document is ready for the `/doc-review` handoff | offering the review without a suggestion |

Three rules bind them. The consequence factors come back as one probability per factor and code
**never aggregates them into a level or a tier** — the no-named-tiers rule above is unchanged. A
confident scope-tier answer never suppresses the disambiguating question this skill would otherwise
ask. And ordering is not filtering: a rigor gap the Phase 1.2 probes found is still probed, whatever
its scores.

The script is `scripts/shaping_judgments.py` inside the directory that contains this `SKILL.md`.
Run that file by its path. Do not resolve `scripts/` from the repository you are editing: a
standalone install is not that repository's working directory.

```bash
# SKILL_DIR is the directory that contains this SKILL.md.
# CLAUDE_PLUGIN_ROOT is the package root when Claude installed the package.
if [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  S="$CLAUDE_PLUGIN_ROOT/skills/brainstorm/scripts/shaping_judgments.py"
else
  S="$SKILL_DIR/scripts/shaping_judgments.py"
fi
python3 "$S" readiness --doc docs/brainstorms/<doc>.md
```

## Phases 1 and 2 — Understand the idea and compare approaches

Follow [the dialogue and approach prompts](references/dialogue-and-approaches.md) at the
depth selected in Phase 0. Verify existing behavior before making claims. Keep the dialogue
in this session and ask a single question where its answer could change the requirements.

## Phase 2.5 — Confirm the proposed scope

For Lightweight work with no blocking questions, give the proposed boundary in one to three
sentences. A brief alignment can finish in chat. If a document is needed, ask the operator
to confirm the boundary or save a draft.

For Standard and Deep work, or whenever a blocking question fired, present what is being
built, what is in scope, what is excluded and the open questions. Ask whether the operator
accepts that boundary, even if the request arrived with extensive requirements.

<!-- gate-record: id=brainstorm-scope-confirmation absence=HALT transport=ask-user-question -->
Keep unconfirmed scope in chat. Write a file only after scope confirmation or an explicit
operator save request. Silence pauses the dialogue. On rejection, revise in chat or finish.
An explicit save before confirmation records `maturity: pending-confirmation` and the exact
proposed boundary. That draft has no durable handoff route.

## Phase 3 — Capture requirements

Use [the section and metadata contract](references/requirements-sections.md) for a durable
document. Write `docs/brainstorms/YYYY-MM-DD-<topic>-requirements.md`. Keep cited paths
repo-relative. Record the producing capability and activity at first save, and include the
ideation source when known. On confirmation, write `maturity: requirements-ready` to the
original path and retain its date and activity. A newly proposed change to a confirmed
boundary stays in chat until confirmed or explicitly saved as a draft. Pause handoff for
the proposed revision while confirmation is outstanding.

## Phase 4 — Handoff

The brainstorm artifact carries handoff maturity **`requirements-ready`** when its frontmatter declares
`maturity: requirements-ready`, which feeds `mission-control` and is consumed by
`/plan`. A `pending-confirmation` artifact declares no durable route. The route-gating is tied to declared maturity, not to file existence.

Present next-step options and execute the operator's selection. Hide options that do not apply and
renumber so visible options stay contiguous. While any "Resolve before planning" question remains
open, hide **Plan** and **Build it now**: resolve those blocking questions first (one at a time), or,
if the operator proceeds anyway, convert each remaining item into an explicit decision, assumption, or
"Deferred to planning" question; if they pause, present the handoff as paused, not complete.

Options:

1. **Plan it with `/plan` (recommended)** — move to `/plan` for structured implementation planning.
   Pass the requirements doc path. Shown only when the artifact on disk declares `maturity: requirements-ready` and no "Resolve before planning" question remains.
2. **Hand off through `mission-control`** — route the `requirements-ready` artifact to it as a
   prepared issue draft for another team or a later session. Shown only when the artifact on disk declares `maturity: requirements-ready`.
3. **Review with `/doc-review`** — dispatch a readiness review of the requirements doc before
   planning. The reviews capability owns that pass. Shown only when the artifact on disk declares `maturity: requirements-ready`.
4. **More clarifying questions** — return to Phase 1.3, keep refining scope, edge cases, and
   constraints one question at a time, then return here. If the artifact on disk is at `maturity: pending-confirmation`, whether never confirmed or declined, or the refinement changed the boundary of an already-confirmed artifact, re-enter Phase 2.5 for fresh confirmation before returning here. Always shown.
5. **Record direction with `strategy`** — when the topic turns out to be a direction question rather than a
   concrete requirements ask. Always available.
6. **Done for now** — the requirements doc is saved and resumable later, or, when no document was written, nothing durable was recorded. Always shown.

Use `AskUserQuestion` when 4 or fewer options are visible; render a numbered list ("Pick a number or
describe what you want.") when 5 or more are visible. Never silently skip the question.

<!-- gate-record: id=brainstorm-handoff-routing absence=HALT transport=ask-user-question -->
This routing choice is a durable gate-record (`brainstorm-handoff-routing-<run-id>`) under the
Interaction-rules contract above: open before prompting, satisfy on answer, `resolve-absent` on
silence (`HALT`).

When the run ends or hands off, close with the requirements doc's absolute path, the key decisions, and
the step to take next (`/plan` when ready, or `strategy` if it bounced back to direction). When paused with
blocking questions still open, state that planning is blocked by those questions and that the operator
can resume with `/brainstorm`.

Optional scratch belongs under `.brainstorm/scratch/` and follows the same write gate.
Check that `.gitignore` covers `.brainstorm/` before using it.
