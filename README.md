# Infiquetra Agent Plugins

Portable Agent Skills, Agent Plugins, and vendor adapters for Infiquetra
engineering workflows.

This public repository is the design and source catalog for behavior that does
not belong to one coding-agent vendor, and it is the only plugin source. The
earlier vendor repositories (`infiquetra-claude-plugins`,
`infiquetra-codex-plugins`, `infiquetra-opencode-plugins`,
`infiquetra-antigravity-plugins`, `infiquetra-hermes-plugins`, and
`mimir-pilot-claude-plugins`) are being archived on 2026-11-22 and are no longer
sources of truth.

## Status

**Custody moved here on 2026-09-22.** This repository is the source of truth
for every Infiquetra plugin. The thirteen live plugins of
`infiquetra-claude-plugins` (commit `acc99fe7`; the fourteenth,
`team-execution`, had already been archived upstream) were imported once,
package by package, and are authored here from that commit: there is no
upstream pin and no provenance manifest any more. The decision, its
rationale, and the four rules it changed are the 2026-09-22 entry in
[`DECISIONS.md`](docs/engineering-journal/DECISIONS.md); the run plan is
[`docs/plans/2026-09-22-custody-move-and-claude-plugins-retirement-plan.md`](docs/plans/2026-09-22-custody-move-and-claude-plugins-retirement-plan.md).

What every package looks like now:

- **Vendor-neutral core at the package root** (`plugin.json`, `skills/`,
  `scripts/`, `references/`, `tests/`). A package whose upstream shipped only
  Claude commands now also carries a portable skill over its scripts, so
  OpenCode and Hermes can reach them.
- **Claude-only behaviour under `com.infiquetra.claude/`** (commands, agents,
  hooks, MCP registration, output styles, Claude Code mods: TypeScript hooks
  modules under `mods/` and a `types/index.d.ts` state contract). The root `.claude-plugin/plugin.json`
  and the generated root marketplace carry paths and identity only
  (`scripts/sync_marketplace.py`, checked by `check_repo.py`).
- **Codex packaging** at `plugins/<pkg>/.codex-plugin/plugin.json` and the
  root `.agents/plugins/marketplace.json`, both generated
  (`scripts/sync_codex_packaging.py`), for the same reason and under the same
  paths-only rule.
