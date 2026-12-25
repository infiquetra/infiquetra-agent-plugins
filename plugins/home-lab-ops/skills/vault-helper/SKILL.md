---
name: vault-helper
description: Streamlines Ansible Vault secret management for the olympus cluster — scaffolds new secrets, validates vault references, and guides _credbroker and break-glass rotation workflows
metadata:
  when_to_use: |
    Use this skill when the user:
    - Needs to add a new secret or credential to the cluster
    - Is setting up a new service that needs credentials
    - Wants to rotate a credential
    - References vault_ variables in Ansible tasks
    - Asks about ansible-vault commands, _credbroker, or encrypted variables
    - Is onboarding a new service VM or agent VM that needs secrets
---

# Ansible Vault Helper — Olympus Cluster

## How vault custody works (`_credbroker` vs. break-glass)

The `home-lab` repository does NOT use whole-file encrypted vault files. Every
vault file is plaintext YAML in which each secret is its own inline `!vault`
string block:

```text
<variable_name>: !vault |
  <ansible-vault ciphertext lines>
```

The files live under `ansible/inventory/group_vars/all/`:

- `all.yml`
- `vault_shared_infra.yml`
- `vault_ai_keys.yml` (project API keys, managed with the `ai-keys` skill)
- per-team split vault files

`~/.vault_pass.txt` is **retired** across all workstations (`infiquetra/home-lab#817`).
The Ansible Vault password, the `Home Lab Break-Glass` 1Password service account token,
and the Workload Root CA live inside `/var/lib/credbroker` on `jeff-mac-studio`, owned by
the dedicated `_credbroker` system account so coding-agent sessions (`uid 501`) can rotate
and seal secrets without ever reading plaintext values:

- **Registered rotations & checks (`jeff-mac-studio`):** `cred-mint rotate <target>` and
  `cred-mint verify <target>` (for example `idrac-r420`..`idrac-r820`, `voice-forge-api-key`).
- **Per-project AI & app variables (`jeff-mac-studio`):** `ai-keys` or
  `cred-mint seal-var <project> <VAR_NAME> --provider <name>` (hidden standard input).
- **Host X.509 certificates (`jeff-mac-studio`):** `cred-mint issue-cert` and `cred-mint renew-cert`.
- **Allowlisted vault playbooks (`jeff-mac-studio`):** `cred-ansible-run <playbook> [--check] [--diff] [--limit <host>]`
  (`dev_agent_secrets.yml`, `monitoring_ipmi.yml`, `voice_forge.yml`).
- **Unbrokered secrets & playbooks (interactive operator break-glass):** the operator runs
  `ansible-vault encrypt_string --ask-vault-pass --stdin-name ...` or
  `ansible-playbook ... --ask-vault-pass`.

## Forbidden: whole-file vault commands

Never run `ansible-vault edit`, `ansible-vault view`, or `ansible-vault decrypt`
on these files. They are not whole-file vaults, so the commands fail, and a
decrypt-in-place habit would leave plaintext secrets in the working tree.
Do not use `ansible-vault encrypt` or `rekey` on them either.

To change a secret, rotate it via `cred-mint rotate` / `ai-keys`, or have the operator
encrypt one value via `--ask-vault-pass --stdin-name` and replace that variable's block.

## Encrypting one unbrokered value (operator break-glass)

Always pipe the secret through standard input and name the variable with
`--stdin-name`. Never pass a secret value as a positional or flag argument:
it lands in shell history and the process list.

```bash
cd ansible
read -rs SECRET_VALUE
printf '%s' "$SECRET_VALUE" | ansible-vault encrypt_string \
  --ask-vault-pass --stdin-name vault_<service>_<credential_type>
unset SECRET_VALUE
```

Paste the printed `!vault |` block into the right vault file, replacing the old
block for that variable.

## Adding a New Secret

### Step 1: Determine the vault variable name

All vault variables are prefixed with `vault_`:

```text
vault_<service>_<credential_type>

# Examples:
vault_grafana_admin_password
vault_pbs_api_token
vault_idrac_r640_1_password
```

### Step 2: Seal and add it

For project AI or app keys, use `ai-keys` (`ai-keys create` / `ai-keys set`). For new
cluster infrastructure secrets, either register a `_credbroker` target in
`ansible/roles/cred_broker/defaults/main.yml` or have the operator seal the inline block
with `--ask-vault-pass --stdin-name`.

### Step 3: Reference in the role

In the role's `tasks/setup.yml`, reference as `{{ vault_<name> }}`.

### Step 4: Protect every secret-bearing task

Every Ansible task that renders, copies, or passes a secret needs both
`no_log: true` and `diff: false`. Without them, task output and diffs print the
secret to the terminal and to logs.

```yaml
- name: Set service password
  ansible.builtin.template:
    src: config.yml.j2
    dest: /etc/service/config.yml
    mode: "0600"
  vars:
    password: "{{ vault_grafana_admin_password }}"
  no_log: true
  diff: false
```

### Step 5: Add a default placeholder in `defaults/main.yml`

```yaml
# roles/<role>/defaults/main.yml
# Do NOT put real values here — this is for documentation only
grafana_admin_password: "{{ vault_grafana_admin_password }}"
```

## New Service Secret Scaffolding

| Service Type | Required Secrets |
|-------------|-----------------|
| Monitoring exporter | `vault_<exporter>_api_token`, `vault_<exporter>_password` |
| Discord bot | `vault_<agent_name>_discord_token` |
| Proxmox API user | `vault_proxmox_api_token_secret` |
| PBS integration | `vault_pbs_api_token` |
| External service | `vault_<service>_api_key` |
| Database | `vault_<db>_password`, `vault_<db>_root_password` |
| Project AI API keys | use the `ai-keys` skill, not hand edits |

## Vault Reference Check

Verify every `vault_*` variable used in tasks has a matching entry. Compare names
only; the vault files are plaintext YAML, so a grep over the variable names works
without decrypting anything:

```bash
# Variables referenced by roles:
grep -rhoE 'vault_[A-Za-z0-9_]+' ansible/roles/ --include="*.yml" | sort -u

# Variables defined in the vault files:
grep -hoE '^vault_[A-Za-z0-9_]+' ansible/inventory/group_vars/all/*.yml | sort -u
```

Any name in the first list and not in the second needs to be added.

## Credential Rotation

1. Check whether the target is registered in `_credbroker` (`ansible/roles/cred_broker/defaults/main.yml`)
   and check every downstream consumer (`grep -r "vault_<var_name>" ansible/ --include="*.yml"`).
2. **Registered `_credbroker` targets (`jeff-mac-studio`):** run `cred-mint rotate <target>`,
   run any paired consumer playbook (for example `cred-ansible-run monitoring_ipmi.yml`), verify health,
   and commit the updated ciphertext that `_credbroker` wrote to the checkout.
3. **Project AI API keys (`jeff-mac-studio`):** run `ai-keys rotate --provider <provider> <project>`,
   sync workstations via `cred-ansible-run dev_agent_secrets.yml`, and commit the catalog/vault diff.
4. **Unbrokered service credentials (operator break-glass):** rotate at the upstream service,
   encrypt the new value via `--ask-vault-pass --stdin-name`, re-apply the affected role with
   `--ask-vault-pass`, and confirm service health before committing.

## Current Vault Variables Reference

See `references/vault-patterns.md` for the list of expected vault variables.
