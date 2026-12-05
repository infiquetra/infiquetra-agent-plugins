---
name: eval-corpus-hygiene
description: Validate evaluation corpus splits offline, calibrate the judge against dev controls, and reserve held-out cases for a locked scorecard.
---

# Eval corpus hygiene

Keep 70% of cases in `dev` and 30% in `held_out`. Inspect cases, debug failures, tune prompts, and choose models using `dev` only. Assign related variants to the same split before validating. Normalized text matching cannot detect paraphrases.

## Check both files without exposing held-out examples

Run from a target checkout with the skill installed. The report gives split names and record positions and omits case text, identifiers, and matched fixture values.

```sh
python3 .agents/skills/eval-corpus-hygiene/scripts/check_eval_split.py \
  --dev corpus/dev.jsonl --held-out corpus/held_out.jsonl --json
```

- Supply one case object per nonblank line, an array of cases, or a JSON object containing a `cases` array.
- Keep `id` and `case_id` unique within and across splits. The checker compares `prompt`, `input`, and message content across splits after case folding and collapsing whitespace.
- Give each case an expectation in `expected`, `oracle`, `rubric`, `assertions`, or `ground_truth`. Boolean false and numeric zero can be valid answers.
- Use synthetic values in world fixtures. Replace addresses, phone numbers, Social Security numbers, and credential-shaped strings wherever they occur in fixture payloads.
- With N cases in total, the allowed dev fraction differs from the target by at most `max(0.05, 1/N)`. Use `--allow-custom-ratio R` only for an intentionally different design and record the reason before tuning. Both splits must contain cases.
- Exit 0 means the checks passed. Exit 1 identifies corpus violations, including malformed records. Exit 2 means to correct the arguments or the file paths. Send held-out fixture repairs to the corpus maintainer without importing failing examples into prompt development.

## Calibrate the judge before a sweep

The eval-foundry campaign found reversed rubric expectations during calibration. Before changing a model or prompt, score known passing and failing **dev** responses with independently assigned oracle labels. Include boundary cases for each decision that could change model selection. Compare the verdicts case by case. Resolve disagreements in the judge or the oracle, record the adjudications, and rerun the controls before ranking candidates. [Campaign findings](https://github.com/infiquetra/infiquetra-agent-plugins/issues/404)

Lock the corpus revision, prompts, judge, model settings, runtime guards, and scoring rules before running `held_out` for the reporting scorecard. Report aggregate results. If a held-out result influences further tuning, record that exposure and reserve fresh unseen cases for the next scorecard.
