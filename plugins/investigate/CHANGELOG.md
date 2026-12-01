# Changelog

## [0.2.0] - 2026-12-01

### Added

- Inspect local Flight Bundles during evidence gathering with the six read-only `flight-mcp`
  tools or the application's `<app> flight` commands. Skip this step when no recording is available.
- Cite the flight ID, event range, and any inspected snapshot or blob in the debug report.

## [0.1.0] - 2026-11-19

### Added

- Initial standalone `investigate` package. Root-cause debugging skill with the causal-chain gate, pattern taxonomy, and debug report, and no run-record client.

### Fixed

- Confirmed defects open through mission-control or `gh issue create`, with the debug report linked as evidence.
