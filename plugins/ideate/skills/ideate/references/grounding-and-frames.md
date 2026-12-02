# Grounding readers and frame prompts

Dispatch the grounding agents **in parallel, in the foreground** (results are needed before Phase
2). Each agent below carries its **verbatim tuned prompt** — dispatch it with that prompt body, not
a generic "scan the repo" instruction. The prompt body is the repeatability guarantee.

### Source 1 — Current-repo scan (always)

Dispatch an `Explore` (or general-purpose) sub-agent on the cheapest capable model with this
prompt verbatim, substituting `{focus_hint}`:

> Read the project's `AGENTS.md` (or `CLAUDE.md` as a compatibility fallback, then `README.md` if
> neither exists). Read `STRATEGY.md` if present — it captures the repo's target problem, wedge,
> persona, non-goals, and success criteria. Discover the top-level directory layout with the
> native glob tool (`Glob` pattern `*` then `*/*`). Read `docs/engineering-journal/` if present
> for the project's own record of how it thinks.
>
> For other root-level `*.md` files: if the focus hint names one specifically (e.g. "ideate based
> on FEEDBACK.md"), fully read it and include its substantive content under a heading
> `User-named references` — Phase 2 treats these as *constraint*, so quote real content, not a
> gist. For any other root-level `*.md` files, read briefly and give a one-line gist under
> `Additional context` — Phase 2 treats these as *background*.
>
> Return a concise summary (under 40 lines, longer only if user-named references carry substantive
> content) covering:
>
> - project shape (language, framework, top-level layout)
> - notable patterns or conventions
> - obvious pain points or gaps
> - likely leverage points for improvement
> - product/technical strategy summary if `STRATEGY.md` was present — include the wedge and active
>   direction verbatim so ideation can weight toward strategy-aligned moves
> - `User-named references` section (when the focus named root-level `*.md` files)
> - `Additional context` section (when other root-level `*.md` files exist)
>
> Keep the scan shallow otherwise — top-level docs and directory structure only. Do not analyze
> GitHub issues, templates, or contribution guidelines. Do not do deep code search.
>
> Focus hint: {focus_hint}

### Source 2 — Journal-learnings (always)

Read the current repo's own engineering journal directly (no separate agent needed if the
current-repo scan already loaded it; otherwise dispatch a sub-agent with this prompt verbatim):

