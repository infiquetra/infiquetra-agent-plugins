# hermod-qa

The bridge between product repositories and team-hermod, the QA team. Any coding agent (Claude,
Codex, OpenCode, Muse, Antigravity) or Ops can use it to:

- **onboard** a repository: author and validate its `.qa/manifest.yaml`;
- **dispatch** QA: print the `qa:intake` issue envelope that asks team-hermod to verify a nonprod
  build;
- **replay** a defect: verify a signed 3/3 repro bundle, stage only the verified files, and run
  the repro fail-first before changing code.

Everything runs offline. Nothing here calls GitHub, AWS or any other network service; `dispatch`
prints an envelope for the operator to file, and `repro` reads a bundle that is already on disk.

## Layout

| Path | What it is |
| --- | --- |
| `skills/qa-manifest/` | Authoring and validating `.qa/manifest.yaml` |
| `skills/qa-dispatch/` | The data-only `qa:intake` envelope |
| `skills/qa-repro/` | Signed repro verification and fail-first replay |
| `scripts/hermod_qa_cli.py` | The command behind all three skills |
| `references/qa-manifest.v1.json` | team-hermod's manifest schema, byte for byte, pinned by SHA-256 |
| `com.infiquetra.claude/commands/` | Claude's `/qa-onboard`, `/qa-dispatch` and `/qa-repro` |

All three skills run only when named.

## Usage

From this package root:

```bash
python3 scripts/hermod_qa_cli.py manifest init --repository infiquetra/<name> --archetype web --output <repo>/.qa/manifest.yaml
python3 scripts/hermod_qa_cli.py manifest validate <repo>/.qa/manifest.yaml
python3 scripts/hermod_qa_cli.py dispatch --request request.json --manifest <repo>/.qa/manifest.yaml
python3 scripts/hermod_qa_cli.py repro run 'bundle/manifest.json' --bundle 'bundle' --into '<repo>/tests/hermod-repro/F1' --cwd '<repo>'
```

`manifest` needs PyYAML and jsonschema. `dispatch` needs them only with `--manifest`. `repro`
uses the standard library, plus `git` for a bundle held in a repository under `tests/`.

## Contracts

All are pinned to `infiquetra/team-hermod` at `3853f28`.

- **Manifest** (team-hermod#58): `schemas/qa-manifest.v1.json` plus the rules ported from
  `tools/cartographer/manifest_validator.py`. These cover nonprod markers, production markers,
  shell metacharacters in `seed_reset`, the twelve bench tags, physical-only runtimes, cross
  references, YAML safety and secrets. One difference: the exact host allowlist lives in
  team-hermod, so here it is checked only when you pass `--allowlist`.
- **Intake** (`docs/intake/README.md` Path A2, `docs/intake/verify-handoff-contract.md`): the form
  headings, the required sections per type, the `Bench tags:` line and the labels `qa:intake`,
  type, `status:triage`, `priority:P*`, `env:nonprod`, `source:agent`.
- **Repro bundle** (team-hermod#60, `tools/repro/clean_reset_runner.py`): HMAC-SHA256 over
  `{"entry_point", "files": [[path, sha256], ...] sorted, "source_uri", "v": 1}`. It uses
  compact, key-sorted ASCII JSON, with a detached `{version, signature_alg, key_id, signature}`
  block and trusted origins under `s3://infiquetra-qa-artifacts-477152411873/` or repository
  `tests/`. The test fixture under `tests/fixtures/repro-f1/` was signed by team-hermod's own
  code, so the tests check compatibility, not just self-consistency. team-hermod's hygiene
  scrubber is not rerun here, because the signature already binds every verified byte. Two
  checks are this package's own: the signed `result.json` must record 3/3, and a `tests/`
  origin must be that path of a Git checkout with every listed file committed unchanged.
  Staging is atomic, stays inside the `--cwd` repository with no symlinked component, and
  needs a new path. Each run selects exactly the staged spec, re-hashes the staged files
  first, and is scored from Playwright's JSON report.

## Exit status

| Command | 0 | 1 | 2 | 3 |
| --- | --- | --- | --- | --- |
| `manifest validate` / `init` | valid / written | invalid | setup error or existing file | - |
| `dispatch` | envelope printed | request refused | setup error | - |
| `repro verify` / `stage` | verified / staged | - | rejected, nothing staged | - |
| `repro run` | 0/3 reproduced (fixed) | the defect reproduced | rejected, nothing run | halted: no clean test result, no score |

Every message the command prints passes through the same redaction filter, and Playwright's own
output is captured rather than passed through.

## Tests

```bash
python3 -m pytest plugins/hermod-qa/tests -q --import-mode=importlib
```
