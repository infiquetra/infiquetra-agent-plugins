# Changelog

## [Unreleased]

## [0.6.0] - 2026-12-27

### Added

- `doc-review` has a sixth spec lens, `anti_dilution_and_proof_depth`. It blocks a plan or spec that
  delivers less than its source asked for, or whose named proof would not catch a cheaper substitute.
  The `blueprint_fidelity` and `spec_fidelity` lenses block the same weakening (#446).
- The review sweep goes through the bundled Fleet Core decision router. TypeSafe is still asked
  first. Fastino or Liquid is asked when TypeSafe cannot answer or its answer is uncertain, and only
  when that provider's key is set. The sweep's result gains `unpriced` and
  `second_opinion_unavailable` (#441).
- Issue #437 pitfall distillation (62 rows: 39 design-correctness + 23 council-review operations, reconciled 1-to-1 in `README.md`):
  - Two deterministic Semgrep rules strictly within the 6 `correctness.pattern.<name>` rows, registered in `scripts/review_calibration.py` `COMPONENTS` (keeping `review-calibration.json` at `corpus_run: "no-run"`), with paired positive and clean-negative `.py`/`.ts` fixtures verified end-to-end in both `review_command.py` and `security_scan.py`:
    - `references/semgrep/swallowed-error-return-ok.yaml` (`saga.swallowed-error-return-ok` -> `correctness.pattern.swallowed-error`)
    - `references/semgrep/silent-skip-return-empty.yaml` (`saga.silent-skip-return-empty` -> `correctness.pattern.silent-skip`)
  - 14 operator-approved generalized `question_bank.v1` additions across `correctness` (+6), `security` (+4), `testing` (+2), and `architecture-maintainability` (+2), stamped on `2026-12-27` via `question_banks.py approve --lens <lens>`.
  - `tests/test_pitfall_distillation_437.py` proving Semgrep `--test`, dual-runner execution (`review_command.py` + `security_scan.py`), deterministic finding identities, `review-records.schema.json` validity, `COMPONENTS` registration, `review_calibration.check()`, approved question-bank + `builder_record` loading, and `jev_sweep._eligible` diff-trigger selection across all 14 new questions.

### Changed

- `doc-review` passes the issue to the plan checker with `--issue` when the plan delivers one (#446).
- Bundle Fleet Core 0.38.0. Read-only surveys default to sonnet/high, and staffing knows the
  `verifier` role (#447, #449).

## [0.5.1] - 2026-12-12

### Fixed

- Bundle Fleet Core 0.37.1 for explicit request identification and token
  accounting in review inputs.
- Record Jev sweep and consequence request counts, failures, missing keys,
  response codes and exception classes in `review-run.json` under `jev_degraded`.
  A failed request leaves the reviewer's reproduced consequence in force.
  Older packets report unknown sweep counts.

## [0.5.0] - 2026-12-02

- Consolidate document readiness into five idea lenses, five spec lenses and four core issue lenses. Record evidence using `PASS`, `REVISE_WITH_QUOTE` and `BLOCK` on both review writers. Numeric `--score` calls remain available.
- Idea slug changes: `prior_art_check` is covered by `alternatives_explored`, `incentive_audit` by `stakeholder_coverage`, and `falsifiability` and `internal_consistency` by `assumption_audit`. Apply the concrete blocker criteria in each lens in place of `devils_advocate_blueprint`.
- Spec slug changes: `scope_unity` is covered by `blueprint_fidelity` and `measurement_plan` by `acceptance_testability`. Each lens carries its own blocker criteria in place of `devils_advocate_spec`.
- Issue slug changes: `issue_sizing` is part of `spec_fidelity`. `context_completeness` and `prerequisite_mapping` are core. Apply the four core blocker criteria in place of `devils_advocate_issue`.

## [0.4.3] - 2026-12-02

- Narrow the implicit descriptions for code and document reviews. Review setup,
  security review, and visual review now require explicit invocation.

## [0.4.2] - 2026-12-02

### Fixed

- Visual comparisons label each candidate with its image number in both orders.
  In custom rubrics, rename the `first` and `second` compare options to
  `candidate_a` and `candidate_b`, and update the compare prompt to use those names.
  A design reference stays in Image 1 while the candidates swap between Images 2 and 3.

## [0.4.1] - 2026-11-30

### Added

- `scripts/capture_control_plane_snapshot.py`: host-side, read-only pre-audit helper that writes `<run-dir>/env/control-plane-snapshot.json` (mode `0644`, atomic). GitHub (`gh api --method GET` only): repository settings, default-branch protection (`not_configured` on 404), rulesets with full rule definitions, deployment environments (reviewer types and ids only), Actions variables (values dropped for secret-like names or values; no `/secrets` endpoint), and self-hosted runners and runner groups. AWS (only with `--aws-profile`): `sts get-caller-identity` (Account and Arn only), IAM role trust policies and policy names, API Gateway REST and HTTP API throttling and usage plans, and CloudFront response-headers security policies. Every command is checked against a GET-only or AWS operation allowlist before it runs; Secrets Manager values and decrypted SSM parameters are refused. An expired SSO session, a missing CLI, or a 403/404 degrades that section and still exits `0`.
- `scripts/run_audit_phases.py`: drives an existing auditor Herdr terminal through three clean-thread chunks (`phases_1_2`, `phases_3_4`, `phases_5_6`) so the parent thread never auto-compacts into OpenAI error `20001326`. Chunks 2 and 3 (and a resumed chunk 1) open `/new` with a settle pause and send plain operational prompts that never invoke the skill macro, carrying parent hygiene and safety rules. Prompts embed peer repositories, the control-plane snapshot, and the Vite mirror recipe from the run directory. Waiting is event driven through `hc wait`; a `20001326` error resets the thread and resumes up to `--max-filter-resets` times, and any other failure exits non-zero with a JSON status. `--dry-run` prints the planned prompts and expected files.
- `scripts/prepare_audit_sandbox.py`: node targets record `node_module_paths` and `node_writable_modules_hint` in `sandbox-config.json`, a per-package recipe (symlink mirror of `/deps/<pkg>/node_modules` into `/tmp/<pkg>`, a source copy, and a run directory) that lets Vite and Vitest start on the first attempt while `/src` and `/deps` stay read-only. `sa_sandbox.py` is unchanged.

### Changed

- `ports/reviews.json`: added `capture_control_plane_snapshot.py` and `run_audit_phases.py` to `assessment.package_scripts` and `assessment.entrypoints`.

### Fixed

- `scripts/prepare_audit_sandbox.py`: when the repo root has no lockfile, discover nested lockfiles at depth 1–2 (skipping vendored, build, and cache directories, never following symlinks) and stage each node package separately into `<deps>/<rel_dir>/node_modules`. Local `file:` dependencies from `package.json` and the lockfile are copied into the stage after a repository-containment check, the smoke probe checks each `/src/<rel_lockfile>`, and `calibration.json` / `sandbox-config.json` record `lockfile`, `lockfiles`, and `packages`. Owner-executable staged files now also get world-execute so UID 65534 can run `node_modules/.bin` tools.
- `scripts/sa_sandbox.py`: `NODE_PATH` lists every staged `/deps/.../node_modules` directory (root first, then nested sorted by path).
- `scripts/prepare_audit_sandbox.py`: the post-staging permission pass checks each path once and calls `chmod` only when world read/execute bits are missing, instead of rewriting every inode. The default `--probe-timeout` is now 120 seconds (the sleep probe stays at 5), so container start right after a large staging run does not falsely fail `smoke` or `mem`.
- `scripts/sa_sandbox.py`: on timeout, the `docker run` client is killed and reaped before `docker rm -f`, which now has a 30-second timeout and one retry for errors other than `No such container`, so timed-out containers are no longer left in the `Created` state.

### Security

- `scripts/sa_sandbox.py`: `/out` is now always kernel-bounded and never a writable host bind mount. By default it is a 16 MiB `noexec` tmpfs whose contents are discarded. Promotion requires a predeclared allowlist (`allowlist=` / repeatable `--allow-artifact <relpath>`, nested safe paths allowed): `/out` then becomes an ephemeral 16 MiB tmpfs volume kept mounted by a read-only holder container. After the target exits and is removed, each allowlisted path is checked with `stat` in the holder, streamed with `docker cp`, verified as a single regular tar member in memory, staged through retained non-inheritable no-follow descriptors, and promoted. Unlisted files are never extracted. The target, holder, volume, descriptors, and scratch are always cleaned up.
- `scripts/sa_sandbox.py`: `promote_artifact()` repeats `fstat` after the bounded read and rejects a changed device, inode, mode, link count, or size, or a byte count that differs from the verified size. It also accepts nested allowlisted paths and retained `src_dir_fd` / `artifacts_fd` roots, and `promote_directory(..., allowlist=)` promotes only the allowlist. Legacy single-filename calls are unchanged.
- `scripts/prepare_audit_sandbox.py`: four more OS-enforced probes gate `SANDBOX_READY`. `disk_quota` fills the 16 MiB `/out` with three 8 MiB files until ENOSPC and checks `/out` noexec and `/tmp` 128 MiB. `cpu` checks the cgroup quota is at most one CPU and that two busy workers get throttled. `deps_ro` checks `/`, `/src`, and the deps mount are read-only and `/out` is noexec. `env` requires the container environment to equal the allowlist exactly while a host canary variable is set. `sandbox-config.json` records `writable_quotas` and `artifact_promotion`.
- `scripts/sa_sandbox.py`: the target and holder `docker run` commands both pass `--pull=never`, so a missing local image fails closed (exit 125) instead of reaching a registry. `scripts/prepare_audit_sandbox.py` records `"pull_policy": "never"` in `calibration.json` and `sandbox-config.json`, plus the local `image_id` (`sha256:...` from `docker image inspect`) when it can be read.
- `scripts/sa_sandbox.py`: target output can no longer exhaust host memory or Docker log storage. The target and holder `docker run` commands pass `--log-driver=none`. `run_sandbox()` reads stdout and stderr incrementally with `selectors` and non-blocking reads against a hard deadline, keeping at most `MAX_OUTPUT_BYTES` (1 MiB) per stream. A flood past the cap stops reading, closes the pipes, kills and reaps the `docker run` client, removes the container, promotes nothing, and returns exit `138` with `output_limit_exceeded=True` (a new `SandboxResult` field defaulting to `False`). `_kill_and_reap()` and the `docker cp` reader no longer call `communicate()`; they close the pipes, kill, and `wait()` with a timeout. The `docker run` client's stdin is `/dev/null`. When `--image` is omitted, `main()` runs the calibrated `image_id` from `sandbox-config.json` instead of the mutable `image` tag.
- `scripts/prepare_audit_sandbox.py`: a tenth probe, `output`, gates `SANDBOX_READY`. It floods 6 MiB to stdout and passes only when the run exits `138` with `output_limit_exceeded` set and no more than 1 MiB captured. `calibration.json` and `sandbox-config.json` record `log_driver` (`none`) and `max_output_bytes`.

## [0.4.0] - 2026-11-29

### Added

- `skills/visual-review/SKILL.md`: an engine-neutral visual review skill for any engine that can save a PNG (web with Playwright, `egui` or `wgpu`, Flutter, SwiftUI, Tauri). It caps repair at three evaluate and compare rounds. Each round starts from a checkpoint (a commit on the work branch, or a `git stash create` snapshot when the operator has uncommitted work), and a REVERT undoes only that round's files, so promoted rounds and operator edits are never discarded. It hands the operator the contact-sheet packet when progress stalls.
- `scripts/visual_review.py evaluate`: deterministic hygiene plus two System-1 calls. Call 1 sends `[Reference, Candidate]` with the noul and score questions. Call 2 sends the candidate alone with the boxes questions, as Liquid requires, and each located region is zoomed and inspected once more, up to the rubric's limit. Writes `.reviews/visual/<view>/{visual-run.json,report.md,contact-sheet.png}` and appends a `visual_verdict` to `visual-verdicts.jsonl`. A missing key, a provider failure, or a ledger or disk failure exits 2 with status `degraded` and no scores. `--offline-hygiene-only` runs hygiene alone as `mode: offline_hygiene_only`.
- `scripts/visual_review.py compare`: asks which version is better as `(Before, After)` and as `(After, Before)`. PROMOTE (exit 0) only when After wins, or ties with a hygiene gain, in both orders. REVERT (exit 1) on position bias, regression or a hygiene regression.
- `scripts/visual_review.py override`: records an operator's pass or fail against a `verdict_hash` already in the ledger.
- `references/visual-rubric.json` and `references/visual-rubric.md`: 16 questions (6 noul, 7 score, 3 boxes) and the compare question. Defaults: 3.8 out of 5 pass floor, hard fail on a defect question at 0.70, hygiene cap of 2.0. Every threshold can be changed without code edits.
- Bundled Fleet Core 0.36.0 modules `systemone_client` and `visual_verdict_log` under `runtime/_bundled/`.
- From #381 (PR #386): `scripts/visual_image.py` (standard-library PNG codec, contact sheets, outer 0 to 10 rulers, OKLCH and WCAG colour math), `scripts/design_twin.py` (Design Twin indexer) and `scripts/visual_hygiene.py` (palette drift, contrast, panel alignment, focal canvas, text wall and twin drift, with the isolated-capture guard), plus `visual_review.py index-ref`, `hygiene` and `contact-sheet`.

### Changed

- `ports/reviews.json`: `LIQUID_` is a credential prefix. `visual_review.py` is a package script and entrypoint, `skills/visual-review` is a skill unit, and `index-ref`, `evaluate`, `compare`, `contact-sheet` and `override` are mutating operations.

## [0.3.0] - 2026-11-29

### Added

- `scripts/sa_sandbox.py`: polyglot offline Docker sandbox runner (`python-uv`, `rust-cargo`, `node-pnpm`, `node-npm`) enforcing unconditional `--network none --read-only --cap-drop ALL --security-opt no-new-privileges --user 65534:65534`, cgroup memory/CPU/PID/fsize limits, bounded `/tmp` tmpfs (`noexec`), a separate `rust-cargo`-only `/work-exec` tmpfs (`exec,size=512m`), `env -i` inert allowlist, read-only `--peer-repo <slug>=<path>` mounts, 6 host slot locks (7th exits `75` without writing artifacts or scratch), `docker rm -f` timeout cleanup, and 11-step descriptor-relative `O_NOFOLLOW` artifact promotion.
- `scripts/prepare_audit_sandbox.py`: pre-Phase-1 ecosystem detector, zero-host-hook offline dependency stager (`--only-binary :all: --require-hashes`, `cargo fetch --locked` + `cargo vendor --locked`, `--ignore-scripts`), optional public-safe CodeArtifact staging flags, and 5 OS-enforced calibration probes (`smoke`, `mem`, `pids`, `sleep`, `disk`) gating `<run-dir>/env/SANDBOX_READY`.
- Updated `skills/security-review/SKILL.md` with the two-stage workflow (Stage 1 deterministic `security_scan.py` followed by Stage 2 multi-agent `security-audit` backed by `prepare_audit_sandbox.py` and `sa_sandbox.py`).

## [0.2.0] - 2026-11-20

### Added

- `scripts/builder_record.py` judges one builder-record file and merges a write onto an issue file under `--store-root`.

## [0.1.0] - 2026-11-19

### Added

- Standalone `reviews` package with `code-review`, `security-review`, `doc-review`, and `review-setup`.
- Review packets are written to `--out` or `.reviews/`. An issue number is optional report metadata.
- Security review keeps deterministic scanner results separate from reasoned findings.
- Document review runs the `idea`, `spec`, and `issue` rubrics without continuing into implementation.
- Review setup records tool status and Semgrep rule-pack digests under `~/.config/infiquetra/reviews/`, and reads `~/.saga/machine.json` when the new file is absent.
