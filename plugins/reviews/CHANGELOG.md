# Changelog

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
