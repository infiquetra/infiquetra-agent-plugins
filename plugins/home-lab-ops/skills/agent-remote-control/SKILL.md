---
name: agent-remote-control
description: Set up, check, and repair the always-on servers that let the Claude, ChatGPT (Codex), and Antigravity apps reach dev-1 to dev-6, the Mac mini, and the Mac Studio, with the agent-remote command from the home-lab repository
metadata:
  when_to_use: |
    Use this skill when the user:
    - Says a machine is missing, offline, or not responding in the Claude, ChatGPT, or Antigravity app
    - Wants the remote control servers checked or repaired, for example after a restart
    - Adds a development VM or a new account and wants it reachable from the apps
    - Needs to sign in again, or pair Codex on a machine
    - Has updated the agent CLIs and wants the servers on the new version
---

# agent-remote-control — servers behind the agent apps

Each machine runs one background service for each agent and account. The `home-lab`
role `agent_remote_control` installs them with the `agent-remote` command. The full
runbook is `docs/runbooks/agent-remote-control.md` in `home-lab`.

- dev-1 to dev-6: Claude, Codex, and Antigravity, personal and company. Six servers.
- Mac mini and Mac Studio: Claude and Antigravity only. Four servers.

## Check first

```bash
agent-remote status                                # this machine
ssh jefcox@dev-3.infiquetra.com '~/.local/bin/agent-remote status'   # another one
```

Trust this over a process list or `codex login status`. Both can look healthy while
the app cannot reach the machine.

| State | What to do |
|---|---|
| `connected` | Nothing. If the app still does not show it, refresh the app. |
| `connecting` | Wait a minute and check again. Then `agent-remote repair`. |
| `stopped`, `unknown` | `agent-remote repair`. Read the detail text if it stays down. |
| `sign-in-needed` | The user must sign in. See below. |
| `not-installed` | Run the playbook. |

`repair` leaves connected servers alone. `restart <server>` ends any turn that is
running in that server, so ask before you restart a connected one.

## Set up a machine or a new VM

New development VMs get the servers from `ansible/dev_workstations.yml`. To add them to
an existing machine, run this in `home-lab/ansible`. It needs no vault password.

```bash
uv run ansible-playbook -i inventory/hosts.yml agent_remote_control.yml --limit <host>
```

Then have the user sign in to each account, run `agent-remote repair`, and pair Codex.

## Sign in and pair

Only the user can do these. Give them the command for the machine in question.
`agent-remote repair` prints the right one for each server that needs it.

```bash
claude auth login                                                        # claude-personal
CLAUDE_CONFIG_DIR=~/.claude-company-bootstrap claude auth login          # claude-company
CODEX_HOME=~/.codex codex login --device-auth                            # codex-personal
CODEX_HOME=~/.codex-company codex login --device-auth                    # codex-company
agy login --no-browser                                                   # agy-personal

agent-remote restart <server>         # after signing in
agent-remote pair personal            # Codex only, once per account and machine
agent-remote pair company
```

A Claude sign-in ends by itself, even while its server runs. `status` names the dates
when it is ten days away or less. Tell the user then, because the machine leaves the app
once it ends.

A pairing code is short-lived. The user runs `pair` and types the code into the
ChatGPT app.

## After a CLI update

A server keeps the version it started with. `status` then says "restart to use the new
version". Restart it when no turn is running.

## Known problems

- **Codex says "control socket is already in use".** A Codex terminal session started its
  own daemon. Let that session finish, then run `codex app-server daemon stop` with the
  same `CODEX_HOME`. The service connects within 30 seconds.
- **A Mac is offline after a restart.** Its servers start at login, and FileVault waits
  for a person. A sleeping Mac is offline too.
- **Antigravity on a Mac says "not signed in" but works in a terminal.** In the desktop
  session, run `agy.pre-auto-trust remote-control start`, then
  `agy.pre-auto-trust remote-control stop`, then `agent-remote restart agy-personal`.
- **A conversation is missing after a restart.** Its transcript is still on the machine.
  Run `claude --resume <id>` in `~/workspace/infiquetra`.

## Rules

- Never add a Codex service on a Mac. The ChatGPT app is already that server, and a
  second one for the same account is refused.
- Never set an API key or token for these services. Remote control needs the
  subscription login.
- Do not start `claude remote-control` or `agy remote-control start` by hand on a machine
  that has the services, except for the Antigravity fix above. It adds a second server
  for the same account.
- Change a service in the `home-lab` role, not in the unit or plist on the machine.
