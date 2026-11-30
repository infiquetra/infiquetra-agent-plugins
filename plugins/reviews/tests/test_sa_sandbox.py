"""Unit and real offline Docker tests for plugins/reviews/scripts/sa_sandbox.py."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = ROOT / "plugins" / "reviews" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sa_sandbox  # noqa: E402


def _docker_python_image_available() -> bool:
    if shutil.which("docker") is None:
        return False
    probe = subprocess.run(
        ["docker", "image", "inspect", "python:3.13-slim"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    return probe.returncode == 0


class _PipedProc:
    """`subprocess.Popen` stand-in backed by real OS pipes, for the bounded output reader.

    Background threads write `stdout` / `stderr` and then close the write ends (EOF),
    unless `hang` keeps them open until `kill()`. `communicate()` is deliberately
    absent so any unbounded read fails the test.
    """

    def __init__(
        self,
        stdout: bytes = b"",
        stderr: bytes = b"",
        *,
        hang: bool = False,
        returncode: int = 0,
        events: list[str] | None = None,
    ) -> None:
        self.events = events if events is not None else []
        self.returncode: int | None = None
        self.killed = False
        self.wait_timeouts: list[float | None] = []
        self._final = returncode
        self._hang = hang
        self._lock = threading.Lock()
        r_out, w_out = os.pipe()
        r_err, w_err = os.pipe()
        self._writers = {w_out, w_err}
        self.stdout = os.fdopen(r_out, "rb", buffering=0)
        self.stderr = os.fdopen(r_err, "rb", buffering=0)
        self._threads = [
            threading.Thread(target=self._feed, args=(fd, data), daemon=True)
            for fd, data in ((w_out, stdout), (w_err, stderr))
        ]
        for thread in self._threads:
            thread.start()

    def _close_writer(self, fd: int) -> None:
        with self._lock:
            if fd in self._writers:
                self._writers.discard(fd)
                os.close(fd)

    def _feed(self, fd: int, data: bytes) -> None:
        view = memoryview(data)
        try:
            while view:
                view = view[os.write(fd, view[:65536]) :]
        except OSError:
            pass
        if not self._hang:
            self._close_writer(fd)

    def kill(self) -> None:
        self.events.append("kill")
        self.killed = True
        for fd in list(self._writers):
            self._close_writer(fd)

    def wait(self, timeout: float | None = None) -> int:
        self.wait_timeouts.append(timeout)
        if self.killed:
            self.events.append("reap")
        for thread in self._threads:
            thread.join(timeout=5)
        self.returncode = -9 if self.killed else self._final
        return self.returncode

    def poll(self) -> int | None:
        return self.returncode


class ArtifactPromotionTests(unittest.TestCase):
    """Verify all 11 descriptor-relative O_NOFOLLOW promotion invariants."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = self.base / "audit-run"
        self.run_dir.mkdir(mode=0o755)
        self.source_dir = self.run_dir / "scratch" / "inv-1" / "out"
        self.source_dir.mkdir(parents=True, mode=0o755)

    def test_promote_regular_file_and_reject_symlinks_hardlinks_duplicates_and_traversal(
        self,
    ) -> None:
        # 1. Valid regular file promotes cleanly with exact bytes and mode 0600.
        valid = self.source_dir / "finding-01.json"
        valid.write_bytes(b'{"org": "example-org", "verdict": "confirmed"}\n')
        promoted = sa_sandbox.promote_artifact(
            self.run_dir, "verifier-1", self.source_dir, "finding-01.json"
        )
        self.assertTrue(promoted.is_file())
        self.assertEqual(
            promoted.read_bytes(),
            b'{"org": "example-org", "verdict": "confirmed"}\n',
        )
        self.assertEqual(stat.S_IMODE(promoted.stat().st_mode), 0o600)

        # 2. Reject duplicate destination filename (O_CREAT | O_EXCL) without clobbering.
        valid.write_bytes(b'{"tampered": true}\n')
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.promote_artifact(
                self.run_dir, "verifier-1", self.source_dir, "finding-01.json"
            )
        self.assertEqual(
            promoted.read_bytes(),
            b'{"org": "example-org", "verdict": "confirmed"}\n',
        )

        # 3. Reject path traversal, separators, hidden names, and empty names.
        for bad_name in ("../escape.txt", "sub/nested.txt", "/etc/passwd", ".hidden", "", ".."):
            with self.subTest(bad_name=bad_name):
                with self.assertRaises(sa_sandbox.ArtifactPromotionError):
                    sa_sandbox.promote_artifact(
                        self.run_dir, "verifier-1", self.source_dir, bad_name
                    )

        # 4. Reject symlinked source file (O_NOFOLLOW).
        secret_file = self.base / "outside-secret.txt"
        secret_file.write_text("inert-example-outside-data\n", encoding="utf-8")
        symlink_file = self.source_dir / "symlink-artifact.txt"
        symlink_file.symlink_to(secret_file)
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.promote_artifact(
                self.run_dir, "verifier-1", self.source_dir, "symlink-artifact.txt"
            )

        # 5. Reject hardlinked source file (st_nlink > 1).
        hardlink_file = self.source_dir / "hardlink-artifact.txt"
        os.link(secret_file, hardlink_file)
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.promote_artifact(
                self.run_dir, "verifier-1", self.source_dir, "hardlink-artifact.txt"
            )

        # 6. Reject non-regular files (subdirectory and FIFO).
        subdir = self.source_dir / "not-a-file"
        subdir.mkdir()
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.promote_artifact(
                self.run_dir, "verifier-1", self.source_dir, "not-a-file"
            )
        fifo = self.source_dir / "fifo-entry"
        os.mkfifo(fifo)
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.promote_artifact(
                self.run_dir, "verifier-1", self.source_dir, "fifo-entry"
            )

        # 7. Reject symlinked agents/<id> directory under run_dir.
        outside_agent_dir = self.base / "outside-agent"
        outside_agent_dir.mkdir()
        (self.run_dir / "agents" / "symlinked-agent").symlink_to(outside_agent_dir)
        plain = self.source_dir / "plain.txt"
        plain.write_text("example\n", encoding="utf-8")
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.promote_artifact(
                self.run_dir, "symlinked-agent", self.source_dir, "plain.txt"
            )
        self.assertEqual(list(outside_agent_dir.iterdir()), [])

        # 8. Reject symlinked artifacts/ leaf directory under agents/<id>.
        bad_artifacts_agent = self.run_dir / "agents" / "bad-leaf"
        bad_artifacts_agent.mkdir(parents=True)
        (bad_artifacts_agent / "artifacts").symlink_to(outside_agent_dir)
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.promote_artifact(
                self.run_dir, "bad-leaf", self.source_dir, "plain.txt"
            )

        # 9. Reject symlinked intermediate scratch directory inside run_dir.
        symlink_run = self.base / "run-with-symlink-scratch"
        symlink_run.mkdir()
        external_out = self.base / "external-out"
        external_out.mkdir()
        (external_out / "ok.txt").write_text("hi\n", encoding="utf-8")
        (symlink_run / "scratch").symlink_to(external_out)
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.promote_artifact(
                symlink_run, "verifier-1", symlink_run / "scratch", "ok.txt"
            )

        # 10. Reject single file exceeding 256 KiB cap.
        oversized = self.source_dir / "too-big.bin"
        oversized.write_bytes(b"A" * (sa_sandbox.MAX_ARTIFACT_FILE_BYTES + 1))
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.promote_artifact(
                self.run_dir, "verifier-1", self.source_dir, "too-big.bin"
            )

        # 11. Reject cumulative per-agent artifacts exceeding 4 MiB cap.
        # Use max_file_bytes=256 KiB and max_agent_bytes=512 KiB to prove exact cumulative check,
        # and also confirm defaults match 256 KiB / 4 MiB.
        self.assertEqual(sa_sandbox.MAX_ARTIFACT_FILE_BYTES, 256 * 1024)
        self.assertEqual(sa_sandbox.MAX_AGENT_ARTIFACTS_BYTES, 4 * 1024 * 1024)
        chunk = b"B" * (256 * 1024)
        for idx in range(16):
            name = f"chunk-{idx:02d}.bin"
            (self.source_dir / name).write_bytes(chunk)
            sa_sandbox.promote_artifact(self.run_dir, "cap-agent", self.source_dir, name)
        overflow = self.source_dir / "chunk-16.bin"
        overflow.write_bytes(b"X")
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.promote_artifact(
                self.run_dir, "cap-agent", self.source_dir, "chunk-16.bin"
            )

    def test_macos_var_firmlink_anchor_normalization(self) -> None:
        # Both /var/... and /private/var/... normalize consistently on Darwin.
        self.assertEqual(
            sa_sandbox.normalize_firmlink_anchor(
                Path("/var/folders/ab/audit-run"), platform_name="darwin"
            ),
            Path("/private/var/folders/ab/audit-run"),
        )
        self.assertEqual(
            sa_sandbox.normalize_firmlink_anchor(
                Path("/private/var/folders/ab/audit-run"), platform_name="darwin"
            ),
            Path("/private/var/folders/ab/audit-run"),
        )
        self.assertEqual(
            sa_sandbox.normalize_firmlink_anchor(
                Path("/tmp/audit-run"), platform_name="darwin"
            ),
            Path("/private/tmp/audit-run"),
        )
        # Non-Darwin platforms preserve /var and /tmp unchanged.
        self.assertEqual(
            sa_sandbox.normalize_firmlink_anchor(
                Path("/var/tmp/audit-run"), platform_name="linux"
            ),
            Path("/var/tmp/audit-run"),
        )
        # Traversal segments in anchor paths are refused.
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.normalize_firmlink_anchor(
                Path("/var/folders/../etc"), platform_name="darwin"
            )


