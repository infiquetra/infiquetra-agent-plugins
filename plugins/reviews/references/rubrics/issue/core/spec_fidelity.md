---
phases: [issue]
applicability: always
---
# Scope, fidelity and issue sizing

Trace the assigned work to an approved objective and check whether it forms one independently verifiable delivery. Identify boundaries with sibling issues.

Check that `Origin requirements:` in the Intent names every upstream requirement the issue delivers, and that each one reaches an acceptance criterion with its form, data source and action intact.

- **PASS** — Cite the in-scope deliverable and its link to the objective or parent requirement.
- **REVISE_WITH_QUOTE** — Quote the mixed or unbounded assignment and propose the smallest independently verifiable split.
- **BLOCK** — Show where the assigned outcome conflicts with its controlling specification, leaving the implementer to choose authority. Cite the decisive evidence and name the decision or prerequisite needed to proceed.
- **BLOCK** — Show where the issue weakens an upstream requirement in one of these ways, unless its `Operator-approved deferrals:` line names that requirement and the operator's ruling. Quote the source beside the weaker text.
  - **Visual or spatial flattening.** The source asks for a chart, map, layout or other visual form and the issue delivers text, a list or a table.
  - **Substituted source.** The source names a live service or database and the issue reads a local file, a log scraper or a mock in its place.
  - **Passive downgrade.** The source asks for an interactive action and the issue delivers a passive badge, a status line or a link to another tool.
  - **Dropped durability or wiring.** Persistence, or an edit to a shared file, is left out, held in volatile state or recorded as a "Known limit". Two units sharing a file is a reason to order them or add a Combine unit, never to cut the work.
  - **Missing experiential proof.** An experiential, visual or live claim is accepted on unit tests alone, with neither a real-app run nor a paired ablation, which is a check that fails without the change and passes with it.
- **BLOCK** — Show where the issue would change a rubric, a verify skill, a QA gate or an eval gate that its `### Files expected to change` does not list. The frozen base-branch copy still grades the change. A listed file is authorized, so an issue that changes one records `rubricFilesModified` truthfully and is held to `unauthorizedRubricFiles == []`.
