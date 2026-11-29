"""Unit and real offline Docker tests for plugins/reviews/scripts/prepare_audit_sandbox.py."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = ROOT / "plugins" / "reviews" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import prepare_audit_sandbox  # noqa: E402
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


class EcosystemDetectionAndStagingTests(unittest.TestCase):
    """Verify lockfile auto-detection and zero-host-hook offline staging commands."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_ecosystem_detection_and_offline_staging_commands(self) -> None:
        cases = (
            ("python-uv", "uv.lock", "version = 1\n"),
            ("rust-cargo", "Cargo.lock", "version = 3\n"),
            ("node-pnpm", "pnpm-lock.yaml", "lockfileVersion: '9.0'\n"),
            ("node-npm", "package-lock.json", '{"name":"example-org-app","lockfileVersion":3}\n'),
        )
        for ecosystem, lockfile_name, content in cases:
            with self.subTest(ecosystem=ecosystem):
                repo = self.base / f"example-org-{ecosystem}"
                repo.mkdir()
                (repo / lockfile_name).write_text(content, encoding="utf-8")
                detected, lock_path = prepare_audit_sandbox.detect_ecosystem(repo)
                self.assertEqual(detected, ecosystem)
                self.assertEqual(lock_path.name, lockfile_name)

                deps_dir = self.base / f"deps-{ecosystem}"
                cmds = prepare_audit_sandbox.build_staging_commands(ecosystem, repo, deps_dir)
                flat = [" ".join(c) for c in cmds]

                if ecosystem == "python-uv":
                    self.assertEqual(len(cmds), 2)
                    self.assertIn("uv export --frozen --no-emit-project", flat[0])
                    self.assertIn("--only-binary :all:", flat[1])
                    self.assertIn("--require-hashes", flat[1])
                elif ecosystem == "rust-cargo":
                    self.assertEqual(len(cmds), 2)
                    self.assertIn("cargo fetch --locked", flat[0])
                    self.assertIn("cargo vendor --locked", flat[1])
                elif ecosystem == "node-pnpm":
                    self.assertEqual(len(cmds), 2)
                    for cmd in cmds:
                        self.assertIn("--ignore-scripts", cmd)
                        self.assertIn("--frozen-lockfile", cmd)
                    self.assertIn("--offline", cmds[1])
                elif ecosystem == "node-npm":
                    self.assertEqual(len(cmds), 1)
                    self.assertIn("npm ci", flat[0])
                    self.assertIn("--ignore-scripts", cmds[0])
                    self.assertIn("--prefix", cmds[0])

        # Missing lockfile fails closed with clear diagnostic.
        empty_repo = self.base / "example-org-empty"
        empty_repo.mkdir()
        with self.assertRaises(prepare_audit_sandbox.PrepareSandboxError):
            prepare_audit_sandbox.detect_ecosystem(empty_repo)
        with self.assertRaises(prepare_audit_sandbox.PrepareSandboxError):
            prepare_audit_sandbox.detect_ecosystem(empty_repo, explicit="rust-cargo")

        # Ephemeral CodeArtifact token env injection uses explicit public-safe CLI parameters
        # and is never persisted into sandbox-config.json or calibration.json.
        recorded_cmds: list[list[str]] = []
        recorded_envs: list[dict[str, str]] = []

        def _fake_runner(cmd, **kwargs):
            recorded_cmds.append(list(cmd))
            if "env" in kwargs and kwargs["env"] is not None:
                recorded_envs.append(dict(kwargs["env"]))
            if cmd[:2] == ["aws", "codeartifact"]:
                return subprocess.CompletedProcess(cmd, 0, "inert-ephemeral-token\n", "")
            if cmd[:2] == ["uv", "export"]:
                out_idx = cmd.index("--output-file")
                Path(cmd[out_idx + 1]).write_text("# empty requirements\n", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        py_repo = self.base / "example-org-python-uv"
        run_dir = self.base / "run-codeartifact"
        report = prepare_audit_sandbox.prepare_audit_sandbox(
            run_dir=run_dir,
            repo_path=py_repo,
            aws_profile="example-audit-profile",
            codeartifact_domain="example-org-domain",
            codeartifact_domain_owner="111122223333",
            codeartifact_repository="example-pypi",
            aws_region="us-east-1",
            staging_runner=_fake_runner,
            sandbox_runner=_passing_sandbox_runner,
        )
        self.assertTrue(report["ready"])
        codeartifact_cmds = [c for c in recorded_cmds if c[:2] == ["aws", "codeartifact"]]
        self.assertEqual(len(codeartifact_cmds), 1)
        self.assertEqual(codeartifact_cmds[0][:3], ["aws", "codeartifact", "get-authorization-token"])
        self.assertIn("--profile", codeartifact_cmds[0])
        self.assertIn("example-audit-profile", codeartifact_cmds[0])
        self.assertIn("example-org-domain", codeartifact_cmds[0])
        # Token passed only ephemerally in staging env.
        self.assertTrue(
            any("inert-ephemeral-token" in env.get("PIP_EXTRA_INDEX_URL", "") for env in recorded_envs)
        )
        # Token NEVER written to any file under run_dir/env/.
        for fname in ("sandbox-config.json", "calibration.json", "SANDBOX_READY"):
            content = (run_dir / "env" / fname).read_text(encoding="utf-8")
            self.assertNotIn("inert-ephemeral-token", content)

    def test_python_wheel_platform_and_abi_detection_for_x86_64_and_arm64(self) -> None:
        # 1. Container architecture inspection: arm64/aarch64 vs amd64/x86_64.
        def _inspect_arm64(cmd, **kwargs):
            if cmd[:3] == ["docker", "image", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, "arm64\n", "")
            return subprocess.CompletedProcess(cmd, 1, "", "unexpected")

        def _inspect_amd64(cmd, **kwargs):
            if cmd[:3] == ["docker", "image", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, "amd64\n", "")
            return subprocess.CompletedProcess(cmd, 1, "", "unexpected")

        def _inspect_missing(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, "", "No such image")

        self.assertEqual(
            prepare_audit_sandbox.wheel_platform_for_architecture(
                prepare_audit_sandbox.detect_target_architecture("python:3.13-slim", runner=_inspect_arm64)
            ),
            "manylinux2014_aarch64",
        )
        self.assertEqual(
            prepare_audit_sandbox.wheel_platform_for_architecture(
                prepare_audit_sandbox.detect_target_architecture("python:3.13-slim", runner=_inspect_amd64)
            ),
            "manylinux2014_x86_64",
        )
        # Host machine fallback when docker image inspect fails (e.g. Apple Silicon arm64).
        self.assertEqual(
            prepare_audit_sandbox.wheel_platform_for_architecture(
                prepare_audit_sandbox.detect_target_architecture(
                    "python:3.13-slim", runner=_inspect_missing, host_machine="arm64"
                )
            ),
            "manylinux2014_aarch64",
        )
        self.assertEqual(
            prepare_audit_sandbox.wheel_platform_for_architecture(
                prepare_audit_sandbox.detect_target_architecture(
                    "python:3.13-slim", runner=_inspect_missing, host_machine="x86_64"
                )
            ),
            "manylinux2014_x86_64",
        )

        # 2. Target Python ABI version derived from image tag or image Config.Env.
        self.assertEqual(
            prepare_audit_sandbox.detect_target_python_version("python:3.12-slim", runner=_inspect_missing),
            "3.12",
        )
        self.assertEqual(
            prepare_audit_sandbox.detect_target_python_version(
                "public.ecr.aws/sam/build-python3.11:latest", runner=_inspect_missing
            ),
            "3.11",
        )

        def _inspect_env_py311(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, "PATH=/usr/bin\nPYTHON_VERSION=3.11.9\n", "")

        self.assertEqual(
            prepare_audit_sandbox.detect_target_python_version(
                "example-org/custom-audit:latest", runner=_inspect_env_py311
            ),
            "3.11",
        )

        # 3. Full prepare_audit_sandbox passes detected arm64 platform + Python 3.12 into pip download.
        repo = self.base / "example-org-arm64-py"
        repo.mkdir()
        (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        run_dir = self.base / "run-arm64"
        seen_pip_cmds: list[list[str]] = []

        def _arm64_stage_runner(cmd, **kwargs):
            if cmd[:3] == ["docker", "image", "inspect"]:
                return subprocess.CompletedProcess(cmd, 0, "arm64\n", "")
            if cmd[:2] == ["uv", "export"]:
                out_idx = cmd.index("--output-file")
                Path(cmd[out_idx + 1]).write_text(
                    "example-pkg==1.0.0 --hash=sha256:0000\n", encoding="utf-8"
                )
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if "-m" in cmd and "pip" in cmd:
                seen_pip_cmds.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        report = prepare_audit_sandbox.prepare_audit_sandbox(
            run_dir=run_dir,
            repo_path=repo,
            image="python:3.12-slim",
            staging_runner=_arm64_stage_runner,
            sandbox_runner=_passing_sandbox_runner,
        )
        self.assertTrue(report["ready"])
        self.assertEqual(len(seen_pip_cmds), 1)
        pip_cmd = seen_pip_cmds[0]
        self.assertEqual(pip_cmd[pip_cmd.index("--platform") + 1], "manylinux2014_aarch64")
        self.assertEqual(pip_cmd[pip_cmd.index("--python-version") + 1], "3.12")
        cfg = json.loads((run_dir / "env" / "sandbox-config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["wheel_platform"], "manylinux2014_aarch64")
        self.assertEqual(cfg["python_version"], "3.12")

        # 4. Explicit overrides (--wheel-platform / --python-version) win over auto-detection.
        seen_pip_cmds.clear()
        run_override = self.base / "run-override"
        prepare_audit_sandbox.prepare_audit_sandbox(
            run_dir=run_override,
            repo_path=repo,
            image="python:3.12-slim",
            wheel_platform="manylinux2014_x86_64",
            python_version="3.11",
            staging_runner=_arm64_stage_runner,
            sandbox_runner=_passing_sandbox_runner,
        )
        self.assertEqual(seen_pip_cmds[0][seen_pip_cmds[0].index("--platform") + 1], "manylinux2014_x86_64")
        self.assertEqual(seen_pip_cmds[0][seen_pip_cmds[0].index("--python-version") + 1], "3.11")

    def test_node_codeartifact_env_sets_npm_auth_token_for_staging(self) -> None:
        def _fake_aws(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, "inert-node-token\n", "")

        env = prepare_audit_sandbox.fetch_codeartifact_env(
            ecosystem="node-pnpm",
            domain="example-org-domain",
            domain_owner="111122223333",
            repository="example-npm",
            aws_profile="example-audit-profile",
            aws_region="us-east-1",
            runner=_fake_aws,
        )
        self.assertEqual(env["NPM_CONFIG_ALWAYS_AUTH"], "true")
        self.assertEqual(env["NPM_CONFIG__AUTHTOKEN"], "inert-node-token")
        self.assertIn("example-org-domain-111122223333.d.codeartifact.us-east-1.amazonaws.com", env["NPM_CONFIG_REGISTRY"])

    def test_smoke_probe_checks_src_lockfile_deps_and_peer_readability(self) -> None:
        probes = prepare_audit_sandbox.build_calibration_probes(
            "python-uv",
            lockfile_name="uv.lock",
            has_deps=True,
            peer_slugs=("contracts",),
        )
        smoke_cmd = " ".join(probes[0].command)
        self.assertIn("test -r /src", smoke_cmd)
        self.assertIn("/src/uv.lock", smoke_cmd)
        self.assertIn("test -r /deps", smoke_cmd)
        self.assertIn("/peers/contracts", smoke_cmd)

    def test_wheel_unpacker_rejects_zip_slip(self) -> None:
        wheels_dir = self.base / "wheels"
        wheels_dir.mkdir()
        site_packages = self.base / "site-packages"
        bad_wheel = wheels_dir / "example_pkg-0.1.0-py3-none-any.whl"
        with zipfile.ZipFile(bad_wheel, "w") as archive:
            archive.writestr("../escape.py", "print('escaped')\n")
        with self.assertRaises(prepare_audit_sandbox.PrepareSandboxError):
            prepare_audit_sandbox._unpack_wheels_safely(wheels_dir, site_packages)


def _passing_sandbox_runner(**kwargs) -> sa_sandbox.SandboxResult:
    """Stub sandbox_runner simulating all 5 OS-enforced limits firing properly."""
    cmd_text = " ".join(kwargs["command"])
    if "SMOKE_OK" in cmd_text:
        return sa_sandbox.SandboxResult(0, "SMOKE_OK\n", "", "c-smoke", list(kwargs["command"]))
    if "MEM_LIMIT_BYPASSED" in cmd_text:
        return sa_sandbox.SandboxResult(137, "", "Killed", "c-mem", list(kwargs["command"]))
    if "PIDS_LIMIT_BYPASSED" in cmd_text:
        return sa_sandbox.SandboxResult(2, "", "Cannot fork", "c-pids", list(kwargs["command"]))
    if "SLEEP_LIMIT_BYPASSED" in cmd_text:
        return sa_sandbox.SandboxResult(
            sa_sandbox.EXIT_TIMEOUT, "", "", "c-sleep", list(kwargs["command"]), timed_out=True
        )
    if "DISK_LIMIT_BYPASSED" in cmd_text:
        return sa_sandbox.SandboxResult(
            153, "", "File size limit exceeded", "c-disk", list(kwargs["command"])
        )
    raise AssertionError(f"unexpected probe command: {cmd_text}")


class CalibrationGateTests(unittest.TestCase):
    """Verify SANDBOX_READY is written ONLY when all 5 calibration probes pass."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "example-org-py"
        self.repo.mkdir()
        (self.repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")

    def test_calibration_probe_gate_refuses_sandbox_ready_when_any_limit_fails(self) -> None:
        # Control: all 5 probes pass -> SANDBOX_READY is written.
        run_ok = self.base / "run-ok"
        report_ok = prepare_audit_sandbox.prepare_audit_sandbox(
            run_dir=run_ok,
            repo_path=self.repo,
            skip_deps=True,
            sandbox_runner=_passing_sandbox_runner,
        )
        self.assertTrue(report_ok["ready"])
        self.assertTrue((run_ok / "env" / "SANDBOX_READY").is_file())
        self.assertEqual(
            [p["name"] for p in report_ok["probes"]],  # type: ignore[index]
            list(prepare_audit_sandbox.CALIBRATION_PROBE_NAMES),
        )

        # Failing ANY single probe must refuse SANDBOX_READY and clear stale markers.
        failing_results = {
            "smoke": sa_sandbox.SandboxResult(1, "", "bad smoke", "c", []),
            "mem": sa_sandbox.SandboxResult(0, "MEM_LIMIT_BYPASSED\n", "", "c", []),
            "pids": sa_sandbox.SandboxResult(0, "PIDS_LIMIT_BYPASSED\n", "", "c", []),
            "sleep": sa_sandbox.SandboxResult(0, "SLEEP_LIMIT_BYPASSED\n", "", "c", [], timed_out=False),
            "disk": sa_sandbox.SandboxResult(0, "DISK_LIMIT_BYPASSED\n", "", "c", []),
        }
        marker_by_probe = {
            "smoke": "SMOKE_OK",
            "mem": "MEM_LIMIT_BYPASSED",
            "pids": "PIDS_LIMIT_BYPASSED",
            "sleep": "SLEEP_LIMIT_BYPASSED",
            "disk": "DISK_LIMIT_BYPASSED",
        }

        for failing_probe in prepare_audit_sandbox.CALIBRATION_PROBE_NAMES:
            with self.subTest(failing_probe=failing_probe):
                run_fail = self.base / f"run-fail-{failing_probe}"
                (run_fail / "env").mkdir(parents=True)
                # Pre-plant a stale SANDBOX_READY to verify it gets deleted on failure.
                stale = run_fail / "env" / "SANDBOX_READY"
                stale.write_text("stale\n", encoding="utf-8")

                def _fail_one(**kwargs):
                    cmd_text = " ".join(kwargs["command"])
                    if marker_by_probe[failing_probe] in cmd_text:
                        return failing_results[failing_probe]
                    return _passing_sandbox_runner(**kwargs)

                report = prepare_audit_sandbox.prepare_audit_sandbox(
                    run_dir=run_fail,
                    repo_path=self.repo,
                    skip_deps=True,
                    sandbox_runner=_fail_one,
                )
                self.assertFalse(report["ready"])
                self.assertFalse(stale.exists(), f"SANDBOX_READY must not exist when {failing_probe} fails")
                saved = json.loads((run_fail / "env" / "calibration.json").read_text(encoding="utf-8"))
                self.assertFalse(saved["ready"])
                probe_map = {p["name"]: p["passed"] for p in saved["probes"]}
                self.assertFalse(probe_map[failing_probe])

    def test_cli_help_succeeds_without_credentials(self) -> None:
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("AWS_", "GH_", "GITHUB_", "TYPESAFE_", "SAGA_LANGFUSE_"))
        }
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "prepare_audit_sandbox.py"), "--help"],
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
class RealOfflineDockerCalibrationTests(unittest.TestCase):
    """Live 5-probe OS calibration and config handoff on real Docker."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "example-org-python"
        self.repo.mkdir(mode=0o755)
        (self.repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        os.chmod(self.repo / "uv.lock", 0o644)
        self.peer = self.base / "example-org-peer"
        self.peer.mkdir(mode=0o755)
        (self.peer / "contract.txt").write_text("example-org-contract\n", encoding="utf-8")
        os.chmod(self.peer / "contract.txt", 0o644)
        self.run_dir = self.base / "audit-run"

    def test_real_offline_docker_calibration_end_to_end(self) -> None:
        report = prepare_audit_sandbox.prepare_audit_sandbox(
            run_dir=self.run_dir,
            repo_path=self.repo,
            peer_repos={"contracts": self.peer},
            skip_deps=True,
            probe_timeout=60.0,
            sleep_timeout=5.0,
        )
        self.assertTrue(report["ready"], f"calibration failed: {report}")
        ready_path = self.run_dir / "env" / "SANDBOX_READY"
        self.assertTrue(ready_path.is_file())
        ready_doc = json.loads(ready_path.read_text(encoding="utf-8"))
        self.assertEqual(ready_doc["status"], "READY")
        self.assertEqual(ready_doc["probes"], list(prepare_audit_sandbox.CALIBRATION_PROBE_NAMES))

        # Verify sa_sandbox.py CLI reads sandbox-config.json produced by prepare_audit_sandbox.py.
        completed = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "sa_sandbox.py"),
                "--run-dir",
                str(self.run_dir),
                "--agent-id",
                "verifier-cli",
                "--",
                "python3",
                "-c",
                "import pathlib; print(pathlib.Path('/peers/contracts/contract.txt').read_text().strip())",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "example-org-contract")

        # Verify an unreadable 0700 host repo fails the smoke probe and refuses SANDBOX_READY.
        private_repo = self.base / "example-org-private"
        private_repo.mkdir(mode=0o700)
        os.chmod(private_repo, 0o700)
        (private_repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        os.chmod(private_repo / "uv.lock", 0o600)
        private_run = self.base / "audit-run-private"
        bad_report = prepare_audit_sandbox.prepare_audit_sandbox(
            run_dir=private_run,
            repo_path=private_repo,
            skip_deps=True,
            probe_timeout=60.0,
            sleep_timeout=5.0,
        )
        self.assertFalse(bad_report["ready"])
        self.assertFalse((private_run / "env" / "SANDBOX_READY").exists())
        probe_map = {p["name"]: p["passed"] for p in bad_report["probes"]}  # type: ignore[union-attr]
        self.assertFalse(probe_map["smoke"])


class NegativeExitProbeGuardTests(unittest.TestCase):
    """Ensure command-not-found / exec errors never masquerade as OS limit enforcement."""

    def test_eval_probes_reject_exit_126_and_127(self) -> None:
        for code in (126, 127):
            res = sa_sandbox.SandboxResult(
                code, "", "sh: 1: rustc: not found\n", "c-missing", ["sh", "-c", "rustc"]
            )
            for evaluator in (
                prepare_audit_sandbox._eval_mem,
                prepare_audit_sandbox._eval_pids,
                prepare_audit_sandbox._eval_disk,
            ):
                passed, detail = evaluator(res)
                self.assertFalse(passed, f"{evaluator.__name__} falsely accepted exit {code}")
                self.assertIn(str(code), detail)

    def test_eval_mem_rejects_generic_non_oom_failure(self) -> None:
        res = sa_sandbox.SandboxResult(1, "", "error: compilation failed\n", "c-err", ["rustc"])
        passed, detail = prepare_audit_sandbox._eval_mem(res)
        self.assertFalse(passed)
        self.assertIn("without OOM signal", detail)

    def test_eval_mem_accepts_oom_kill_137_and_memory_error(self) -> None:
        oom_kill = sa_sandbox.SandboxResult(137, "", "Killed\n", "c-oom", ["python3"])
        self.assertTrue(prepare_audit_sandbox._eval_mem(oom_kill)[0])
        py_oom = sa_sandbox.SandboxResult(1, "", "MemoryError\n", "c-oom", ["python3"])
        self.assertTrue(prepare_audit_sandbox._eval_mem(py_oom)[0])


if __name__ == "__main__":
    unittest.main()
