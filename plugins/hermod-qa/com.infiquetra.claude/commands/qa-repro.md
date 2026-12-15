---
name: qa-repro
description: Verify a signed team-hermod 3/3 repro bundle and run it fail-first before fixing the defect
argument-hint: "<bundle directory> [repository path]"
---

Replay a team-hermod defect repro.

## Instructions

1. Load the qa-repro skill at `${CLAUDE_PLUGIN_ROOT}/skills/qa-repro/SKILL.md`.
2. Confirm the bundle is already on disk and `HERMOD_REPRO_SIGNING_KEY` and
   `HERMOD_REPRO_SIGNING_KEY_ID` are set. Never print the key.
3. Verify it with
   `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/hermod_qa_cli.py repro verify <bundle>/manifest.json --bundle <bundle>`.
   On exit 2, stop and report the rejection code.
4. Run it fail-first with
   `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/hermod_qa_cli.py repro run <bundle>/manifest.json --bundle <bundle> --into <repo>/tests/hermod-repro/<finding> --cwd <repo>`.
   Exit 1 means the defect reproduces. Only then change code, and rerun until it exits 0.

Arguments provided to the command:

`$ARGUMENTS`
