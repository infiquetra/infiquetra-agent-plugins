# Changelog

## [0.2.1] - 2026-12-27

### Fixed

- The bundled TypeSafe client identifies itself, because the service rejected Python's default
  identifier, and reports why a request failed (#434).
- The bundled client asks for the pinned model `jev-1.16.0` instead of the moving `jev-latest`. It
  refuses a redirect that leaves HTTPS, and drops every credential header when a redirect changes
  host (#441).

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
