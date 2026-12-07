"""Offline contract tests for the Apple delivery guard and its packaged skills."""

import copy
import importlib.util
import io
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
GUARD = PACKAGE / "scripts" / "apple_delivery_guard.py"
MINI = "jeff-mac-mini.infiquetra.com"
GUEST = "macos-test-02.local"

# Exact Galdris mobile/ios/ci_scripts/ci_post_clone.sh from commit 347bc60d.
POST_CLONE = r"""#!/bin/bash
# Xcode Cloud post-clone step for the Galdris iOS app.
#
# Apple runs this script once for every action in a workflow: the build or archive and each
# test destination. It therefore stays small and deterministic:
#   * no Homebrew, Node, Kotlin or FFmpeg installs (GitHub Actions runs those checks on
#     ubuntu-latest), and a hard 60-second budget;
#   * stop an archive whose Xcode Cloud build number is not above the command-line build
#     already in TestFlight (scripts/release_build_number.py), then stamp the number into
#     CURRENT_PROJECT_VERSION so the archive's CFBundleVersion matches what TestFlight shows;
#   * check the signing, universal iPhone and iPad metadata and packaged resources with
#     scripts/verify_ios_archive_contract.py before any compute is spent on xcodebuild;
#   * keep pull request test actions to the two Simulator destinations below (R12).
set -euo pipefail

budget_seconds=60
started=$SECONDS
here="$(cd "$(dirname "$0")" && pwd)"
repo="${CI_PRIMARY_REPOSITORY_PATH:-$(cd "$here/../../.." && pwd)}"
project="$repo/mobile/ios/Galdris.xcodeproj/project.pbxproj"

fail() {
  echo "ci_post_clone: $*" >&2
  exit 1
}

# The Xcode Cloud workflow chooses the test destinations. These are the only two device types
# a test action may use: one iPhone and one iPad. "Recommended" destination sets fan out to
# several devices and spend the included compute hours, so any other device stops here.
allowed_test_devices=("iPhone 17 Pro" "iPad (A16)")
if [[ -n "${CI_TEST_DESTINATION_DEVICE_TYPE:-}" ]]; then
  allowed=false
  for device in "${allowed_test_devices[@]}"; do
    [[ "$CI_TEST_DESTINATION_DEVICE_TYPE" == "$device" ]] && allowed=true
  done
  [[ "$allowed" == true ]] || fail "test destination '$CI_TEST_DESTINATION_DEVICE_TYPE' is not" \
    "one of the two allowed devices (${allowed_test_devices[*]}); edit the Xcode Cloud workflow."
fi

if [[ -n "${CI_BUILD_NUMBER:-}" ]]; then
  [[ "$CI_BUILD_NUMBER" =~ ^[0-9]+$ ]] || fail "CI_BUILD_NUMBER '$CI_BUILD_NUMBER' is not an integer"
  # Xcode Cloud distributes an archive under CI_BUILD_NUMBER whatever the project says, so a
  # number at or below the command-line builds would go backwards in TestFlight.
  python3 "$repo/scripts/release_build_number.py" check-cloud --build "$CI_BUILD_NUMBER" \
    --action "${CI_XCODEBUILD_ACTION:-}" || fail "build number check failed"
  sed -E -i.bak "s/CURRENT_PROJECT_VERSION = [0-9.]+;/CURRENT_PROJECT_VERSION = ${CI_BUILD_NUMBER};/" \
    "$project"
  rm -f "$project.bak"
  stamped=$(grep -c "CURRENT_PROJECT_VERSION = ${CI_BUILD_NUMBER};" "$project" || true)
  [[ "$stamped" == 2 ]] || fail "expected 2 Galdris build configurations to carry build" \
    "${CI_BUILD_NUMBER}, found ${stamped}"
  echo "ci_post_clone: CURRENT_PROJECT_VERSION = ${CI_BUILD_NUMBER} (Debug and Release)"
fi

python3 "$repo/scripts/verify_ios_archive_contract.py"

elapsed=$((SECONDS - started))
echo "ci_post_clone: finished in ${elapsed}s (budget ${budget_seconds}s)"
((elapsed <= budget_seconds)) || fail "took ${elapsed}s, over the ${budget_seconds}s budget"
"""


class AppleDeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = {
            "PATH": os.defpath,
            "HOME": temp.name,
            "TMPDIR": temp.name,
            "GIT_CONFIG_NOSYSTEM": "1",
            "ASC_TELEMETRY_DISABLED": "1",
        }
        self.enterContext(patch.dict(os.environ, env, clear=True))

    def load_guard(self):
        self.assertTrue(GUARD.is_file(), f"Missing guard script: {GUARD}")
        spec = importlib.util.spec_from_file_location("apple_delivery_guard", GUARD)
        guard = importlib.util.module_from_spec(spec)
        self.enterContext(patch.dict(sys.modules, {spec.name: guard}))
        spec.loader.exec_module(guard)
        return guard

    def check(self, guard, expected, command, *args, finding=None):
        argv = [command, *map(str, args), "--json"]
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = guard.main(argv)
        self.assertEqual(status, expected, (argv, stdout.getvalue(), stderr.getvalue()))
        self.assertNotIn("Traceback", stderr.getvalue())
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["schema"], "apple-delivery-guard/v1")
        self.assertEqual(report["command"], command)
        self.assertEqual(report["exit_code"], expected)
        outcome = {0: "pass", 1: "fail", 2: "fail", 3: "refused", 75: "blocked"}[expected]
        self.assertEqual(report["outcome"], outcome)
        self.assertIsInstance(report["findings"], list)
        if finding:
            self.assertIn(finding, [item["code"] for item in report["findings"]])
        return report["result"]

    def release_args(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        options = self.root / "ExportOptions.plist"
        options.write_bytes(plistlib.dumps({"testFlightInternalTestingOnly": True}))
        return ["release-preflight", "--repo", self.root, "--export-options", options]

    def test_blocks_external_testflight_and_app_store_without_operator_flag(self):
        guard = self.load_guard()
        args = self.release_args()
        for flags, consent, code in [
            (["--target", "external"], "--confirm-external", "EXTERNAL_TESTFLIGHT_UNAPPROVED"),
            (
                ["--target", "app-store"],
                "--confirm-app-store-review",
                "APP_STORE_REVIEW_UNAPPROVED",
            ),
            (["--new-app-record"], "--confirm-new-app-record", "NEW_APP_RECORD_UNAPPROVED"),
        ]:
            with self.subTest(flags=flags):
                self.check(guard, 3, *args, *flags, finding=code)
                self.check(guard, 0, *args, *flags, consent)

        with patch.dict(os.environ):
            del os.environ["ASC_TELEMETRY_DISABLED"]
            self.check(guard, 1, *args, finding="ASC_TELEMETRY_ENABLED")
        args[-1].write_bytes(plistlib.dumps({"testFlightInternalTestingOnly": False}))
        self.check(guard, 1, *args, finding="EXPORT_OPTIONS_NOT_INTERNAL_ONLY")
        args[-1].write_bytes(b"<plist><dict>")
        self.check(guard, 2, *args)

    def test_blocks_repo_hold_marker_hg_store_accounts_unless_approved(self):
        guard = self.load_guard()
        args = self.release_args()
        git = ["git", "-C", str(self.root), "remote"]
        subprocess.run(
            [*git, "add", "origin", "git@github.com:infiquetra/campps-ios.git"], check=True
        )
        self.check(guard, 3, *args, finding="STORE_ACCOUNT_HOLD")
        subprocess.run([*git, "remove", "origin"], check=True)
        self.check(guard, 0, *args)
        marker = self.root / "fastlane" / "Fastfile"
        marker.parent.mkdir()
        marker.write_text("# HG-STORE-ACCOUNTS\n", encoding="utf-8")
        self.check(guard, 3, *args, finding="STORE_ACCOUNT_HOLD")
        for value in ("1", "TRUE", "false"):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, HG_STORE_ACCOUNTS_APPROVED=value),
            ):
                self.check(guard, 3, *args, finding="STORE_ACCOUNT_APPROVAL_VALUE_INVALID")
        with patch.dict(os.environ, HG_STORE_ACCOUNTS_APPROVED="true"):
            self.check(guard, 0, *args)

    def test_enforces_sdk_26_floor_quarantine_strip_no_leftover_p8_and_four_state_receipt(self):
        guard = self.load_guard()
        app = self.root / "Example.app"
        info = app / "Contents" / "Info.plist"
        info.parent.mkdir(parents=True)
        quarantined = True
        verified_after_strip = False

        def mac_command(argv, **kwargs):
            nonlocal quarantined, verified_after_strip
            tool, *args = map(str, argv)
            if Path(tool).name == "plutil":
                data = plistlib.loads(info.read_bytes())
                if "-extract" in args:
                    output = str(data[args[args.index("-extract") + 1]])
                elif "xml1" in args:
                    output = plistlib.dumps(data).decode()
                else:
                    output = json.dumps(data)
                return subprocess.CompletedProcess(argv, 0, output, "")
            self.assertEqual(Path(tool).name, "xattr")
            self.assertIn(str(app), args)
            if "-dr" in args or "-rd" in args or "-d" in args:
                self.assertIn("com.apple.quarantine", args)
                quarantined = False
                return subprocess.CompletedProcess(argv, 0, "", "")
            if not quarantined:
                verified_after_strip = True
            reading_value = "com.apple.quarantine" in args
            status = int(reading_value and not quarantined)
            content = "0081;fixture" if reading_value else "com.apple.quarantine"
            return subprocess.CompletedProcess(
                argv, status, content if quarantined else "", "No such xattr" if status else ""
            )

        with patch.object(guard, "run_command", side_effect=mac_command):
            args = ["artifact-check", "--app", app]
            for platform, sdk in [("25.0", "macosx26.0"), ("26.0", "macosx25.0")]:
                with self.subTest(platform=platform, sdk=sdk):
                    info.write_bytes(
                        plistlib.dumps({"DTPlatformVersion": platform, "DTSDKName": sdk})
                    )
                    self.check(guard, 1, *args, finding="SDK_BELOW_FLOOR")
            info.write_bytes(
                plistlib.dumps({"DTPlatformVersion": "26.0", "DTSDKName": "macosx26.0"})
            )
            self.check(guard, 1, *args, finding="QUARANTINE_PRESENT")
            self.assertTrue(quarantined)
            self.check(guard, 0, *args, "--strip-quarantine")
            self.assertFalse(quarantined)
            self.assertTrue(
                verified_after_strip, "guard must check again after stripping quarantine"
            )

        scan = ["p8-leftover", "--scan-dir", self.root]
        self.check(guard, 0, *scan)
        (self.root / "asc-x.p8").touch()
        self.check(guard, 1, *scan, finding="P8_LEFTOVER")

        receipt = self.root / "receipt.json"
        states = {
            "signed_archive_and_ipa_created": {
                "ok": True,
                "archive": "a.xcarchive",
                "ipa": "a.ipa",
            },
            "upload_accepted": {"ok": True, "build_id": "fixture-build"},
            "processing_state_valid": {"ok": True, "processing_state": "VALID"},
            "attached_to_internal_group": {
                "ok": True,
                "group": "Internal",
                "group_id": "fixture",
                "attachment": "added",
            },
        }
        args = ["receipt-check", "--receipt", receipt]

        def write_receipt(contents, status="internal_testflight_ready"):
            receipt.write_text(json.dumps({"status": status, "states": contents}), encoding="utf-8")

        for attachment in ("added", "automatic: the group has access to all builds"):
            states["attached_to_internal_group"]["attachment"] = attachment
            write_receipt(states)
            self.check(guard, 0, *args)
        for state in states:
            with self.subTest(state=state):
                broken = copy.deepcopy(states)
                broken[state]["ok"] = False
                write_receipt(broken)
                self.check(guard, 1, *args)
        for state, key, value, finding in [
            ("upload_accepted", "build_id", "", None),
            (
                "processing_state_valid",
                "processing_state",
                "PROCESSING",
                "RECEIPT_PROCESSING_NOT_VALID",
            ),
            ("attached_to_internal_group", "attachment", "pending", "RECEIPT_GROUP_NOT_ATTACHED"),
        ]:
            with self.subTest(key=key):
                broken = copy.deepcopy(states)
                broken[state][key] = value
                write_receipt(broken)
                self.check(guard, 1, *args, finding=finding)
        write_receipt(states, status="started")
        self.check(guard, 1, *args)
        receipt.write_text("{", encoding="utf-8")
        self.check(guard, 2, *args)

    def test_pre_ci_host_routing_and_utm_axe_simulator_tap_style(self):
        guard = self.load_guard()
        args = ["pre-ci-route"]
        first = self.check(guard, 0, *args)
        self.assertEqual((first["host"], first["host_kind"]), (MINI, "bare-metal"))
        self.assertEqual(first["axe_tap_style"], "simulator")
        guest = self.check(guard, 0, *args, "--unavailable", MINI, "--illustrated-canvas")
        self.assertEqual((guest["host"], guest["host_kind"]), (GUEST, "utm-guest"))
        self.assertEqual(
            guest["guest_lock"], "~/native-test-workspace/infiquetra-company/.guest-runner.lock"
        )
        self.assertIs(guest["serial"], True)
        self.assertEqual(guest["axe_tap_style"], "simulator")
        liquid = guest["liquid"]
        self.assertIs(liquid["allowed"], True)
        self.assertEqual(liquid["rubric_profile"], "illustrated-canvas")
        self.assertCountEqual(
            liquid["drop_checks"], ["panel_misalignment", "collapsed_focal_canvas"]
        )
        self.assertEqual(liquid["pass_floor"], 3.8)
        self.check(
            guard,
            75,
            *args,
            "--unavailable",
            MINI,
            "--unavailable",
            GUEST,
            finding="NO_PRE_CI_HOST",
        )

    def test_refuses_liquid_visual_review_in_cloud_ci_env(self):
        guard = self.load_guard()
        for env in [
            {"GITHUB_ACTIONS": "true"},
            {"CI_XCODE_CLOUD": "TRUE"},
            {"CI": "true"},
            {"GITHUB_ACTIONS": "false", "PRE_CI_LOCAL_OPT_IN": "1"},
            {"CI_XCODE_CLOUD": "1", "PRE_CI_LOCAL_OPT_IN": "1"},
        ]:
            with self.subTest(env=env), patch.dict(os.environ, env):
                self.check(guard, 3, "pre-ci-route", finding="CLOUD_CI_REFUSED")
        with patch.dict(os.environ, CI="true", PRE_CI_LOCAL_OPT_IN="1"):
            self.assertIs(self.check(guard, 0, "pre-ci-route")["liquid"]["allowed"], True)

    def test_lints_xcode_cloud_destination_cap_and_lean_post_clone(self):
        guard = self.load_guard()
        script = self.root / "ci_scripts" / "ci_post_clone.sh"
        script.parent.mkdir()
        script.write_text(POST_CLONE, encoding="utf-8")
        args = ["xcode-cloud-lint", "--repo", self.root]
        self.check(guard, 0, *args)
        for before, after, code in [
            ('"iPad (A16)")', '"iPad (A16)" "iPhone SE")', "XC_DESTINATIONS_OVER_CAP"),
            ("set -euo pipefail", "set -eu", "XC_POST_CLONE_NOT_STRICT"),
            (
                "started=$SECONDS",
                "brew install swiftlint\nstarted=$SECONDS",
                "XC_POST_CLONE_BREW_INSTALL",
            ),
            ("budget_seconds=60", "budget_seconds=90", "XC_POST_CLONE_BUDGET_OVER"),
            ("CI_TEST_DESTINATION_DEVICE_TYPE", "UNRELATED", "XC_DESTINATION_GUARD_MISSING"),
        ]:
            with self.subTest(code=code):
                self.assertIn(before, POST_CLONE)
                script.write_text(POST_CLONE.replace(before, after), encoding="utf-8")
                self.check(guard, 1, *args, finding=code)

    def test_device_lab_receipt_never_downgrades_locked_hardware_to_simulator(self):
        guard = self.load_guard()
        tag = "env:ipados-device"
        action = "Unlock the fixture iPad and leave the screen awake."
        probe = {
            "schema": "mac-mini-bench-probe/v1",
            "host_guard_ok": True,
            "envs": {"env:ios-sim": "ok", tag: "locked"},
            "checks": {
                "ios_sim": {"status": "ok", "reason": "", "action": ""},
                "ipados_devices": {"status": "locked", "reason": "screen_locked", "action": action},
            },
        }
        path = self.root / "probe.json"
        args = ["device-lab", "--probe", path, "--require", tag]
        path.write_text(json.dumps(probe), encoding="utf-8")
        result = self.check(guard, 75, *args, finding="HARDWARE_LOCKED")
        self.assertEqual(result["board_state"], f"Verify / Blocked ({tag} screen_locked)")
        (target,) = result["targets"]
        self.assertEqual(
            (target["env"], target["status"], target["reason"], target["action"]),
            (tag, "locked", "screen_locked", action),
        )
        self.assertIsNone(target["satisfied_by"])
        (request,) = result["needed_inputs"]
        self.assertEqual(request["identifier"], f"{tag}:screen_locked")
        self.assertEqual(request["kind"], "hardware")
        self.assertEqual(request["question"], action)
        self.assertCountEqual(request["choices"], ["unlocked", "hold"])
        probe["envs"][tag] = "ok"
        probe["checks"]["ipados_devices"] = {"status": "ok", "reason": "", "action": ""}
        path.write_text(json.dumps(probe), encoding="utf-8")
        result = self.check(guard, 0, *args)
        self.assertEqual(result["targets"][0]["satisfied_by"], "physical")

    def test_skills_contain_required_commands_and_no_mcp_definitions(self):
        skills = PACKAGE / "skills"
        release = (skills / "testflight-release" / "SKILL.md").read_text(encoding="utf-8")
        for literal in (
            "ai-keys run apple -- with-asc-key",
            "ASC_TELEMETRY_DISABLED=1",
            "HG_STORE_ACCOUNTS_APPROVED=true",
        ):
            self.assertIn(literal, release)
        self.assertRegex(release, r"testFlightInternalTestingOnly\s*=\s*true")
        pre_ci = (skills / "pre-ci-apple-verify" / "SKILL.md").read_text(encoding="utf-8")
        for literal in (
            MINI,
            GUEST,
            ".guest-runner.lock",
            "--tap-style simulator",
            "plugins/reviews/scripts/visual_review.py",
        ):
            self.assertIn(literal, pre_ci)
        self.assertEqual(list(PACKAGE.rglob(".mcp.json")), [])
        key = re.compile(rb"""(?m)(?:["']mcpServers["']\s*:|^\s*mcpServers\s*[:=])""")
        for path in PACKAGE.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                self.assertIsNone(key.search(path.read_bytes()), f"Server definition in {path}")


if __name__ == "__main__":
    unittest.main()
