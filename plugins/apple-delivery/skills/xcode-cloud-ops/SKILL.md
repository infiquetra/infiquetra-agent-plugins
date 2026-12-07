---
name: xcode-cloud-ops
disable-model-invocation: true
description: Keep Xcode Cloud inside its compute budget. Lints ci_post_clone.sh for the two-device cap on pull request tests, a 60-second budget, and no Homebrew installs, and states which Apple work belongs in Xcode Cloud, GitHub Actions, or local Pre-CI.
---

# Xcode Cloud operations

Xcode Cloud bills compute by the minute, and Apple runs `ci_post_clone.sh` once for every action: the build and each test destination. Two rules keep the bill bounded: at most 2 Simulator destinations on pull request tests, and a post-clone step that finishes in 60 seconds with no install chains.

## Where Apple work runs

| Repository | GitHub Actions | Apple build and test |
|---|---|---|
| Private | Linux only. No macOS job on any trigger. | Local Pre-CI before push, and Xcode Cloud |
| Public | Free GitHub-hosted macOS runners are allowed | Either |

Do not add a macOS job to a private repository's workflow, including a disabled one or one on a third-party runner.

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

## Lint the post-clone script

```bash
python3 "$G" xcode-cloud-lint --repo . --json
python3 "$G" xcode-cloud-lint --post-clone <path/to/ci_scripts/ci_post_clone.sh> --json
```

`--repo` finds every `ci_scripts/ci_post_clone.sh` in the checkout. A repository with none passes with status `not_onboarded`. Exit 1 means a rule failed:

| Finding | The script must |
|---|---|
| `XC_POST_CLONE_NOT_STRICT` | run under `set -euo pipefail` |
| `XC_DESTINATIONS_OVER_CAP` | define `allowed_test_devices=( ... )` with one or two devices |
| `XC_DESTINATION_GUARD_MISSING` | compare `CI_TEST_DESTINATION_DEVICE_TYPE` with that list and exit non-zero on any other device |
| `XC_POST_CLONE_BUDGET_OVER` | set `budget_seconds=<N>` with N of 60 or less, compare elapsed time with it, and exit non-zero when over |
| `XC_POST_CLONE_BREW_INSTALL` | contain no `brew install` |

A passing shape:

```bash
set -euo pipefail
budget_seconds=60
started=$SECONDS
allowed_test_devices=("iPhone 17 Pro" "iPad (A16)")
if [[ -n "${CI_TEST_DESTINATION_DEVICE_TYPE:-}" ]]; then
  allowed=false
  for device in "${allowed_test_devices[@]}"; do
    [[ "$CI_TEST_DESTINATION_DEVICE_TYPE" == "$device" ]] && allowed=true
  done
  [[ "$allowed" == true ]] || { echo "device not allowed" >&2; exit 1; }
fi
elapsed=$((SECONDS - started))
((elapsed <= budget_seconds)) || { echo "over budget" >&2; exit 1; }
```

## What the lint cannot see

The lint reads the script's structure; it does not run it. It accepts a device guard and a budget check only when the block that makes the comparison can also end the script: an `exit` with a non-zero number, or a call to a function that has one. Use `(( ... ))` or `[ ... -gt ... ]` for the time comparison. Keep both checks in the shape above, because an unusual shape that works can still be reported.

The real destination list lives in the Xcode Cloud workflow in App Store Connect, not in the repository. The lint proves the in-repository guard that fails a run on a third device. It cannot read the App Store Connect setting. When you change a workflow there, choose the two devices by name and never a "Recommended" destination set, which fans out to several devices.

## Operator gates

- Linking a repository to Xcode Cloud for the first time is a one-time step the operator performs. Stop and ask; do not attempt it.
- Report monthly usage when it reaches 1,200 minutes, which is 80% of the included hours.
- Tools the build needs belong in the repository or the Xcode Cloud image, not in a Homebrew install inside the post-clone step. Checks that need Node, Kotlin, or similar toolchains run on Linux in GitHub Actions.
