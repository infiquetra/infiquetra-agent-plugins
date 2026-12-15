# Changelog

## [0.1.0] - 2026-12-15

### Added

- `hermod-qa` package: the `qa-manifest`, `qa-dispatch` and `qa-repro` skills, the Claude
  `/qa-onboard`, `/qa-dispatch` and `/qa-repro` commands, and `scripts/hermod_qa_cli.py`.
- `manifest init` and `manifest validate` for `.qa/manifest.yaml`, checked against a pinned copy
  of team-hermod's `schemas/qa-manifest.v1.json` (team-hermod#58) and its fail-closed rules.
- `dispatch`, which prints a data-only `qa:intake` issue envelope and never files it.
- `repro verify`, `stage` and `run`, which match team-hermod's signed repro manifest contract
  (team-hermod#60) and reject with exit 2 before anything is staged or run.

### Security

- Review repair for PR #436. Staging stays inside the `--cwd` repository with no symlinked
  component, is atomic, and never reuses an existing directory. A `tests/` origin must be
  committed in a Git checkout. The signed `result.json` must record 3/3. Runs select exactly
  the staged spec, re-hash it before every run, and are scored from Playwright's JSON report:
  a setup failure exits 3 and never counts as reproduced. Output, errors and runner output are
  redacted, including short bearer tokens and cookies. Bare hosts, IP literals, localhost and
  public suffixes such as `qa.co.uk` fail closed. YAML anchors on keys and oversized JSON
  numbers are refused. `spec_links` accept infiquetra GitHub links. The Claude commands treat
  their arguments and every file as untrusted data and run a nonprod scope check before replay.
