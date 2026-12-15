---
name: qa-dispatch
description: Build a data-only qa:intake envelope asking team-hermod to verify a nonprod build
argument-hint: "[engagement|e2e|retest|security] [details]"
---

Prepare a team-hermod QA request.

## Instructions

1. Load the qa-dispatch skill at `${CLAUDE_PLUGIN_ROOT}/skills/qa-dispatch/SKILL.md`.
2. Write the request JSON from the arguments and the card: type, system, title, the nonprod build
   and the bench tags. Use only plain text with no secrets, codes or token links.
3. Render it with
   `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/hermod_qa_cli.py dispatch --request <file> [--manifest <repo>/.qa/manifest.yaml]`.
4. Show the title, labels and body. File the issue on `infiquetra/team-hermod` only when the
   operator confirms, then wake Hermóðr with the link.

Arguments provided to the command:

`$ARGUMENTS`
