# Home lab operations

Portable Agent Plugins package for operating a Proxmox VE and Ceph cluster
with Ansible: preflight checks, inventory change lists, monitoring guards,
and vault workflows.
The procedures live in the skills. Claude-only behavior is the
`homelab-sre` agent under the client extension directory. This package does
not ship a Fleet Core bundle and does not read credentials from the
environment.

The package is authored in this repository from
`infiquetra-claude-plugins` commit `acc99fe7` (upstream version 1.2.1). There
is no provenance manifest. The import and the changes made while authoring
it are in [CHANGELOG.md](CHANGELOG.md).

## What is in the package

| Path | What it is |
|---|---|
| [`plugin.json`](plugin.json) | Agent Plugins manifest. Vendor-neutral. |
| [`.claude-plugin/plugin.json`](.claude-plugin/plugin.json) | Claude Code packaging manifest. Paths only: the agent directory under `com.infiquetra.claude/` and the portable `skills/` directory. |
| [`skills/ansible-preflight/`](skills/ansible-preflight/SKILL.md) | Checks to run before an Ansible change is applied. |
| [`skills/inventory-sync/`](skills/inventory-sync/SKILL.md) | File checklist for a hardware or address change. |
| [`skills/monitoring-guard/`](skills/monitoring-guard/SKILL.md) | Exporter, dashboard, and scrape-target checks. |
| [`skills/proxmox-operations/`](skills/proxmox-operations/SKILL.md) | Proxmox VE 9 and Ceph command patterns. |
| [`skills/vault-helper/`](skills/vault-helper/SKILL.md) | Inline `!vault` secrets: `--stdin-name` encryption, `no_log`, rotation. |
| [`skills/ai-keys/`](skills/ai-keys/SKILL.md) | Per-project AI provider keys with the `ai-keys` command: list, emit, run, and the `mac-studio`-only create, set, and rotate. |
| [`skills/agent-remote-control/`](skills/agent-remote-control/SKILL.md) | The always-on servers behind the Claude, ChatGPT, and Antigravity apps: set up, check, repair, sign in, and pair with `agent-remote`. |
| [`com.infiquetra.claude/`](com.infiquetra.claude/plugin.json) | Claude adapter: manifest and the `homelab-sre` agent. |
| [`tests/`](tests/) | Checks the seven installed skills and their invocation policies. |

Invoke `inventory-sync` and `monitoring-guard` by name in Claude Code and Codex.

## How a harness reaches it

Claude Code installs this package from the repository marketplace. The
install root is this directory, so the skills and the adapter travel
together. The agent is `homelab-sre`.

OpenCode, Gemini CLI, Muse, and Hermes are skill-scoped. Point each of them
at a directory under [`skills/`](skills/). Each directory has a `SKILL.md`
whose `name` is the directory name.

## Tests

From the catalog repository root:

```bash
python3 -m pytest plugins/home-lab-ops/tests -q
```
