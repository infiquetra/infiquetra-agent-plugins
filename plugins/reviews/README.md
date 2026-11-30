# reviews

Standalone review package for a git range, a committed-tree security audit, SDLC document rubrics, visual review of UI screenshots, and review-tool setup.

| Skill | When to use it |
|---|---|
| [code-review](skills/code-review/SKILL.md) | A diff or pull request. `--base` and `--head` select the range. `--issue` is optional. The packet is `.reviews/` or `--out`. |
| [security-review](skills/security-review/SKILL.md) | A committed repository tree. Scanner results and reasoned findings stay in separate sections. |
| [doc-review](skills/doc-review/SKILL.md) | A plan, spec, or issue. Rubrics cover `idea`, `spec`, and `issue`. |
| [visual-review](skills/visual-review/SKILL.md) | A UI screenshot against its design reference, from any engine that can save a PNG. Writes `.reviews/visual/<view>/` and guards repair loops with a position-swapped compare. |
| [review-setup](skills/review-setup/SKILL.md) | Tool pins and the Semgrep rule-pack digest on this machine. |

Packets and grades are produced by `scripts/review_command.py`. The grade calculation is `scripts/review_formula.py`. Security scans go through `scripts/security_scan.py`. Deep multi-agent security audits pre-stage offline dependencies and calibrate OS limits with `scripts/prepare_audit_sandbox.py` before executing target verification harnesses inside `scripts/sa_sandbox.py`. Document rubrics go through `scripts/lifecycle_review.py`. `scripts/builder_record.py check` judges one builder-record file against this package's policy list and the proving tests named in it. It does not open an issue file. `write` merges that file onto one unit of `issue-<N>.json` in the directory given by `--store-root`.

Visual review goes through `scripts/visual_review.py`, which uses only the standard library. `index-ref`, `hygiene` and `contact-sheet` are deterministic and need no credentials: a PNG codec (`scripts/visual_image.py`), a Design Twin indexer (`scripts/design_twin.py`) and pixel hygiene checks (`scripts/visual_hygiene.py`). `evaluate` adds the System-1 rubric in `references/visual-rubric.json` (explained in `references/visual-rubric.md`) through the bundled Fleet Core client, `runtime/_bundled/systemone_client.py`, which reads `LIQUID_API_KEY` (or `TYPESAFE_API_KEY`). Without a key it exits 2 unless `--offline-hygiene-only` is passed. `compare` asks which of two versions is better in both orders and returns PROMOTE or REVERT. `override` records an operator's verdict. Verdicts and overrides are appended to `~/.config/infiquetra/reviews/visual-verdicts.jsonl` as image digests and answers, never image bytes.

The machine record is `~/.config/infiquetra/reviews/machine.json`. When that file is absent, reads fall back to `~/.saga/machine.json` and do not rewrite it.

```bash
python3 plugins/reviews/scripts/review_command.py --help
python3 plugins/reviews/scripts/security_scan.py --help
python3 plugins/reviews/scripts/prepare_audit_sandbox.py --help
python3 plugins/reviews/scripts/sa_sandbox.py --help
python3 plugins/reviews/scripts/lifecycle_review.py --help
python3 plugins/reviews/scripts/review_setup.py --help
python3 plugins/reviews/scripts/builder_record.py --help
python3 plugins/reviews/scripts/visual_review.py --help
```
