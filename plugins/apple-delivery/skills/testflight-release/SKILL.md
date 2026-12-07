---
name: testflight-release
disable-model-invocation: true
description: Release a signed build to Internal TestFlight from Mac Studio with App Store Connect credentials scoped to one command. Runs the guard before upload and checks the four-state receipt after. External TestFlight, App Store Review, new app records, and held repositories need operator approval for each run.
---

# TestFlight release

Release one build to an Internal TestFlight group, with a guard check before anything is uploaded and a receipt check after. Run it on Mac Studio: the App Store Connect key exists only there.

## Resolve the guard

```bash
# SKILL_DIR is the directory that contains this SKILL.md.
# CLAUDE_PLUGIN_ROOT is the package root when the package is installed.
if [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  G="$CLAUDE_PLUGIN_ROOT/scripts/apple_delivery_guard.py"
else
  G="$SKILL_DIR/../../scripts/apple_delivery_guard.py"
fi
```

Exit codes: 0 passed, 1 a check failed, 2 bad usage or unreadable input, 3 refused by policy, 75 blocked on a person. Add `--json` for one JSON object on stdout. The guard makes no network calls and never contacts App Store Connect.

## What needs the operator's approval for this run

The guard exits 3 and nothing is uploaded unless the operator approved that exact run:

| Action | Approval |
|---|---|
| External TestFlight | `--target external --confirm-external` |
| App Store Review | `--target app-store --confirm-app-store-review` |
| Creating an App Store Connect app record | `--new-app-record --confirm-new-app-record` |
| Any upload from a repository under the store-account hold `HG-STORE-ACCOUNTS` | `HG_STORE_ACCOUNTS_APPROVED=true` in the environment |

Never add one of these on your own judgment. An approval covers one run, not the next one.

The store-account hold applies to `infiquetra/campps-ios` and to any repository whose `fastlane/Fastfile` contains `HG-STORE-ACCOUNTS`. The only approving value is exactly `true`. The value `1` is refused with `STORE_ACCOUNT_APPROVAL_VALUE_INVALID`, because the Fastfile itself accepts only `true`.

## Before upload

```bash
export ASC_TELEMETRY_DISABLED=1 ASC_BYPASS_KEYCHAIN=1
python3 "$G" release-preflight --repo . --export-options <ExportOptions.plist> --group "<Internal group>" --json
python3 "$G" artifact-check --ipa <path.ipa> --json
```

- The export options must set `testFlightInternalTestingOnly = true` (plist `<true/>`). A build exported that way cannot be promoted beyond Internal TestFlight.
- `ASC_TELEMETRY_DISABLED=1` keeps the `asc` tool's usage telemetry off. The guard fails without it.
- `artifact-check` takes `--app`, `--ipa`, `--archive`, or `--pkg`. The build must link SDK 26 or later (`DTPlatformVersion` and `DTSDKName`).
- A macOS `.app` or `.pkg` must not carry `com.apple.quarantine`. Add `--strip-quarantine` to remove it and check again. The guard cannot read the SDK of a `.pkg`; check the `.app` inside before packaging.

## Credentials

Wrap each command that needs the key, and only that command:

```bash
ai-keys run apple -- with-asc-key <command>
```

`ai-keys run apple` loads the key identifiers. `with-asc-key` writes the private key to a temporary `asc-*.p8` file readable only by you, exports `ASC_PRIVATE_KEY_PATH` for the one command, and deletes the file when it exits. Never print the key, copy it, or write it into a repository.

After every wrapped command, confirm no key file stayed behind:

```bash
python3 "$G" p8-leftover --json
```

## Upload and attach

Use the repository's own release script when it has one. Otherwise the steps are, each wrapped as above:

1. Archive and export with `xcodebuild`, passing `-authenticationKeyPath "$ASC_PRIVATE_KEY_PATH"`, `-authenticationKeyID`, and `-authenticationKeyIssuerID`.
2. `asc publish testflight --app <app-id> --ipa <path.ipa>`
3. `asc builds wait --build-id <id> --fail-on-invalid --timeout 60m --output json`, until `processingState` is `VALID`.
4. `asc builds add-groups --build-id <id> --group <group-id> --output json`, without `--submit`.

A group with access to all builds reports the build under `alreadyCoveredGroupIds`. That counts as attached and is recorded as `automatic: the group has access to all builds`.

## After upload

```bash
python3 "$G" receipt-check --receipt <receipt.json> --json
```

The receipt must show all four states: signed archive and `.ipa` created, upload accepted with a build id, `processing_state` equal to `VALID`, and attached to the Internal group (`added` or the automatic form above), with top-level `status` `internal_testflight_ready`. Report the release as done only when this check exits 0. "Upload accepted" alone is not a release.
