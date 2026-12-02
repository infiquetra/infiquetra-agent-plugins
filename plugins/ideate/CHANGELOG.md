# Changelog

## [0.2.0] - 2026-12-02

- Give each ideation frame its own evidence slice and draft titles independently before elaboration. Frames 3 and 5 can use sanitized public prior art.
- Record `cheapest_falsification_spike` on each survivor. Add the standalone `deep-research` skill for bounded, source-verified research.

## [0.1.1] - 2026-12-02

- Make idea generation available by explicit invocation.

## [0.1.0] - 2026-11-19

### Added

- Initial standalone `ideate` package. Grounded ideation skill with skill-local fail-open `shaping_judgments.py` and its Fleet Core modules.

### Fixed

- Judgment commands resolve `shaping_judgments.py` from the skill directory, not the repository working directory.
- Named-repo and context-library grounding check `~/workspace/infiquetra` clones before a remote read.
- `.ideate/runs/` scratch is gitignored.
