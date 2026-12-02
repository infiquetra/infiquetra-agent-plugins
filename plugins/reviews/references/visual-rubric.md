# Visual rubric

`visual-rubric.json` is the bank of questions, weights and thresholds that `scripts/visual_review.py evaluate` and `compare` use. Every number below lives in that file. Calibrating the rubric is an edit to the JSON, never to the script. The script checks the file when it loads it, and a malformed rubric makes the run exit 2 (degraded) before anything is sent.

The defaults are a starting point, not a calibrated result. Issue #383 records them as a hypothesis for dark technical interfaces: no live provider run has calibrated them yet. Calibration runs are operator sessions with real keys, never automated tests.

## How a view is judged

1. **Deterministic hygiene.** `visual_hygiene.py` scores the candidate from 0 to 5: palette drift, text contrast, panel alignment, focal-canvas size, text walls, and, with a design twin, drift in token shares and region proportions.
2. **Call 1: reference and candidate.** One request carries both images, `[Reference, Candidate]`, and every question under `questions.pair`: the `noul` defect questions and the `score` questions.
3. **Call 2: the candidate alone.** One request carries the candidate and every question under `questions.candidate`, all of type `boxes`. Liquid accepts exactly one image in a request with a `box` or `boxes` question, which is why this is a separate call.
4. **Zoomed follow-ups.** Each located region with `found` at or above `thresholds.box_found_min` is cut out with `zoom.padding` of extra margin and enlarged until its short side reaches `zoom.min_side` (and its long side stays within `zoom.max_side`). The crop is sent alone with one `noul` question built from `zoom.question` and the region's `label`. At most `zoom.max_crops` regions are inspected, highest `found` first. The rest are listed as not inspected.
5. **Composite.** The score questions are scaled to 0 to `thresholds.max_score` (level divided by the highest level) and averaged with their `weight`s. That System-1 score and the hygiene score are blended with `composite_weights`.
6. **Hygiene cap.** If any hygiene finding named in `hygiene_cap.checks` is at or above the severity given for it, the composite is capped at `hygiene_cap.score`.
7. **Verdict.** The view passes only when the composite is at least `thresholds.pass_floor`, no `noul` defect question reaches `thresholds.noul_defect_fail`, and no zoomed follow-up reaches `thresholds.zoom_confirm_fail`.

With `--offline-hygiene-only` only step 1 runs. The composite is the capped hygiene score, and the view also fails when hygiene itself fails (any major or critical finding).

## Fields

| Field | Default | Meaning |
|---|---|---|
| `provider.default` | `liquid` | Provider when `--provider` is not given |
| `provider.models.liquid` | `d1.2-ultra` | Liquid model alias. `d1.2` is the faster one |
| `provider.models.typesafe` | `null` | TypeSafe model; `null` takes the client's default |
| `thresholds.max_score` | `5.0` | Top of every score scale |
| `thresholds.pass_floor` | `3.8` | Lowest passing composite |
| `thresholds.noul_defect_fail` | `0.7` | A defect question at or above this probability fails the view |
| `thresholds.box_found_min` | `0.5` | A located region below this `found` is ignored. It matches the 0.5 under which Liquid's single `box` answer is null |
| `thresholds.zoom_confirm_fail` | `0.7` | A zoomed follow-up at or above this confirms the defect and fails the view |
| `composite_weights.system1` | `0.7` | Weight of the System-1 score in the composite |
| `composite_weights.hygiene` | `0.3` | Weight of the hygiene score in the composite |
| `hygiene_cap.score` | `2.0` | The cap |
| `hygiene_cap.checks` | see below | Hygiene check name mapped to the lowest severity that triggers the cap |
| `zoom.max_crops` | `4` | Most regions inspected per view (0 to 8) |
| `zoom.padding` | `0.15` | Margin around a region, as a share of its size |
| `zoom.min_side`, `zoom.max_side` | `280`, `1568` | Crop size bounds after zooming, in pixels. They match TypeSafe's per-side image limits |
| `zoom.question` | text | Follow-up question; `{label}` is replaced with the region's label |
| `state.*` | text | The context sent with each call. `{reference_note}` in `state.compare` says which image is which |

The default cap checks are `wcag_contrast` and `off_palette_drift` and `collapsed_focal_canvas` at `critical`, and `panel_misalignment` and `excessive_text_wall` at `major`. Those two are never reported as critical, so a failing alignment or text-density check caps the score. The loader refuses a check name that `visual_hygiene.py` does not report, so a misspelt name cannot silently switch the cap off. It also refuses a `zoom.question` with any placeholder other than `{label}`, and `provider.models` entries other than `liquid` or `typesafe` mapped to a model name or `null`.

## Questions

Each question carries the fields the provider reads (`type`, `instructions`, and `criteria` or `max` where the type needs them) plus fields only this script reads: `weight` on score questions and `label` on boxes questions. The script strips its own fields before sending.

| Key | Type | Call | Weight |
|---|---|---|---|
| `text_clipped` | noul | 1 | |
| `elements_overlap` | noul | 1 | |
| `region_missing` | noul | 1 | |
| `broken_render` | noul | 1 | |
| `text_unreadable` | noul | 1 | |
| `siblings_inconsistent` | noul | 1 | |
| `hierarchy` | score | 1 | 0.2 |
| `focal_canvas` | score | 1 | 0.2 |
| `density` | score | 1 | 0.15 |
| `palette_fidelity` | score | 1 | 0.15 |
| `layout_fidelity` | score | 1 | 0.15 |
| `typography` | score | 1 | 0.1 |
| `spacing_rhythm` | score | 1 | 0.05 |
| `clipped_text_regions` | boxes | 2 | |
| `overlap_regions` | boxes | 2 | |
| `sibling_defect_regions` | boxes | 2 | |

Score questions have six levels, 0 to 5, so a level maps straight onto the five-point scale. A rubric with a different number of levels is scaled to the same range.

`questions.compare` holds the one question `compare` asks. It must be a `choice` with exactly the options `candidate_a`, `candidate_b` and `tie`. The command adds the image number to each candidate's description. With a reference, A and B are Images 2 and 3. Without one, they are Images 1 and 2.

## Compare

`compare` sends the same question twice: once as `(Before, After)` and once as `(After, Before)`, with the reference first in both when `--reference` is given. Vision models favour one slot position: PerceptUI (2026) measured up to 98% preference for one slot in single-order comparisons. A preference counts only when it survives the swap.

| Outcome in both orders | Decision |
|---|---|
| After wins both | `PROMOTE` |
| After wins or ties in each, and every tie has a hygiene gain | `PROMOTE` |
| The same slot wins both (`candidate_a` twice or `candidate_b` twice) | `REVERT`, `position_bias` |
| Before wins both | `REVERT`, `regressed` |
| After triggers the hygiene cap and Before does not | `REVERT`, `hygiene_regressed` |
| A tie without a hygiene gain, or any other split | `REVERT` |

A hygiene gain means After's deterministic hygiene score is higher than Before's.
