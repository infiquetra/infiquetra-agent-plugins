## Phase 0 — Resume, assess, route

### 0.1 Resume

Scan `docs/brainstorms/*-requirements.md` and read each file's frontmatter, then apply an
explicitly ordered three-tier rule. The tiers are ordered and must be evaluated in sequence — tier 3
is reachable only after both earlier tiers found nothing, so "no exact match" never collapses into
"start fresh." See Legacy artifacts below for tier 2.

1. **Tier 1 — Exact match.** Among files that carry the producer facts (`capability`, `activity` per Phase 0.2 and the section contract) and `topic` and `maturity`, match on `topic` (case-insensitive comparison of the operator's topic slugged the same way the filename is, via the slugify helper in this skill) plus `capability`. Exactly one match restores directly: summarize the restored boundary and continue
   from it without re-presenting settled decisions. A **near-match** is a file whose producer facts carry the same `capability` and whose `topic` slug stands in a strict subset relation to the operator's slugged topic over hyphen-separated tokens — one token set contains the other and the two are not equal, equality being the exact match handled above — or whose `topic` slug carries equal token sets whose slug strings differ (a reordered topic). The subset relation is **symmetric**: either token set may be the subset of the other. Worked both ways, operator topic `prune` against file topic `saga-worktree-prune` is a near-match, and so is operator topic `saga-worktree-prune` against file topic `prune`. The symmetry is deliberate — a directed reading would drop the shorter-topic case to tier 3 and start a duplicate brainstorm, which is exactly the continuity failure this rule exists to prevent. It is computed from the slugs alone. A single near-match carrying the producer facts is offered to the operator for confirmation rather than falling to tier 3. If the operator declines that offer, the declined file is excluded and the scan continues at tier 2 with the remaining files, then at tier 3 if tier 2 qualifies nothing. A decline never starts fresh on its own. Two or more tier 1 matches of any kind, exact or near, stop and ask the
   operator to choose, explicitly never by recency, filename, or broad content match. A match at
   `maturity: pending-confirmation` re-enters at the Phase 2.5 confirmation, not at Phase 1; a match at `maturity: requirements-ready` re-enters at Phase 4 (Handoff) with the durable routes already available. Re-entry at `pending-confirmation` carries the matched artifact's existing path forward.
2. **Tier 2 — Legacy inference.** Only when tier 1 produced no match, consider the files that exist
   but lack the producer facts. These enter the labelled-inference path described in the "Legacy
   artifacts" section below rather than being treated as absent. A file missing `capability`
   is a legacy artifact, never a miss.
3. **Tier 3 — Empty scan.** Only a genuinely empty scan — no file matched in tier 1 and no file
   qualified for tier 2 — starts fresh.

Legacy artifacts carry no `capability` or `activity` because they predate the producer facts; the
ordered tiers above guarantee tier 1 can never reach them and tier 2 handles them explicitly.

### 0.2 Seed capture

If the topic arrived from a `/ideate` handoff, ingest the survivor using `/ideate`'s SURVIVOR SCHEMA
(defined in the ideate skill): its
title, description, `axis` (when the ideation run produced an axis list), basis, rationale, downsides,
`cheapest_falsification_spike`, complexity (Low/Med/High), and status. Treat status (`Unexplored` / `Explored`) as
informational only — it records ideation-side state, not a requirement. Treat the basis and rationale
as starting context, not settled requirements — the brainstorm still pressure-tests them. Any schema
field absent from the handoff is treated as unstated, not invented; never fabricate a basis, axis, or
test result the survivor did not carry. Read older survivors without requiring the new field.

**Capture provenance.** Record the ideation doc's repo-relative path (e.g.
`docs/ideation/YYYY-MM-DD-<topic>-ideation.md`) and the survivor reference — its title or its `R#` id —
so Phase 3 can populate the `source` field in the requirements-doc metadata. If the handoff did not
name the ideation doc path, ask for it once; if still unavailable, note provenance as unstated rather
than inventing a path. Extend the capture to record two metadata fields alongside the existing
`source`: the producing capability, fixed as `brainstorm`; the producing activity identity, formed as
`brainstorm-<topic-slug>-<UTC timestamp YYYYMMDDTHHMMSSZ>` at the moment the artifact is first
written. Do not invent a run identity.

If the topic is direct (no `/ideate` handoff), treat the operator's opening as the seed and leave
`source` unset — there is no upstream ideation doc to reference. The producer facts `capability: brainstorm` and the `activity` identity are always written.

### 0.3 Need check

Scan for clear-requirements signals: specific acceptance criteria, a referenced pattern to follow,
exact expected behavior, constrained well-defined scope. If requirements are already clear, keep it
brief — confirm understanding and skip the Phase 1 *dialogue probes*. Still run the Phase 1.1
existing-context scan: its verify-before-claiming rule holds even when no dialogue is needed. Then go to Phase 2.5. Standard and Deep runs still need explicit scope confirmation even when all requirements arrived with the request.

### 0.4 Scope assessment

Classify the work from the seed plus a light repo scan:

- **Lightweight** — small, well-bounded, low ambiguity.
- **Standard** — a normal feature or bounded refactor with real decisions to make.
- **Deep** — cross-cutting, strategic, or highly ambiguous.

If scope is unclear, ask one targeted question to disambiguate, then proceed.

**Deep sub-mode — feature vs product.** For Deep scope, also classify whether the brainstorm must
establish product shape or inherit it:

- **Deep — feature** (default): the existing product shape anchors the decisions. Primary actors,
  core outcome, positioning, and primary flows are already established in the repo or product. The
  brainstorm extends or refines within that shape.
- **Deep — product**: the brainstorm must establish product shape rather than inherit it. Primary
  actors, core outcome, positioning against adjacent products, or primary end-to-end flows are
  materially unresolved. Existing code lowers the odds of product-tier but does not rule it out — a
  half-built tool with ambiguous shape is still product-tier.

Product-tier triggers the extra Phase 1.2 probes and the extra requirements sections noted in the
section contract. Feature-tier uses Deep behavior unchanged.

### 0.5 Consequence calibration (internal)

Product size and assurance need are different signals. Calibrate rigor from the concrete
consequence factors actually present in scope, separately from product size: data sensitivity,
granted authority, exposure to untrusted input, reversibility and blast radius, safety, financial,
legal or operational consequence, recovery expectations, and auditability or consent obligations.
Rigor rises and falls as those factors enter or leave scope. The trigger is never a domain name
alone. No named tiers are used — the factors themselves are named. What changes with consequence is how much time the dialogue spends on mitigations rather than whether a checklist appears: a factor in scope means more questions about its mitigations, a different ordering of those questions, and an explicit assumption recorded when an obligation is left unaddressed. For example, a small one-line webhook credential rotation carries high consequence via granted authority and blast radius, so the dialogue probes retention and revert expectations before narrowing on scope boundaries, even though the product tier is Lightweight.


## Legacy artifacts (referenced from Phase 0.1 tier 2)

For an artifact missing the producer facts (`capability`, `activity`), provenance may be inferred from
durable document evidence; the inference is labelled inferred in what the operator is shown; the
operator confirms it before it is used; two or more candidate inferences are a hard stop, never a recency or
filename guess — tier 1's near-match predicate does not apply here, because it requires the
producer facts these files are defined as lacking; and discovery never writes to the file. Operator confirmation of an inference does
not backfill the producer facts into the legacy file — the confirmation governs this session only, and
the file on disk is left exactly as found.