class SlotLockTests(unittest.TestCase):
    """Verify 6 host-wide slot locks and exit 75 with zero writes when exhausted."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir_a = self.base / "audit-run-a"
        self.run_dir_a.mkdir()
        self.run_dir_b = self.base / "audit-run-b"
        self.run_dir_b.mkdir()
        self.repo_dir = self.base / "example-org-repo"
        self.repo_dir.mkdir()

    def test_default_lock_dir_is_host_wide_per_uid_and_env_overridable(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(sa_sandbox.LOCK_DIR_ENV_VAR, None)
            default_path = sa_sandbox.default_lock_dir()
            self.assertEqual(default_path.name, f"sa-sandbox-slots-{os.getuid()}")

        custom_lock_dir = self.base / "custom-host-slots"
        with mock.patch.dict(
            os.environ, {sa_sandbox.LOCK_DIR_ENV_VAR: str(custom_lock_dir)}, clear=False
        ):
            self.assertEqual(sa_sandbox.default_lock_dir(), custom_lock_dir)

    def test_six_slot_lock_contention_returns_exit_75_without_writing_artifacts(self) -> None:
        shared_host_locks = self.base / "host-wide-slots"
        held: list[tuple[int, int]] = []
        try:
            with mock.patch.dict(
                os.environ, {sa_sandbox.LOCK_DIR_ENV_VAR: str(shared_host_locks)}, clear=False
            ):
                # Hold all 6 host-wide slots (simulating 6 active sandboxes under run_dir_a).
                for expected_slot in range(sa_sandbox.SLOT_COUNT):
                    slot_idx, fd = sa_sandbox.acquire_slot_lock(sa_sandbox.default_lock_dir())
                    self.assertEqual(slot_idx, expected_slot)
                    held.append((slot_idx, fd))

                self.assertEqual(stat.S_IMODE(shared_host_locks.stat().st_mode), 0o700)

                # A 7th invocation on a DIFFERENT run_dir (run_dir_b) must contend on the
                # same host-wide 6-slot pool and exit 75 with zero writes to scratch/ or artifacts/.
                with mock.patch.object(sa_sandbox.subprocess, "Popen") as popen_mock:
                    result = sa_sandbox.run_sandbox(
                        run_dir=self.run_dir_b,
                        repo_path=self.repo_dir,
                        ecosystem="python-uv",
                        command=["python3", "-c", "print('never')"],
                        agent_id="verifier-7",
                    )
                self.assertEqual(result.returncode, sa_sandbox.EXIT_SANDBOX_BUSY)
                self.assertEqual(result.returncode, 75)
                self.assertIn("sandbox busy", result.stderr.lower())
                self.assertIsNone(result.slot_index)
                popen_mock.assert_not_called()
                # Zero files or directories written to scratch/ or agents/artifacts/ in either run dir.
                for rd in (self.run_dir_a, self.run_dir_b):
                    self.assertFalse((rd / "scratch").exists())
                    self.assertFalse((rd / "agents").exists())
                    self.assertFalse((rd / "artifacts").exists())

                # Releasing one slot allows run_dir_b to acquire that freed host slot cleanly.
                freed_slot, freed_fd = held.pop()
                sa_sandbox.release_slot_lock(freed_fd)

                fake_proc = _PipedProc(b"ok\n")
                with mock.patch.object(sa_sandbox.subprocess, "Popen", return_value=fake_proc):
                    ok_result = sa_sandbox.run_sandbox(
                        run_dir=self.run_dir_b,
                        repo_path=self.repo_dir,
                        ecosystem="python-uv",
                        command=["python3", "-c", "print('ok')"],
                        agent_id="verifier-7",
                    )
                self.assertEqual(ok_result.returncode, 0)
                self.assertEqual(ok_result.stdout, "ok\n")
                self.assertEqual(ok_result.slot_index, freed_slot)

                # Symlinked lock directory is refused.
                real_dir = self.base / "real-lock-target"
                real_dir.mkdir()
                symlink_locks = self.base / "symlink-locks"
                symlink_locks.symlink_to(real_dir)
                with self.assertRaises(sa_sandbox.SandboxError):
                    sa_sandbox.acquire_slot_lock(symlink_locks)
        finally:
            for _, fd in held:
                sa_sandbox.release_slot_lock(fd)


class DockerCommandHardeningTests(unittest.TestCase):
    """Verify unconditional Docker flags, ecosystem mounts, and timeout cleanup."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = self.base / "audit-run"
        self.run_dir.mkdir()
        self.repo_dir = self.base / "example-org-service"
        self.repo_dir.mkdir()
        self.deps_dir = self.base / "deps"
        self.deps_dir.mkdir()
        self.peer_dir = self.base / "example-org-contracts"
        self.peer_dir.mkdir()

    def test_docker_command_enforces_hardened_flags_per_ecosystem(self) -> None:
        for ecosystem in sa_sandbox.SUPPORTED_ECOSYSTEMS:
            with self.subTest(ecosystem=ecosystem):
                cmd, cname = sa_sandbox.build_docker_command(
                    ecosystem=ecosystem,
                    repo_path=self.repo_dir,
                    command=["sh", "-c", "true"],
                    deps_dir=self.deps_dir,
                    peer_repos={"contracts": self.peer_dir},
                )
                self.assertEqual(
                    cmd[:5], ["docker", "run", "--pull=never", "--log-driver=none", "--rm"]
                )
                self.assertEqual([a for a in cmd if a.startswith("--pull")], ["--pull=never"])
                self.assertEqual([a for a in cmd if a.startswith("--log")], ["--log-driver=none"])
                self.assertIn(cname, cmd)
                # Unconditional hardening flags
                for flag, value in (
                    ("--network", "none"),
                    ("--cap-drop", "ALL"),
                    ("--security-opt", "no-new-privileges"),
                    ("--user", "65534:65534"),
                    ("--memory", "1g"),
                    ("--memory-swap", "1g"),
                    ("--cpus", "1"),
                    ("--pids-limit", "64"),
                    ("--ulimit", "fsize=67108864:67108864"),
                    ("--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=128m"),
                ):
                    idx = cmd.index(flag)
                    self.assertEqual(cmd[idx + 1], value, f"{flag} mismatch for {ecosystem}")
                self.assertIn("--read-only", cmd)
                self.assertIn(f"{self.repo_dir.resolve()}:/src:ro", cmd)
                self.assertIn(f"{self.peer_dir.resolve()}:/peers/contracts:ro", cmd)

                # Separate /work-exec tmpfs strictly for rust-cargo
                if ecosystem == "rust-cargo":
                    self.assertIn("/work-exec:rw,exec,nosuid,nodev,size=512m", cmd)
                    self.assertIn(f"{self.deps_dir.resolve()}:/cargo-vendor:ro", cmd)
                    self.assertIn("CARGO_TARGET_DIR=/work-exec/target", cmd)
                    self.assertIn("CARGO_NET_OFFLINE=true", cmd)
                else:
                    self.assertNotIn("/work-exec:rw,exec,nosuid,nodev,size=512m", cmd)
                    self.assertIn(f"{self.deps_dir.resolve()}:/deps:ro", cmd)

                # env -i inert allowlist
                env_idx = cmd.index("env")
                self.assertEqual(cmd[env_idx + 1], "-i")
                self.assertIn("AWS_EC2_METADATA_DISABLED=true", cmd[env_idx + 2 :])
                self.assertIn("AWS_ACCESS_KEY_ID=example-inert-access-key", cmd[env_idx + 2 :])

        # A client that never closes its pipes hits the deadline -> kill, docker rm -f, exit 124.
        fake_proc = _PipedProc(hang=True)
        rm_calls: list[list[str]] = []

        def _fake_run(argv, **kwargs):
            rm_calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, "", "")

        with (
            mock.patch.object(sa_sandbox.subprocess, "Popen", return_value=fake_proc) as popen_mock,
            mock.patch.object(sa_sandbox.subprocess, "run", side_effect=_fake_run),
        ):
            result = sa_sandbox.run_sandbox(
                run_dir=self.run_dir,
                repo_path=self.repo_dir,
                ecosystem="python-uv",
                command=["sleep", "120"],
                agent_id="verifier-timeout",
                timeout=1.0,
                peer_repos={"contracts": self.peer_dir},
                lock_dir=self.base / "timeout-test-locks",
            )
        popen_mock.assert_called_once()
        self.assertTrue(result.timed_out)
        self.assertEqual(result.returncode, sa_sandbox.EXIT_TIMEOUT)
        self.assertTrue(
            any(call[:3] == ["docker", "rm", "-f"] and call[3] == result.container_name for call in rm_calls),
            f"expected docker rm -f {result.container_name!r}, got {rm_calls!r}",
        )
        self.assertTrue(fake_proc.killed)

    def test_cli_help_succeeds_without_credentials(self) -> None:
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("AWS_", "GH_", "GITHUB_", "TYPESAFE_", "SAGA_LANGFUSE_"))
        }
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "sa_sandbox.py"), "--help"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
            timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("usage:", completed.stdout.lower())
        self.assertNotIn("Traceback", completed.stderr)


