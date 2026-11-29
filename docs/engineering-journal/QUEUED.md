# Queued work - infiquetra-agent-plugins

## 2026-11-28 Fleet Core follow-up

### Share Jev follow-up routing when a catalog package needs it

**What it is.** A proposed `jev_chain.py` helper would route dependent questions
in code. Each follow-up would record its parent's verdict in a
`parent_verdict_hash` field. The helper would ask each control case more than
once with fresh requests and log the spread alongside the wording hash.

**Why deferred.** The question-writing guidance can be used directly. A consumer
with a concrete sequence of decisions will establish what the shared helper
and its verdict records need to support.

**Revisit when.** The first catalog package needs to bundle and call a multi-step
Jev helper. Use that package's follow-up and control cases to design and test it.
[Fleet Core question-craft issue](https://github.com/infiquetra/infiquetra-agent-plugins/issues/273)

## 2026-10-26 reviewer temp folder follow-up

### Give the Claude reviewer's non-Python tools a writable TMPDIR

**Priority.** P2. Deferred from the PR #291 repair pass.

**What it is.** The shell prefix sets `TEMP` and `TMP` to the reviewer's temp folder, which fixes
Python's `tempfile` only. Claude Code's command string exports its own sandbox temp folder as
`TMPDIR`, which the reviewer's settings deny, so Node, Go, Rust and `mktemp` still see an
unwritable `TMPDIR` in the reviewer sandbox. Their temp writes fail rather than land in the copy,
but a reproduction that needs a temp file fails in the reviewer and passes in finish's re-run,
which gives its commands a writable `TMPDIR`.

**Why deferred.** Making `TMPDIR` itself win means either rewriting Claude's command string,
which is fragile, or pointing Claude's own temp root somewhere writable. The 2.1.311 executable
says `CLAUDE_CODE_TMPDIR` moves that root, but that a path longer than about 30 bytes makes
child processes fall back to the default; one try with the reviewer's long folder path left
`TMPDIR` unchanged. A short path was not measured. The settings' sandbox temp behaviour was
last measured on Claude Code 2.1.292 (2026-10-06) and may be stale.

**Revisit when.** A reviewer reproduction in a language other than Python fails for want of a
temp folder, or before the next Claude reviewer probe record: re-measure `CLAUDE_CODE_TMPDIR`
with a short private path on the current Claude Code.

**Refs.** [Learning](LEARNINGS.md#a-shell-prefix-cannot-have-the-last-word-on-a-variable-the-vendor-sets-inside-the-command).

## 2026-10-14 review follow-up

### Muse stage command and observation hooks (ARCH-4)

**Priority.** P2. Deferred from the single issue #237 repair pass.

**What it is.** `stage_argvs`, `run_stage` and `assess` currently check the Muse
plan name to supply extra commands, parser retries, preparation and JSON
observations. Move those choices into `StageSpec` command data and optional
per-plan prepare/observe hooks, then remove those Muse name checks.

**Why deferred.** The change affects every client's generic stage engine without
changing current behaviour. This repair pass fixes attribution, staging safety
and validation first. The controller explicitly deferred this architecture item.

**Revisit when.** A second client needs extra stage commands or JSON observation.

**Refs.** [Repair decision](DECISIONS.md#keep-client-selection-explicit-refuse-muse-project-scope-and-defer-the-stage-engine-refactor).

## Remaining work from the custody move

- Revisit Grok's install identifier and OpenCode's skill discovery command at
  the next client assessment. The September run recorded blocked stages for both.
- Move site-specific `home-lab-ops` values and team-scaffold host specifications
  into an operator profile.
- Refit the repository tests for derived packages with synthetic fixtures where
  those tests still cover supported import tooling.
- Give Fleet Core's plugin-resolution tests a fixture root for sibling imports.
- Check the home-lab blueprint script and Hermes watched-repository list for
  references to the archived vendor catalog. The archive action itself is complete.
- The September run left a Grok cache for an unregistered marketplace. Check
  whether the cache still exists before considering manual cleanup.

## Mission Control follow-ups

Maintain these in [the authored Mission Control package](../../plugins/mission-control/README.md).
The [archived review](ARCHIVE.md#upstream-filings-raised-by-the-integrated-code-review-of-the-2152-resync)
preserves the original findings and measurements.

- **Schema lookup.** The default lookup in `_resolve_sdlc_schema` reads GitHub
  before the vendored schema. Tests opt out with `INFIQUETRA_SDLC_SCHEMA_OFFLINE=1`.
  Evaluate making the network read opt-in for ordinary callers and cover a missing
  `gh` executable.
- **Field option guidance.** Correct instructions that say `fields create-option`
  adds an option. It inspects the field. Direct writes through the project settings
  or `fields set-options --options-file` with the complete list and existing option IDs.
  Give automation a machine-readable result when inspection succeeds without a write.
- **Output formats.** Reject unsupported `--format` values for individual commands
  or implement the requested output. Cover `fields set-options` and
  `issue intent-envelope` alongside the handlers identified in the original review.
- **Mapping PR cleanup.** Handle a failure of `gh pr create` after `_open_mapping_pr`
  pushes its branch. Identify the branch in the error and clean up the failed attempt.
- **Board skill.** Bring its ten-board overview up to date with the 16 per-project
  boards in the package mapping.
- **Flow examples.** Document the package-relative script location and invoke
  `python3 scripts/sdlc_manager.py` in examples that currently assume a command on the path.
- **Label checks.** Distinguish an empty required-label catalog from a successful
  comparison in rollout gap analysis and the labels audit.

## P0

Nothing open. The one P0 this file carried shipped in `4c1d30f` and is recorded in
[ARCHIVE.md](ARCHIVE.md); it sat here reading "No repair has begun" through four review
cycles before anyone compared it to the tree.

## P1

### Declare the Python floor in the UniFi skills' frontmatter

**Priority.** P2. If a consuming client needs the Python requirement in skill
metadata, add `metadata.compatibility: python>=3.12` in the two authored
UniFi skills. The [floor tests](../../tests/test_python_floor.py) check its
value when present.

### The documented default site-profile runtime path is never read

**Author.** Jeff Cox and Claude

**Priority.** P1

**Effort.** One implementation unit spanning the portable profile contract, the discovery
and drift reporting that consume it, and the Claude adapter's loader, with their tests.

**Worth it when.** Before a second operator deploys a site profile on a host this
repository does not control. The Infiquetra instance is already covered by its deployment;
every other operator is not.

**Context.** The portable contract resolves a profile in this order: the
`UNIFI_SITE_PROFILE` environment variable, then the path remembered in `config.json`, then
no profile at all. The same contract separately documents
`${XDG_CONFIG_HOME:-~/.config}/infiquetra/unifi/site-profile.json` as the deployed runtime
default. Nothing reads that default directly. An operator who deploys a profile there
without also setting the environment variable silently gets discovery-only mode. This was
found during the pilot, when a correctly deployed profile produced `mode=discovery-only`
with zero subjects.

**Status update, 2026-08-22.** Closed for Infiquetra in the private `home-lab` repository
by having the Ansible deployment also write `config.json`, so the remembered rung resolves
the deployed file. The portable resolution order was deliberately left unchanged by
operator decision, which is what keeps this item open rather than shipped.

**Still open.** The general fix adds the default runtime path as a final resolution rung,
touching the portable site-profile module, the discovery and drift reporting that read it,
and the Claude adapter's `site_profile_loader.py`, each with its tests. Adding a rung
changes what an existing host resolves, so it is a contract change and not a patch.

**Refs.** [Resolution-order decision](DECISIONS.md#leave-the-portable-profile-resolution-order-at-two-rungs-and-close-the-infiquetra-gap-in-deployment),
[seam learning](LEARNINGS.md#every-unit-passed-its-own-tests-and-the-defect-lived-in-the-seam-between-two-correct-units),
[pilot plan](../plans/2026-08-21-unifi-fleet-core-portability-pilot-plan.md)

## P2

### Define the presentation-field list once

**Author.** Jeff Cox and Claude

**Priority.** P2

**What it is.** Issue #235 left the list of presentation fields in several places:
`PORTABLE_PRESENTATION_FIELDS` and `CLAUDE_PRESENTATION_FIELDS` in `scripts/check_repo.py`,
`CARRIED_PRESENTATION_FIELDS` in `scripts/import_vendor_package.py`, `PORTABLE_STRINGS` in
`scripts/sync_codex_packaging.py`, and `MUSE_UNSUPPORTED_KEYS` in `scripts/sync_marketplace.py`. The lists differ
partly by design (the last one also strips `types`, `outputStyles` and `agents`). `check_repo.py` also repeats
`CLAUDE_MANIFEST_RELATIVE`. Define the list once and derive the others from it.

**Revisit when.** A fifth presentation field is added, or any one of these lists changes.

### Move Muse staging into its own adapter script

**Author.** Jeff Cox and Claude

**Priority.** P2

**What it is.** Muse staging lives in `scripts/sync_marketplace.py`, which is the Claude marketplace generator.
Codex has its own `scripts/sync_codex_packaging.py`. Give Muse the same shape.

**Revisit when.** Issue #237 adds `install_client.py --client muse`, which is the operator entry point for
staging.

### Have the gate check the shape of the staged Muse manifest

**Author.** Jeff Cox and Claude

**Priority.** P2

**What it is.** `check_repo.py` only checks that staging succeeds and leaves no competing manifest. It does not
look at the staged `.claude-plugin/plugin.json` itself (no rejected key, list-shaped `skills` and `commands`).
Only `MuseValidationTests`, which needs the `muse` CLI and is skipped in continuous integration, checks that.

**Revisit when.** The unit test that seeds every rejected key (`StageMusePluginTests`) proves insufficient, or a
Muse release changes what it rejects.

### Stage tracked files only

**Author.** Jeff Cox and Claude

**Priority.** P2

**What it is.** Staging copies the package directory as it sits on disk, so an untracked or ignored file in a
package would reach a Muse install. Only `__pycache__` and `.pytest_cache` are skipped today. Copy the files
`git ls-files` lists instead.

**Revisit when.** Before `build/muse-marketplace` becomes an install source in issue #237.

## P3

No items.

## Maybe

### Keep the matrix binding an identity check; do not add an execution-proof gate

**Author.** Jeff Cox

**Priority.** Maybe

**Effort.** None. Recording only.

**Worth it when.** Only if a later operator separately decides that
proving stage execution needs a new evidence mode. Not as a repair of
cycle-two open item O7.

**Recording only.** This entry records an operator ruling. No repair has
begun, and none is authorized. The finding is a non-blocking evidence
limitation, not a new gate. Do not add a blocking check. Do not weaken
the existing matrix binding.

**Context.** Ox Alpha finding F6, consensus O7: the matrix binding proves
the recorded digest identifies the shipped tree. It does not prove the
forty stages were actually executed against that tree — identity is not
execution. The approved plan already requires real runtime execution and
readback in specific places, so a new validator would duplicate intent
the machine still could not enforce:

- Plan unit U11, with requirements R22 and R43: the operator-run
  ten-client, forty-stage assessment (placement, discovery, load,
  invocation) recorded in
  [`docs/evidence/2026-08-22-unifi-compatibility-matrix.md` (superseded)](../evidence/2026-08-22-unifi-compatibility-matrix.md).
- Plan unit U9, requirement R40: post-activation installed-version and
  digest readback.
- Plan unit U9, requirement R41: a fresh client session proving the
  three profile states, recorded in
  [`docs/evidence/2026-08-22-unifi-post-activation-readback.md` (superseded)](../evidence/2026-08-22-unifi-post-activation-readback.md).

**Guardrail.** Do not invent a broader new gate. Do not add a blocking
check. Do not weaken `check_package_binding`.

**Refs.**
[identity-is-not-execution learning](LEARNINGS.md#a-bound-digest-names-the-tree-not-the-forty-stages-that-assessed-it),
[binding decision](DECISIONS.md#bind-a-current-matrix-to-the-tree-it-assessed-and-make-supersession-the-only-exemption),
[pilot plan](../plans/2026-08-21-unifi-fleet-core-portability-pilot-plan.md),
[Ox Alpha F6](../reviews/2026-08-22-code-review-cycle2-ox-alpha-max.md),
[cycle-two consensus O7](../reviews/2026-08-22-code-review-cycle2-consensus.md).

When work ships or is rejected, move the complete entry to
[ARCHIVE.md](ARCHIVE.md); do not silently delete it.
