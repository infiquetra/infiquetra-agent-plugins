# Changelog

## [Unreleased]

### Fixed

- `scripts/prepare_audit_sandbox.py`: when the repo root has no lockfile, discover nested lockfiles at depth 1–2 (skipping vendored, build, and cache directories, never following symlinks) and stage each node package separately into `<deps>/<rel_dir>/node_modules`. Local `file:` dependencies from `package.json` and the lockfile are copied into the stage after a repository-containment check, the smoke probe checks each `/src/<rel_lockfile>`, and `calibration.json` / `sandbox-config.json` record `lockfile`, `lockfiles`, and `packages`. Owner-executable staged files now also get world-execute so UID 65534 can run `node_modules/.bin` tools.
- `scripts/sa_sandbox.py`: `NODE_PATH` lists every staged `/deps/.../node_modules` directory (root first, then nested sorted by path).
- `scripts/prepare_audit_sandbox.py`: the post-staging permission pass checks each path once and calls `chmod` only when world read/execute bits are missing, instead of rewriting every inode. The default `--probe-timeout` is now 120 seconds (the sleep probe stays at 5), so container start right after a large staging run does not falsely fail `smoke` or `mem`.
- `scripts/sa_sandbox.py`: on timeout, the `docker run` client is killed and reaped before `docker rm -f`, which now has a 30-second timeout and one retry for errors other than `No such container`, so timed-out containers are no longer left in the `Created` state.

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
