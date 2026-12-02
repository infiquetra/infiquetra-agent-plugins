# Changelog

## [0.2.1] - 2026-12-02

- Codex patch events now run the advisory plan checker. Archiving a plan under
  `docs/plans/completed/` completes silently in both harnesses.

## [0.2.0] - 2026-12-02

- Keep single-seat, single-session changes of up to two files in chat unless they change a schema or a foreign function interface.
- Check declared write targets across ordered units with `--check-lanes`. Archive merged plans under `docs/plans/completed/` with `--archive`.

## [0.1.1] - 2026-12-02

- Clarify when to break a change into implementation and verification steps.

## [0.1.0] - 2026-11-19

### Added

- Standalone `plan` package: auto-triggered planning guidelines in `skills/plan/SKILL.md`, the standard-library checker `skills/plan/scripts/check_plan.py`, and a Claude `PostToolUse` advisory hook that runs only when a `docs/plans/*.md` file is written.