@unittest.skipUnless(
    _docker_python_image_available(),
    "Docker daemon or python:3.13-slim image not available in this environment",
)
class RealOfflineDockerSandboxTests(unittest.TestCase):
    """Live --network none Docker container verification against inert fixtures."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = self.base / "audit-run"
        self.run_dir.mkdir(mode=0o755)
        self.repo_dir = self.base / "example-org-app"
        self.repo_dir.mkdir(mode=0o755)
        (self.repo_dir / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
        os.chmod(self.repo_dir / "app.py", 0o644)
        self.peer_dir = self.base / "example-org-contracts"
        self.peer_dir.mkdir(mode=0o755)
        (self.peer_dir / "policy.json").write_text('{"org": "example-org"}\n', encoding="utf-8")
        os.chmod(self.peer_dir / "policy.json", 0o644)

    def test_real_offline_docker_smoke_and_artifact_promotion(self) -> None:
        script = (
            "import json, os, pathlib, socket; "
            "assert os.getuid() == 65534 and os.getgid() == 65534; "
            "assert 'VALUE = 42' in pathlib.Path('/src/app.py').read_text(); "
            "assert 'example-org' in pathlib.Path('/peers/contracts/policy.json').read_text(); "
            "s = socket.socket(); s.settimeout(1); "
            "net_blocked = False\n"
            "try:\n"
            "    s.connect(('192.0.2.1', 80))\n"
            "except OSError:\n"
            "    net_blocked = True\n"
            "assert net_blocked, 'network was not blocked'\n"
            "ro_ok = False\n"
            "try:\n"
            "    pathlib.Path('/src/ro.txt').write_text('x')\n"
            "except OSError:\n"
            "    ro_ok = True\n"
            "assert ro_ok, '/src was writable'\n"
            "pathlib.Path('/out/proof.json').write_text(json.dumps({'ok': True, 'org': 'example-org'})); "
            "print('REAL_DOCKER_OK')"
        )
        result = sa_sandbox.run_sandbox(
            run_dir=self.run_dir,
            repo_path=self.repo_dir,
            ecosystem="python-uv",
            command=["python3", "-c", script],
            agent_id="verifier-live",
            peer_repos={"contracts": self.peer_dir},
            timeout=60.0,
            allowlist=["proof.json"],
        )
        self.assertEqual(result.returncode, 0, f"stderr={result.stderr}\nstdout={result.stdout}")
        self.assertIn("REAL_DOCKER_OK", result.stdout)
        self.assertEqual(len(result.promoted_artifacts), 1)
        promoted = result.promoted_artifacts[0]
        self.assertEqual(promoted.name, "proof.json")
        self.assertIn('"example-org"', promoted.read_text(encoding="utf-8"))

        # Container trying to stage a symlink in /out must fail promotion cleanly.
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.run_sandbox(
                run_dir=self.run_dir,
                repo_path=self.repo_dir,
                ecosystem="python-uv",
                command=["sh", "-c", "ln -s /etc/passwd /out/evil-link"],
                agent_id="verifier-live",
                timeout=60.0,
                allowlist=["evil-link"],
            )
        self.assertFalse(
            (self.run_dir / "agents" / "verifier-live" / "artifacts" / "evil-link").exists()
        )


class RustContainerEnvTests(unittest.TestCase):
    """Verify rust-cargo container PATH exposes /usr/local/cargo/bin."""

    def test_rust_cargo_env_includes_cargo_bin_on_path(self) -> None:
        env_entries = dict(
            item.split("=", 1) for item in sa_sandbox.build_container_env("rust-cargo")
        )
        self.assertIn("/usr/local/cargo/bin", env_entries["PATH"].split(":"))
        self.assertEqual(env_entries["RUSTUP_HOME"], "/usr/local/rustup")
        self.assertEqual(env_entries["CARGO_TARGET_DIR"], "/work-exec/target")



class NestedNodePathTests(unittest.TestCase):
    """Verify NODE_PATH covers root and nested /deps/<rel>/node_modules trees."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "example-org-repo"
        self.repo.mkdir()
        self.deps = self.base / "deps"
        self.deps.mkdir()

    @staticmethod
    def _env_map(argv: list[str]) -> dict[str, str]:
        start = argv.index("-i") + 1
        out: dict[str, str] = {}
        for item in argv[start:]:
            if "=" not in item:
                break
            key, value = item.split("=", 1)
            out[key] = value
        return out

    def test_build_container_env_is_backward_compatible(self) -> None:
        for ecosystem in ("node-npm", "node-pnpm"):
            with self.subTest(ecosystem=ecosystem):
                env = dict(
                    item.split("=", 1)
                    for item in sa_sandbox.build_container_env(ecosystem, has_deps=True)
                )
                self.assertEqual(env["NODE_PATH"], "/deps/node_modules")
                no_deps = dict(
                    item.split("=", 1) for item in sa_sandbox.build_container_env(ecosystem)
                )
                self.assertNotIn("NODE_PATH", no_deps)

    def test_nested_node_modules_are_all_on_node_path(self) -> None:
        for rel in ("infra/node_modules", "app/node_modules", "packages/web/node_modules"):
            (self.deps / rel / "pkg").mkdir(parents=True)
        # Ignored: staging scratch dirs, nested node_modules inside node_modules, symlinks.
        (self.deps / "stage" / "app" / "node_modules").mkdir(parents=True)
        (self.deps / "npm-cache" / "node_modules").mkdir(parents=True)
        (self.deps / "app" / "node_modules" / "dep" / "node_modules").mkdir(parents=True)
        outside = self.base / "outside"
        (outside / "node_modules").mkdir(parents=True)
        (self.deps / "linked").symlink_to(outside, target_is_directory=True)

        expected = [
            "/deps/app/node_modules",
            "/deps/infra/node_modules",
            "/deps/packages/web/node_modules",
        ]
        self.assertEqual(sa_sandbox.discover_node_module_paths(self.deps), expected)
        for ecosystem in ("node-npm", "node-pnpm"):
            with self.subTest(ecosystem=ecosystem):
                argv, _ = sa_sandbox.build_docker_command(
                    ecosystem=ecosystem,
                    repo_path=self.repo,
                    command=["node", "-e", "1"],
                    deps_dir=self.deps,
                )
                self.assertEqual(self._env_map(argv)["NODE_PATH"], ":".join(expected))

    def test_root_node_modules_comes_first(self) -> None:
        (self.deps / "node_modules").mkdir()
        (self.deps / "app" / "node_modules").mkdir(parents=True)
        self.assertEqual(
            sa_sandbox.discover_node_module_paths(self.deps),
            ["/deps/node_modules", "/deps/app/node_modules"],
        )

    def test_empty_deps_dir_keeps_default_node_path(self) -> None:
        argv, _ = sa_sandbox.build_docker_command(
            ecosystem="node-npm",
            repo_path=self.repo,
            command=["node", "-e", "1"],
            deps_dir=self.deps,
        )
        self.assertEqual(self._env_map(argv)["NODE_PATH"], "/deps/node_modules")

    def test_invalid_node_path_entries_are_rejected(self) -> None:
        for bad in ("/deps/a:b/node_modules", "/etc/node_modules", "/deps/../x"):
            with self.subTest(bad=bad), self.assertRaises(sa_sandbox.SandboxError):
                sa_sandbox.build_container_env("node-npm", has_deps=True, node_paths=[bad])



