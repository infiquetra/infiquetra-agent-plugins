---
name: agent-launcher
disable-model-invocation: true
description: Create coding-agent sessions with the local agents wrapper in the Herdr app, then operate them with hc. The package also holds the SDLC roles prompts and a headless sandboxed review command.
---

# Agent launcher

Session creation is the installed `agents` wrapper in the Herdr app. After a session exists, herdr core (`hc`) lists, reads, sends, and waits. This package does not launch panes and does not ship a copy of those commands.

Resolve the script from this package: `skills/agent-launcher/scripts/launcher.py`.

## Create a session in the Herdr app

One named tab in a workspace:

```bash
agents --workspace "<Workspace name>" --task <tab-name> --cwd <dir> <tool>
```

A machine other than this one takes `--app-machine <machine>`.

A crew takes `agents --crew --workspace "<name>"`.

## Run the interface here and the agent on another machine

Use this when the person wants to talk to an agent that works on another machine. The microphone and speaker are the ones on this machine; the files and commands are on the other one, in its always-on service.

```bash
agents --dev-2 --attach --task <tab-name> --cwd <dir> codex
agents --dev-2 --attach --task <tab-name> --cwd <dir> agy --company-account
```

- **Where:** `codex` on dev-1 to dev-6; `agy` on those and on the Macs. `--cwd` takes the folder as either machine names it.
- **Voice:** `/voice` or F8 in Codex; F5 for dictation and F6 for live voice in Antigravity.
- **Reconnect:** closing the tab leaves the work running. Add `resume --last` after `codex`, or `--continue` after `agy`.
- **Claude Code cannot attach.** The launcher refuses it. Use the Claude app, or start it there with `--app-machine`.
- **Model and effort flags are refused.** Choose the model in the session.
- **`agy` needs the same folder path on both machines.** When it is missing, the tab prints the `sudo ln -s` command. It changes that machine, so ask before running it.
- **"The service is not running":** use the `agent-remote-control` skill in `home-lab-ops`.

## Security audit sessions

Defensive security audits launch with `agents --security-audit [--audit-run <dir>] [--no-audit-preflight] [--no-herdr] (codex|claude) [--company-account]`.

- **Codex defensive audit seat (`codex`):** defaults to `gpt-daybreak-blue-latest`, forces standard service tier, stages an isolated `CODEX_HOME` overlay, keeps host Docker sandbox tooling reachable, and exports `AGENT_SECURITY_AUDIT=1` plus `AGENT_MODEL_LOCK=gpt-daybreak-blue-latest` so subagent staffing preserves the Daybreak Blue model lock across work shapes.
- **Claude defensive audit seat (`claude`):** defaults to `claude-opus-5-5`, trims MCP servers with an empty strict MCP config while keeping subagent spawning enabled (never combine `--security-audit` with `--lean`), and exports `AGENT_SECURITY_AUDIT=1`.
- **Audit pre-flight (`--audit-run <dir>`):** runs the configured audit sandbox pre-flight helper before opening a tab (unless `--no-audit-preflight` is passed) and exports `AGENT_AUDIT_RUN_DIR=<dir>`.
- **Conflicting flags:** combining `--security-audit` with `--lean`, `--fast`, `--crew`, `--recipe`, or unsupported tool kinds exits non-zero before creating a session.

Single-engine or dual-engine (`gpt-daybreak-blue-latest` + `claude-opus-5-5`) cross-model verification pairing against the same audit run directory:

```bash
# Codex defensive audit seat (defaults to gpt-daybreak-blue-latest)
agents --security-audit --audit-run /path/to/audit-run \
  --workspace "Security Audit" --task audit-codex --cwd /path/to/repo codex

# Claude defensive audit seat (defaults to claude-opus-5-5) for single- or dual-engine verification
agents --security-audit --audit-run /path/to/audit-run \
  --workspace "Security Audit" --task audit-claude --cwd /path/to/repo claude
```

## Operate the session with hc

- `hc ls` lists terminals.
- `hc read` reads a terminal.
- `hc send` writes to a terminal.
- `hc wait` waits on a terminal.

## Roles

`roles/` holds the fourteen SDLC role prompts. Nothing in this package spawns those roles. After the session exists, send a prompt with the `hc send` command above.

## Headless review

`launcher.py review` starts the targeted reviewer in a sandboxed copy of one commit. `reviewer-probe` checks that sandbox.

The sandbox denies `/tmp`, `/private/tmp`, and `/private/var/folders`. Claude screens `AGENTS.md` for `@` imports that leave the copy.

```bash
python3 skills/agent-launcher/scripts/launcher.py review --help
python3 skills/agent-launcher/scripts/launcher.py reviewer-probe --help
```