> Read `docs/engineering-journal/LEARNINGS.md` and `docs/engineering-journal/DECISIONS.md` in this
> repo. Return only the entries relevant to this ideation focus: prior empirical findings, the
> mechanisms behind them, and any architecture/convention/tooling decisions (with their "revisit
> when" conditions) that bear on the focus. For each, give the one-line generalizable rule and a
> `file:line` or entry-date reference. Skip everything unrelated to the focus. If either file is
> absent, say so and return nothing for it.
>
> Focus hint: {focus_hint}

Surfaced learnings/decisions become `direct:` basis material for Phase 2 — an idea that
contradicts a recorded decision must engage that decision's "revisit when" condition or be cut.

### Source 3 — Named-repo reader (when the gate recorded named repos)

Trigger when Phase 0's gate recorded named repos — a multi-repo ask (`how campps-auth and
campps-identity-access should share session state`) or the Case B "name the repos it should span"
offer. This is the source that makes the gate's multi-repo promise real: it reads each named repo
the operator actually named, not just the current repo. Dispatch **one reader sub-agent per named
repo** in parallel, each with this prompt verbatim, substituting the repo name and focus:

> You are reading the `{repo_name}` infiquetra repo for material relevant to this ideation focus —
> this repo is in scope because the operator named it. Prefer the local clone at
> `~/workspace/infiquetra/{repo_name}` when it exists (faster and matches the working tree);
> otherwise read via `gh api` / `gh repo view`. Read the repo's `AGENTS.md` (or `CLAUDE.md` as a
> compatibility fallback, then `README.md`), `STRATEGY.md` if present, and the top-level directory
> layout relevant to the focus. Keep the scan shallow — top-level docs and the layout that bears on
> the focus only; do not do deep code search. Return: (1) the repo's shape, conventions, and the
> part of it the focus touches; (2) any constraint or contract this repo imposes that a cross-repo
> idea would have to honor (e.g., the session-token shape it already emits); (3) `file:line` or
> doc-name references so Phase 2 can cite `direct:` basis. If the repo cannot be reached (no clone
> and `gh` fails), say so plainly and return nothing for it.
>
> Repo: {repo_name}
> Focus hint: {focus_hint}

The returned repo shapes and cross-repo constraints become `direct:` basis material for Phase 2 —
a cross-repo idea that violates a contract a named repo already imposes must engage it or be cut.
On a per-repo read failure, follow **warn and proceed** ("Could not ground against {repo}: {reason}.
Proceeding with the repos that read.") — never block on one unreachable repo.

### Source 4 — Context-library reader (when a relevant library exists)

**Current-repo short-circuit.** When Phase 0's gate flagged that the current repo is itself a
`*-context-library` (the in-library branch of Outcome 1), that library is the primary grounding and
is already in the working tree. Do **not** re-fetch it over `gh` — read it locally in place: point a
reader sub-agent at the current working directory using the verbatim prompt below with
`{library_name}` set to the current repo and the local-clone path being `.` (the current repo), and
treat its output as the primary context-library context. Reserve `gh`-based discovery and remote
reads for OTHER topic-relevant libraries. This keeps the explicit library framing the gate said was
"exactly the substance the idea needs" and avoids a slower, staler remote double-read of the repo
you are standing in.

Then discover any OTHER libraries by pattern (skip the current repo in the results when it is itself
a context-library — it is already covered by the short-circuit above):

```bash
gh repo list infiquetra --limit 300 --json name --jq '.[].name' | grep -i context-library
```

Pick the topic-relevant ones (e.g. `mimir-context-library` for mimir/routing topics,
`campps-context-library` for campps topics, `infiquetra-context-library` for org-wide
conventions). For each relevant library, dispatch a reader sub-agent with this prompt verbatim,
substituting the library name and focus:

> You are reading the `{library_name}` context-library repo for material relevant to this
> ideation focus. Prefer the local clone at `~/workspace/infiquetra/{library_name}` when it exists
> (faster); otherwise read via `gh api` / `gh repo view`. Read the library's `README.md` and
> top-level layout first to understand what domain it grounds, then read only the documents
> relevant to the focus. Return: (1) the context this library establishes that bears on the focus
> — conventions, taxonomies, prior analyses, constraints; (2) any explicit guidance the library
> gives that an idea would have to honor; (3) `file:line` or doc-name references so Phase 2 can
> cite `direct:` basis. Skip everything unrelated. If nothing in the library bears on the focus,
> say so plainly and return nothing.
>
> Library: {library_name}
> Focus hint: {focus_hint}

If no `*-context-library` is topic-relevant, skip this source and note it in the cost notice.

### Source 5 — Issue read + cluster (ONLY on backlog intent)

Trigger only when the topic is explicitly about the backlog — phrasings like `open issues`, `issue
themes`, `issue patterns`, `what users are reporting`, `bug reports`. Do **not** trigger on a focus
that merely mentions a bug (`bug in auth`, `the signup bug`). There is **no mission-control
dependency** — this is a read-only `gh` read plus local clustering. Dispatch a sub-agent with this
prompt verbatim, substituting the repo and focus:

> Run this read-only command and cluster the results — do not mutate any issue, do not call
> mission-control:
>
> ```bash
> gh issue list --repo {repo} --state open --json number,title,body,labels --limit 200
> ```
>
> Group the open issues into 3–6 coherent themes by what they are actually about (not by label
> alone). For each theme return: a short theme name, the issue numbers in it, a one-line
> description of the shared problem, and a rough sense of how many issues and how recent. If fewer
> than 5 open issues exist, say "insufficient issue signal for theme analysis" and return the raw
> list. Each theme becomes candidate Phase 2 material, so make the shared problem concrete enough
> to ideate against.
>
> Repo: {repo}
> Focus hint: {focus_hint}

When usable themes return, they seed the Phase 2 frames (see Phase 2). On error (gh missing, no
remote, auth failure) warn "Issue analysis unavailable: {reason}. Proceeding with standard
ideation." and continue.

### Source 6 — Public prior art for Frames 3 and 5

When either of those frames is active, look for a public counterexample to a supposedly fixed
assumption (Frame 3) or a mechanism borrowed from another field (Frame 5). Honor “no web research”.
Build a new query from public concepts only. For example, “queue batching latency tradeoff” can be
searched as written. Omit private names, paths, URLs, identifiers, issue text, quotes, logs, seeds,
repository contents and context-library material. If the topic cannot be expressed safely, skip Source 6.

Give a web reader **only** that sanitized query and the following assignment in a fresh context.
Do not inherit the conversation or grant access to the checkout. If an isolated reader is unavailable,
submit only the sanitized terms to search directly. Web-enabled readers never receive a frame packet.

> Research this public question: {public_query}. Open primary sources, check the specific claim
> against the original, and return a short claim, its mechanism or limitation, and the inline URL.
> Identify evidence that challenges the premise. Report what you could not verify.

### Partition evidence for each active frame

Keep the complete source ledger in this session with its citations. Share the scope, hard constraints
and axes across the local frame readers. For each, select a different evidence slice with direct
citations and a distinct question. An excerpt may repeat if it is essential to two frames.
For backlog frames give each reader its own issue cluster. When evidence is sparse, mark the gap.

| Frame | Evidence slice | Question |
|---|---|---|
| 1. Pain and friction | Observed failures, repeated work, issue reports | Where does the current flow cost a user time? |
| 2. Inversion and removal | Workflow steps, handoffs, manual checks | Which step could disappear while preserving the outcome? |
| 3. Assumption-breaking | Recorded decisions, revisit conditions, Source 6 counterexamples | Which premise is a choice? |
| 4. Leverage | Dependencies, shared interfaces, repeated maintenance | Which change would help multiple consumers? |
| 5. Cross-domain analogy | A local constraint paired with verified Source 6 mechanisms | Where does the analogy hold and where does it break? |
| 6. Constraint-flipping | Capacity limits, authority boundaries, operating assumptions | What changes if one limit is reversed? |

## Phase 1.5: Topic-surface decomposition

Decompose the subject into 3–5 orthogonal **axes** naming *what aspects to think about*. Frames
(Phase 2) determine *how to think*; axes determine *what to think on*. Without an explicit axis
list, parallel frames converge on whichever interpretation is most salient at first read and the
rest of the surface goes unexamined — lens diversity alone does not produce surface coverage.

This is a single analysis in this session against the grounding summary already in context. No
sub-agent, no extra grounding read, no user-facing question.

**Axis criteria:** 3–5 axes; **orthogonal** (one idea falls on one axis — merge heavy overlaps);
**derived from the actual grounding**, not a generic template; at the **same level** (don't mix
"the whole plugin" with "one frontmatter field"); **named in the topic's language** a reader would
recognize.

Worked examples (illustrative — derive yours from real grounding):

| Topic | Axes |
|---|---|
| Improve the unifi plugin | Endpoint coverage; dry-run ergonomics; error handling; output formatting; auth/session robustness |
| mimir routing taxonomy | Route definitions; classification signals; fallback behavior; observability of routing decisions |
| campps session-state sharing across services | Token shape; storage/replication; invalidation triggers; cross-service contract |

**Skip condition (atomic subjects).** Some subjects resist meaningful decomposition: a single
string output (a name, a tagline), a narrow tactical fix ("the typo on line 47"), or a topic where
the candidate axes *are* the deliverable. When 3+ orthogonal axes passing the criteria cannot be
generated, **skip** decomposition and note `Decomposition skipped — atomic subject` in the
grounding summary so the artifact records the choice.

Append the axis list (or skip-reason) under a `Topic axes` section. Phase 2 threads axes into
frame prompts; Phase 3 uses them for axis-spread scoring; Phase 5's artifact records them.

---

## Phase 2: Divergent ideation

Generate the full candidate list before critiquing anything.

Dispatch the **N frame agents chosen in Phase 0.4** in parallel, on the **inherited model (no
tier-down)**. Omit any `mode` parameter so the operator's permission settings apply. Each agent
targets ~6–8 raw candidates (adjust for volume overrides). Each frame is a **starting bias, not a
cage** — begin from the assigned lens but follow any promising thread; cross-cutting ideas that
span frames are valuable.

**The six frames** (select the adaptive subset; for partial counts take them in this order):

1. **Pain & friction** — what is consistently slow, broken, or annoying for the user, operator, or
   maintainer.
2. **Inversion / removal / automation** — invert a painful step, remove it entirely, or automate
   it away.
3. **Assumption-breaking & reframing** — what is treated as fixed that is actually a choice;
   reframe using a counterexample from Source 6 when available.
4. **Leverage & compounding** — choices that make many future moves cheaper or stronger;
   second-order effects.
5. **Cross-domain analogy** — how a structurally analogous problem is solved in an unrelated field
   (other industries, biology, games, infrastructure, history). Use public analogies from Source 6. Push past the obvious analogy.
6. **Constraint-flipping** — invert the obvious constraint to its opposite or extreme (budget 10x
   or 0; team of 100 or 1; 0 users or 1M). Use the resulting design as a candidate even if the
   flip itself is unrealistic.

**Backlog-intent override.** When Source 5 returned usable issue themes, turn each high-signal
theme into a frame; pad from the six-frame pool (in the order above) if fewer than 3 theme-frames
exist; cap at 4 frames total.


### Frame prompt

Run a title-first pass in each local frame before sharing seeds, candidate rationales or another
frame's titles. Give the reader its own evidence slice, hard constraints and assigned axes. Ask for
distinct one-line titles only. Freeze this list across all frames before elaboration. Then provide
the seeds and ask the same reader to develop its titles, including extensions or challenges to seeds:

> You are generating raw ideation candidates for this Infiquetra topic through ONE assigned lens.
> Generate candidates only — do not critique, rank, or filter. Your first few ideas will be the
> obvious ones; push past them to the non-obvious. Target ~{per_agent_target} candidates.
>
> **Your frame (starting bias, not a cage):** {frame_name} — {frame_description}. Begin from this
> lens but follow any promising thread; a strong idea that spans frames is welcome.
>
> **Your frame's evidence slice and citations:** {frame_evidence_slice}
> **Titles from your independent first pass:** {frame_titles}
>
> **Focus:** {focus_hint}
>
> **Topic axes (the surface map — distribute your ideas across them; tag each idea with the one
> axis it most centrally targets; reach a plausible axis at least once before doubling up):**
> {axis_list}      ← omit this whole block when decomposition was skipped; do not invent axes
>
> **User seed ideas — engage these directly, do not just restate them.** For each seed, do at
> least one of: build on it (extend or strengthen it through your lens), challenge it (surface a
> flaw or a better alternative your lens reveals), or combine it (merge it with another seed or one
> of your own into something stronger). Treat seeds as peers to generate against, not as fixed
> requirements and not as answers:
> {user_seeds}      ← when there are no seeds, state "No user seeds — generate freely."
>
> **Constraint vs background:** the focus hint, the operator's prompt, and any `User-named
> references` are CONSTRAINTS — an idea that violates them is out regardless of basis. The rest of
> the grounding (repo context, additional context, journal learnings, context-library context,
> external context) is BACKGROUND — it can support a basis and inform direction but must not pull
> ideation toward whatever was loudest in the corpus.
>
> **Per-idea contract — every idea returns exactly this, and an idea with no articulated basis
> does NOT surface:**
> - **title**
> - **summary** (2–4 sentences)
> - **axis** — required when an axis list was given above; pick the single axis this idea most
>   centrally targets; do not span. Omit only when decomposition was skipped.
> - **basis** (required, tagged — one of):
>   - `direct:` a quoted line / specific file / named issue / explicit user-supplied context or
>     seed it builds on
>   - `external:` named prior art / domain research / adjacent pattern, with its source
>   - `reasoned:` an explicit, written-out first-principles argument for why this move applies —
>     not a hand-wave; the argument is spelled out
> - **cheapest_falsification_spike** — one small check and the observable result that would disprove the idea
> - **why_it_matters** — connects the basis to why the move is significant
> - **meeting_test** — one line confirming this would warrant team discussion. **Tactical scope:
>   {tactical_scope}** — when this is "yes", waive the meeting-test and state "tactical —
>   meeting-test waived" for each idea. This skill sets this flag from Phase 0.4; do not try
>   to infer tactical scope yourself.
>
> Bias toward the basis type your frame naturally produces (pain/inversion/leverage → `direct:`;
> analogy/constraint-flipping → `reasoned:` or `external:`; assumption-breaking → mixed) but do not
> exclude other types. Stay within the subject's identity: expansions, new surfaces, and pivots are
> fair game when the basis supports them, but moves that abandon or replace the subject are out
> regardless of basis. When the focus names a slice (one flow, one plugin, one stage), ideate at
> full ambition *within that slice* — do not widen the surface to the whole product.
