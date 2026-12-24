# Changelog

## [0.1.0] - 2026-12-24

### Added

- Initial standalone `verify` package. Explicit-only outcome verification in two modes: builder pre-PR, and independent verifier on a merged result from another vendor.
- `outcome-receipt.v1` template with every receipt field and the truth-table layout.
- `check_verify_receipt.py`, a standard-library checker that validates a receipt against Git, a trusted expected inventory, and a pinned issue snapshot. It writes nothing and reads no credentials.
- Port descriptor and marketplace entries for the Claude, Codex, and Muse catalogs, on the full and lean tiers.
