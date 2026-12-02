---
name: security-review
disable-model-invocation: true
description: Audit one committed repository tree for security issues, keeping scanner output separate from reasoned findings. Use when someone asks for a security review, a security scan, a vulnerability sweep, or a trust-boundary review. Suggest code-review for a diff or pull request, doc-review for a plan, spec, or issue, and review-setup when scanner pins or the Semgrep rule-pack digest are missing.
---

# Security Review

Two sections, kept apart, with an optional Stage 2 offline Docker sandbox for deep multi-agent security audits.

## Stage 1: Deterministic Scanner Results

Run the committed-tree scanner. It reads the selected commit through Git, builds a disposable snapshot, and leaves the target untouched.

The script is `scripts/security_scan.py` at the package root, two directories above this skill. Run that file by its path. Do not resolve the script from the repository checkout you are editing: a standalone install is not that repository's working directory.

```bash
# SKILL_DIR is the directory that contains this SKILL.md.
# CLAUDE_PLUGIN_ROOT is the package root when the package is installed.
if [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  S="$CLAUDE_PLUGIN_ROOT/scripts/security_scan.py"
else
  S="$SKILL_DIR/../../scripts/security_scan.py"
fi
python3 "$S" --repo <repository> --output <results-directory>
```

Exit `0` means every applicable row finished clean. Exit `1` means every applicable row finished and at least one finding was reported. Exit `2` means an applicable row was incomplete or degraded. Incomplete takes precedence over findings. Do not treat exit `2` as a clean audit.

Read `summary.md` and `summary.json`. Report those rows, findings, unscanned submodules, and gaps under the heading **Deterministic Scanner Results**. Quote the scanner. Do not put hypotheses in that section.

Optional flags: `--commit`, `--profile`, `--include-synthesized cdk-nag`, `--include-synthesized checkov-cdk`, `--timeout`.

## Reasoned Security Findings

After the scanner result is recorded, reason about the same committed tree under the heading **Reasoned Security Findings**. Cover trust boundaries, authentication, authorization, injection, secret handling, and data-flow exposure. Label each item as reasoned. A reasoned item does not change the scanner exit code and does not appear inside Deterministic Scanner Results.

## Stage 2: Deep Multi-Agent Security Audit (Offline Docker Sandbox)

When a repository needs deeper multi-agent security auditing and local runtime verification of candidate findings (for example, invoking an external `security-audit` skill), run Stage 2 only after pre-flight calibration produces `<run-dir>/env/SANDBOX_READY`.

### 1. Pre-Phase-1 calibration (`scripts/prepare_audit_sandbox.py`)

`prepare_audit_sandbox.py` auto-detects the ecosystem from the committed lockfile (`uv.lock` -> `python-uv`, `Cargo.lock` -> `rust-cargo`, `pnpm-lock.yaml` -> `node-pnpm`, `package-lock.json` -> `node-npm`), stages offline dependencies with zero host package install/build hooks (`--only-binary :all: --require-hashes` for Python, `cargo fetch --locked` + `cargo vendor --locked` for Rust, `--ignore-scripts` for Node), and runs 10 OS-enforced calibration probes inside Docker (`smoke`, `mem`, `pids`, `sleep`, `disk`, `disk_quota`, `cpu`, `deps_ro`, `env`, `output`). The `output` probe floods 6 MiB to stdout and passes only when the host stops reading at the 1 MiB cap and the run exits `138`. `sandbox-config.json` records the writable quotas, the artifact-promotion contract, `pull_policy` (`never`), the local `image_id`, `log_driver` (`none`), and `max_output_bytes`.

`<run-dir>/env/SANDBOX_READY` is written **only** when all 10 probes pass. Do not execute untrusted target code before `SANDBOX_READY` exists.

```bash
if [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  PREP="$CLAUDE_PLUGIN_ROOT/scripts/prepare_audit_sandbox.py"
  SANDBOX="$CLAUDE_PLUGIN_ROOT/scripts/sa_sandbox.py"
else
  PREP="$SKILL_DIR/../../scripts/prepare_audit_sandbox.py"
  SANDBOX="$SKILL_DIR/../../scripts/sa_sandbox.py"
fi

# Pre-flight calibration (add --peer-repo <slug>=<path> for read-only sibling repos)
python3 "$PREP" --run-dir <run-dir> --repo <repository> \
  --peer-repo contracts=/path/to/example-org-contracts
```

