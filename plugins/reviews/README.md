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

## Distilled Review Pitfall Manifest (#437)

Sixty-two generalized review pitfalls distilled 1-to-1 from empirical design-correctness (`E01`–`E39`, 39 items) and automated council-review operations (`B01`–`B23`, 23 items) histories. Dispositions are `semgrep-rule` (6 items mapped to 2 new deterministic rules within the 6 `correctness.pattern.<name>` rows), `question-bank` (51 items mapped to 14 operator-approved `question_bank.v1` additions across `correctness`, `security`, `testing`, and `architecture-maintainability`, stamped on `2026-12-27` via `question_banks.py approve --lens <lens>`), and `already-covered-duplicate` (5 items covered by existing approved questions).

| ID | Generalized Pitfall Slug | Disposition | Route | Target ID |
|---|---|---|---|---|
| E01 | `interleaved-document-wrapper-stripping` | `already-covered-duplicate` | `review_command.py` | `correctness.round-trip-loses-a-field` |
| E02 | `unverified-draft-example-fixture` | `question-bank` | `review_command.py` | `testing.test-fixture-masks-production-signal` |
| E03 | `incomplete-input-census-sibling-parser` | `question-bank` | `review_command.py` | `correctness.parser-bypasses-sibling-paths` |
| E04 | `decomposed-child-card-drift-from-plan` | `question-bank` | `review_command.py` | `architecture-maintainability.plan-or-child-artifacts-diverge` |
| E05 | `cold-only-fail-closed-guard-warm-snapshot` | `question-bank` | `review_command.py` | `correctness.warm-snapshot-bypasses-validation` |
| E06 | `narrow-membership-predicate-duplicates-resolver` | `question-bank` | `review_command.py` | `architecture-maintainability.narrow-predicate-duplicates-resolver` |
| E07 | `argparse-only-coverage-misses-shell-syntax` | `question-bank` | `review_command.py` | `correctness.parser-bypasses-sibling-paths` |
| E08 | `cwd-only-protected-root-resolution` | `question-bank` | `both` | `security.path-or-symlink-race-escapes-root` |
| E09 | `unverified-profile-symlink-generation-root` | `question-bank` | `both` | `security.path-or-symlink-race-escapes-root` |
| E10 | `unvalidated-operator-identifier-path-join` | `question-bank` | `both` | `security.path-or-symlink-race-escapes-root` |
| E11 | `machine-readable-checker-exits-zero-on-fail` | `semgrep-rule` | `both` | `saga.swallowed-error-return-ok` |
| E12 | `unit-test-depends-on-sibling-checkout` | `already-covered-duplicate` | `review_command.py` | `testing.branches-on-environment` |
| E13 | `reviewing-diff-without-unchanged-callers` | `question-bank` | `review_command.py` | `architecture-maintainability.plan-or-child-artifacts-diverge` |
| E14 | `treating-plan-or-doc-change-as-low-risk` | `question-bank` | `review_command.py` | `architecture-maintainability.plan-or-child-artifacts-diverge` |
| E15 | `unnecessary-abstraction-to-show-effort` | `already-covered-duplicate` | `review_command.py` | `architecture-maintainability.single-user-abstraction` |
| E16 | `widened-detector-inherits-legacy-fixer` | `question-bank` | `review_command.py` | `correctness.widened-enum-reaches-wrong-handler` |
| E17 | `additive-drift-reassert-via-generic-writer` | `question-bank` | `review_command.py` | `correctness.widened-enum-reaches-wrong-handler` |
| E18 | `user-endpoint-assumed-for-app-token-actor` | `question-bank` | `both` | `security.token-class-identity-mismatch` |
| E19 | `partial-final-ledger-suppresses-side-effect` | `question-bank` | `review_command.py` | `correctness.durable-sentinel-unverified-identity` |
| E20 | `prefiltering-malformed-finals-before-validation` | `semgrep-rule` | `both` | `saga.silent-skip-return-empty` |
| E21 | `grouping-ledgers-by-mutable-payload-identity` | `question-bank` | `review_command.py` | `correctness.durable-sentinel-unverified-identity` |
| E22 | `phase-grouping-overwrites-path-owned-evidence` | `question-bank` | `review_command.py` | `correctness.durable-sentinel-unverified-identity` |
| E23 | `dropping-orphan-or-broken-phase-records` | `semgrep-rule` | `both` | `saga.silent-skip-return-empty` |
| E24 | `mkdir-exist-ok-race-without-lstat-revalidation` | `question-bank` | `both` | `security.path-or-symlink-race-escapes-root` |
| E25 | `committed-evidence-counts-drift-from-gate` | `question-bank` | `review_command.py` | `correctness.generated-or-pinned-surface-drift` |
| E26 | `stale-generated-artifact-not-re-emitted` | `question-bank` | `review_command.py` | `correctness.generated-or-pinned-surface-drift` |
| E27 | `render-command-cited-without-digest-binding` | `question-bank` | `review_command.py` | `correctness.generated-or-pinned-surface-drift` |
| E28 | `required-verification-skips-into-green-null` | `semgrep-rule` | `both` | `saga.swallowed-error-return-ok` |
| E29 | `cross-package-shipped-skill-bump-omitted` | `question-bank` | `review_command.py` | `correctness.generated-or-pinned-surface-drift` |
| E30 | `bridge-package-bump-missing-version-proof` | `question-bank` | `review_command.py` | `correctness.generated-or-pinned-surface-drift` |
| E31 | `pin-migration-leaves-stale-fixtures-or-docs` | `question-bank` | `review_command.py` | `correctness.generated-or-pinned-surface-drift` |
| E32 | `workstation-local-state-mistaken-for-regression` | `already-covered-duplicate` | `review_command.py` | `testing.branches-on-environment` |
| E33 | `action-sha-pin-breaks-symbolic-tag-tests` | `question-bank` | `review_command.py` | `correctness.generated-or-pinned-surface-drift` |
| E34 | `provider-repo-validator-drops-generic-ledgers` | `semgrep-rule` | `both` | `saga.silent-skip-return-empty` |
| E35 | `pat-actor-lookup-fails-on-installation-token` | `question-bank` | `both` | `security.token-class-identity-mismatch` |
| E36 | `narrow-env-scrub-leaks-sibling-prefix-var` | `question-bank` | `review_command.py` | `testing.env-scrub-leaks-sibling-variable` |
| E37 | `deleting-hook-drops-authority-liveness-fence` | `question-bank` | `both` | `security.removed-guard-drops-fail-closed-check` |
| E38 | `content-only-retirement-guard-misses-file-path` | `question-bank` | `both` | `security.removed-guard-drops-fail-closed-check` |
| E39 | `posting-review-findings-under-wrong-identity` | `question-bank` | `both` | `security.token-class-identity-mismatch` |
| B01 | `synchronize-diff-reviewed-without-prior-findings` | `question-bank` | `review_command.py` | `correctness.parser-bypasses-sibling-paths` |
| B02 | `new-drift-kind-untested-on-resolution-actions` | `question-bank` | `review_command.py` | `correctness.widened-enum-reaches-wrong-handler` |
| B03 | `plan-review-ignores-legacy-partial-state-duplication` | `question-bank` | `review_command.py` | `correctness.durable-sentinel-unverified-identity` |
| B04 | `final-verdict-ignores-prior-inline-and-raw-reviews` | `question-bank` | `both` | `security.stale-head-or-closed-state-write` |
| B05 | `webhook-delivery-guid-used-instead-of-integer-id` | `already-covered-duplicate` | `review_command.py` | `correctness.api-contract.breaks-a-contract` |
| B06 | `abandoning-app-write-rail-on-hook-read-403` | `question-bank` | `both` | `security.token-class-identity-mismatch` |
| B07 | `human-credential-helper-used-for-app-git-fetch` | `question-bank` | `both` | `security.token-class-identity-mismatch` |
| B08 | `approving-closed-or-draft-pr-after-sync-race` | `question-bank` | `both` | `security.stale-head-or-closed-state-write` |
| B09 | `approving-opened-dispatch-for-already-merged-pr` | `question-bank` | `both` | `security.stale-head-or-closed-state-write` |
| B10 | `short-local-ref-used-instead-of-bot-app-slug` | `question-bank` | `both` | `security.token-class-identity-mismatch` |
| B11 | `carrying-old-wave-approval-onto-successor-head` | `question-bank` | `both` | `security.stale-head-or-closed-state-write` |
| B12 | `recheck-and-write-shell-lacks-fail-closed-exit` | `question-bank` | `review_command.py` | `correctness.required-check-skips-green` |
| B13 | `posting-formal-status-after-stale-head-fallback` | `question-bank` | `both` | `security.stale-head-or-closed-state-write` |
| B14 | `skipping-pre-write-open-unmerged-head-gate` | `question-bank` | `both` | `security.stale-head-or-closed-state-write` |
| B15 | `green-unit-tests-hide-release-surface-or-extra-gates` | `question-bank` | `review_command.py` | `correctness.generated-or-pinned-surface-drift` |
| B16 | `whitespace-only-shell-hook-fixtures-miss-operators` | `question-bank` | `review_command.py` | `correctness.parser-bypasses-sibling-paths` |
| B17 | `workflow-sha-pin-breaks-tag-assertions-or-runners` | `question-bank` | `review_command.py` | `correctness.generated-or-pinned-surface-drift` |
| B18 | `env-isolation-test-not-probed-with-sibling-poison` | `question-bank` | `review_command.py` | `testing.env-scrub-leaks-sibling-variable` |
| B19 | `partial-env-ignored-after-pinned-session-snapshot` | `question-bank` | `review_command.py` | `correctness.warm-snapshot-bypasses-validation` |
| B20 | `security-scan-conflates-test-fixtures-with-prod` | `question-bank` | `review_command.py` | `testing.test-fixture-masks-production-signal` |
| B21 | `provider-threaded-only-in-auto-path-not-manual-cli` | `question-bank` | `review_command.py` | `architecture-maintainability.narrow-predicate-duplicates-resolver` |
| B22 | `ledger-grouped-by-mutable-fields-not-key-filename` | `question-bank` | `review_command.py` | `correctness.durable-sentinel-unverified-identity` |
| B23 | `narrow-provider-repo-check-drops-shorthand-ledgers` | `semgrep-rule` | `both` | `saga.silent-skip-return-empty` |
