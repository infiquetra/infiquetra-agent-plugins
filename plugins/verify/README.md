# verify

Explicit-only verification of one change. Nothing triggers this skill by itself: a person has to name it. It has two modes.

- **Builder pre-PR.** The builder checks its own work before it opens a pull request. It runs the real program, compares the result with the base commit, and grades every origin requirement and acceptance criterion.
- **Independent verifier.** A session from another vendor, which has not read the builder's claims, judges the merged result the same way.

Both modes support two receipt schemas:

- **`goal-receipt.v1` (plan-free, issue-optional).** Binds verification to the agreed goal snapshot (`--goal-snapshot`), a `goal-inventory.v1` file, Git revisions, the ready delivered build (`deliveredBuild`), and required checks (`requiredChecks`) without requiring `planId`, `planRevision`, or a GitHub issue number.
- **`outcome-receipt.v1` (historical plan-and-issue).** Retained for backward compatibility with existing `expected-inventory.v1` and `--issue-snapshot` records.

Each writes a JSON receipt and a Markdown truth table. The package also ships `check_verify_receipt.py`, a standard-library command that checks a receipt against Git, a trusted expected inventory, and the pinned goal or issue snapshot.

The package has no hooks, no Model Context Protocol server, and no bundled Fleet Core.

## What is in the package

| Path | What it is |
|---|---|
| [`plugin.json`](plugin.json) | Agent Plugins manifest. Name, version, and description |
| [`.claude-plugin/plugin.json`](.claude-plugin/plugin.json) | Claude Code packaging manifest. Paths into the skill directory |
| [`.codex-plugin/plugin.json`](.codex-plugin/plugin.json) | Codex packaging manifest, generated from the portable manifest |
| [`skills/verify/SKILL.md`](skills/verify/SKILL.md) | The skill: both modes and the procedure for each |
| [`skills/verify/references/outcome-receipt-template.md`](skills/verify/references/outcome-receipt-template.md) | Every receipt field and the truth-table layout |
| [`skills/verify/scripts/check_verify_receipt.py`](skills/verify/scripts/check_verify_receipt.py) | Standard-library receipt checker |
| [`skills/verify/agents/openai.yaml`](skills/verify/agents/openai.yaml) | Codex policy that turns off implicit invocation. Generated |
| [`com.infiquetra.claude/`](com.infiquetra.claude/plugin.json) | Claude adapter manifest. The skill is the command surface, so this directory carries no command wrapper |
| [`tests/`](tests/test_check_verify_receipt.py) | Package tests that run under pytest in continuous integration |
| [`CHANGELOG.md`](CHANGELOG.md) | Package history |

The checker sits inside the skill directory on purpose. Harnesses that install only the skill directory still receive it.

## Explicit-only use

`SKILL.md` sets `disable-model-invocation: true`, and `skills/verify/agents/openai.yaml` sets `allow_implicit_invocation: false`. Both are required by the package tests. The port descriptor [`ports/verify.json`](../../ports/verify.json) names the skill in `explicit_only_skills`.

## Running the checker

It needs Python 3 and the standard library only. From the repository root:

```bash
python3 plugins/verify/skills/verify/scripts/check_verify_receipt.py --help
python3 plugins/verify/skills/verify/scripts/check_verify_receipt.py \
  --repo DIR --base REV [--head REV] --receipt FILE \
  --expected-inventory FILE --goal-snapshot FILE
python3 plugins/verify/skills/verify/scripts/check_verify_receipt.py \
  --repo DIR --base REV [--head REV] --receipt FILE \
  --expected-inventory FILE --issue-snapshot FILE
```

The checker prints one JSON object. Exit code 0 accepts the receipt and exit code 1 rejects it. It reads files and runs read-only Git commands. It writes nothing and reads no credentials.

## Claude Code install, from a checkout of this repository

```bash
claude plugin marketplace add /path/to/infiquetra-agent-plugins
claude plugin install verify@infiquetra-agent-plugins
```