Optional public-safe staging flags for private package indexes: `--aws-profile`, `--codeartifact-domain`, `--codeartifact-domain-owner`, `--codeartifact-repository`, `--aws-region`. For `python-uv` targets, the Linux wheel platform (`manylinux2014_aarch64` vs `manylinux2014_x86_64`) and CPython ABI version are auto-detected from the container image architecture/tag (overridable via `--wheel-platform` and `--python-version`). Ephemeral tokens are used only during host staging and are never written to disk or passed into containers.

For `node-npm` and `node-pnpm` targets, `sandbox-config.json` also records `node_module_paths` and `node_writable_modules_hint`. Vite and Vitest write `<config>.timestamp-*.mjs` beside `vite.config.*` and create `node_modules/.vite-temp`, so they fail with `EROFS` against the read-only `/src` and `/deps`. The hint gives each package a verified recipe that works on the first attempt while `/deps` stays read-only: mirror the staged modules into `/tmp` as symlinks (`mkdir -p /tmp/<pkg>/node_modules && cp -as /deps/<pkg>/node_modules/. /tmp/<pkg>/node_modules/`), copy the package source beside the mirror, and run Vitest from `/tmp/<pkg>`. The mirror alone, run from `/src`, still fails. The root package mirrors to `/tmp/node_modules`. The source copy counts against the 128 MiB `/tmp` quota, so copy only what the test needs for a large package. `sa_sandbox.py` itself is unchanged.

Optionally, before Phase 1, record the deployment controls the source tree cannot show with `scripts/capture_control_plane_snapshot.py`. It writes `<run-dir>/env/control-plane-snapshot.json` (mode `0644`, atomic) using only read-only calls: `gh api --method GET` for repository settings, default-branch protection, rulesets, deployment environments, Actions variables (values kept only for names and values that do not look like secrets; no `/secrets` endpoint is ever called), and self-hosted runners and runner groups; and, when `--aws-profile` is given, `aws sts get-caller-identity` followed by IAM role trust policies and attached and inline policy names, API Gateway REST and HTTP API throttling and usage plans, and CloudFront response-headers security policies. Secrets Manager values and decrypted SSM parameters are never read. A missing CLI, an expired AWS SSO session, or a GitHub 403/404 is recorded as `unavailable` or `not_configured` for that section, and the script still exits `0`.

```bash
SNAP="${CLAUDE_PLUGIN_ROOT:-$SKILL_DIR/../..}/scripts/capture_control_plane_snapshot.py"
python3 "$SNAP" --run-dir <run-dir> --repo-dir <repository> \
  [--aws-profile <profile> --aws-role-prefix <prefix> \
   --apigw-name-filter <substr> --cloudfront-comment-filter <substr>]
```

When launching an isolated multi-agent audit session through the workstation launcher, use the matching contract:

```bash
agents --security-audit [--audit-run <run-dir>] [--no-audit-preflight] [--no-herdr] (codex|claude) [--company-account]
```

### 2. Zero-egress runtime verification (`scripts/sa_sandbox.py`)

Every verification harness or target test runs through `sa_sandbox.py` with unconditional container hardening:

