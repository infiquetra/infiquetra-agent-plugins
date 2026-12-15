---
name: qa-manifest
disable-model-invocation: true
description: Author or validate a repository's .qa/manifest.yaml, the contract team-hermod reads before testing it. Use to onboard a repository to team-hermod QA or to check a manifest change before review.
metadata:
  compatibility: python>=3.12
---

# QA Manifest

`.qa/manifest.yaml` tells team-hermod what a repository is: its surfaces, the bench tags each
one runs on, the nonprod environment, personas, reset steps and Tier-1 journeys. The contract is
team-hermod's `schemas/qa-manifest.v1.json` (team-hermod#58). This package carries a byte-for-byte
copy in `references/qa-manifest.v1.json`, pinned by SHA-256.

## Commands

Run from the hermod-qa package root. `manifest` needs PyYAML and jsonschema.

```bash
python3 scripts/hermod_qa_cli.py manifest init --repository infiquetra/<name> \
  --archetype web [--archetype api] [--base-url https://app.nonprod.<product>.infiquetra.com] \
  --output <repo>/.qa/manifest.yaml
python3 scripts/hermod_qa_cli.py manifest validate [--allowlist hosts.allowlist] <repo>/.qa/manifest.yaml
```

`init` writes a cold-start manifest and never overwrites an existing file. Every gap it cannot
know goes into `needs_info`. Fill those in from the repository, and never guess. `validate` exits
0 when the manifest is valid, 1 when it is not (one `file:line:column: message [path]` per
problem), and 2 on a setup error.

## What fails closed

- Any URL or host that is not https, lacks a nonprod marker label (`nonprod`, `dev`, `qa`,
  `test`, `sandbox`, `uat`), carries a production marker (`prod`, `production`, `prd`, `live`),
  or is an IP literal, `localhost` or an internal name. Free-text steps and notes are checked too,
  including host names, IP literals and `localhost` written without a scheme. The marker must
  sit left of the registrable domain, so `qa.co.uk` has no nonprod marker.
- `seed_reset` values with shell metacharacters or whitespace, reset task names without a seed or
  reset word or with a deploy or production word, and any command-like key. Reset steps are
  declarative presets only.
- Bench tags outside the twelve canonical tags, and physical-only tags (`env:ios-device`,
  `env:ipados-device`, `env:android-pixel`, `env:audio-mic`, `env:macos-intel`) on any runtime
  but `physical-device`.
- Unknown personas or surfaces in journeys, YAML anchors and aliases (on keys too), duplicate keys, NaN,
  symlinked manifests, and anything that looks like a secret. A secret's value is never printed.

## The host allowlist

team-hermod checks hosts against its exact nonprod allowlist, which lives in team-hermod. Pass
`--allowlist FILE` (one host per line) or set `HERMOD_SCOPE_ALLOWLIST` to check that here too.
Without one, the marker rules above still apply and the command prints a note. team-hermod's
intake check then remains the authority.

## Rules

- Nonprod only. A manifest has no prod or staging key.
- Never put credentials, verification codes or token links in a manifest.
- Commit the manifest through the repository's normal review. This skill writes only the file
  named by `--output`.