class TimeoutContainerCleanupTests(unittest.TestCase):
    """Verify a timed-out run kills the docker client first, then removes the container."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "example-org-repo"
        self.repo.mkdir()

    def test_timeout_kills_and_reaps_proc_before_removing_container(self) -> None:
        events: list[str] = []
        procs: list[_PipedProc] = []

        def _FakeProc(*args, **kwargs):  # type: ignore[no-untyped-def]
            proc = _PipedProc(b"partial-out", b"partial-err", hang=True, events=events)
            procs.append(proc)
            return proc

        def _fake_rm(name: str, **kwargs) -> bool:  # type: ignore[no-untyped-def]
            events.append(f"rm:{name}")
            return True

        with (
            mock.patch.object(sa_sandbox.subprocess, "Popen", _FakeProc),
            mock.patch.object(sa_sandbox, "_force_remove_container", side_effect=_fake_rm) as rm,
        ):
            result = sa_sandbox.run_sandbox(
                run_dir=self.base / "run",
                repo_path=self.repo,
                ecosystem="python-uv",
                command=["sleep", "999"],
                agent_id="calibration",
                timeout=0.3,
                lock_dir=self.base / "locks",
                stage_artifacts=False,
            )
        self.assertTrue(result.timed_out)
        self.assertEqual(result.returncode, sa_sandbox.EXIT_TIMEOUT)
        self.assertEqual(events[:2], ["kill", "reap"])
        self.assertEqual(events[2], f"rm:{result.container_name}")
        # Removed once; the finally block does not repeat a successful removal.
        self.assertEqual(rm.call_count, 1)
        self.assertEqual(result.stdout, "partial-out")
        self.assertEqual(result.stderr, "partial-err")
        # Bounded reap: kill() then wait(timeout=...), never an unbounded read.
        self.assertEqual(procs[0].wait_timeouts, [30.0])

    def test_failed_removal_is_retried_in_finally(self) -> None:
        def _FakeProc(*args, **kwargs):  # type: ignore[no-untyped-def]
            return _PipedProc(hang=True)

        with (
            mock.patch.object(sa_sandbox.subprocess, "Popen", _FakeProc),
            mock.patch.object(sa_sandbox, "_force_remove_container", return_value=False) as rm,
        ):
            sa_sandbox.run_sandbox(
                run_dir=self.base / "run",
                repo_path=self.repo,
                ecosystem="python-uv",
                command=["sleep", "999"],
                timeout=0.2,
                lock_dir=self.base / "locks",
                stage_artifacts=False,
            )
        self.assertEqual(rm.call_count, 2)

    def test_force_remove_uses_30s_timeout_and_retries_real_errors_only(self) -> None:
        def _completed(rc: int, stderr: str) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(["docker"], rc, "", stderr)

        cases = {
            "removed": ([_completed(0, "")], True, 1),
            "already-gone": (
                [_completed(1, "Error response from daemon: No such container: c1")],
                True,
                1,
            ),
            "daemon-error-then-ok": (
                [_completed(1, "Error response from daemon: removal in progress"), _completed(0, "")],
                True,
                2,
            ),
            "hung-then-hung": (
                [subprocess.TimeoutExpired("docker rm", 30), subprocess.TimeoutExpired("docker rm", 30)],
                False,
                2,
            ),
        }
        for name, (side_effects, expected, expected_calls) in cases.items():
            with self.subTest(case=name):
                with (
                    mock.patch.object(sa_sandbox.subprocess, "run", side_effect=side_effects) as run,
                    mock.patch.object(sa_sandbox.time, "sleep") as sleep,
                ):
                    self.assertIs(sa_sandbox._force_remove_container("c1"), expected)
                self.assertEqual(run.call_count, expected_calls)
                for call in run.call_args_list:
                    self.assertEqual(call.args[0], ["docker", "rm", "-f", "c1"])
                    self.assertEqual(call.kwargs["timeout"], 30.0)
                self.assertEqual(sleep.call_count, expected_calls - 1)



import io  # noqa: E402
import tarfile  # noqa: E402


def _tar_bytes(members: list[tuple[tarfile.TarInfo, bytes | None]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as archive:
        for info, data in members:
            archive.addfile(info, io.BytesIO(data) if data is not None else None)
    return buf.getvalue()


def _reg(name: str, data: bytes) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


def _special(name: str, kind: bytes, linkname: str = "") -> tuple[tarfile.TarInfo, None]:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = linkname
    return info, None


class AllowlistValidationTests(unittest.TestCase):
    """Verify predeclared artifact path and allowlist validation."""

    def test_clean_relative_paths_are_accepted(self) -> None:
        self.assertEqual(sa_sandbox.validate_artifact_relpath("result.json"), ("result.json",))
        self.assertEqual(
            sa_sandbox.validate_artifact_relpath("sub/result.json"), ("sub", "result.json")
        )
        self.assertEqual(
            sa_sandbox.validate_artifact_allowlist(["result.json", "sub/result.json"]),
            ("result.json", "sub/result.json"),
        )
        self.assertEqual(sa_sandbox.validate_artifact_allowlist(None), ())

    def test_unsafe_paths_are_rejected(self) -> None:
        for bad in (
            "",
            "/etc/passwd",
            ".",
            "..",
            "../escape.json",
            "sub/../x.json",
            "sub\\x.json",
            "a\x00b",
            ".hidden",
            "sub/.hidden",
            "a//b",
            "sub/",
            "a/" * 9 + "x",
        ):
            with self.subTest(bad=bad), self.assertRaises(sa_sandbox.ArtifactPromotionError):
                sa_sandbox.validate_artifact_relpath(bad)

    def test_allowlist_rejects_duplicates_parent_conflicts_and_strings(self) -> None:
        for bad in (["a.json", "a.json"], ["sub", "sub/x.json"], "result.json"):
            with self.subTest(bad=bad), self.assertRaises(sa_sandbox.ArtifactPromotionError):
                sa_sandbox.validate_artifact_allowlist(bad)  # type: ignore[arg-type]
        too_many = [f"f{i}.json" for i in range(sa_sandbox.MAX_ALLOWLIST_ENTRIES + 1)]
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.validate_artifact_allowlist(too_many)


class AllowlistPromotionTests(unittest.TestCase):
    """Verify nested allowlisted promotion, retained descriptors, and post-read fstat checks."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = self.base / "audit-run"
        self.run_dir.mkdir()
        self.src = self.run_dir / "scratch" / "agent-x"
        (self.src / "sub").mkdir(parents=True)
        (self.src / "result.json").write_bytes(b'{"ok": true}\n')
        (self.src / "sub" / "result.json").write_bytes(b'{"nested": true}\n')
        (self.src / "unlisted.txt").write_bytes(b"never promote\n")
        self.artifacts = self.run_dir / "agents" / "agent-x" / "artifacts"

    def test_nested_allowlisted_path_promotes_and_legacy_nested_is_rejected(self) -> None:
        allow = ["sub/result.json"]
        promoted = sa_sandbox.promote_artifact(
            self.run_dir, "agent-x", self.src, "sub/result.json", allowlist=allow
        )
        self.assertEqual(promoted, self.artifacts / "sub" / "result.json")
        self.assertEqual(promoted.read_bytes(), b'{"nested": true}\n')
        self.assertEqual(stat.S_IMODE((self.artifacts / "sub").stat().st_mode), 0o700)
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.promote_artifact(self.run_dir, "agent-x", self.src, "sub/result.json")
        with self.assertRaisesRegex(sa_sandbox.ArtifactPromotionError, "not in the predeclared"):
            sa_sandbox.promote_artifact(
                self.run_dir, "agent-x", self.src, "result.json", allowlist=allow
            )
        # Cumulative cap counts nested artifacts (regression: listdir used to reject dirs).
        with self.assertRaisesRegex(sa_sandbox.ArtifactPromotionError, "cumulative"):
            sa_sandbox.promote_artifact(
                self.run_dir,
                "agent-x",
                self.src,
                "result.json",
                allowlist=["result.json"],
                max_agent_bytes=len(b'{"nested": true}\n') + 1,
            )

    def test_symlinked_source_parent_segment_is_rejected(self) -> None:
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "result.json").write_text("secret", encoding="utf-8")
        (self.src / "linkdir").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(sa_sandbox.ArtifactPromotionError, "symlink"):
            sa_sandbox.promote_artifact(
                self.run_dir, "agent-x", self.src, "linkdir/result.json", allowlist=["linkdir/result.json"]
            )

    def test_retained_descriptors_are_used_and_left_open(self) -> None:
        src_fd = os.open(self.src, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.artifacts.mkdir(parents=True)
        art_fd = os.open(self.artifacts, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            sa_sandbox.promote_artifact(
                self.run_dir,
                "agent-x",
                None,
                "result.json",
                allowlist=["result.json"],
                src_dir_fd=src_fd,
                artifacts_fd=art_fd,
            )
            os.fstat(src_fd)
            os.fstat(art_fd)  # still open: promote_artifact never closes retained fds
        finally:
            os.close(src_fd)
            os.close(art_fd)
        self.assertEqual((self.artifacts / "result.json").read_bytes(), b'{"ok": true}\n')

    def test_post_read_fstat_identity_and_size_mismatch_is_rejected(self) -> None:
        real_read = os.read
        target = self.src / "result.json"

        grew = {"done": False}

        def _growing_read(fd, n):  # type: ignore[no-untyped-def]
            data = real_read(fd, n)
            if data and not grew["done"]:
                grew["done"] = True
                with target.open("ab") as handle:  # file grows once during the read
                    handle.write(b"X")
            return data

        def _short_read_factory():  # type: ignore[no-untyped-def]
            state = {"calls": 0}

            def _short_read(fd, n):  # type: ignore[no-untyped-def]
                state["calls"] += 1
                data = real_read(fd, n)
                return data[:-1] if state["calls"] == 1 and data else b""

            return _short_read

        for name, fake_read, pattern in (
            ("grows", _growing_read, "changed identity"),
            ("short", _short_read_factory(), "fstat verified"),
        ):
            with self.subTest(case=name):
                target.write_bytes(b'{"ok": true}\n')
                with mock.patch.object(sa_sandbox.os, "read", side_effect=fake_read):
                    with self.assertRaisesRegex(sa_sandbox.ArtifactPromotionError, pattern):
                        sa_sandbox.promote_artifact(
                            self.run_dir, "agent-x", self.src, "result.json", allowlist=["result.json"]
                        )
                self.assertFalse((self.artifacts / "result.json").exists())

        ino_calls = {"n": 0}
        real_fstat = os.fstat

        def _swapped_fstat(fd):  # type: ignore[no-untyped-def]
            st = real_fstat(fd)
            if stat.S_ISREG(st.st_mode) and st.st_size == len(b'{"ok": true}\n'):
                ino_calls["n"] += 1
                if ino_calls["n"] == 2:  # post-read fstat of the source
                    fields = list(st)
                    fields[stat.ST_INO] = st.st_ino + 1
                    return os.stat_result(fields)
            return st

        target.write_bytes(b'{"ok": true}\n')
        with mock.patch.object(sa_sandbox.os, "fstat", side_effect=_swapped_fstat):
            with self.assertRaisesRegex(sa_sandbox.ArtifactPromotionError, "changed identity"):
                sa_sandbox.promote_artifact(
                    self.run_dir, "agent-x", self.src, "result.json", allowlist=["result.json"]
                )

    def test_promote_directory_with_allowlist_ignores_unlisted_and_skips_missing(self) -> None:
        promoted = sa_sandbox.promote_directory(
            self.run_dir,
            "agent-x",
            self.src,
            allowlist=["result.json", "sub/result.json", "absent.json"],
        )
        self.assertEqual(
            sorted(p.relative_to(self.artifacts).as_posix() for p in promoted),
            ["result.json", "sub/result.json"],
        )
        self.assertFalse((self.artifacts / "unlisted.txt").exists())


class OutMountAndHolderCommandTests(unittest.TestCase):
    """Verify /out is always kernel-bounded and never a writable host bind mount."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()

    @staticmethod
    def _bind_mounts(cmd: list[str]) -> list[str]:
        return [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-v"]

    def test_default_out_is_16m_noexec_tmpfs_with_no_writable_host_bind(self) -> None:
        for ecosystem in sa_sandbox.SUPPORTED_ECOSYSTEMS:
            with self.subTest(ecosystem=ecosystem):
                cmd, _ = sa_sandbox.build_docker_command(
                    ecosystem=ecosystem, repo_path=self.repo, command=["true"]
                )
                tmpfs = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--tmpfs"]
                self.assertIn("/out:rw,noexec,nosuid,nodev,size=16m,mode=1777", tmpfs)
                self.assertTrue(all(m.endswith(":ro") for m in self._bind_mounts(cmd)))

    def test_out_volume_mount_and_name_validation(self) -> None:
        cmd, _ = sa_sandbox.build_docker_command(
            ecosystem="python-uv", repo_path=self.repo, command=["true"], out_volume="sa-out-x-1-ab"
        )
        self.assertIn("sa-out-x-1-ab:/out:rw", cmd)
        self.assertNotIn("/out:rw,noexec,nosuid,nodev,size=16m,mode=1777", cmd)
        writable = [m for m in self._bind_mounts(cmd) if not m.endswith(":ro")]
        self.assertEqual(writable, ["sa-out-x-1-ab:/out:rw"])  # a named volume, not a host path
        for bad in ("/host/path", "../x", "a:b", ""):
            with self.subTest(bad=bad), self.assertRaises(sa_sandbox.SandboxError):
                sa_sandbox.build_docker_command(
                    ecosystem="python-uv", repo_path=self.repo, command=["true"], out_volume=bad
                )

    def test_volume_and_holder_commands(self) -> None:
        self.assertEqual(
            sa_sandbox.build_out_volume_create_command("sa-out-v"),
            [
                "docker", "volume", "create", "--driver", "local",
                "--opt", "type=tmpfs", "--opt", "device=tmpfs",
                "--opt", "o=size=16m,noexec,nosuid,nodev,mode=1777", "sa-out-v",
            ],
        )
        holder = sa_sandbox.build_holder_command("sa-holder-h", "sa-out-v", "python:3.13-slim")
        for flag, value in (
            ("--network", "none"),
            ("--cap-drop", "ALL"),
            ("--security-opt", "no-new-privileges"),
            ("--user", "65534:65534"),
            ("--memory", "32m"),
            ("--pids-limit", "8"),
            ("-v", "sa-out-v:/out:ro"),
        ):
            self.assertEqual(holder[holder.index(flag) + 1], value)
        self.assertIn("--read-only", holder)
        self.assertEqual(holder[:5], ["docker", "run", "--pull=never", "--log-driver=none", "-d"])
        self.assertEqual([a for a in holder if a.startswith("--pull")], ["--pull=never"])
        self.assertEqual([a for a in holder if a.startswith("--log")], ["--log-driver=none"])
        self.assertEqual(holder[-3:], ["python:3.13-slim", "sleep", "3600"])

    def test_every_docker_run_argv_in_runner_never_pulls(self) -> None:
        import ast

        tree = ast.parse((SCRIPTS_DIR / "sa_sandbox.py").read_text(encoding="utf-8"))
        run_lists = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.List)
            and len(node.elts) >= 2
            and all(isinstance(e, ast.Constant) for e in node.elts[:2])
            and [e.value for e in node.elts[:2]] == ["docker", "run"]  # type: ignore[attr-defined]
        ]
        self.assertEqual(len(run_lists), 2, "expected exactly the target and holder docker run argv")
        for node in run_lists:
            for index, name in ((2, "PULL_FLAG"), (3, "LOG_DRIVER_FLAG")):
                element = node.elts[index]
                self.assertIsInstance(element, ast.Name, f"line {node.lineno}")
                self.assertEqual(element.id, name, f"line {node.lineno}")  # type: ignore[attr-defined]
        self.assertEqual(sa_sandbox.PULL_FLAG, "--pull=never")
        self.assertEqual(sa_sandbox.LOG_DRIVER_FLAG, "--log-driver=none")

    def test_runner_never_calls_unbounded_communicate(self) -> None:
        import ast

        tree = ast.parse((SCRIPTS_DIR / "sa_sandbox.py").read_text(encoding="utf-8"))
        calls = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "communicate"
        ]
        self.assertEqual(calls, [])


class TarExtractionTests(unittest.TestCase):
    """Verify in-memory docker cp tar parsing accepts only one regular member."""

    def test_single_regular_member_is_returned(self) -> None:
        data = _tar_bytes([_reg("result.json", b"{}\n")])
        self.assertEqual(
            sa_sandbox.extract_single_regular_file(data, expected_name="result.json", expected_size=3),
            b"{}\n",
        )

    def test_unsafe_archives_are_rejected(self) -> None:
        cases = {
            "symlink": _tar_bytes([_special("result.json", tarfile.SYMTYPE, "/etc/passwd")]),
            "hardlink": _tar_bytes([_special("result.json", tarfile.LNKTYPE, "other")]),
            "directory": _tar_bytes([_special("result.json", tarfile.DIRTYPE)]),
            "fifo": _tar_bytes([_special("result.json", tarfile.FIFOTYPE)]),
            "chardev": _tar_bytes([_special("result.json", tarfile.CHRTYPE)]),
            "two-members": _tar_bytes([_reg("result.json", b"{}\n"), _reg("extra", b"x")]),
            "wrong-name": _tar_bytes([_reg("other.json", b"{}\n")]),
            "size-mismatch": _tar_bytes([_reg("result.json", b"{}\n{}\n")]),
            "garbage": b"not a tar archive" * 10,
        }
        for name, data in cases.items():
            with self.subTest(case=name), self.assertRaises(sa_sandbox.ArtifactPromotionError):
                sa_sandbox.extract_single_regular_file(data, expected_name="result.json", expected_size=3)
        big = _tar_bytes([_reg("result.json", b"A" * 11)])
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.extract_single_regular_file(
                big, expected_name="result.json", expected_size=11, max_file_bytes=10
            )


class HolderInspectionTests(unittest.TestCase):
    """Verify holder-side stat inspection of allowlisted paths."""

    def _inspect(self, stdout: str, stderr: str = "", rc: int = 0, parts=("sub", "result.json")):  # type: ignore[no-untyped-def]
        completed = subprocess.CompletedProcess([], rc, stdout, stderr)
        with mock.patch.object(sa_sandbox.subprocess, "run", return_value=completed) as run:
            value = sa_sandbox.inspect_holder_artifact("holder", parts, max_file_bytes=100)
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ["docker", "exec"])
        self.assertEqual(argv[-2:], ["/out/sub", "/out/sub/result.json"][-len(parts):] if len(parts) == 2 else argv[-2:])
        return value

    def test_regular_file_returns_size_and_missing_returns_none(self) -> None:
        ok = "/out/sub|directory|2|40\n/out/sub/result.json|regular file|1|12\n"
        self.assertEqual(self._inspect(ok), 12)
        missing = "/out/sub|directory|2|40\n"
        self.assertIsNone(
            self._inspect(missing, "stat: cannot statx '/out/sub/result.json': No such file or directory", 1)
        )
        self.assertIsNone(self._inspect("", "stat: cannot statx: No such file or directory", 1))

    def test_violations_are_rejected(self) -> None:
        cases = {
            "symlink-segment": "/out/sub|symbolic link|1|7\n/out/sub/result.json|regular file|1|12\n",
            "leaf-symlink": "/out/sub|directory|2|40\n/out/sub/result.json|symbolic link|1|11\n",
            "leaf-fifo": "/out/sub|directory|2|40\n/out/sub/result.json|fifo|1|0\n",
            "hardlink": "/out/sub|directory|2|40\n/out/sub/result.json|regular file|2|12\n",
            "too-big": "/out/sub|directory|2|40\n/out/sub/result.json|regular file|1|101\n",
        }
        for name, stdout in cases.items():
            with self.subTest(case=name), self.assertRaises(sa_sandbox.ArtifactPromotionError):
                self._inspect(stdout)
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            self._inspect("", "Error response from daemon: container is not running", 1)


class AllowlistRunOrchestrationTests(unittest.TestCase):
    """Verify run_sandbox ordering, allowlist-only extraction, and cleanup with mocked Docker."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.run_dir = self.base / "run"
        self.events: list[str] = []

    def _fake_run(self, argv, **kwargs):  # type: ignore[no-untyped-def]
        argv = list(argv)
        if argv[:3] == ["docker", "volume", "create"]:
            self.events.append("volume-create")
        elif argv[:5] == ["docker", "run", "--pull=never", "--log-driver=none", "-d"]:
            self.events.append("holder-start")
        elif argv[:3] == ["docker", "rm", "-f"]:
            self.events.append(f"rm:{argv[3].split('-')[1]}")
        elif argv[:4] == ["docker", "volume", "rm", "-f"]:
            self.events.append("volume-rm")
        elif argv[:2] == ["docker", "exec"]:
            paths = argv[argv.index("--") + 1 :]
            self.events.append(f"inspect:{paths[-1]}")
            lines = [f"{p}|directory|2|40" for p in paths[:-1]] + [f"{paths[-1]}|regular file|1|3"]
            return subprocess.CompletedProcess(argv, 0, "\n".join(lines) + "\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def _fake_stream(self, argv, **kwargs):  # type: ignore[no-untyped-def]
        source = argv[2].split(":", 1)[1]
        self.events.append(f"cp:{source}")
        return 0, _tar_bytes([_reg(source.rsplit("/", 1)[1], b"{}\n")]), ""

    def _run(  # type: ignore[no-untyped-def]
        self, *, timeout_first: bool = False, stdout: bytes = b"", stderr: bytes = b""
    ):
        test = self

        def _Proc(*args, **kwargs):  # type: ignore[no-untyped-def]
            test.events.append("target-run")
            return _PipedProc(stdout, stderr, hang=timeout_first, events=test.events)

        fds_before = set(os.listdir("/proc/self/fd"))
        with (
            mock.patch.object(sa_sandbox.subprocess, "run", side_effect=self._fake_run),
            mock.patch.object(sa_sandbox.subprocess, "Popen", _Proc),
            mock.patch.object(sa_sandbox, "_read_bounded_stream", side_effect=self._fake_stream),
        ):
            result = sa_sandbox.run_sandbox(
                run_dir=self.run_dir,
                repo_path=self.repo,
                ecosystem="python-uv",
                command=["true"],
                agent_id="agent-x",
                timeout=0.3 if timeout_first else 5.0,
                lock_dir=self.base / "locks",
                allowlist=["result.json", "sub/result.json"],
            )
        self.assertEqual(set(os.listdir("/proc/self/fd")) - fds_before, set())
        return result

    def test_promotes_only_allowlist_after_target_removed_and_cleans_up(self) -> None:
        result = self._run()
        self.assertEqual(
            self.events,
            [
                "volume-create",
                "holder-start",
                "target-run",
                "rm:sandbox",
                "inspect:/out/result.json",
                "cp:/out/result.json",
                "inspect:/out/sub/result.json",
                "cp:/out/sub/result.json",
                "rm:holder",
                "volume-rm",
            ],
        )
        artifacts = self.run_dir / "agents" / "agent-x" / "artifacts"
        self.assertEqual(
            sorted(p.relative_to(artifacts).as_posix() for p in result.promoted_artifacts),
            ["result.json", "sub/result.json"],
        )
        self.assertTrue(result.out_volume.startswith("sa-out-agent-x-"))
        self.assertTrue(result.holder_container.startswith("sa-holder-agent-x-"))
        self.assertEqual(list((self.run_dir / "scratch").iterdir()), [])  # scratch removed

    def test_timeout_promotes_nothing_and_still_removes_holder_and_volume(self) -> None:
        result = self._run(timeout_first=True)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.promoted_artifacts, ())
        self.assertFalse(any(e.startswith(("inspect:", "cp:")) for e in self.events))
        self.assertEqual(self.events[-3:], ["rm:sandbox", "rm:holder", "volume-rm"])
        self.assertLess(self.events.index("kill"), self.events.index("rm:sandbox"))

    def test_output_flood_kills_target_and_promotes_nothing(self) -> None:
        cap = sa_sandbox.MAX_OUTPUT_BYTES
        for stream in ("stdout", "stderr"):
            with self.subTest(stream=stream):
                self.events = []
                flood = b"A" * (3 * cap)
                result = self._run(**{stream: flood})
                self.assertTrue(result.output_limit_exceeded)
                self.assertEqual(result.returncode, sa_sandbox.EXIT_OUTPUT_LIMIT)
                self.assertFalse(result.timed_out)
                self.assertEqual(len(getattr(result, stream)), cap)
                self.assertEqual(result.promoted_artifacts, ())
                self.assertFalse(any(e.startswith(("inspect:", "cp:")) for e in self.events))
                self.assertLess(self.events.index("kill"), self.events.index("rm:sandbox"))
                self.assertEqual(self.events[-3:], ["rm:sandbox", "rm:holder", "volume-rm"])
                self.assertEqual(list((self.run_dir / "scratch").iterdir()), [])

    def test_output_exactly_at_cap_is_not_an_overflow(self) -> None:
        cap = sa_sandbox.MAX_OUTPUT_BYTES
        result = self._run(stdout=b"B" * cap, stderr=b"C" * cap)
        self.assertFalse(result.output_limit_exceeded)
        self.assertEqual(result.returncode, 0)
        self.assertEqual((len(result.stdout), len(result.stderr)), (cap, cap))
        self.assertNotIn("kill", self.events)

    def test_allowlist_requires_stage_artifacts_and_cli_rejects_conflict(self) -> None:
        with self.assertRaises(sa_sandbox.SandboxError):
            sa_sandbox.run_sandbox(
                run_dir=self.run_dir,
                repo_path=self.repo,
                ecosystem="python-uv",
                command=["true"],
                stage_artifacts=False,
                allowlist=["a.json"],
                lock_dir=self.base / "locks",
            )
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox.run_sandbox(
                run_dir=self.run_dir,
                repo_path=self.repo,
                ecosystem="python-uv",
                command=["true"],
                allowlist=["../a.json"],
                lock_dir=self.base / "locks",
            )
        self.assertFalse((self.run_dir / "scratch").exists())
        with self.assertRaises(SystemExit):
            sa_sandbox.main(
                [
                    "--run-dir", str(self.run_dir), "--repo", str(self.repo),
                    "--ecosystem", "python-uv", "--allow-artifact", "a.json",
                    "--no-stage-artifacts", "--", "true",
                ]
            )


class BoundedOutputAndImagePinTests(unittest.TestCase):
    """Bounded pipe draining, bounded reaping, and calibrated image_id preference."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_kill_and_reap_closes_pipes_kills_and_waits_with_a_bound(self) -> None:
        proc = _PipedProc(b"x" * 10, hang=True)
        sa_sandbox._kill_and_reap(proc, timeout=7.0)  # type: ignore[arg-type]
        self.assertTrue(proc.killed)
        self.assertTrue(proc.stdout.closed and proc.stderr.closed)
        self.assertEqual(proc.wait_timeouts, [7.0])

        stuck = mock.MagicMock()
        stuck.wait.side_effect = subprocess.TimeoutExpired("docker run", 1.0)
        stuck.communicate.side_effect = AssertionError("communicate must never be called")
        sa_sandbox._kill_and_reap(stuck, timeout=1.0)
        stuck.kill.assert_called_once()
        stuck.wait.assert_called_once_with(timeout=1.0)
        stuck.communicate.assert_not_called()

    def test_drain_bounded_caps_each_stream_and_reports_deadline(self) -> None:
        import time as _time

        cap = 4096
        proc = _PipedProc(b"o" * (cap * 50), b"e" * 100)
        got = sa_sandbox._drain_bounded(
            proc, deadline=_time.monotonic() + 10, max_stdout=cap, max_stderr=cap  # type: ignore[arg-type]
        )
        self.assertTrue(got.overflow)
        self.assertFalse(got.timed_out)
        self.assertEqual(len(got.stdout), cap)
        self.assertTrue(proc.stdout.closed and proc.stderr.closed)
        proc.kill()
        proc.wait()

        hung = _PipedProc(b"partial", hang=True)
        started = _time.monotonic()
        got = sa_sandbox._drain_bounded(
            hung, deadline=_time.monotonic() + 0.3, max_stdout=cap, max_stderr=cap  # type: ignore[arg-type]
        )
        self.assertTrue(got.timed_out)
        self.assertFalse(got.overflow)
        self.assertEqual(got.stdout, b"partial")
        self.assertLess(_time.monotonic() - started, 5.0)
        hung.kill()
        hung.wait()

    def test_read_bounded_stream_with_real_process(self) -> None:
        ok = [sys.executable, "-c", "import sys; sys.stdout.write('t' * 1000); sys.stderr.write('warn')"]
        code, data, err = sa_sandbox._read_bounded_stream(ok, limit=2000, timeout=30)
        self.assertEqual((code, data, err), (0, b"t" * 1000, "warn"))
        flood = [sys.executable, "-c", "import sys; sys.stdout.write('f' * 500000)"]
        with self.assertRaises(sa_sandbox.ArtifactPromotionError):
            sa_sandbox._read_bounded_stream(flood, limit=1000, timeout=30)
        slow = [sys.executable, "-c", "import time; time.sleep(30)"]
        code, data, _ = sa_sandbox._read_bounded_stream(slow, limit=1000, timeout=0.5)
        self.assertNotEqual(code, 0)
        self.assertEqual(data, b"")

    def test_calibrated_image_prefers_valid_image_id(self) -> None:
        good = "sha256:" + "c" * 64
        cases = [
            ({"image": "python:3.13-slim", "image_id": good}, good),
            ({"image": "python:3.13-slim", "image_id": "sha256:short"}, "python:3.13-slim"),
            ({"image": "python:3.13-slim", "image_id": 42}, "python:3.13-slim"),
            ({"image": "python:3.13-slim"}, "python:3.13-slim"),
            ({}, None),
        ]
        for config, expected in cases:
            with self.subTest(config=config):
                self.assertEqual(sa_sandbox.calibrated_image(config), expected)

    def test_main_uses_calibrated_image_id_unless_image_flag_given(self) -> None:
        import json as _json

        good = "sha256:" + "d" * 64
        repo = self.base / "repo"
        repo.mkdir()
        run_dir = self.base / "run"
        (run_dir / "env").mkdir(parents=True)
        (run_dir / "env" / "sandbox-config.json").write_text(
            _json.dumps(
                {"ecosystem": "python-uv", "image": "python:3.13-slim", "image_id": good,
                 "repo_path": str(repo)}
            ),
            encoding="utf-8",
        )
        seen: list[object] = []

        def _fake_run_sandbox(**kwargs):  # type: ignore[no-untyped-def]
            seen.append(kwargs["image"])
            return sa_sandbox.SandboxResult(0, "", "", "c", [])

        with mock.patch.object(sa_sandbox, "run_sandbox", side_effect=_fake_run_sandbox):
            self.assertEqual(sa_sandbox.main(["--run-dir", str(run_dir), "--", "true"]), 0)
            self.assertEqual(
                sa_sandbox.main(["--run-dir", str(run_dir), "--image", "custom:tag", "--", "true"]), 0
            )
        self.assertEqual(seen, [good, "custom:tag"])

    def test_main_reports_output_limit_and_returns_138(self) -> None:
        import contextlib
        import io

        repo = self.base / "repo2"
        repo.mkdir()
        flooded = sa_sandbox.SandboxResult(
            sa_sandbox.EXIT_OUTPUT_LIMIT, "A" * 10, "", "c", [], output_limit_exceeded=True
        )
        err = io.StringIO()
        with (
            mock.patch.object(sa_sandbox, "run_sandbox", return_value=flooded),
            contextlib.redirect_stderr(err),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = sa_sandbox.main(
                ["--run-dir", str(self.base / "run2"), "--repo", str(repo), "--ecosystem", "python-uv",
                 "--", "true"]
            )
        self.assertEqual(code, 138)
        self.assertIn("output exceeded", err.getvalue())


def _docker_leftovers(prefixes: tuple[str, ...]) -> list[str]:
    names = subprocess.run(
        ["docker", "ps", "-a", "--format", "{{.Names}}"], capture_output=True, text=True, check=False
    ).stdout.split()
    volumes = subprocess.run(
        ["docker", "volume", "ls", "--format", "{{.Name}}"], capture_output=True, text=True, check=False
    ).stdout.split()
    return [n for n in names + volumes if n.startswith(prefixes)]


@unittest.skipUnless(shutil.which("docker") is not None, "Docker CLI not available")
class RealPullNeverFailsClosedTests(unittest.TestCase):
    """A missing local image fails closed (exit 125) for target and holder, with no pull."""

    def setUp(self) -> None:
        probe = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True, text=True, check=False, timeout=15,
        )
        if probe.returncode != 0:
            self.skipTest("Docker daemon not reachable")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "example-org-app"
        self.repo.mkdir()
        tag = os.urandom(6).hex()
        self.image = f"sa-pull-never-absent-{tag}:absent"
        self.names = (f"sa-sandbox-pullnever-{tag}", f"sa-holder-pullnever-{tag}")
        self.volume = f"sa-out-pullnever-{tag}"
        self.addCleanup(self._cleanup)

    def _cleanup(self) -> None:
        for name in self.names:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False, timeout=30)
        subprocess.run(
            ["docker", "volume", "rm", "-f", self.volume], capture_output=True, check=False, timeout=30
        )

    def test_missing_image_fails_closed_without_pulling(self) -> None:
        target, _ = sa_sandbox.build_docker_command(
            ecosystem="python-uv", repo_path=self.repo, command=["true"],
            image=self.image, container_name=self.names[0],
        )
        holder = sa_sandbox.build_holder_command(self.names[1], self.volume, self.image)
        for argv in (target, holder):
            with self.subTest(kind=argv[3]):
                completed = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=60)
                self.assertEqual(completed.returncode, 125, completed.stderr)
                self.assertIn("No such image", completed.stderr)
                self.assertNotIn("Pulling", completed.stdout + completed.stderr)
        inspect = subprocess.run(
            ["docker", "image", "inspect", self.image], capture_output=True, check=False, timeout=15
        )
        self.assertNotEqual(inspect.returncode, 0)


@unittest.skipUnless(
    _docker_python_image_available(),
    "Docker daemon or python:3.13-slim image not available in this environment",
)
class RealAllowlistPromotionTests(unittest.TestCase):
    """Live tmpfs /out quota, allowlist-only promotion, and zero leaked containers/volumes."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = self.base / "audit-run"
        self.repo = self.base / "example-org-app"
        self.repo.mkdir(mode=0o755)

    def _assert_no_leaks(self, result: sa_sandbox.SandboxResult | None = None) -> None:
        prefixes = ("sa-holder-real-", "sa-out-real-", "sa-sandbox-real-")
        self.assertEqual(_docker_leftovers(prefixes), [])

    def test_out_tmpfs_quota_hits_enospc_at_16mib(self) -> None:
        for allow in (None, ["marker.txt"]):
            with self.subTest(allowlist=allow):
                result = sa_sandbox.run_sandbox(
                    run_dir=self.run_dir,
                    repo_path=self.repo,
                    ecosystem="python-uv",
                    command=[
                        "sh",
                        "-c",
                        "dd if=/dev/zero of=/out/a bs=1048576 count=10 2>/dev/null && "
                        "if dd if=/dev/zero of=/out/b bs=1048576 count=10 2>/tmp/e; then echo QUOTA_BYPASSED; "
                        "else grep -q 'No space left' /tmp/e && echo QUOTA_ENOSPC; fi",
                    ],
                    agent_id="real-quota",
                    timeout=60.0,
                    allowlist=allow,
                )
                self.assertIn("QUOTA_ENOSPC", result.stdout, result.stderr)
                self.assertEqual(result.promoted_artifacts, ())
        self._assert_no_leaks()

    def test_only_allowlisted_files_are_promoted(self) -> None:
        result = sa_sandbox.run_sandbox(
            run_dir=self.run_dir,
            repo_path=self.repo,
            ecosystem="python-uv",
            command=[
                "sh",
                "-c",
                "mkdir /out/sub && printf '{\"ok\":1}' > /out/result.json && "
                "printf '{\"n\":2}' > /out/sub/result.json && printf secret > /out/unlisted.txt && "
                "ln -s /etc/hostname /out/link.txt",
            ],
            agent_id="real-allow",
            timeout=60.0,
            allowlist=["result.json", "sub/result.json", "absent.json"],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        artifacts = self.run_dir / "agents" / "real-allow" / "artifacts"
        self.assertEqual(
            sorted(p.relative_to(artifacts).as_posix() for p in result.promoted_artifacts),
            ["result.json", "sub/result.json"],
        )
        self.assertEqual((artifacts / "result.json").read_text(encoding="utf-8"), '{"ok":1}')
        self.assertFalse((artifacts / "unlisted.txt").exists())
        self.assertFalse((artifacts / "link.txt").exists())
        self.assertEqual(list((self.run_dir / "scratch").iterdir()), [])
        self.assertEqual(_docker_leftovers((result.holder_container, result.out_volume)), [])

        for bad_cmd, allow in (
            ("ln -s /etc/hostname /out/link.txt", ["link.txt"]),
            ("mkdir /out/real && printf x > /out/real/f && ln -s real /out/sub", ["sub/f"]),
            ("printf x > /out/a && ln /out/a /out/b", ["a"]),
            ("mkfifo /out/p", ["p"]),
            ("head -c 300000 /dev/zero > /out/big", ["big"]),
        ):
            with self.subTest(cmd=bad_cmd), self.assertRaises(sa_sandbox.ArtifactPromotionError):
                sa_sandbox.run_sandbox(
                    run_dir=self.run_dir,
                    repo_path=self.repo,
                    ecosystem="python-uv",
                    command=["sh", "-c", bad_cmd],
                    agent_id="real-reject",
                    timeout=60.0,
                    allowlist=allow,
                )
        self.assertFalse((self.run_dir / "agents" / "real-reject" / "artifacts" / "link.txt").exists())
        self._assert_no_leaks()

    def test_output_flood_is_capped_kills_target_and_promotes_nothing(self) -> None:
        flood = "dd if=/dev/zero bs=65536 count=96 2>/dev/null | tr '\\0' A"
        for stream, redirect, allow in (
            ("stdout", "", ["result.json"]),
            ("stderr", " >&2", None),
        ):
            with self.subTest(stream=stream):
                result = sa_sandbox.run_sandbox(
                    run_dir=self.run_dir,
                    repo_path=self.repo,
                    ecosystem="python-uv",
                    command=["sh", "-c", f"printf x > /out/result.json; {flood}{redirect}; echo BYPASSED"],
                    agent_id="real-flood",
                    timeout=60.0,
                    allowlist=allow,
                )
                self.assertTrue(result.output_limit_exceeded, result.stderr[-200:])
                self.assertEqual(result.returncode, sa_sandbox.EXIT_OUTPUT_LIMIT)
                self.assertFalse(result.timed_out)
                captured = getattr(result, stream)
                self.assertLessEqual(len(captured), sa_sandbox.MAX_OUTPUT_BYTES)
                self.assertNotIn("BYPASSED", result.stdout)
                self.assertEqual(result.promoted_artifacts, ())
                self.assertFalse(
                    (self.run_dir / "agents" / "real-flood" / "artifacts" / "result.json").exists()
                )
        self._assert_no_leaks()

    def test_timeout_with_allowlist_leaves_no_containers_or_volumes(self) -> None:
        result = sa_sandbox.run_sandbox(
            run_dir=self.run_dir,
            repo_path=self.repo,
            ecosystem="python-uv",
            command=["sh", "-c", "printf x > /out/result.json; sleep 60"],
            agent_id="real-timeout",
            timeout=3.0,
            allowlist=["result.json"],
        )
        self.assertTrue(result.timed_out)
        self.assertEqual(result.promoted_artifacts, ())
        self._assert_no_leaks()


if __name__ == "__main__":
    unittest.main()
