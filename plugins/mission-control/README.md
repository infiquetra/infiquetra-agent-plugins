# mission-control portable package

Portable Agent Plugins 1.0 package for managing the software development
lifecycle on Infiquetra's 18 active per-project `stage_flow` boards,
#4 and #10–#26 (upstream plugin version 2.21.0).
This tree is authored in this repository from the import of
`infiquetra-claude-plugins` (a retired, archived repository; this one is the only
plugin source) at `acc99fe7`. The package version is 2.24.3.
It does not ship `PROVENANCE.json`; the pin is the changelog entry above
the 2.21.0 history.

The shared CLI is `scripts/sdlc_manager.py`. Three Agent Skills document
slices of it. Claude-only files live under `com.infiquetra.claude/`.

`/issue [type]` is the Claude command for issue creation. The script verbs
are `issue prepare` and `issue create-prepared`.

## What is in the package

| Path | What it is |
|---|---|
| [`plugin.json`](plugin.json) | Agent Plugins 1.0 manifest |
| [`CHANGELOG.md`](CHANGELOG.md) | Version history, including the import pin |
| [`fleet-bundle.json`](fleet-bundle.json) | Fleet Core modules this package loads |
| `scripts/sdlc_manager.py` | The shared CLI |
| `scripts/board_census.py` | Board-schema census |
| `scripts/check_pagination.py` | Pagination check for `gh api` list calls |
| `scripts/sync_template_docs.py` | Regenerates the issue-template reference from infiquetra-sdlc |
| `scripts/executor_profile_lint.py` | Executor-profile lint over the bundled tier palette |
| `scripts/qa_directive.py` | QA Directive checks and the team-hermod intake compiler; imported by the CLI, not a second entrypoint |
| `scripts/issue_audit.py` | Issue audits: check, whole-goal readiness (`--goal-readiness`), contained reviewer, and list; reached through `sdlc_manager.py issue audit-*` |
| `scripts/six_state_view.py` | Read-only six-state operator board projection; reached through `sdlc_manager.py board view --six-state` |
| `scripts/triage_suggest.py` | Advisory triage judgments; imported by the CLI, not a second entrypoint |
| `skills/` | The three skills below |
| `config/` | Vendored board and workflow configuration |
| `com.infiquetra.claude/` | Claude adapter: manifest, four commands, `sdlc-operator` agent |
| `tests/` | This package's pytest suite |

## Skills

| Skill | Activates when... |
|---|---|
| [`issues`](skills/issues/SKILL.md) | Issue creation, the five issue types, prepared drafts, and Team Mimir intake |
| [`board-ops`](skills/board-ops/SKILL.md) | Triage, board discovery, card movement, project fields, sub-issue links, and standup |
| [`board-admin`](skills/board-admin/SKILL.md) | Explicit requests for label administration, metrics, and milestones |

Use `config show` for current board keys and `flow discover-project --repo <repo>`
for repository routing. The four Claude commands remain `/issue`, `/board`,
`/triage`, and `/metrics`.

## How a harness runs it

From this package root, the directory that contains `scripts/` and `skills/`:

```text
python3 scripts/sdlc_manager.py --help
```

A skill-scoped harness (OpenCode or Hermes) installs a skill
directory and follows that skill's commands. Those commands use the same
package-root invocation.

Claude Code installs the package root. The root `.claude-plugin/plugin.json`
points at `com.infiquetra.claude/` for commands and the agent, and at
`skills/` for the skills. Adapter commands set:

```bash
SCRIPT="$CLAUDE_PLUGIN_ROOT/scripts/sdlc_manager.py"
```

`scripts/` stays at the package root, so that variable still names the CLI.
The catalog requires `python>=3.12`.

## Read-only and GitHub-mutating subcommands

Every GitHub access goes through the `gh` CLI. The split recorded in
[`ports/mission-control.json`](../../ports/mission-control.json):

| Group | Read-only against GitHub | Mutates GitHub |
|---|---|---|
| `board` | `view` (incl. `--six-state`), `wip`, `standup`, `discover-fields` | `add`, `move`, `archive` |
| `issue` | `prepare`, `intent-envelope`, `invalidate-bogus-objectives`, `audit-check` (incl. `--goal-readiness`), `audit-list`, `audit-run --dry-run` | `audit-run`, `create`, `create-prepared`, `approve`, `close`, `reopen`, `comment`, `label-add`, `label-remove` |
| `labels` | `audit` | `deploy`, `auto-label`, `sync-fields` |
| `fields` | `discover`, `create-option` | `set-options` |
| `metrics` | `cycle-time`, `throughput`, `wip-age`, `column-time` | — |
| `milestones` | `list`, `progress` | `create`, `link` |
| `rollout` | `status`, `gap-analysis` | `deploy-labels`, `deploy-templates`, `deploy-all` |
| `flow` | `field-options`, `discover-project`, `validate-card`, `compile-qa-intake` | `set-field`, `assign-mimir`, `link-sub-issue`, `unlink-sub-issue`, `verify-label`, `repair-window` |
| `config` | `show`, `show-defaults`, `init-defaults` | — |
| `audit-ingest` | Default preview or `--dry-run` | `--apply` |

`issue prepare` writes a local draft. `config init-defaults` writes a local
defaults file. `issue invalidate-bogus-objectives` appends to the local
verdict log. `flow repair-window` adds or removes the repair-window label
and posts a comment. When `issue create-prepared` meets an unmapped
repository it opens a mapping pull request (`_open_mapping_pr` in the
descriptor): real `git` worktree add, commit, and push, plus `gh pr create`.

