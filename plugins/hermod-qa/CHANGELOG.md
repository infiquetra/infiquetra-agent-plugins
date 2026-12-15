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
