---
phases: [spec]
applicability: always
---
# Dilution and depth of proof

Put each upstream requirement beside the text that delivers it. Ask what the cheapest build that satisfies this document would look like, and whether the person who wrote the source would accept it. Then ask whether the named proof would catch that build.

For a plan, read `## Origin Coverage` row by row. The plan checker confirms that each row names a unit and a valid proof type. It cannot tell whether the unit delivers the requirement or whether the invariant would catch a substitute. That judgment belongs here.

- **PASS** — Cite, for each upstream requirement, the text that keeps its form, its data source, its action and its durability, and a proof that would fail for a cheaper substitute.
- **REVISE_WITH_QUOTE** — Quote the requirement whose proof or invariant is too vague to judge, such as "tests pass" or "works as expected", and request the observation that separates the real behavior from a substitute.
- **BLOCK** — Quote the source beside the weaker text when the document does any of the following, unless an operator ruling names that requirement. A request, a plan author's decision or a ruling on another requirement is not approval.
  - **Visual or spatial flattening.** The source asks for a chart, map, layout or other visual form and the document delivers text, a list or a table.
  - **Substituted source.** The source names a live service or database and the document reads a local file, a log scraper or a mock in its place.
  - **Passive downgrade.** The source asks for an interactive action and the document delivers a passive badge, a status line or a link to another tool.
  - **Dropped durability or wiring.** Persistence, or an edit to a shared file, is left out, held in volatile state or recorded as a "Known limit". Two units sharing a file is a reason to order them or add a Combine unit, never to cut the work.
  - **Missing experiential proof.** An experiential, visual or live claim is accepted on unit tests alone, with neither a real-app run nor a paired ablation, which is a check that fails without the change and passes with it.
  - **Movable judge.** The change would be graded by a rubric, verify skill, QA gate or eval gate that it edits itself. The frozen base-branch copy grades the change. Editing a judge file is allowed when the issue's `### Files expected to change` lists it: `rubricFilesModified` is then recorded truthfully as true and `unauthorizedRubricFiles == []` still holds.
