---
name: security-review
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

Suggest `code-review` for a change range, `doc-review` for a plan, spec, or issue, and `review-setup` when a pin or the Semgrep rule-pack digest is missing.
