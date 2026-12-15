---
name: qa-repro
disable-model-invocation: true
description: Verify a team-hermod signed 3/3 repro bundle (HMAC-SHA256 over its file digests), stage only the verified files, and run the Playwright repro fail-first before fixing the defect. Use when a defect card links a repro bundle.
metadata:
  compatibility: python>=3.12
---

# QA Repro

When team-hermod files a defect it attaches a repro bundle: a compiled Playwright spec, each
run's artifacts and a `manifest.json`. The manifest lists every file's SHA-256 and carries an
HMAC-SHA256 signature over one canonical payload: the sorted (path, sha256) pairs, the entry
point and the source URI. That is team-hermod's `tools/repro/clean_reset_runner.py`
(team-hermod#60), which this command matches byte for byte.

## Commands

Run from the hermod-qa package root. Standard library only.

```bash
export HERMOD_REPRO_SIGNING_KEY=...      # hex, at least 32 bytes, from the vault
export HERMOD_REPRO_SIGNING_KEY_ID=...
python3 scripts/hermod_qa_cli.py repro verify bundle/manifest.json --bundle bundle
python3 scripts/hermod_qa_cli.py repro stage bundle/manifest.json --bundle bundle --into <repo>/tests/hermod-repro/F1
python3 scripts/hermod_qa_cli.py repro run bundle/manifest.json --bundle bundle --into <repo>/tests/hermod-repro/F1 --cwd <repo>
```

The bundle must already be on disk. Copy it with read-only credentials from
`s3://infiquetra-qa-artifacts-477152411873/...`; this command never downloads anything.

## Fail-first

`run` verifies, stages and then runs `npx --no-install playwright test <entry>` three times from
`--cwd`. Stage into a directory the product's Playwright `testDir` covers. The repro asserts the
expected behaviour, so it fails while the defect exists:

- exit 1, `score 3/3 reproduced`: the defect is present. Fix the code.
- exit 0, `score 0/3 reproduced`: the repro passes. The fix works.

The run gets only `PATH`, `HOME`, locale, `CI`, `PLAYWRIGHT_BROWSERS_PATH` and `QA_FIXTURE_*`
variables. The signing key and any other credential never reach the script.

## Rejections (exit 2, before anything is staged or run)

- A missing, empty, malformed or forged signature, an unknown key id, or no key.
- A file whose bytes changed, a digest changed in the manifest, or paths renamed or swapped
  (the signature binds each path to its digest).
- A `source_uri` that is not under `s3://infiquetra-qa-artifacts-477152411873/` or a committed
  repository path under `tests/`, even when it is validly signed.
- An absolute path, `..`, a backslash, a symlink anywhere in the bundle, a duplicate path, a
  file the manifest does not list, or a duplicate JSON key.
- A staging directory that is not empty, is a symlink, or sits inside the bundle.

If verification fails, stop and report the code to Hermóðr. Never edit a manifest to make it
pass, and never run a repro by hand when verification failed.
