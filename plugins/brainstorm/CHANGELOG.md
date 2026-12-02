# Changelog

## [0.2.0] - 2026-12-02

- Keep proposed requirements in chat until scope confirmation or an explicit request to save a draft. Resume existing drafts and preserve the original activity when promoting them.
- Load detailed intake and dialogue prompts on demand. Accept the survivor's falsification check as input.

## [0.1.1] - 2026-12-02

- Clarify when to turn a selected idea into requirements.

## [0.1.0] - 2026-11-19

### Added

- Initial standalone `brainstorm` package. Requirements-shaping skill with an inlined slugify helper and skill-local fail-open judgments.

### Fixed

- Judgment commands resolve `shaping_judgments.py` from the skill directory, not the repository working directory.
- `.brainstorm/scratch/` is gitignored.
