# Changelog

## [0.3.0] - 2026-12-27

### Added

- A plan maps every upstream requirement and every acceptance criterion of its issue to a unit, in
  an `## Origin Coverage` table. Each row names a proof type and the shortcut it rules out. The
  checker refuses a plan without the table, unless the plan says `Origin: _standalone_` (#446).
- `check_plan.py --issue <file>` checks that every acceptance checkbox of the issue has a row (#446).
- The checker refuses work that is cut as a "Known limit" or because another unit owns the file,
  also when the plan says so in plain words. Order the units, add a Combine unit, or cite the
  operator's ruling (#446, #448).

### Changed

- The skill says when a unit is done: its tests pass, and each of its rows has the proof it names.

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