- `--pull=never --log-driver=none --network none --read-only --cap-drop ALL --security-opt no-new-privileges --user 65534:65534` (a missing local image fails closed with exit `125`; Docker keeps no daemon-side log of target output)
- `--memory 1g --memory-swap 1g --cpus 1 --pids-limit 64 --ulimit fsize=67108864:67108864`
- Bounded `/tmp` tmpfs (`rw,noexec,nosuid,nodev,size=128m`), plus a separate bounded `/work-exec` tmpfs (`rw,exec,nosuid,nodev,size=512m`) strictly for `rust-cargo` so `cargo test --offline` executes while `/tmp` remains `noexec` and `/src` + `/cargo-vendor` stay read-only
- Bounded `/out` (`noexec`, 16 MiB tmpfs); no writable host directory is ever bind-mounted
- `env -i` inert allowlist (zero host credentials)
- Read-only `/src:ro` and optional `/peers/<slug>:ro` mounts via `--peer-repo <slug>=<path>`
- 6 host-wide per-user concurrency slot locks (defaulting to a mode `0700` per-UID lock directory under the system temp root, overridable via `--lock-dir` or `SA_SANDBOX_LOCK_DIR`, so concurrent audit runs contend on the same 6 host slots and a 7th exits `75` without writing to `scratch/` or `artifacts/`)
- Hard timeout enforcement with `docker rm -f` cleanup in `finally`
- Bounded output capture: stdout and stderr are each read incrementally and capped at 1 MiB on the host; a flood past the cap kills and removes the container, promotes nothing, and exits `138`
- When `--image` is omitted, the calibrated `image_id` (`sha256:...`) from `sandbox-config.json` is used instead of the mutable image tag
- Allowlist-only artifact promotion: nothing leaves `/out` unless predeclared with repeatable `--allow-artifact <relpath>`. With an allowlist, `/out` is an ephemeral 16 MiB tmpfs volume kept mounted by a read-only holder container; after the target exits and is removed, each allowlisted file alone is inspected, streamed with `docker cp`, verified as a single regular tar member, staged through retained no-follow descriptors, and promoted into `<run-dir>/agents/<agent-id>/artifacts/` with a post-read `fstat` identity and size check (rejecting symlinks or symlinked path segments, hardlinks, FIFOs, devices, duplicates, path traversal, files over 256 KiB, and cumulative per-agent outputs over 4 MiB)

```bash
python3 "$SANDBOX" --run-dir <run-dir> --agent-id verifier-1 --timeout 60 \
  --allow-artifact result.json -- \
  sh -c 'python3 -m pytest -q > /out/result.json'
```

### 3. Phase-boundary driver (`scripts/run_audit_phases.py`)

A long audit in one Codex thread eventually triggers automatic compaction of the parent thread, which can stall the turn with OpenAI API error `20001326`. `run_audit_phases.py` drives an existing auditor Herdr terminal through three chunks, each in a fresh thread:

1. `phases_1_2`: Phases 1-2 only; writes `run-metadata.json`, `architecture.md`, `coverage-ledger.json`, and `scratch/phase3_manifest.json`, then stops.
2. `phases_3_4`: opens `/new`, validates every Phase 3 candidate, writes `findings.json`, passes `validate-findings.cjs` and `validate-coverage-ledger.cjs`, and writes `scratch/phase5_manifest.json`.
3. `phases_5_6`: opens `/new`, independently verifies every `confirmed` and `needs_validation` record, re-runs both validators, writes `REPORT.md`, `FINDINGS-DETAIL.md`, and `NEEDS-VALIDATION.md`, and sets `run_status` to `complete`.

Chunks 2 and 3 get a plain operational prompt (tool calls only, no chat prose) that never invokes the skill macro or re-reads the attack-class catalog. Every prompt carries the run's read-only context: peer repositories from `sandbox-config.json`, the control-plane snapshot when present, the Vite mirror recipe for node targets, and the `SANDBOX_READY` rule. After each chunk the driver checks the expected files, re-runs both validators on the host, and after chunk 3 checks that the target's `git status --porcelain` is empty.

Waiting uses `hc wait --timeout` (no sleep loop). On a timeout it checks the terminal once with `hc get` and waits again, up to `--chunk-timeout` seconds per chunk. When the agent stops in an error state and the last 30 lines contain `20001326`, it opens `/new` and resends the chunk in resume mode, at most `--max-filter-resets` times (default 3). Any other error, a blocked prompt, a missing file, a failing validator, or an exhausted cap exits non-zero with a JSON status.

```bash
DRIVER="${CLAUDE_PLUGIN_ROOT:-$SKILL_DIR/../..}/scripts/run_audit_phases.py"
python3 "$DRIVER" --target <auditor-terminal> --run-dir <run-dir> --repo <repository> \
  [--profile standard|deep|quick] [--start-chunk 1|2|3] [--dry-run]
```

Suggest `code-review` for a change range, `doc-review` for a plan, spec, or issue, and `review-setup` when a pin or the Semgrep rule-pack digest is missing.