- **Muse installs plugin bundles through a staged marketplace** at
  `build/muse-marketplace/` (`scripts/sync_marketplace.py`). The installer
  selects packages for the requested tier and scope, projects their Claude-compatible manifests,
  and installs via `muse plugins`, registered under this repository's own name,
  `infiquetra-agent-plugins`. `fleet-core` is
  excluded.
  See [the Muse install workflow](docs/runbooks/install-clients.md#muse).
- **Fleet Core is a library, bundled at build time** into each consumer's
  `_bundled/` directory (`scripts/bundle_fleet_module.py`); it is not
  installed as a plugin by any harness. The upstream discovery shim
  (`fleet_commons_shim.py`) does not cross the boundary.
- **Tests travel with the package** under `plugins/<pkg>/tests/` and run in
  CI with pytest's importlib import mode; repository-level tests stay
  standard-library-only.

How a harness on a machine installs the catalog is
[`docs/runbooks/install-clients.md`](docs/runbooks/install-clients.md)
(`scripts/install_client.py`, with `--check` readback and a legacy uninstall
for placements that recorded the old repository).

The default global Full tier includes twelve packages. The eight skills in
`home-lab-ops` and `unifi` target the `infiquetra/home-lab` checkout.
Preview their installation with `python3 scripts/install_client.py --target-repo ../home-lab`.
The three skills in `web-and-prototype` target web and prototype repositories.
Four mobile and wearable packages target the Android, Apple, and Garmin
repositories. Twelve more `vendor-*` packages carry third-party skills to
the cloud, web, game, machine learning, observability, and security
repositories. All fifteen `vendor-*` packages are derived from pinned upstream
commits recorded in [`schemas/vendor-pins.json`](schemas/vendor-pins.json).
On a Mac, `python3 scripts/sync_xcode_agent_docs.py` copies the agent guides
Xcode ships into a cache outside every repository.
Use `python3 scripts/install_client.py --workspace /path/to/checkouts` to preview
packages matching each direct child's GitHub origin. Add `--execute` to sync or
`--check` to verify the copies, relative Claude and Cursor skill links, and
project settings. To preview cleanup of earlier global
installs, run `python3 scripts/install_client.py --client all --prune-repo-scoped`.

A checkout that already holds hand-made copies of these skills blocks that sync.
Run `python3 scripts/reconcile_workspace_skills.py --workspace /path/to/checkouts`
first. It prints what [`schemas/shadow-skill-migrations.json`](schemas/shadow-skill-migrations.json)
declares for each copy and changes nothing. With `--execute` it moves the declared
copies into a backup directory inside the checkout, and `--restore <run-id>` puts
them back. Gemini Desktop has no installer, so
`python3 scripts/build_gemini_desktop_skills.py` compiles the skills named in
[`schemas/gemini-desktop-profile.json`](schemas/gemini-desktop-profile.json) into
`build/gemini-desktop/`, which is never committed.

The global implicit skill listing must stay under 6,000 characters. Package port
descriptors identify skills that Claude Code and Codex expose by explicit invocation.
Repository-scoped skills are counted separately. In Mission Control, use `issues` to
file work, `board-ops` to triage and move cards, and `board-admin` by name for
labels, metrics, or milestones.

Compatibility evidence binds to a released package version rather than to
every tree (2026-09-22 decision). The ten-client matrices under
[`docs/evidence/`](docs/evidence/) that predate the import are superseded
and kept as historical context; fresh assessments for the authored versions
are queued work, not a claim this README makes.

The record of the work, in the order a new reader should take it:

- The custody-move [run plan](docs/plans/2026-09-22-custody-move-and-claude-plugins-retirement-plan.md)
  and the per-package import narratives under
  [`docs/engineering-journal/narratives/`](docs/engineering-journal/narratives/)
  (`2026-09-22-import-<package>.md`).
- The earlier ports that proved the layout, each ten-client matrix now
  superseded and kept as historical context:
  [agent-launcher matrix, superseded 2026-09-22](docs/evidence/2026-08-27-agent-launcher-compatibility-matrix-pre-authored-import.md),
  [Mission Control matrix, superseded 2026-09-22](docs/evidence/2026-08-30-mission-control-compatibility-matrix.md),
  and [UniFi matrix, superseded 2026-09-22](docs/evidence/2026-08-22-unifi-compatibility-matrix.md).
- [Cross-vendor plugin architecture brief](docs/cross-vendor-plugin-architecture-brief.md)
  — the research and proposed direction the ports tested.
- [Engineering journal](docs/engineering-journal/README.md) — the decisions
  taken, the learnings produced, and the work deliberately deferred.

## Packages

| Package | Version | Description | Installable surfaces |
|---|---|---|---|
| [`plugins/agent-launcher/`](plugins/agent-launcher/README.md) | `3.4.0` | Headless sandboxed review, the SDLC roles library, and the herdr-app plus hc session workflow | Claude, Codex, Muse, 1 skill |
| [`plugins/apple-delivery/`](plugins/apple-delivery/README.md) | `0.1.0` | Guarded Apple Pre-CI, Internal TestFlight release, Xcode Cloud checks, and device-lab readiness | Claude, Codex, Muse, 4 skills |
| [`plugins/aws-serverless-polyglot/`](plugins/aws-serverless-polyglot/README.md) | `0.1.0` | Polyglot Lambda layout, synthesized template checks, and tenant-isolated DynamoDB access | Claude, Codex, Muse, 2 skills |
| [`plugins/brainstorm/`](plugins/brainstorm/README.md) | `0.2.0` | Pressure-tests one chosen idea into a right-sized requirements document | Claude, Codex, Muse, 1 skill |
| [`plugins/deploy/`](plugins/deploy/README.md) | `0.2.6` | Tag-promotion deployment operations for Infiquetra repositories | Claude, Codex, Muse, 1 skill |
| [`plugins/eval-driven-dev/`](plugins/eval-driven-dev/README.md) | `0.1.0` | Evaluation split checks, judge calibration, and model routing sweeps | Claude, Codex, Muse, 2 skills |
| [`plugins/fleet-core/`](plugins/fleet-core/README.md) | `0.37.1` | Shared staffing, tier resolution, retries, run intent, TypeSafe judgments, and Langfuse | Build-time library |
| [`plugins/hermod-qa/`](plugins/hermod-qa/README.md) | `0.1.0` | Onboards a repository to team-hermod QA, builds a data-only qa:intake request, and replays signed 3/3 repro bundles fail-first | Claude, Codex, Muse, 3 skills |
| [`plugins/home-lab-ops/`](plugins/home-lab-ops/README.md) | `1.4.0` | Proxmox VE cluster operations, Ansible pre-flight validation, Ceph management,… | Claude, Codex, Muse, 6 skills |
| [`plugins/ideate/`](plugins/ideate/README.md) | `0.2.0` | Grounded ideation and research with verified primary sources | Claude, Codex, Muse, 2 skills |
| [`plugins/investigate/`](plugins/investigate/README.md) | `0.2.0` | Finds the root cause of a bug or failure before any fix | Claude, Codex, Muse, 1 skill |
| [`plugins/macos-guest-uat/`](plugins/macos-guest-uat/README.md) | `0.1.0` | Isolated macOS guest sessions, capture provenance, and native window audits | Claude, Codex, Muse, 2 skills |
| [`plugins/mission-control/`](plugins/mission-control/README.md) | `2.24.1` | Issues, labels, fields, and metrics for 18 per-project boards (#4 and #10–#26) | Claude, Codex, Muse, 3 skills |
| [`plugins/mobile-garmin-connectiq/`](plugins/mobile-garmin-connectiq/README.md) | `0.1.0` | Monkey C typing, memory and AMOLED burn-in guidance for Garmin Connect IQ, with an offline manifest checker | Claude, Codex, Muse, 1 skill |
| [`plugins/plan/`](plugins/plan/README.md) | `0.2.1` | Lightweight planning package: guidelines for breaking work into verifiable units | Claude, Codex, Muse, 1 skill |
| [`plugins/reviews/`](plugins/reviews/README.md) | `0.5.1` | Standalone code review, security review, document rubrics, visual review, and review-tool setup | Claude, Codex, Muse, 5 skills |
| [`plugins/rust-native-ffi/`](plugins/rust-native-ffi/README.md) | `0.1.0` | Rust panic boundaries, deterministic simulation, and native cockpit layout and performance | Claude, Codex, Muse, 2 skills |
| [`plugins/strategy/`](plugins/strategy/README.md) | `0.1.1` | Maintains the repository root STRATEGY.md | Claude, Codex, Muse, 1 skill |
| [`plugins/unifi/`](plugins/unifi/README.md) | `2.0.8` | Portable UniFi Network and Protect package: two Agent Skills with their bundled Python… | Claude, Codex, Muse, 2 skills |
| [`plugins/vendor-android/`](plugins/vendor-android/README.md) | `0.1.0` | Google's Wear Compose Material 3 and AGP 9 upgrade skills, derived from android/skills at a pinned commit | Claude, Codex, Muse, 2 skills |
| [`plugins/vendor-apple-app-intents/`](plugins/vendor-apple-app-intents/README.md) | `0.1.0` | Anton Novoselov's App Intents skill, derived from n0an/App-Intents-Agent-Skill at a pinned commit | Claude, Codex, Muse, 1 skill |
| [`plugins/vendor-apple-swift/`](plugins/vendor-apple-swift/README.md) | `0.1.0` | Antoine van der Lee's SwiftUI expert skill, derived from AvdLee/SwiftUI-Agent-Skill at a pinned commit | Claude, Codex, Muse, 1 skill |
| [`plugins/vendor-aws-iam/`](plugins/vendor-aws-iam/README.md) | `0.1.0` | AWS's IAM policy, trust, and STS corrections, pinned from aws/agent-toolkit-for-aws | Claude, Codex, Muse, 1 skill |
| [`plugins/vendor-bevy/`](plugins/vendor-bevy/README.md) | `0.1.0` | Bevy engine concepts, entity component system design, assets, and profiling, pinned from chrisgliddon/bevy-skills | Claude, Codex, Muse, 6 skills |
| [`plugins/vendor-blender-kiln/`](plugins/vendor-blender-kiln/README.md) | `0.1.0` | Blender 3D asset production through a Blender MCP server, pinned from elithril/blender-kiln | Claude, Codex, Muse, 1 skill |
| [`plugins/vendor-deepmind-mujoco/`](plugins/vendor-deepmind-mujoco/README.md) | `0.1.0` | MuJoCo Python simulation and MjSpec model editing, pinned from google-deepmind/mujoco | Claude, Codex, Muse, 2 skills |
| [`plugins/vendor-gamedev-skills/`](plugins/vendor-gamedev-skills/README.md) | `0.1.0` | Game feel, interface, documentation, audio, AI, saves, shaders, and Unity builds, pinned from gamedev-skills/awesome-gamedev-agent-skills | Claude, Codex, Muse, 19 skills |
| [`plugins/vendor-grafana/`](plugins/vendor-grafana/README.md) | `0.1.0` | Grafana, PromQL, alerting, dashboards, Prometheus, Tempo, and Mimir operations, pinned from grafana/skills | Claude, Codex, Muse, 7 skills |
| [`plugins/vendor-hf-ml/`](plugins/vendor-hf-ml/README.md) | `0.1.0` | The hf command line, TRL fine-tuning, and the datasets library, pinned from huggingface/skills | Claude, Codex, Muse, 3 skills |
| [`plugins/vendor-impeccable/`](plugins/vendor-impeccable/README.md) | `0.1.0` | Frontend design guidance and its reference guides, pinned from pbakaus/impeccable | Claude, Codex, Muse, 1 skill |
| [`plugins/vendor-playwright-cli/`](plugins/vendor-playwright-cli/README.md) | `0.1.0` | Playwright command line browser automation and end-to-end testing, pinned from microsoft/playwright-cli | Claude, Codex, Muse, 1 skill |
| [`plugins/vendor-stripe/`](plugins/vendor-stripe/README.md) | `0.1.0` | Stripe Checkout, PaymentIntents, Connect, and billing guidance, pinned from stripe/ai | Claude, Codex, Muse, 1 skill |
| [`plugins/vendor-trailofbits/`](plugins/vendor-trailofbits/README.md) | `0.1.0` | Six Trail of Bits security review skills under CC-BY-SA-4.0, pinned from trailofbits/skills | Claude, Codex, Muse, 6 skills |
| [`plugins/vendor-vercel-react/`](plugins/vendor-vercel-react/README.md) | `0.1.0` | React performance rules, composition patterns, and web interface guidelines, pinned from vercel-labs/agent-skills | Claude, Codex, Muse, 3 skills |
| [`plugins/verify/`](plugins/verify/README.md) | `0.1.0` | Explicit-only verification of one change, with a builder pre-PR check, an independent verifier judgment, an outcome receipt, and a receipt checker | Claude, Codex, Muse, 1 skill |
| [`plugins/web-and-prototype/`](plugins/web-and-prototype/README.md) | `0.1.0` | Web platform guidance, frontend design checks, and throwaway prototype briefs | Claude, Codex, Muse, 3 skills |

### Portable Fleet Core scope

Fleet Core ships its shared modules in `plugins/fleet-core/scripts/fleet_commons/`
alongside the Jev command-line tool and references. Its [module inventory](plugins/fleet-core/README.md#library-modules)
describes the shipped code. [DEFERRED.md](plugins/fleet-core/DEFERRED.md) records
the exclusions from the import and the later catalog cutover.

### Operator site profile

The portable UniFi package can read an optional operator site profile — a JSON
file describing one site's topology and intent — from a machine-local path. The
profile is optional in the strong sense: a runtime with no profile anywhere loads
successfully in discovery-only mode and infers no trust role, criticality, or
ownership rather than guessing a default.

How a profile is authored and deployed is the operator's business. The Infiquetra
instance keeps its profile in a private repository and renders JSON at deployment
time through an existing Ansible harness. That arrangement is one operator's
custody instance and is not required by the portable contract, which knows only a
path. See [`plugins/unifi/references/site-profile.md`](plugins/unifi/references/site-profile.md)
for the contract itself.

## Repository layout

| Path | Purpose |
|---|---|
| [`plugins/`](plugins/) | Portable packages, authored here since the 2026-09-22 custody move |
| [`ports/`](ports/README.md) | One port descriptor per package: identity, custody, and assessment settings |
| [`schemas/`](schemas/) | JSON Schemas for the contracts this repository validates |
| [`scripts/`](scripts/) | Validation, synchronization, bundling, and inventory tools |
| [`docs/runbooks/install-clients.md`](docs/runbooks/install-clients.md) | Place this catalog on each harness, read the placement back, and remove the old marketplace |
| [`docs/`](docs/README.md) | Architecture, public guidance, and durable repository knowledge |
| [`docs/plans/`](docs/plans/2026-08-24-mission-control-port-run-plan.md) | Approved implementation plans |
| [`docs/evidence/`](docs/evidence/2026-09-22-mission-control-compatibility-notice.md) | Assessment records, written under the public evidence rules |
| [`docs/engineering-journal/`](docs/engineering-journal/README.md) | Learnings, decisions, queued work, and archive |
| [`.github/`](.github/PULL_REQUEST_TEMPLATE.md) | Pull request, issue, and validation workflow configuration |

Client-specific material lives in an explicit adapter directory inside the package
that needs it, never at the package root. `plugins/unifi/com.infiquetra.claude/`
and `plugins/mission-control/com.infiquetra.claude/` are Claude adapters; the
portable manifests, skills, schemas, and scripts beside them carry no
client-specific assumption.

## Validation

Run the same checks used by continuous integration (CI):

```bash
python3 scripts/check_repo.py
python3 -m unittest discover -s tests -v
git diff --check
```

The validation script checks the repository baseline, local Markdown links, the
Agent Plugin manifests under `plugins/`, each package's provenance manifest, the
build declarations and generated bundle stamps, the portable skills'
frontmatter, and that no TypeScript or JavaScript module source (nor the
`tsconfig.json` Claude Code writes at a package root) sits outside a Claude
adapter. It installs nothing and makes no network call, so this baseline
cannot be broken by a package index outage. A second continuous integration job
pins the catalog's declared floor, `python>=3.12`, installs
[`requirements-plugin-tests.txt`](requirements-plugin-tests.txt) under the observed
[`constraints-plugin-tests.txt`](constraints-plugin-tests.txt) resolution, and runs
all ported plugin tests with importlib isolation. Requirements remain the owner of
dependency intent and additions; constraints select the tested versions. The pin is the floor
itself rather than the newest interpreter, because a floor that is never
exercised is not a floor. The floor is a single value with a single owner,
[`tests/test_python_floor.py`](tests/test_python_floor.py), and every place the
catalog states it is checked against that owner.

A third continuous integration job, `claude-mods`, installs Claude Code at the
recorded floor build (2.1.286) and at the pinned build (2.1.289) and, for every
package whose Claude adapter names a hooks module, runs
`claude plugin validate --strict` and `claude plugin test`. Neither command
needs a login.

CI caches only pip downloads/wheels and the versioned Claude npm download cache;
every install, postinstall check, and live validation still runs. Cache keys include
exact requirement/constraint inputs or CLI version and interpreter/platform/tool
policy. Unknown Claude cache platforms run without that optional cache. No installed
environment, global binary, credentials, or configuration is cached.

The root job uses the standard-library-only `scripts/ci/run_root_tests.py` wrapper
for full unittest discovery and per-module test-call timings.
The wrapper delegates execution and exit policy to unittest and reports timings
and result counts without collecting test identities or prewalking suites.
The plugin job emits
JUnit and the 25 slowest durations. Root timing and plugin JUnit artifacts are
uploaded even after test failures and retained for 14 days; timings are observations,
not a savings estimate. Provisioning is bounded by five-minute installer steps;
root, plugin, and CLI jobs have five-, twenty-, and ten-minute deadlines respectively.

Four dependency-backed repository checks live in the provisioned plugin lane:
[the two independent template audits](plugins/mission-control/tests/test_template_sync_audit.py),
[documented command execution](plugins/mission-control/tests/test_readme_commands.py),
and the plugin suites under `plugins/*/tests/`.
Their assertion bodies and original fixture/absence conditions are retained.
The remaining root tests import with the standard library alone; plugin tests use
real installed dependencies, including PyYAML. Template audits use the canonical
checkout selected by `INFIQUETRA_SDLC_PATH` and keep their original per-case
absence conditions. Integration requires the existing `Ported plugin tests` job
as a required check alongside `Repository validation`; this prerequisite does not
change workflow commands or branch protection.

## Development

- Read [`AGENTS.md`](AGENTS.md) before changing the repository.
- Use conventional commit messages.
- Use pull requests after the initial repository bootstrap.
- Update the engineering journal when work creates a durable learning,
  repository decision, or deferred item.
- Do not commit credentials, generated installed copies, or local agent state.

Public development guidance is summarized in
[`docs/public-safe-summary.md`](docs/public-safe-summary.md).
