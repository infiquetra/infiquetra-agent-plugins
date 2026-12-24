---
phases: [spec]
applicability: always
---
# Fidelity to approved scope

Trace requirements to the decisions that authorized them. Check that additions, exclusions and deviations are explicit. For a standalone spec, use its own stated scope.

Compare what each requirement delivers with what its source asked for, in the source's own words. A requirement that keeps its name and delivers less is a deviation.

- **PASS** — Cite the scope decision and the requirement that implements it.
- **REVISE_WITH_QUOTE** — Quote the requirement that expands or drops an agreed boundary and request its disposition.
- **BLOCK** — Show where the spec requires a change forbidden by the controlling decision and no authority has resolved the conflict. Cite the decisive evidence and name the decision or prerequisite needed to proceed.
- **BLOCK** — Show where the spec weakens an approved requirement in one of these ways, unless an operator ruling names that requirement. Quote the source beside the weaker text.
  - **Visual or spatial flattening.** The source asks for a chart, map, layout or other visual form and the spec delivers text, a list or a table.
  - **Substituted source.** The source names a live service or database and the spec reads a local file, a log scraper or a mock in its place.
  - **Passive downgrade.** The source asks for an interactive action and the spec delivers a passive badge, a status line or a link to another tool.
  - **Dropped durability or wiring.** Persistence, or an edit to a shared file, is left out, held in volatile state or recorded as a "Known limit". Two units sharing a file is a reason to order them or add a Combine unit, never to cut the work.
  - **Missing experiential proof.** An experiential, visual or live claim is accepted on unit tests alone, with neither a real-app run nor a paired ablation, which is a check that fails without the change and passes with it.
