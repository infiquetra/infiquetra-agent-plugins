"""Regression tests for the guard's fail-closed behavior.

Each test pins one case where "could not check" used to be read as "nothing
found". The contract tests are in test_apple_delivery_guard.py and are not
touched here.
"""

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
SKILLS = PACKAGE / "skills"

POST_CLONE = """#!/bin/bash
set -euo pipefail
budget_seconds=60
started=$SECONDS
fail() {
  echo "ci_post_clone: $*" >&2
  exit 1
}
allowed_test_devices=("iPhone 17 Pro" "iPad (A16)")
if [[ -n "${CI_TEST_DESTINATION_DEVICE_TYPE:-}" ]]; then
  allowed=false
  for device in "${allowed_test_devices[@]}"; do
    [[ "$CI_TEST_DESTINATION_DEVICE_TYPE" == "$device" ]] && allowed=true
  done
  [[ "$allowed" == true ]] || fail "device not allowed"
fi
elapsed=$((SECONDS - started))
((elapsed <= budget_seconds)) || fail "took ${elapsed}s, over the ${budget_seconds}s budget"
"""
REJECT_DEVICE = '  [[ "$allowed" == true ]] || fail "device not allowed"\n'
ENFORCE_BUDGET = (
    '((elapsed <= budget_seconds)) || fail "took ${elapsed}s, over the ${budget_seconds}s budget"\n'
)
DEVICE_GUARD = POST_CLONE[POST_CLONE.index("if [[ -n") : POST_CLONE.index("elapsed=")]


def completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def no_origin(argv):
    """A runner for a checkout with no origin remote."""
    return completed(1, "", "error: No such remote 'origin'")


class GuardFailClosedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        spec = importlib.util.spec_from_file_location("apple_delivery_guard_fail_closed", GUARD)
        self.guard = importlib.util.module_from_spec(spec)
        self.enterContext(patch.dict(sys.modules, {spec.name: self.guard}))
        spec.loader.exec_module(self.guard)

    def run_guard(self, *argv, env=None, runner=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = self.guard.main([*map(str, argv), "--json"], env=env or {}, runner=runner)
        self.assertNotIn("Traceback", stderr.getvalue())
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["exit_code"], status)
        return status, report

    def codes(self, report):
        return [finding["code"] for finding in report["findings"]]

    # --- release-preflight: the store-account hold marker ---------------------

    def preflight(self, **env):
        options = self.root / "ExportOptions.plist"
        options.write_bytes(plistlib.dumps({"testFlightInternalTestingOnly": True}))
        return self.run_guard(
            "release-preflight", "--repo", self.root, "--export-options", options,
            env={"ASC_TELEMETRY_DISABLED": "1", **env}, runner=no_origin,
        )

    def test_unreadable_fastfile_stops_preflight_instead_of_passing(self):
        fastfile = self.root / "fastlane" / "Fastfile"
        status, _ = self.preflight()
        self.assertEqual(status, 0, "a repository with no Fastfile has no marker")

        fastfile.parent.mkdir()
        marker = "# HG-STORE-ACCOUNTS\n"
        unreadable = {
            "a directory": lambda: fastfile.mkdir(),
            "UTF-16 with a byte order mark": lambda: fastfile.write_bytes(marker.encode("utf-16")),
            "UTF-16 without one": lambda: fastfile.write_bytes(marker.encode("utf-16-le")),
            "a link to nothing": lambda: fastfile.symlink_to(self.root / "absent"),
        }
        for label, make in unreadable.items():
            with self.subTest(fastfile=label):
                make()
                for env in ({}, {"HG_STORE_ACCOUNTS_APPROVED": "true"}):
                    status, report = self.preflight(**env)
                    self.assertEqual(status, 2, report)
                    self.assertEqual(report["findings"][0]["path"], "fastlane/Fastfile")
                if fastfile.is_dir() and not fastfile.is_symlink():
                    fastfile.rmdir()
                else:
                    fastfile.unlink()

        fastfile.write_text(marker, encoding="utf-8")
        denied = PermissionError(13, "Permission denied")
        with patch.object(self.guard.Path, "read_bytes", side_effect=denied):
            status, report = self.preflight()
        self.assertEqual(status, 2, report)
        self.assertIn("Permission denied", report["findings"][0]["message"])
        status, report = self.preflight()
        self.assertEqual((status, self.codes(report)), (3, ["STORE_ACCOUNT_HOLD"]))

    # --- p8-leftover: a directory that cannot be listed ------------------------

    def test_unlistable_scan_directory_is_not_a_clean_scan(self):
        (self.root / "asc-x.p8").touch()
        denied = PermissionError(13, "Permission denied")
        with patch.object(self.guard.os, "scandir", side_effect=denied):
            status, report = self.run_guard("p8-leftover", "--scan-dir", self.root)
        self.assertEqual(status, 2, report)
        self.assertNotIn("count", report["result"])
        self.assertIn("Permission denied", report["findings"][0]["message"])

        status, report = self.run_guard("p8-leftover", "--scan-dir", self.root / "absent")
        self.assertEqual(status, 2, report)

    def test_default_scan_needs_one_directory_that_exists(self):
        clean = self.root / "clean"
        clean.mkdir()
        absent = str(self.root / "absent")
        with patch.object(self.guard, "P8_SCAN_DIRS", (absent, "$TMPDIR")):
            for env in ({}, {"TMPDIR": ""}, {"TMPDIR": str(self.root / "also-absent")}):
                with self.subTest(env=env):
                    status, report = self.run_guard("p8-leftover", env=env)
                    self.assertEqual(status, 2, report)
            status, report = self.run_guard("p8-leftover", env={"TMPDIR": str(clean)})
            self.assertEqual(status, 0, report)
            self.assertEqual(report["result"]["scan_dirs"], [os.path.realpath(clean)])
            (clean / "asc-left.p8").touch()
            status, report = self.run_guard("p8-leftover", env={"TMPDIR": str(clean)})
            self.assertEqual((status, self.codes(report)), (1, ["P8_LEFTOVER"]))

    # --- bench probe: host health must be stated -------------------------------

    def test_probe_without_boolean_host_guard_ok_is_rejected(self):
        probe = {
            "schema": "mac-mini-bench-probe/v1",
            "envs": {"env:ios-sim": "ok", "env:ipados-device": "ok"},
            "checks": {},
        }
        path = self.root / "probe.json"
        commands = (
            ("device-lab", "--probe", path, "--require", "env:ipados-device"),
            ("pre-ci-route", "--probe", path),
        )
        missing = object()
        for value in (missing, None, "true", 1):
            report_input = dict(probe) if value is missing else {**probe, "host_guard_ok": value}
            path.write_text(json.dumps(report_input), encoding="utf-8")
            for command in commands:
                with self.subTest(host_guard_ok=repr(value), command=command[0]):
                    status, report = self.run_guard(*command)
                    self.assertEqual(status, 2, report)
                    self.assertEqual(self.codes(report), ["PROBE_SCHEMA_MISMATCH"])

        path.write_text(json.dumps({**probe, "host_guard_ok": False}), encoding="utf-8")
        status, report = self.run_guard(*commands[0])
        self.assertEqual((status, self.codes(report)), (75, ["HOST_GUARD_BREACH"]))
        self.assertIsNone(report["result"]["targets"][0]["satisfied_by"])
        self.assertEqual(
            report["result"]["board_state"], "Verify / Blocked (host:guard host_guard_breach)"
        )
        named = {**probe, "host_guard_ok": False}
        named["envs"] = {**probe["envs"], "host:utm-guard": "violation", "host:memory": "ok"}
        named["checks"] = {
            "utm_running_guests": {"reason": "too_many_guests", "action": "Stop one."}
        }
        path.write_text(json.dumps(named), encoding="utf-8")
        status, report = self.run_guard(*commands[0])
        self.assertEqual(
            report["result"]["board_state"], "Verify / Blocked (host:utm-guard too_many_guests)"
        )
        path.write_text(json.dumps({**probe, "host_guard_ok": False}), encoding="utf-8")
        status, report = self.run_guard(*commands[1])
        self.assertEqual((status, report["result"]["host_kind"]), (0, "utm-guest"))

        path.write_text(json.dumps({**probe, "host_guard_ok": True}), encoding="utf-8")
        status, report = self.run_guard(*commands[0])
        self.assertEqual((status, report["result"]["targets"][0]["satisfied_by"]), (0, "physical"))

    # --- artifact-check: quarantine inspection ---------------------------------

    def quarantine(self, *reads, strip=False, removal=None):
        """Run artifact-check on a macOS bundle. `reads` answers each xattr -p in turn."""
        app = self.root / "Example.app"
        info = app / "Contents" / "Info.plist"
        info.parent.mkdir(parents=True, exist_ok=True)
        info.write_bytes(plistlib.dumps({"DTPlatformVersion": "26.0", "DTSDKName": "macosx26.0"}))
        answers = list(reads)

        def runner(argv):
            self.assertEqual(argv[0], "xattr")
            return (removal or completed()) if "-dr" in argv else answers.pop(0)

        flags = ["--strip-quarantine"] if strip else []
        return self.run_guard("artifact-check", "--app", app, *flags, runner=runner)

    def test_quarantine_inspection_error_is_not_read_as_absent(self):
        no_attribute = "xattr: Example.app/a: No such xattr: com.apple.quarantine"
        denied = "xattr: [Errno 13] Permission denied: 'Example.app/b'"

        status, report = self.quarantine(completed(1, "", f"{no_attribute}\n{denied}\n"))
        self.assertEqual((status, self.codes(report)), (2, ["QUARANTINE_CHECK_INCOMPLETE"]))
        self.assertEqual(report["result"]["quarantine"], "incomplete")
        self.assertIn("Permission denied", report["findings"][0]["message"])

        status, report = self.quarantine(completed(1, "", ""))
        self.assertEqual((status, self.codes(report)), (2, ["QUARANTINE_CHECK_INCOMPLETE"]))

        for clean in (completed(1, "", f"{no_attribute}\n{no_attribute}\n"), completed(0, "", "")):
            status, report = self.quarantine(clean)
            self.assertEqual((status, report["result"]["quarantine"]), (0, "absent"))

    def test_strip_reports_why_it_failed_and_rechecks_completely(self):
        present = completed(0, "Example.app/a: 0081;fixture\n", "")
        refused = completed(1, "", "xattr: [Errno 1] Operation not permitted: 'Example.app/a'")
        status, report = self.quarantine(present, present, strip=True, removal=refused)
        self.assertEqual((status, self.codes(report)), (1, ["QUARANTINE_PRESENT"]))
        self.assertIn("Operation not permitted", report["findings"][0]["message"])

        unknown = completed(1, "", "xattr: [Errno 13] Permission denied: 'Example.app/b'")
        status, report = self.quarantine(present, unknown, strip=True)
        self.assertEqual((status, self.codes(report)), (2, ["QUARANTINE_CHECK_INCOMPLETE"]))
        self.assertEqual(report["result"]["quarantine"], "incomplete")

    # --- xcode-cloud-lint: the checks must be able to stop the run -------------

    def lint(self, script):
        path = self.root / "ci_post_clone.sh"
        path.write_text(script, encoding="utf-8")
        status, report = self.run_guard("xcode-cloud-lint", "--post-clone", path)
        return status, self.codes(report)

    def swapped(self, before, after):
        self.assertIn(before, POST_CLONE)
        return POST_CLONE.replace(before, after)

    def test_lint_requires_a_non_zero_exit_for_an_unlisted_device(self):
        self.assertEqual(self.lint(POST_CLONE), (0, []))
        in_function = "check_device() {\n" + DEVICE_GUARD + "}\n"
        accepted = {
            "exit inside an if block": (
                '  if [[ "$allowed" != true ]]; then\n    echo "device not allowed" >&2\n'
                "    exit 1\n  fi\n"
            ),
            "exit inside a brace group": (
                '  [[ "$allowed" == true ]] || { echo "device not allowed" >&2; exit 1; }\n'
            ),
        }
        for label, after in accepted.items():
            with self.subTest(accepted=label):
                self.assertEqual(self.lint(self.swapped(REJECT_DEVICE, after)), (0, []))
        with self.subTest(accepted="guard in a function that is called"):
            script = self.swapped(DEVICE_GUARD, in_function + "check_device\n")
            self.assertEqual(self.lint(script), (0, []))

        rejected = {
            "only prints": '  [[ "$allowed" == true ]] || echo "device not allowed" >&2\n',
            "exits zero": '  [[ "$allowed" == true ]] || exit 0\n',
            "calls a function that does not exit": (
                '  [[ "$allowed" == true ]] || warn "device not allowed"\n'
            ),
            "no rejection at all": "",
        }
        for label, after in rejected.items():
            with self.subTest(rejected=label):
                script = self.swapped(REJECT_DEVICE, after).replace(
                    "allowed_test_devices=(", 'warn() {\n  echo "$*" >&2\n}\nallowed_test_devices=('
                )
                self.assertEqual(self.lint(script), (1, ["XC_DESTINATION_GUARD_MISSING"]))
        with self.subTest(rejected="guard in a function nobody calls"):
            self.assertEqual(
                self.lint(self.swapped(DEVICE_GUARD, in_function)),
                (1, ["XC_DESTINATION_GUARD_MISSING"]),
            )
        with self.subTest(rejected="blocks do not balance"):
            status, codes = self.lint(self.swapped(DEVICE_GUARD, DEVICE_GUARD + "fi\n"))
            self.assertEqual(status, 1)
            self.assertIn("XC_DESTINATION_GUARD_MISSING", codes)

    def test_lint_does_not_take_a_redirection_for_a_budget_check(self):
        accepted = {
            "if block": 'if ((elapsed > budget_seconds)); then\n  echo "late" >&2\n  exit 1\nfi\n',
            "test with -le": '[ "$elapsed" -le "$budget_seconds" ] || fail "late"\n',
            "clock read in the comparison": "((SECONDS - started <= budget_seconds)) || exit 1\n",
        }
        for label, after in accepted.items():
            with self.subTest(accepted=label):
                self.assertEqual(self.lint(self.swapped(ENFORCE_BUDGET, after)), (0, []))

        rejected = {
            "redirection to stderr": 'echo "${elapsed}s of ${budget_seconds}s" >&2\n',
            "redirection to a file": "echo $elapsed $budget_seconds > /dev/null\n",
            "comparison that only prints": '((elapsed <= budget_seconds)) || echo "late" >&2\n',
            "string comparison": '[[ "$elapsed" > "$budget_seconds" ]] && fail "late"\n',
            "not an elapsed time": '((budget_seconds > 0)) || fail "no budget"\n',
            "no check at all": "",
        }
        for label, after in rejected.items():
            with self.subTest(rejected=label):
                self.assertEqual(
                    self.lint(self.swapped(ENFORCE_BUDGET, after)),
                    (1, ["XC_POST_CLONE_BUDGET_OVER"]),
                )

    # --- skills: what they tell an agent to type -------------------------------

    def test_release_skill_keeps_wrapper_values_out_of_the_calling_shell(self):
        release = (SKILLS / "testflight-release" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn('-authenticationKeyPath "{ASC_PRIVATE_KEY_PATH}"', release)
        self.assertNotRegex(release, r"-authenticationKeyPath\s+\"?\$")
        self.assertRegex(release, r"asc publish testflight [^\n]*--upload-only --output json")
        self.assertIn(".buildId", release)

    def test_the_post_clone_shape_the_skill_shows_passes_the_lint(self):
        skill = (SKILLS / "xcode-cloud-ops" / "SKILL.md").read_text(encoding="utf-8")
        shape = re.search(r"A passing shape:\n\n```bash\n(.*?)```", skill, re.DOTALL)
        self.assertIsNotNone(shape, "the skill no longer shows a passing shape")
        self.assertEqual(self.lint(shape.group(1)), (0, []))


if __name__ == "__main__":
    unittest.main()
