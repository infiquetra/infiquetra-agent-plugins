---
name: pre-ci-apple-verify
disable-model-invocation: true
description: Run the local Apple Pre-CI loop before a push. Routes Simulator work to the Mac mini bench or the macos-test-02 guest, applies the guest lock and AXe simulator tap style, and runs Liquid visual review through the reviews package. Refuses cloud CI.
---

# Pre-CI Apple verify

Pre-CI is the build, Simulator test, and visual check an Apple change passes on a local machine before it is pushed. Private repositories run no macOS jobs on GitHub Actions, so this loop is where an Apple build is proven to compile. The warm budget is 180 seconds.

The guard script decides the route and refuses unsafe runs. It reads files and environment variables only and makes no network calls. The target repository's own scripts build, test, and capture.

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

Exit codes are the same for every guard command: 0 passed, 1 a check failed, 2 bad usage or unreadable input, 3 refused by policy, 75 blocked on a person. Add `--json` for one JSON object on stdout.

## Choose the host

```bash
ssh jeff-mac-mini.infiquetra.com mac-mini-bench-probe --json > probe.json   # optional; exit 2 means a host-guard breach
python3 "$G" pre-ci-route --probe probe.json --json
```

The order is fixed:

1. `jeff-mac-mini.infiquetra.com`, the bare-metal Mac mini. It is skipped when the probe does not report `env:ios-sim` as `ok`, when the probe reports a host-guard breach, or when you pass `--unavailable jeff-mac-mini.infiquetra.com` because it is busy or unreachable.
2. `macos-test-02.local`, the UTM guest on Mac Studio. The result then carries `serial: true` and `guest_lock`.

When neither host can run, the guard exits 75 with `NO_PRE_CI_HOST`. Stop and ask the operator which host to free. Do not run the Simulator on the operator's own desktop instead.

## Rules on the guest

- Hold the lock for the whole run. The lock file is `~/native-test-workspace/infiquetra-company/.guest-runner.lock` on the guest, and every product shares it. Take it with `flock` and run one job at a time.
- Pass AXe `--tap-style simulator` on every tap. Inside an Apple Virtualization guest the default tap style fails without an error, so a test can pass without having touched the screen. The guard returns `axe_tap_style: "simulator"` for both hosts; on the guest it is mandatory.

## Liquid visual review

Liquid review belongs to the local loop only. The guard exits 3 with `CLOUD_CI_REFUSED` when `GITHUB_ACTIONS` or `CI_XCODE_CLOUD` is set to anything, and when `CI` is `true`, `TRUE`, or `1` without `PRE_CI_LOCAL_OPT_IN=1`. Set that opt-in only on a local machine whose tools export `CI`.

This package holds no review logic. Call the reviews package's script, which is `plugins/reviews/scripts/visual_review.py` in the catalog:

```bash
V="${VISUAL_REVIEW:-$(dirname "$G")/../../reviews/scripts/visual_review.py}"
[ -f "$V" ] || { echo "set VISUAL_REVIEW to the installed reviews visual_review.py" >&2; exit 2; }
python3 "$V" evaluate --view <view-name> --reference <baseline-png> --candidate <capture-png> --twin <design-twin-json>
```

The pass floor is 3.8, from the reviews rubric (`infiquetra.reviews.visual-rubric/v1`). A missing script or a missing `LIQUID_API_KEY` fails the run; it never counts as a pass.

For an illustrated, full-bleed canvas such as a game battlefield, ask the guard with `--illustrated-canvas`. It returns `drop_checks: ["panel_misalignment", "collapsed_focal_canvas"]` and keeps the 3.8 floor. Those two pixel checks are built for application layouts and misfire on illustration. Copy the reviews rubric, delete those two entries from `hygiene_cap.checks`, and pass the copy with `--rubric`. Use this profile only for screens that are illustration, not for menus or settings.

## Report

State the host used, the elapsed seconds against the 180-second budget, the test result, and each Liquid score. A run the guard refused or blocked is reported as refused or blocked, with the finding code.
