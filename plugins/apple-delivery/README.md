# Apple delivery

Guarded Apple delivery for Infiquetra repositories: local Pre-CI before a push, Internal TestFlight release, Xcode Cloud budget checks, and device-lab readiness on the Mac mini bench. The package is command-line first. It defines no Model Context Protocol servers.

The package installs in the global Full tier, and every skill is explicit-only: name the skill to use it. The [port descriptor](../../ports/apple-delivery.json) records that choice.

| Skill | Use it to |
|---|---|
| [pre-ci-apple-verify](skills/pre-ci-apple-verify/SKILL.md) | choose the Simulator host, apply the guest lock and AXe tap style, and run Liquid visual review locally |
| [testflight-release](skills/testflight-release/SKILL.md) | release a build to Internal TestFlight with a guard before upload and a receipt check after |
| [xcode-cloud-ops](skills/xcode-cloud-ops/SKILL.md) | lint `ci_post_clone.sh` and place Apple work in Xcode Cloud, GitHub Actions, or Pre-CI |
| [apple-device-lab](skills/apple-device-lab/SKILL.md) | report whether required physical hardware is ready, or blocked on a person |

## The guard

[`scripts/apple_delivery_guard.py`](scripts/apple_delivery_guard.py) needs Python 3.12 or later and the standard library only. It reads files, environment variables, and JSON that other tools wrote. It makes no network calls and never contacts App Store Connect.

```sh
python3 scripts/apple_delivery_guard.py release-preflight --repo . --export-options ExportOptions.plist --json
python3 scripts/apple_delivery_guard.py artifact-check --ipa build/App.ipa --json
python3 scripts/apple_delivery_guard.py p8-leftover --json
python3 scripts/apple_delivery_guard.py receipt-check --receipt receipt.json --json
python3 scripts/apple_delivery_guard.py pre-ci-route --probe probe.json --json
python3 scripts/apple_delivery_guard.py xcode-cloud-lint --repo . --json
python3 scripts/apple_delivery_guard.py device-lab --probe probe.json --require env:ipados-device --json
```

| Exit | Meaning |
|---|---|
| 0 | passed |
| 1 | a check failed: SDK below 26, quarantine flag, leftover key file, receipt, or lint |
| 2 | bad usage, unreadable or malformed input, or a tool this platform lacks |
| 3 | refused by policy: an approval is missing, or Pre-CI was asked for in cloud CI |
| 75 | blocked on a person: hardware is locked or offline, or no Pre-CI host is free |

With `--json` the guard prints one object with `schema` (`apple-delivery-guard/v1`), `command`, `outcome`, `exit_code`, `findings`, and `result`. Messages for people go to stderr.

## Limits

- The guard cannot read the SDK of a `.pkg`. It checks only the quarantine flag there.
- The quarantine check and `--strip-quarantine` need `xattr`, so they run on macOS only. Elsewhere they exit 2. They also exit 2, with `QUARANTINE_CHECK_INCOMPLETE`, when `xattr` cannot inspect a file in the bundle.
- Input that exists but cannot be read stops a run with exit 2. That covers a `fastlane/Fastfile` that might carry the store-account hold, a scan directory that might hold a key file, and a bench probe that does not state `host_guard_ok`.
- `xcode-cloud-lint` checks the script in the repository. The real test destination list is a setting in App Store Connect that the guard cannot read.
- `xcode-cloud-lint` reads the script's structure and does not run it. It can report a guard written in an unusual shape, and it cannot prove a guard's logic is right.
- The Liquid visual review itself belongs to the [reviews](../reviews/README.md) package. This package only decides whether and where it may run.

## Tests

```sh
python3 -m unittest discover -s plugins/apple-delivery/tests -p 'test_*.py' -v
```