## Filing audit findings

Run `python3 scripts/sdlc_manager.py audit-ingest --findings findings.json --repo OWNER/REPO --objective OPTION`
from the package root to preview a validated security-audit report. The command reads
the repository's mapped board, checks the existing field options and required labels,
and prints the proposed issue bodies. Use an Objective that already exists on the board.

| Verdict | Issue and labels | Board fields |
|---|---|---|
| `confirmed` | Defect with `defect` and `needs-plan` | Shaping / Defining requirements, with Priority P0 for critical, P1 for high, P2 for medium and P3 for low or informational |
| `needs_validation` | Exploration with `exploration` and `research` | Intake / Triage |
| `rejected` | Skip, or retire a matching open exploration with `--retire-rejected` | Retro / Ready to close on retirement |

Use `--apply` to execute the previewed actions and provision any missing labels from
the canonical label configuration. Retirement records the disposition
before closing the issue as `NOT_PLANNED`. The command compares exact fingerprint
markers across open and closed issues and reads back each item after setting its fields.
If a run stops partway through, rerun the same command to finish pending items.
Run one apply per repository at a time. GitHub issue creation and fingerprint lookup
are separate requests.

## Auditing issues before planning

`issue audit-check`, `issue audit-run` and `issue audit-list` say whether an issue has been
reviewed by a model that did not write it. [The issue audit](skills/issues/references/issue-workflow.md#issue-audit)
explains the states and options.

The reviewer reads text that anybody may have written, so it runs contained. Before every
audit the command proves, without AI, that a write, a read outside the audit folder and a
network connection all fail under the reviewer's own settings, and it refuses to start if
one succeeds. The proof covers the sandbox settings only. The reviewer's other tools, such as
mail, web search and file tools, are switched off by its start options, and the proof does
not test that. For Codex the proof uses `codex sandbox`. For Claude it runs the real `claude`
program with the reviewer's own options against a small local server that takes the model's
place and orders the test commands. The reviewer gets only a short list of environment
variables, so no API key can end up in a posted comment.

## Sending a card to team-hermod for testing

`### QA Directive` is an optional card section that says who tests the change. It takes one
`key: value` per line: `mode` (`hermod`, `self-verify` or `none`), `environment` (`nonprod` or
`staging`), `bench_tags`, `personas`, `journeys` and `regression_ring`. A card labeled
`qa:required` must have one, with mode `hermod` or `self-verify`. Leaving out `regression_ring`
means true; a blank value is refused. Never put a password, token or access code in it:
validation refuses the card and does not repeat the value.

When the mode is `hermod`, this command prints the request that team-hermod takes:

```text
python3 scripts/sdlc_manager.py flow compile-qa-intake --repo REPO --number N --build REF [--format json]
```

`--build` names the commit, version or nonprod URL to test. The default output is the Markdown
intake brief, and `--format json` prints the job payload. The command reads the issue, writes
nothing to GitHub, and prints no request when the card fails validation.

## Authentication and environment

- `gh` must be installed and authenticated. The scripts do not read a token
  themselves. `gh` honors `GH_TOKEN`, `GITHUB_TOKEN`, and `GH_HOST`.
- `INFIQUETRA_SDLC_PATH` names an infiquetra-sdlc checkout. The script
  documents the path it uses when the variable is unset.
- `TYPESAFE_API_KEY` is required only for `--suggest`. When it is unset, the
  advisory path reports that and does not fail the command.
- `sync_template_docs.py` imports PyYAML at module scope.
  `sdlc_manager.py` imports PyYAML inside Team Mimir coverage validation and
  names PyYAML in the error if the import fails.

## Configuration resolution

- **Workflow schema** (`config/sdlc-schema.json`) — the `gh` API read of
  infiquetra-sdlc on `main` first, then the vendored file, then a local checkout.
- **Project mappings** — the `INFIQUETRA_SDLC_PATH` checkout, then the vendored
  file, then the `gh` API.
- **Board schema** — vendored `config/board-schema.json`.
  `board_census.py --check` reports drift; `--write` regenerates the file.

## Fleet Core bundle

The CLI loads `intent_envelope`, `plugin_resolution`, `typesafe_client`, and
`jev_log`. Those modules load `tier_resolver`, `tier_palette`,
`retry_backoff`, and `staffing.json`. `executor_profile_lint.py` loads
`tier_palette`. `fleet-bundle.json` declares that set.
[`scripts/bundle_fleet_module.py`](../../scripts/bundle_fleet_module.py)
writes `scripts/_bundled/`. This package does not ship `fleet_commons_shim`.

The Fleet Core source is [`plugins/fleet-core/`](../fleet-core/README.md).

## Validation

From the repository root. The probes below parse arguments and do not call
GitHub.

```bash
python3 scripts/bundle_fleet_module.py --check
python3 scripts/check_repo.py
python3 plugins/mission-control/scripts/sdlc_manager.py --help
python3 plugins/mission-control/scripts/board_census.py --help
python3 plugins/mission-control/scripts/check_pagination.py --help
python3 plugins/mission-control/scripts/sync_template_docs.py --help
python3 plugins/mission-control/scripts/executor_profile_lint.py --help
python3 -m pytest plugins/mission-control/tests -q
```

## Further reading

- [Port descriptor](../../ports/mission-control.json)
- [Changelog](CHANGELOG.md)
- [Portable Fleet Core](../fleet-core/README.md)
- [Repository commands](../../AGENTS.md)
