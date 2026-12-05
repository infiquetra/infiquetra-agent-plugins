"""Test the packaged macOS guest tool without a guest, network, or GUI."""

import contextlib
import importlib.util
import io
import json
import shlex
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_repo  # noqa: E402
import port_config  # noqa: E402

PACKAGE = ROOT / "plugins/macos-guest-uat"
SCRIPT = PACKAGE / "skills/utm-guest-session/scripts/guest_uat_session.py"
spec = importlib.util.spec_from_file_location("guest_uat_session", SCRIPT)
guest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guest)


def png(width, height):
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    # One-bit grayscale, one filter byte per scanline.
    header = struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0)
    rows = bytes(height * (1 + (width + 7) // 8))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


class GuestSessionTests(unittest.TestCase):
    def setUp(self):
        self.run_process = self.enterContext(patch.object(guest.subprocess, "run"))
        self.hostname = self.enterContext(
            patch.object(guest.socket, "gethostname", return_value="example-host.local")
        )
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.png = root / "shot.png"
        self.sidecar = root / "shot.capture.json"
        self.shot = {
            "logical_size": [1440, 900],
            "backing_scale": 2,
            "git_sha": "ace1234",
            "window_id": 9,
            "guest_hostname": "macos-test-02",
            "host_hostname": "example-host",
        }

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = guest.main(list(args))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def command(self, command, target="macos-test-02", lock="gui-uat", owner="suite"):
        args = [command, "--guest", target]
        if command in ("acquire", "status", "release"):
            args += ["--lock-name", lock]
        if command in ("acquire", "release"):
            args += ["--owner", owner]
        return args

    def test_guest_uat_session_refuses_non_allowlisted_or_host_target(self):
        for name in ("acquire", "status", "release", "start-guest", "stop-guest"):
            for host, target in (
                ("example-host", ""),
                ("example-host", "unlisted"),
                ("example-host", "-bad"),
                ("macos-test-02", "macos-test-02"),
                ("MACOS-TEST-03.local.", "macos-test-03"),
                ("macos-test-02.local", "macos-test-02.local"),
            ):
                with self.subTest(name=name, target=target, host=host):
                    self.hostname.return_value = host
                    code, _, _ = self.invoke(*self.command(name, target), "--execute")
                    self.assertEqual(code, 2)
        self.hostname.return_value = "example-host"
        for name in ("acquire", "status", "release"):
            for lock in ("", "a/b", "a..b", "x; echo", "nested\nlock"):
                self.assertEqual(self.invoke(*self.command(name, lock=lock), "--execute")[0], 2)
        for owner in (" ", "x\ny"):
            self.assertEqual(self.invoke(*self.command("release", owner=owner), "--execute")[0], 2)
        self.assertEqual(self.invoke(*self.command("start-guest"), "--execute", "--dry-run")[0], 2)
        self.run_process.assert_not_called()

    def test_guest_uat_session_dry_run_emits_hidden_utmctl_and_atomic_ssh_lock_argv(self):
        plans = {}
        for name in ("start-guest", "stop-guest", "acquire", "status", "release"):
            code, out, err = self.invoke(*self.command(name), "--json")
            self.assertEqual(code, 0, err)
            report = json.loads(out)
            self.assertIs(report["dry_run"], True)
            plans[name] = report["argv"]
        self.assertEqual(plans["start-guest"], ["utmctl", "start", "--hide", "macos-test-02"])
        self.assertEqual(plans["stop-guest"], ["utmctl", "stop", "macos-test-02"])
        scripts = {}
        for name in ("acquire", "status", "release"):
            self.assertEqual(plans[name][0], "ssh")
            self.assertEqual(plans[name][-2], "macos-test-02")
            shell, flag, scripts[name] = shlex.split(plans[name][-1])
            self.assertEqual([shell, flag], ["/bin/sh", "-c"])
        self.assertIn("if mkdir /tmp/gui-uat.lock; then", scripts["acquire"])
        self.assertNotIn("mkdir -p", scripts["acquire"])
        self.assertNotIn("rm ", scripts["acquire"])
        self.assertIn('"owner": "suite"', scripts["acquire"])
        self.assertIn('"host": "example-host.local"', scripts["acquire"])
        self.assertIn('"acquired_at_utc":', scripts["acquire"])
        self.assertIn("cat owner.json", scripts["status"])
        self.assertNotIn("rm ", scripts["status"])
        self.assertIn("plutil -extract owner raw", scripts["release"])
        self.assertLess(
            scripts["release"].index('"$held" != suite'), scripts["release"].index("rm owner.json")
        )
        self.assertNotIn("rm -r", scripts["release"])
        self.run_process.assert_not_called()

    def test_guest_uat_session_execute_uses_mocked_subprocess_without_live_calls(self):
        for name in ("start-guest", "stop-guest", "status", "acquire", "release"):
            self.run_process.return_value = subprocess.CompletedProcess([], 0, "success\n", "")
            args = self.command(name, "macos-test-03")
            code, out, _ = self.invoke(*args, "--execute")
            self.assertEqual((code, out), (0, "success\n"))
            self.assertIn("macos-test-03", self.run_process.call_args.args[0])
        for name in ("acquire", "release"):
            held = json.dumps({"owner": "other-session"})
            self.run_process.return_value = subprocess.CompletedProcess([], 1, held, "")
            args = self.command(name)
            code, out, _ = self.invoke(*args, "--execute", "--json")
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["stdout"], held)
        self.assertEqual(self.run_process.call_count, 7)

    def verify(self, *args):
        return self.invoke(
            "verify-sidecar",
            "--png",
            str(self.png),
            "--sidecar",
            str(self.sidecar),
            "--json",
            *args,
        )

    def test_verify_sidecar_validates_png_header_dimensions_and_guest_provenance(self):
        for width, height, scale in ((1440, 900, 2), (1280, 800, 1)):
            self.png.write_bytes(png(width * scale, height * scale))
            for size in ([width, height], {"width": width, "height": height}, f"{width}x{height}"):
                self.sidecar.write_text(
                    json.dumps({**self.shot, "logical_size": size, "backing_scale": scale})
                )
                code, out, err = self.verify()
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out)["pixel_size"], [width * scale, height * scale])
        for damaged in (b"invalid", png(0, 900), png(1280, 800)[:29] + bytes(4)):
            self.png.write_bytes(damaged)
            self.assertEqual(self.verify()[0], 1)
        self.sidecar.unlink()
        self.assertEqual(self.verify()[0], 2)
        self.sidecar.write_text(json.dumps(self.shot))
        self.png.unlink()
        self.assertEqual(self.verify()[0], 2)
        self.run_process.assert_not_called()

    def test_verify_sidecar_rejects_host_hostname_or_scale_mismatch(self):
        self.png.write_bytes(png(2880, 1800))
        for key, value in (
            ("host_hostname", "MACOS-TEST-02.local"),
            ("guest_hostname", "elsewhere"),
            ("backing_scale", 1),
            ("backing_scale", True),
            ("backing_scale", 0),
            ("logical_size", "1280x900"),
            ("logical_size", {"width": [], "height": 800}),
            ("window_id", 0),
            ("window_id", True),
            ("git_sha", "xyz"),
        ):
            with self.subTest(key=key, value=value):
                self.sidecar.write_text(json.dumps({**self.shot, key: value}))
                self.assertEqual(self.verify()[0], 1)
        for dropped in ("git_sha", "guest_hostname"):
            self.sidecar.write_text(
                json.dumps({k: v for k, v in self.shot.items() if k != dropped})
            )
            self.assertEqual(self.verify()[0], 1)
        self.sidecar.write_text("{")
        self.assertEqual(self.verify()[0], 1)
        self.sidecar.write_text(json.dumps(self.shot))
        self.assertEqual(self.verify("--host-hostname", "macos-test-02.local")[0], 1)
        self.hostname.return_value = "macos-test-02"
        self.assertEqual(self.verify()[0], 1)
        self.run_process.assert_not_called()

    def test_macos_guest_uat_port_descriptor_declares_mutating_operations(self):
        cfg = port_config.load(PACKAGE.name, ROOT)
        self.assertTrue(cfg.is_authored)
        self.assertEqual(cfg.installation_scope, "repo")
        self.assertEqual(set(cfg.installation_tiers), {"full"})
        self.assertCountEqual(
            cfg.target_repos,
            [
                "infiquetra/infiquetra-company",
                "infiquetra/infiquetra-herdr-console",
                "infiquetra/mimir",
                "infiquetra/sovereign-circuit",
                "infiquetra/argus",
            ],
        )
        self.assertCountEqual(
            cfg.assessment.mutating_operations,
            ("acquire", "release", "start-guest", "stop-guest"),
        )
        self.assertEqual(set(cfg.assessment.declared_none), {"credential_prefixes"})
        self.assertEqual(cfg.assessment.entrypoints, (str(SCRIPT.relative_to(PACKAGE)),))
        self.assertFalse(cfg.explicit_only_skills)
        self.assertCountEqual(
            cfg.assessment.skill_units, ["skills/native-window-audit", "skills/utm-guest-session"]
        )
        with (
            patch.object(check_repo, "plugin_directories", return_value=[PACKAGE]),
            patch.object(
                check_repo, "implicit_listing_size", wraps=check_repo.implicit_listing_size
            ) as measure,
        ):
            self.assertEqual(check_repo.check_skill_frontmatter(ROOT), [])
            measure.assert_called_once_with([])
        self.assertEqual(check_repo.implicit_listing_size([]), 0)
        for unit in cfg.assessment.skill_units:
            document = (PACKAGE / unit / "SKILL.md").read_text(encoding="utf-8")
            self.assertLessEqual(len(document.splitlines()), 220)
            self.assertLessEqual(len(check_repo.read_frontmatter(document)["description"]), 250)
        code, out, _ = self.invoke("--help")
        self.assertEqual(code, 0)
        self.assertIn("verify-sidecar", out)
        self.run_process.assert_not_called()
