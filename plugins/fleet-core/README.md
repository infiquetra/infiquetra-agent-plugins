# Fleet Core

The shared library Infiquetra plugins use for staffing, tier vocabulary,
rate-limit retry, the run-start intent envelope, TypeSafe judgments, and
Langfuse tracing. It is authored in this repository. The import that moved
authorship here took the full module set from `infiquetra-claude-plugins` at
commit `acc99fe7`, which is upstream Fleet Core 0.32.0. There is no provenance
manifest and no upstream pin after that commit.

[`DEFERRED.md`](DEFERRED.md) records the modules excluded from the library
and the retirement of the former model registry.

## What is in the package

| Path | What it is |
|---|---|
| [`plugin.json`](plugin.json) | Agent Plugins manifest. Version `0.37.1`. |
| [`CHANGELOG.md`](CHANGELOG.md) | Version history |
| [`DEFERRED.md`](DEFERRED.md) | Excluded modules and retired data files |
| [`scripts/jev.py`](scripts/jev.py) | Command-line tool for the judgment verbs |
| [`references/staffing.md`](references/staffing.md) | How the staffing registry is shaped |
| [`references/typesafe.md`](references/typesafe.md) | Data rules the TypeSafe client enforces, the house rules, and the three-provider router |
| [`references/systemone-multimodal.md`](references/systemone-multimodal.md) | Providers, models, image limits and answer schemas for the System One client, the visual verdict ledger, and the calibration harness |
| [`references/langfuse.md`](references/langfuse.md) | Data rule, keys and visibility rule the Langfuse client enforces |
| [`scripts/fleet_commons/`](scripts/fleet_commons/) | The library modules and their data files |

### Library modules

| Module | What it does |
|---|---|
| `staffing.py` | Resolves a work shape, role, or review lens to a model and an effort. Reads `staffing.json`. |
| `tier_palette.py` | The closed model and effort vocabulary, derived at import from `staffing.json`. |
| `tier_resolver.py` | Maps a work shape to a model and an effort, including the one-rung cheaper fallback. |
| `intent_envelope.py` | The one run-start posture schema: run mode, ceremony gates, spend envelope. |
| `retry_backoff.py` | Shared 429 retry, backoff, and circuit breaker. |
| `plugin_resolution.py` | Finds a sibling plugin root. It is not the retired discovery shim. |
| `typesafe_client.py` | Client for the TypeSafe System One endpoint. Standard library transport, with an optional vendor SDK. |
| `langfuse_client.py` | Langfuse client bundled by `reviews`. Redacts trace payloads before sending them. |
| `jev_verbs.py` | Named judgment verbs: questions, criteria, confidence floor. |
| `decision_router.py` | Sends each verb to its matched provider, with failover, a second opinion for uncertain answers, and widen-only combining. |
| `decision_eval.py` | Scores each provider and the routed cascade on labeled fixtures. |
| `jev_log.py` | Verdict log and answer cache. |
| `systemone_client.py` | System One client for Liquid Decisions (`d1.3-ultra` by default), TypeSafe, and Fastino GLiDE for text. TypeSafe images need an explicit opt-in. Checks the image budget before any request and parses box and boxes answers. |
| `visual_verdict_log.py` | Append-only visual verdict and override ledger plus the visual answer cache. Stores image digests and dimensions, never image data. |
| `jev_sweep.py` | Applies a question bank to a set of inputs to identify which need review. |
| `jev_widen.py` | Widen-only union: a pattern floor a model may raise and may not lower. |

The data file beside the modules is `staffing.json` (palette, work shapes,
vendors, ratings, roles). The ordinal cost table was removed on 2026-10-04
because nothing read it. `models.json`, an earlier data file
the palette stopped reading, was removed 2026-09-22 once no bundle declared it
any more; see [`DEFERRED.md`](DEFERRED.md).

## Requirements

The catalog requires `python>=3.12`. That is a minimum, not a pin: any later
interpreter is in contract. The modules are standard library only and carry
`from __future__ import annotations`. They need no third-party package at run
time. The TypeSafe SDK transport imports `typesafe-sdk` only when a caller
selects that transport and does not inject a client.

## How a consumer gets a module

Not by installing this package. A consuming plugin lists the modules it needs
in `fleet-bundle.json`. The build step copies each one into that plugin as a
generated, read-only, digest-stamped file. The installable artifact is already
complete when a user receives it. Agent Plugins has no dependency field, so
there is nothing to declare at install time. For example, [the reviews bundle
declaration](../reviews/fleet-bundle.json) places `jev_sweep` at
`runtime/_bundled/jev_sweep.py`. Brainstorm, Ideate, Mission Control, and
UniFi each declare their own selection of modules.

A module that needs another module loads it from the same directory. That is
what lets one file work in `scripts/fleet_commons/` and in any generated
`_bundled/` copy. The Claude Code discovery shim is not part of this package.
[`DEFERRED.md`](DEFERRED.md) says why.

Two digest domains keep a bundle honest, and they fail for different reasons.
A source-payload digest covers the module's bytes and answers whether a bundle
has gone stale. A generated-output digest covers the generated file with its
own stamp block excluded and answers whether a bundle was edited by hand. A
digest is never computed over bytes that contain it.

An authored package has no provenance manifest. The bundle stamp records this
package's `plugin.json` version and `source-commit: authored`. The source
digest, not that marker, is what proves the bytes match.

```bash
python3 scripts/bundle_fleet_module.py
python3 scripts/bundle_fleet_module.py --check
```

## Further reading

- [Custody move and retirement plan](../../docs/plans/2026-09-22-custody-move-and-claude-plugins-retirement-plan.md)
- [Repository boundary and validation commands](../../AGENTS.md)
