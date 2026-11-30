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
from unittest import mock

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


def _expected_env_stdout(kwargs: dict) -> str:  # type: ignore[type-arg]
    deps = kwargs.get("deps_dir")
    return "\n".join(sa_sandbox.container_env_assignments(kwargs["ecosystem"], deps)) + "\n"


def _passing_sandbox_runner(**kwargs) -> sa_sandbox.SandboxResult:
    """Stub sandbox_runner simulating all 10 OS-enforced limits firing properly."""
    cmd_text = " ".join(kwargs["command"])
    if list(kwargs["command"]) == ["env"]:
        return sa_sandbox.SandboxResult(0, _expected_env_stdout(kwargs), "", "c-env", ["env"])
    if "DISK_QUOTA_ENFORCED" in cmd_text:
        return sa_sandbox.SandboxResult(
            0, "DISK_QUOTA_ENFORCED enospc_on_8MiB_file=3 of 3\n", "", "c-quota", list(kwargs["command"])
        )
    if "CPU_QUOTA_ENFORCED" in cmd_text:
        return sa_sandbox.SandboxResult(
            0, "CPU_QUOTA_ENFORCED quota=100000 period=100000 nr_throttled=0->9\n", "", "c-cpu", []
        )
    if "DEPS_RO_ENFORCED" in cmd_text:
        return sa_sandbox.SandboxResult(0, "DEPS_RO_ENFORCED / /src read-only\n", "", "c-ro", [])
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
    if "OUTPUT_LIMIT_BYPASSED" in cmd_text:
        return sa_sandbox.SandboxResult(
            sa_sandbox.EXIT_OUTPUT_LIMIT,
            "A" * sa_sandbox.MAX_OUTPUT_BYTES,
            "",
            "c-output",
            list(kwargs["command"]),
            output_limit_exceeded=True,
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
            "disk_quota": sa_sandbox.SandboxResult(1, "DISK_QUOTA_BYPASSED\n", "", "c", []),
            "cpu": sa_sandbox.SandboxResult(1, "CPU_QUOTA_UNLIMITED quota=max\n", "", "c", []),
            "deps_ro": sa_sandbox.SandboxResult(1, "DEPS_RO_VIOLATION writable:/src\n", "", "c", []),
            "env": sa_sandbox.SandboxResult(0, "HOME=/tmp\nSA_HOST_ENV_CANARY=host-canary-do-not-leak\n", "", "c", []),
            "output": sa_sandbox.SandboxResult(0, "AAAA" + "OUTPUT_LIMIT_BYPASSED\n", "", "c", []),
        }
        marker_by_probe = {
            "smoke": "SMOKE_OK",
            "mem": "MEM_LIMIT_BYPASSED",
            "pids": "PIDS_LIMIT_BYPASSED",
            "sleep": "SLEEP_LIMIT_BYPASSED",
            "disk": "DISK_LIMIT_BYPASSED",
            "disk_quota": "DISK_QUOTA_ENFORCED",
            "cpu": "CPU_QUOTA_ENFORCED",
            "deps_ro": "DEPS_RO_ENFORCED",
            "output": "OUTPUT_LIMIT_BYPASSED",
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
                    if failing_probe == "env":
                        if list(kwargs["command"]) == ["env"]:
                            return failing_results["env"]
                    elif marker_by_probe[failing_probe] in cmd_text:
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
    """Live 9-probe OS calibration and config handoff on real Docker."""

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
        output_probe = {p["name"]: p for p in report["probes"]}["output"]  # type: ignore[union-attr]
        self.assertTrue(output_probe["passed"], output_probe)
        self.assertEqual(output_probe["returncode"], sa_sandbox.EXIT_OUTPUT_LIMIT)
        config = json.loads((self.run_dir / "env" / "sandbox-config.json").read_text(encoding="utf-8"))
        self.assertEqual((config["log_driver"], config["max_output_bytes"]), ("none", 1024 * 1024))
        local_id = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", config["image"]],
            capture_output=True, text=True, check=True, timeout=15,
        ).stdout.strip()
        self.assertEqual(config["image_id"], local_id)

        # Verify sa_sandbox.py CLI reads sandbox-config.json produced by prepare_audit_sandbox.py
        # (and runs the calibrated image_id, not the mutable tag).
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



def _write_npm_package(
    package_dir: Path,
    *,
    dependencies: dict[str, str] | None = None,
    lock_packages: dict[str, dict[str, object]] | None = None,
) -> Path:
    package_dir.mkdir(parents=True, exist_ok=True)
    deps = dependencies or {}
    (package_dir / "package.json").write_text(
        json.dumps({"name": f"example-org-{package_dir.name}", "dependencies": deps}),
        encoding="utf-8",
    )
    packages: dict[str, dict[str, object]] = {"": {"dependencies": deps}}
    packages.update(lock_packages or {})
    lockfile = package_dir / "package-lock.json"
    lockfile.write_text(
        json.dumps({"name": f"example-org-{package_dir.name}", "lockfileVersion": 3, "packages": packages}),
        encoding="utf-8",
    )
    return lockfile


class _RecordingNodeRunner:
    """Fake npm/pnpm runner: records calls and fabricates a staged node_modules tree."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], Path]] = []
        self.seen_vendor_files: list[Path] = []

    def __call__(self, cmd, **kwargs):  # type: ignore[no-untyped-def]
        if list(cmd[:3]) == ["docker", "image", "inspect"]:
            # Readiness metadata image-ID lookup; the image is not cached in unit tests.
            return subprocess.CompletedProcess(cmd, 1, "", "No such image")
        cwd = Path(kwargs["cwd"])
        self.calls.append((list(cmd), cwd))
        self.seen_vendor_files.extend(sorted((cwd / "vendor").glob("*")) if (cwd / "vendor").is_dir() else [])
        bin_target = cwd / "node_modules" / "example-tool" / "bin" / "cli.js"
        bin_target.parent.mkdir(parents=True, exist_ok=True)
        bin_target.write_text("#!/usr/bin/env node\n", encoding="utf-8")
        os.chmod(bin_target, 0o700)
        bin_dir = cwd / "node_modules" / ".bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        link = bin_dir / "example-tool"
        if not link.exists():
            link.symlink_to("../example-tool/bin/cli.js")
        return subprocess.CompletedProcess(cmd, 0, "", "")


class NestedLockfileDiscoveryTests(unittest.TestCase):
    """Verify bounded nested multi-package lockfile discovery with root priority."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "example-org-multi"
        self.repo.mkdir()

    def test_nested_multi_package_discovery_returns_all_lockfiles_sorted(self) -> None:
        _write_npm_package(self.repo / "infra")
        _write_npm_package(self.repo / "app")
        # Skipped: vendored, node_modules, depth 3, and symlinked directories.
        _write_npm_package(self.repo / "vendor" / "lib")
        _write_npm_package(self.repo / "node_modules" / "dep")
        _write_npm_package(self.repo / "tools" / "deep" / "deeper")
        outside = self.base / "outside-pkg"
        _write_npm_package(outside)
        (self.repo / "linked").symlink_to(outside, target_is_directory=True)

        ecosystem, lockfiles = prepare_audit_sandbox.discover_lockfiles(self.repo)
        self.assertEqual(ecosystem, "node-npm")
        rels = [prepare_audit_sandbox.lockfile_relpath(self.repo, lf) for lf in lockfiles]
        self.assertEqual(rels, ["app/package-lock.json", "infra/package-lock.json"])

        detected, primary = prepare_audit_sandbox.detect_ecosystem(self.repo)
        self.assertEqual(detected, "node-npm")
        self.assertEqual(primary, self.repo.resolve() / "app" / "package-lock.json")

    def test_depth_two_lockfile_is_discovered(self) -> None:
        _write_npm_package(self.repo / "packages" / "web")
        _, lockfiles = prepare_audit_sandbox.discover_lockfiles(self.repo)
        self.assertEqual(
            [prepare_audit_sandbox.lockfile_relpath(self.repo, lf) for lf in lockfiles],
            ["packages/web/package-lock.json"],
        )

    def test_root_lockfile_keeps_priority_over_nested(self) -> None:
        _write_npm_package(self.repo)
        _write_npm_package(self.repo / "app")
        ecosystem, lockfiles = prepare_audit_sandbox.discover_lockfiles(self.repo)
        self.assertEqual(ecosystem, "node-npm")
        self.assertEqual(lockfiles, [self.repo.resolve() / "package-lock.json"])
        # A root lockfile of a later ecosystem still beats a nested earlier ecosystem.
        (self.repo / "tools").mkdir()
        (self.repo / "tools" / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        self.assertEqual(prepare_audit_sandbox.discover_lockfiles(self.repo)[0], "node-npm")

    def test_nested_detection_follows_ecosystem_order_and_explicit_override(self) -> None:
        _write_npm_package(self.repo / "app")
        (self.repo / "tools").mkdir()
        (self.repo / "tools" / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        ecosystem, lockfiles = prepare_audit_sandbox.discover_lockfiles(self.repo)
        self.assertEqual(ecosystem, "python-uv")
        self.assertEqual(lockfiles, [self.repo.resolve() / "tools" / "uv.lock"])

        ecosystem, lockfiles = prepare_audit_sandbox.discover_lockfiles(self.repo, explicit="node-npm")
        self.assertEqual(ecosystem, "node-npm")
        self.assertEqual(lockfiles, [self.repo.resolve() / "app" / "package-lock.json"])

        with self.assertRaisesRegex(prepare_audit_sandbox.PrepareSandboxError, "required for ecosystem"):
            prepare_audit_sandbox.discover_lockfiles(self.repo, explicit="rust-cargo")

    def test_no_lockfile_anywhere_fails_closed(self) -> None:
        (self.repo / "docs").mkdir()
        with self.assertRaisesRegex(
            prepare_audit_sandbox.PrepareSandboxError, "no supported lockfile found"
        ):
            prepare_audit_sandbox.detect_ecosystem(self.repo)


class NestedNodeStagingTests(unittest.TestCase):
    """Verify per-package node staging, safe local file: copying, and chmod propagation."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "example-org-multi"
        self.repo.mkdir()
        self.deps = self.base / "run" / "env" / "deps"

    def _campps_like_layout(self) -> list[Path]:
        app_lock = _write_npm_package(
            self.repo / "app",
            dependencies={"@example-org/contracts": "file:vendor/example-contracts-1.0.0.tgz"},
            lock_packages={
                "node_modules/@example-org/contracts": {
                    "version": "1.0.0",
                    "resolved": "file:vendor/example-contracts-1.0.0.tgz",
                }
            },
        )
        (self.repo / "app" / "vendor").mkdir()
        (self.repo / "app" / "vendor" / "example-contracts-1.0.0.tgz").write_bytes(b"\x1f\x8bfake")
        infra_lock = _write_npm_package(self.repo / "infra")
        return [app_lock, infra_lock]

    def test_nested_packages_stage_separately_with_local_tarball_copied(self) -> None:
        lockfiles = self._campps_like_layout()
        runner = _RecordingNodeRunner()
        prepare_audit_sandbox.stage_dependencies(
            ecosystem="node-npm",
            repo_path=self.repo,
            deps_dir=self.deps,
            runner=runner,
            lockfiles=lockfiles,
        )
        resolved_deps = self.deps.resolve()
        self.assertEqual(
            [cwd for _cmd, cwd in runner.calls],
            [resolved_deps / "stage" / "app", resolved_deps / "stage" / "infra"],
        )
        for cmd, _cwd in runner.calls:
            self.assertIn("--ignore-scripts", cmd)
        # The vendored tarball was present in the isolated stage dir before npm ci ran.
        self.assertEqual(
            [p.name for p in runner.seen_vendor_files], ["example-contracts-1.0.0.tgz"]
        )
        self.assertTrue((resolved_deps / "app" / "node_modules" / "example-tool").is_dir())
        self.assertTrue((resolved_deps / "infra" / "node_modules" / "example-tool").is_dir())
        self.assertFalse((resolved_deps / "node_modules").exists())
        cli = resolved_deps / "app" / "node_modules" / "example-tool" / "bin" / "cli.js"
        self.assertEqual(os.stat(cli).st_mode & 0o555, 0o555)
        self.assertTrue((resolved_deps / "app" / "node_modules" / ".bin" / "example-tool").is_symlink())

    def test_root_package_layout_is_preserved(self) -> None:
        lockfile = _write_npm_package(self.repo)
        runner = _RecordingNodeRunner()
        prepare_audit_sandbox.stage_dependencies(
            ecosystem="node-npm",
            repo_path=self.repo,
            deps_dir=self.deps,
            runner=runner,
            lockfiles=[lockfile],
        )
        resolved_deps = self.deps.resolve()
        self.assertEqual([cwd for _cmd, cwd in runner.calls], [resolved_deps / "stage"])
        self.assertTrue((resolved_deps / "node_modules" / "example-tool").is_dir())
        self.assertTrue((resolved_deps / "stage" / "package-lock.json").is_file())

        # Default lockfiles=None keeps the original root-only behaviour.
        runner2 = _RecordingNodeRunner()
        prepare_audit_sandbox.stage_dependencies(
            ecosystem="node-npm", repo_path=self.repo, deps_dir=self.deps, runner=runner2
        )
        self.assertEqual([cwd for _cmd, cwd in runner2.calls], [resolved_deps / "stage"])

    def test_local_file_reference_escaping_repo_is_rejected_before_any_install(self) -> None:
        outside = self.base / "outside.tgz"
        outside.write_bytes(b"secret")
        cases = {
            "traversal-spec": {"dependencies": {"evil": "file:../../outside.tgz"}},
            "absolute-spec": {"dependencies": {"evil": f"file:{outside}"}},
            "lockfile-resolved": {
                "lock_packages": {"node_modules/evil": {"resolved": "file:../../outside.tgz"}}
            },
            "overrides": {},
        }
        for name, kwargs in cases.items():
            with self.subTest(case=name):
                repo = self.base / f"repo-{name}"
                repo.mkdir()
                lockfile = _write_npm_package(repo / "app", **kwargs)  # type: ignore[arg-type]
                if name == "overrides":
                    pkg = json.loads((repo / "app" / "package.json").read_text(encoding="utf-8"))
                    pkg["overrides"] = {"dep": {".": "file:../../outside.tgz"}}
                    (repo / "app" / "package.json").write_text(json.dumps(pkg), encoding="utf-8")
                runner = _RecordingNodeRunner()
                with self.assertRaisesRegex(prepare_audit_sandbox.PrepareSandboxError, "escapes"):
                    prepare_audit_sandbox.stage_dependencies(
                        ecosystem="node-npm",
                        repo_path=repo,
                        deps_dir=self.base / f"deps-{name}",
                        runner=runner,
                        lockfiles=[lockfile],
                    )
                self.assertEqual(runner.calls, [])

    def test_symlinked_local_file_escaping_repo_is_rejected(self) -> None:
        outside = self.base / "outside.tgz"
        outside.write_bytes(b"secret")
        lockfile = _write_npm_package(
            self.repo / "app", dependencies={"evil": "file:vendor/evil.tgz"}
        )
        (self.repo / "app" / "vendor").mkdir()
        (self.repo / "app" / "vendor" / "evil.tgz").symlink_to(outside)
        runner = _RecordingNodeRunner()
        with self.assertRaisesRegex(prepare_audit_sandbox.PrepareSandboxError, "symlink"):
            prepare_audit_sandbox.stage_dependencies(
                ecosystem="node-npm",
                repo_path=self.repo,
                deps_dir=self.deps,
                runner=runner,
                lockfiles=[lockfile],
            )
        self.assertEqual(runner.calls, [])

    def test_local_directory_dependency_is_copied_without_node_modules(self) -> None:
        lockfile = _write_npm_package(
            self.repo / "app", dependencies={"shared": "file:../shared"}
        )
        shared = self.repo / "shared"
        (shared / "node_modules" / "junk").mkdir(parents=True)
        (shared / "package.json").write_text('{"name":"shared"}', encoding="utf-8")
        (shared / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")
        copied = prepare_audit_sandbox.copy_local_file_dependencies(
            repo_path=self.repo,
            package_dir=lockfile.parent,
            stage_base=self.deps / "stage",
            ecosystem="node-npm",
        )
        self.assertEqual(copied, ["shared"])
        staged_shared = self.deps / "stage" / "shared"
        self.assertTrue((staged_shared / "index.js").is_file())
        self.assertFalse((staged_shared / "node_modules").exists())

    def test_pnpm_lockfile_file_references_are_copied(self) -> None:
        pkg_dir = self.repo / "app"
        pkg_dir.mkdir()
        (pkg_dir / "package.json").write_text('{"name":"app"}', encoding="utf-8")
        (pkg_dir / "pnpm-lock.yaml").write_text(
            "lockfileVersion: '9.0'\n"
            "importers:\n  .:\n    dependencies:\n      '@example-org/contracts':\n"
            "        specifier: file:vendor/c.tgz\n        version: file:vendor/c.tgz\n",
            encoding="utf-8",
        )
        (pkg_dir / "vendor").mkdir()
        (pkg_dir / "vendor" / "c.tgz").write_bytes(b"tgz")
        copied = prepare_audit_sandbox.copy_local_file_dependencies(
            repo_path=self.repo,
            package_dir=pkg_dir,
            stage_base=self.deps / "stage",
            ecosystem="node-pnpm",
        )
        self.assertEqual(copied, ["app/vendor/c.tgz"])

    def test_pnpm_v9_unquoted_yaml_mapping_keys_strip_trailing_colon(self) -> None:
        pkg_dir = self.repo / "app"
        pkg_dir.mkdir()
        (pkg_dir / "package.json").write_text('{"name":"app"}', encoding="utf-8")
        (pkg_dir / "pnpm-lock.yaml").write_text(
            "lockfileVersion: '9.0'\n"
            "packages:\n"
            "  my-local@file:vendor/my-local-1.0.0.tgz:\n"
            "    resolution: {integrity: sha512-example}\n"
            "  shared-lib@file:../shared:\n"
            "    resolution: {directory: ../shared, type: directory}\n"
            "snapshots:\n"
            "  my-local@file:vendor/my-local-1.0.0.tgz: {}\n"
            "  shared-lib@file:../shared: {}\n"
            "  ignored@file::: {}\n",
            encoding="utf-8",
        )
        (pkg_dir / "vendor").mkdir()
        (pkg_dir / "vendor" / "my-local-1.0.0.tgz").write_bytes(b"tgz-bytes")
        shared = self.repo / "shared"
        shared.mkdir()
        (shared / "package.json").write_text('{"name":"shared-lib"}', encoding="utf-8")
        (shared / "index.js").write_text("module.exports = 42;\n", encoding="utf-8")

        refs = prepare_audit_sandbox.collect_local_file_references(
            pkg_dir, ecosystem="node-pnpm"
        )
        self.assertEqual(
            refs,
            [
                (pkg_dir, "vendor/my-local-1.0.0.tgz"),
                (pkg_dir, "../shared"),
            ],
        )

        copied = prepare_audit_sandbox.copy_local_file_dependencies(
            repo_path=self.repo,
            package_dir=pkg_dir,
            stage_base=self.deps / "stage",
            ecosystem="node-pnpm",
        )
        self.assertEqual(copied, ["app/vendor/my-local-1.0.0.tgz", "shared"])
        self.assertEqual(
            (self.deps / "stage" / "app" / "vendor" / "my-local-1.0.0.tgz").read_bytes(),
            b"tgz-bytes",
        )
        self.assertTrue((self.deps / "stage" / "shared" / "index.js").is_file())

    def test_chmod_propagates_owner_execute_to_world(self) -> None:
        root = self.base / "tree"
        (root / "bin").mkdir(parents=True)
        exe = root / "bin" / "tool"
        exe.write_text("#!/bin/sh\n", encoding="utf-8")
        os.chmod(exe, 0o700)
        data = root / "data.json"
        data.write_text("{}", encoding="utf-8")
        os.chmod(data, 0o600)
        prepare_audit_sandbox._chmod_world_readable(root)
        self.assertEqual(os.stat(exe).st_mode & 0o777, 0o755)
        self.assertEqual(os.stat(data).st_mode & 0o777, 0o644)

    def test_multiple_python_lockfiles_fail_closed(self) -> None:
        locks = []
        for name in ("a", "b"):
            (self.repo / name).mkdir()
            lock = self.repo / name / "uv.lock"
            lock.write_text("version = 1\n", encoding="utf-8")
            locks.append(lock)
        with self.assertRaisesRegex(prepare_audit_sandbox.PrepareSandboxError, "exactly one lockfile"):
            prepare_audit_sandbox.stage_dependencies(
                ecosystem="python-uv",
                repo_path=self.repo,
                deps_dir=self.deps,
                runner=_RecordingNodeRunner(),
                lockfiles=locks,
            )


class NestedCalibrationMetadataTests(unittest.TestCase):
    """Verify the smoke probe and metadata use repo-relative nested lockfile paths."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "example-org-multi"
        self.repo.mkdir()
        _write_npm_package(self.repo / "app")
        _write_npm_package(self.repo / "infra")

    def test_smoke_probe_checks_each_nested_lockfile(self) -> None:
        probes = prepare_audit_sandbox.build_calibration_probes(
            "node-npm",
            lockfile_name="app/package-lock.json",
            lockfile_names=["app/package-lock.json", "infra/package-lock.json"],
            has_deps=True,
        )
        smoke_cmd = " ".join(probes[0].command)
        self.assertIn("/src/app/package-lock.json", smoke_cmd)
        self.assertIn("/src/infra/package-lock.json", smoke_cmd)
        self.assertNotIn("/src/package-lock.json", smoke_cmd)
        self.assertEqual(smoke_cmd.count("/src/app/package-lock.json"), 2)  # test -r + head
        with self.assertRaises(prepare_audit_sandbox.PrepareSandboxError):
            prepare_audit_sandbox.build_calibration_probes("node-npm", lockfile_name="../x.json")

    def test_prepare_records_nested_lockfiles_and_packages(self) -> None:
        seen_smoke: list[str] = []

        def _runner(**kwargs):  # type: ignore[no-untyped-def]
            cmd_text = " ".join(kwargs["command"])
            if "SMOKE_OK" in cmd_text:
                seen_smoke.append(cmd_text)
            return _passing_sandbox_runner(**kwargs)

        run_dir = self.base / "run"
        report = prepare_audit_sandbox.prepare_audit_sandbox(
            run_dir=run_dir,
            repo_path=self.repo,
            staging_runner=_RecordingNodeRunner(),
            sandbox_runner=_runner,
        )
        self.assertTrue(report["ready"])
        self.assertEqual(report["lockfile"], "app/package-lock.json")
        self.assertEqual(report["lockfiles"], ["app/package-lock.json", "infra/package-lock.json"])
        self.assertEqual(report["packages"], ["app", "infra"])
        config = json.loads((run_dir / "env" / "sandbox-config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["lockfiles"], report["lockfiles"])
        self.assertEqual(config["packages"], ["app", "infra"])
        self.assertEqual(config["lockfile"], "app/package-lock.json")
        self.assertIn("/src/infra/package-lock.json", seen_smoke[0])
        deps = run_dir.resolve() / "env" / "deps"
        self.assertTrue((deps / "app" / "node_modules").is_dir())
        self.assertTrue((deps / "infra" / "node_modules").is_dir())

    def test_root_metadata_stays_bare_lockfile_name(self) -> None:
        root_repo = self.base / "example-org-root"
        root_repo.mkdir()
        (root_repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        report = prepare_audit_sandbox.prepare_audit_sandbox(
            run_dir=self.base / "run-root",
            repo_path=root_repo,
            skip_deps=True,
            sandbox_runner=_passing_sandbox_runner,
        )
        self.assertEqual(report["lockfile"], "uv.lock")
        self.assertEqual(report["lockfiles"], ["uv.lock"])
        self.assertEqual(report["packages"], ["."])



class PostStagingWritebackTests(unittest.TestCase):
    """Verify staging avoids needless inode writes and probes get a post-staging start budget."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "deps"

    def _make(self, rel: str, mode: int, *, is_dir: bool = False) -> Path:
        path = self.root / rel
        if is_dir:
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        os.chmod(path, mode)
        return path

    def test_chmod_skips_paths_that_already_satisfy_world_read_and_exec(self) -> None:
        self.root.mkdir(mode=0o775)
        os.chmod(self.root, 0o775)
        self._make("app/node_modules/pkg", 0o775, is_dir=True)
        self._make("app/node_modules/pkg/index.js", 0o664)
        self._make("app/node_modules/pkg/bin/cli.js", 0o775)
        self._make("app/node_modules/pkg/README.md", 0o644)
        bin_dir = self._make("app/node_modules/.bin", 0o755, is_dir=True)
        (bin_dir / "cli").symlink_to("../pkg/bin/cli.js")
        (bin_dir / "dangling").symlink_to("../missing")
        for parent in (self.root / "app", self.root / "app" / "node_modules", self.root / "app/node_modules/pkg/bin"):
            os.chmod(parent, 0o775)
        with mock.patch.object(prepare_audit_sandbox.os, "chmod") as chmod:
            prepare_audit_sandbox._chmod_world_readable(self.root)
        chmod.assert_not_called()
        # Group-write bits from umask 0002 are preserved, not forced to 0o755.
        self.assertEqual(os.stat(self.root / "app").st_mode & 0o777, 0o775)

    def test_chmod_fixes_restrictive_modes_once_per_path(self) -> None:
        self.root.mkdir()
        os.chmod(self.root, 0o700)
        secret_dir = self._make("pkg", 0o700, is_dir=True)
        data = self._make("pkg/data.json", 0o600)
        exe = self._make("pkg/tool", 0o700)
        calls: list[str] = []
        real_chmod = os.chmod

        def _spy(path, mode, *args, **kwargs):  # type: ignore[no-untyped-def]
            calls.append(str(path))
            return real_chmod(path, mode, *args, **kwargs)

        with mock.patch.object(prepare_audit_sandbox.os, "chmod", side_effect=_spy):
            prepare_audit_sandbox._chmod_world_readable(self.root)
        self.assertEqual(sorted(calls), sorted({str(self.root), str(secret_dir), str(data), str(exe)}))
        self.assertEqual(os.stat(self.root).st_mode & 0o777, 0o755)
        self.assertEqual(os.stat(secret_dir).st_mode & 0o777, 0o755)
        self.assertEqual(os.stat(data).st_mode & 0o777, 0o644)
        self.assertEqual(os.stat(exe).st_mode & 0o777, 0o755)

    def test_default_probe_timeout_is_120_seconds_and_sleep_stays_5(self) -> None:
        import inspect

        self.assertEqual(prepare_audit_sandbox.DEFAULT_PROBE_TIMEOUT, 120.0)
        for func in (
            prepare_audit_sandbox.build_calibration_probes,
            prepare_audit_sandbox.run_calibration_probes,
            prepare_audit_sandbox.prepare_audit_sandbox,
        ):
            with self.subTest(func=func.__name__):
                params = inspect.signature(func).parameters
                self.assertEqual(params["probe_timeout"].default, 120.0)
                self.assertEqual(params["sleep_timeout"].default, 5.0)
        probes = {p.name: p.timeout for p in prepare_audit_sandbox.build_calibration_probes("node-npm")}
        expected = {name: 120.0 for name in prepare_audit_sandbox.CALIBRATION_PROBE_NAMES}
        expected["sleep"] = 5.0
        self.assertEqual(probes, expected)
        args = prepare_audit_sandbox.build_parser().parse_args(["--run-dir", "/tmp/x"])
        self.assertEqual(args.probe_timeout, 120.0)
        self.assertEqual(args.sleep_probe_timeout, 5.0)



class ExpandedCalibrationProbeTests(unittest.TestCase):
    """Verify the 4 added OS-enforced probes (disk_quota, cpu, deps_ro, env) and metadata."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_ten_probes_are_built_in_order_and_gate_ready(self) -> None:
        names = [p.name for p in prepare_audit_sandbox.build_calibration_probes("python-uv")]
        self.assertEqual(
            names,
            ["smoke", "mem", "pids", "sleep", "disk", "disk_quota", "cpu", "deps_ro", "env", "output"],
        )
        self.assertEqual(tuple(names), prepare_audit_sandbox.CALIBRATION_PROBE_NAMES)

    def test_output_probe_floods_6mib_and_requires_the_host_cap(self) -> None:
        probe = {p.name: p for p in prepare_audit_sandbox.build_calibration_probes("node-npm")}[
            "output"
        ]
        self.assertEqual(probe.command[:2], ["sh", "-c"])
        self.assertIn("bs=65536 count=96", probe.command[2])
        self.assertGreater(prepare_audit_sandbox.OUTPUT_FLOOD_BYTES, 4 * sa_sandbox.MAX_OUTPUT_BYTES)
        self.assertIn("OUTPUT_LIMIT_BYPASSED", probe.command[2])
        cap = sa_sandbox.MAX_OUTPUT_BYTES
        limit = sa_sandbox.EXIT_OUTPUT_LIMIT

        def _result(code, out, *, exceeded=True, timed_out=False):  # type: ignore[no-untyped-def]
            return sa_sandbox.SandboxResult(
                code, out, "", "c", [], timed_out=timed_out, output_limit_exceeded=exceeded
            )

        cases = {
            "enforced": (_result(limit, "A" * cap), True),
            "not-exceeded": (_result(0, "A" * cap, exceeded=False), False),
            "wrong-exit": (_result(0, "A" * cap), False),
            "timed-out": (_result(limit, "A", timed_out=True), False),
            "over-cap": (_result(limit, "A" * (cap + 1)), False),
            "bypass-marker": (_result(limit, "A" * 8 + "OUTPUT_LIMIT_BYPASSED\n"), False),
        }
        for label, (result, expected) in cases.items():
            with self.subTest(case=label):
                self.assertEqual(probe.evaluator(result)[0], expected)

    def test_disk_quota_probe_writes_three_8mib_files_and_checks_mounts(self) -> None:
        probe = {p.name: p for p in prepare_audit_sandbox.build_calibration_probes("node-npm")}[
            "disk_quota"
        ]
        script = probe.command[2]
        self.assertIn("for i in 1 2 3", script)
        self.assertIn("bs=1048576 count=8", script)  # 8 MiB < 64 MiB fsize ulimit
        self.assertIn("size=16384k", script)
        self.assertIn("size=131072k", script)
        self.assertIn("noexec", script)
        self.assertIn("No space left", script)
        ok = sa_sandbox.SandboxResult(0, "DISK_QUOTA_ENFORCED enospc_on_8MiB_file=3 of 3\n", "", "c", [])
        bypass = sa_sandbox.SandboxResult(1, "DISK_QUOTA_BYPASSED\n", "", "c", [])
        rc0_bypass = sa_sandbox.SandboxResult(0, "DISK_QUOTA_BYPASSED\n", "", "c", [])
        self.assertTrue(probe.evaluator(ok)[0])
        self.assertFalse(probe.evaluator(bypass)[0])
        self.assertFalse(probe.evaluator(rc0_bypass)[0])

    def test_cpu_probe_checks_quota_and_throttling(self) -> None:
        probe = {p.name: p for p in prepare_audit_sandbox.build_calibration_probes("python-uv")}["cpu"]
        script = probe.command[2]
        for needle in ("/sys/fs/cgroup/cpu.max", "cpu.cfs_quota_us", "nr_throttled", 'if [ "$q" -gt "$p" ]'):
            self.assertIn(needle, script)
        self.assertEqual(script.count("timeout 1 sh -c 'while :; do :; done' &"), 2)
        self.assertTrue(
            probe.evaluator(sa_sandbox.SandboxResult(0, "CPU_QUOTA_ENFORCED quota=1 period=1 nr_throttled=0->9\n", "", "c", []))[0]
        )
        for bad in ("CPU_QUOTA_UNLIMITED quota=max", "CPU_THROTTLE_NOT_OBSERVED nr_throttled=0->0"):
            with self.subTest(bad=bad):
                self.assertFalse(probe.evaluator(sa_sandbox.SandboxResult(1, bad + "\n", "", "c", []))[0])
        self.assertFalse(
            probe.evaluator(sa_sandbox.SandboxResult(124, "", "", "c", [], timed_out=True))[0]
        )

    def test_deps_ro_probe_targets_per_ecosystem(self) -> None:
        def _script(ecosystem: str, has_deps: bool) -> str:
            probes = prepare_audit_sandbox.build_calibration_probes(ecosystem, has_deps=has_deps)
            return {p.name: p for p in probes}["deps_ro"].command[2]

        self.assertIn("for d in / /src /deps; do", _script("node-npm", True))
        self.assertIn("for d in / /src /cargo-vendor; do", _script("rust-cargo", True))
        self.assertIn("for d in / /src; do", _script("python-uv", False))
        self.assertIn("/out/.sa_exec_probe", _script("python-uv", False))

    def test_env_probe_requires_exact_allowlist_and_absent_canary(self) -> None:
        expected = sa_sandbox.build_container_env("node-npm", has_deps=True)
        probe = {
            p.name: p
            for p in prepare_audit_sandbox.build_calibration_probes(
                "node-npm", has_deps=True, expected_env=expected
            )
        }["env"]
        self.assertEqual(probe.command, ["env"])
        exact = "\n".join(expected) + "\n"
        self.assertTrue(probe.evaluator(sa_sandbox.SandboxResult(0, exact, "", "c", []))[0])
        cases = {
            "extra-var": exact + "HOSTNAME=leaky\n",
            "missing-var": "\n".join(e for e in expected if not e.startswith("HOME=")) + "\n",
            "changed-var": exact.replace("NO_PROXY=*", "NO_PROXY=example.invalid"),
            "canary": exact + "SA_HOST_ENV_CANARY=host-canary-do-not-leak\n",
        }
        for name, stdout in cases.items():
            with self.subTest(case=name):
                passed, detail = probe.evaluator(sa_sandbox.SandboxResult(0, stdout, "", "c", []))
                self.assertFalse(passed)
                self.assertNotIn("example-inert", detail)  # never echo env values

    def test_env_canary_is_set_only_during_env_probe(self) -> None:
        repo = self.base / "example-org-py"
        repo.mkdir()
        (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        seen: dict[str, str | None] = {}

        def _runner(**kwargs):  # type: ignore[no-untyped-def]
            key = "env" if list(kwargs["command"]) == ["env"] else " ".join(kwargs["command"])[:20]
            seen[key] = os.environ.get(prepare_audit_sandbox.HOST_ENV_CANARY_NAME)
            return _passing_sandbox_runner(**kwargs)

        os.environ.pop(prepare_audit_sandbox.HOST_ENV_CANARY_NAME, None)
        report = prepare_audit_sandbox.prepare_audit_sandbox(
            run_dir=self.base / "run", repo_path=repo, skip_deps=True, sandbox_runner=_runner
        )
        self.assertTrue(report["ready"])
        self.assertEqual(seen["env"], prepare_audit_sandbox.HOST_ENV_CANARY_VALUE)
        self.assertEqual(
            [v for k, v in seen.items() if k != "env"], [None] * (len(seen) - 1)
        )
        self.assertNotIn(prepare_audit_sandbox.HOST_ENV_CANARY_NAME, os.environ)

    def test_sandbox_config_records_quotas_and_promotion_contract(self) -> None:
        for ecosystem, lock in (("python-uv", "uv.lock"), ("rust-cargo", "Cargo.lock")):
            with self.subTest(ecosystem=ecosystem):
                repo = self.base / f"repo-{ecosystem}"
                repo.mkdir()
                (repo / lock).write_text("version = 1\n", encoding="utf-8")
                run_dir = self.base / f"run-{ecosystem}"
                report = prepare_audit_sandbox.prepare_audit_sandbox(
                    run_dir=run_dir, repo_path=repo, skip_deps=True, sandbox_runner=_passing_sandbox_runner
                )
                self.assertTrue(report["ready"])
                config = json.loads((run_dir / "env" / "sandbox-config.json").read_text(encoding="utf-8"))
                expected_quotas = {"tmp_mib": 128, "out_mib": 16}
                if ecosystem == "rust-cargo":
                    expected_quotas["work_exec_mib"] = 512
                self.assertEqual(config["writable_quotas"], expected_quotas)
                self.assertEqual(
                    config["artifact_promotion"],
                    {
                        "predeclared_allowlist_required": True,
                        "post_read_fstat_verified": True,
                        "per_file_max_bytes": 256 * 1024,
                        "per_agent_max_bytes": 4 * 1024 * 1024,
                        "host_writable_bind_mounts": 0,
                        "out_mount": "tmpfs",
                    },
                )
                ready = json.loads((run_dir / "env" / "SANDBOX_READY").read_text(encoding="utf-8"))
                self.assertEqual(len(ready["probes"]), 10)
                calibration = json.loads((run_dir / "env" / "calibration.json").read_text(encoding="utf-8"))
                for payload in (config, calibration):
                    self.assertEqual(payload["pull_policy"], "never")
                    self.assertEqual(payload["log_driver"], "none")
                    self.assertEqual(payload["max_output_bytes"], 1024 * 1024)
                self.assertEqual(ready["probes"][-1], "output")

    def test_readiness_metadata_records_local_image_id_only_when_resolvable(self) -> None:
        image_id = "sha256:" + "ab" * 32
        repo = self.base / "repo-image-id"
        repo.mkdir()
        (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        inspected: list[list[str]] = []

        def _inspect(stdout: str, code: int = 0, events: list[str] | None = None):  # type: ignore[no-untyped-def]
            def _runner(cmd, **kwargs):  # type: ignore[no-untyped-def]
                if cmd[:3] == ["docker", "image", "inspect"] and "{{.Id}}" in cmd:
                    inspected.append(list(cmd))
                    if events is not None:
                        events.append("inspect")
                    return subprocess.CompletedProcess(cmd, code, stdout, "")
                return subprocess.CompletedProcess(cmd, 1, "", "")
            return _runner

        for label, stdout, code, expected, expected_probe_image in (
            ("resolved", image_id + "\n", 0, image_id, image_id),
            ("missing-image", "", 1, None, sa_sandbox.DEFAULT_IMAGES["python-uv"]),
            ("garbage", "not-an-id\n", 0, None, sa_sandbox.DEFAULT_IMAGES["python-uv"]),
        ):
            with self.subTest(case=label):
                events: list[str] = []
                probe_images: list[str] = []

                def _tracking_sandbox(**kwargs):  # type: ignore[no-untyped-def]
                    events.append("probe")
                    probe_images.append(kwargs["image"])
                    return _passing_sandbox_runner(**kwargs)

                run_dir = self.base / f"run-image-id-{label}"
                report = prepare_audit_sandbox.prepare_audit_sandbox(
                    run_dir=run_dir, repo_path=repo, skip_deps=True,
                    staging_runner=_inspect(stdout, code, events),
                    sandbox_runner=_tracking_sandbox,
                )
                self.assertTrue(report["ready"])
                self.assertEqual(events[0], "inspect")
                self.assertEqual(events.count("probe"), len(prepare_audit_sandbox.CALIBRATION_PROBE_NAMES))
                self.assertEqual(set(probe_images), {expected_probe_image})
                for fname in ("sandbox-config.json", "calibration.json"):
                    payload = json.loads((run_dir / "env" / fname).read_text(encoding="utf-8"))
                    self.assertEqual(payload["pull_policy"], "never")
                    self.assertEqual(payload.get("image_id"), expected, fname)
        self.assertTrue(all("pull" not in " ".join(c) for c in inspected))

        def _broken(cmd, **kwargs):  # type: ignore[no-untyped-def]
            raise FileNotFoundError("docker")

        self.assertIsNone(prepare_audit_sandbox.resolve_local_image_id("x:y", runner=_broken))


@unittest.skipUnless(
    _docker_python_image_available()
    and subprocess.run(
        ["docker", "image", "inspect", "rust:1.85-slim"], capture_output=True, check=False, timeout=15
    ).returncode
    == 0,
    "Docker daemon or rust:1.85-slim image not available in this environment",
)
class RealRustCalibrationTests(unittest.TestCase):
    """Live 9-probe calibration for rust-cargo with a staged /cargo-vendor mount."""

    def test_real_rust_cargo_ten_probes_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "example-org-rs"
            repo.mkdir(mode=0o755)
            (repo / "Cargo.lock").write_text("version = 3\n", encoding="utf-8")
            os.chmod(repo / "Cargo.lock", 0o644)
            run_dir = base / "run"
            report = prepare_audit_sandbox.prepare_audit_sandbox(
                run_dir=run_dir, repo_path=repo, skip_deps=True
            )
            self.assertTrue(report["ready"], f"calibration failed: {report}")
            details = {p["name"]: p["detail"] for p in report["probes"]}  # type: ignore[union-attr]
            self.assertIn("/cargo-vendor", details["deps_ro"])
            self.assertIn("output cap enforced", details["output"])



def _docker_node_image_available() -> bool:
    if shutil.which("docker") is None:
        return False
    probe = subprocess.run(
        ["docker", "image", "inspect", "node:22-slim"],
        capture_output=True,
        check=False,
        timeout=15,
    )
    return probe.returncode == 0


class NodeWritableModulesHintTests(unittest.TestCase):
    """The Vite/Vitest /tmp mirror hint recorded in sandbox-config.json for node runs."""

    def test_nested_packages_get_template_mirror_commands_in_node_path_order(self) -> None:
        paths, hint = prepare_audit_sandbox.build_node_writable_modules_hint(["infra", "app"])
        self.assertEqual(paths, ["/deps/app/node_modules", "/deps/infra/node_modules"])
        template = prepare_audit_sandbox.NODE_MIRROR_COMMAND_TEMPLATE
        self.assertEqual(
            template,
            "mkdir -p /tmp/<pkg>/node_modules && "
            "cp -as /deps/<pkg>/node_modules/. /tmp/<pkg>/node_modules/",
        )
        self.assertEqual(hint["command_template"], template)
        packages = hint["packages"]
        self.assertEqual([p["package"] for p in packages], ["app", "infra"])
        for pkg in packages:
            with self.subTest(pkg=pkg["package"]):
                self.assertEqual(pkg["mirror_command"], template.replace("<pkg>", pkg["package"]))
                self.assertEqual(pkg["run_from"], f"/tmp/{pkg['package']}")
                self.assertEqual(
                    pkg["copy_source_command"],
                    f"(cd /src/{pkg['package']} && tar -cf - --exclude=./node_modules .)"
                    f" | tar -xf - -C /tmp/{pkg['package']}",
                )
        self.assertEqual(hint["writable_root"], "/tmp")
        self.assertEqual(hint["tmp_quota_mib"], sa_sandbox.WRITABLE_QUOTAS_MIB["tmp_mib"])

    def test_root_package_mirrors_the_deps_layout_into_tmp(self) -> None:
        paths, hint = prepare_audit_sandbox.build_node_writable_modules_hint(["apps/web", "."])
        self.assertEqual(paths, ["/deps/node_modules", "/deps/apps/web/node_modules"])
        root, nested = hint["packages"]
        self.assertEqual(
            root["mirror_command"],
            "mkdir -p /tmp/node_modules && cp -as /deps/node_modules/. /tmp/node_modules/",
        )
        self.assertEqual(root["run_from"], "/tmp")
        self.assertEqual(
            root["copy_source_command"],
            "(cd /src && tar -cf - --exclude=./node_modules --exclude=./.git .) | tar -xf - -C /tmp",
        )
        self.assertEqual(nested["run_from"], "/tmp/apps/web")
        self.assertEqual(
            nested["copy_source_command"],
            "(cd /src/apps/web && tar -cf - --exclude=./node_modules .) | tar -xf - -C /tmp/apps/web",
        )
        self.assertIn("cp -as /deps/apps/web/node_modules/.", nested["mirror_command"])

    def test_node_paths_match_the_sandbox_node_path_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            deps = Path(tmp)
            for rel in ("node_modules", "infra/node_modules", "app/node_modules"):
                (deps / rel).mkdir(parents=True)
            paths, _ = prepare_audit_sandbox.build_node_writable_modules_hint(
                [".", "infra", "app"]
            )
            self.assertEqual(paths, sa_sandbox.discover_node_module_paths(deps))

    def test_prepare_records_hint_for_node_and_omits_it_otherwise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "example-org-multi"
            repo.mkdir()
            _write_npm_package(repo / "app")
            _write_npm_package(repo / "infra")
            run_dir = base / "run"
            report = prepare_audit_sandbox.prepare_audit_sandbox(
                run_dir=run_dir,
                repo_path=repo,
                staging_runner=_RecordingNodeRunner(),
                sandbox_runner=_passing_sandbox_runner,
            )
            self.assertTrue(report["ready"])
            config = json.loads((run_dir / "env" / "sandbox-config.json").read_text("utf-8"))
            self.assertEqual(
                config["node_module_paths"],
                ["/deps/app/node_modules", "/deps/infra/node_modules"],
            )
            hint = config["node_writable_modules_hint"]
            self.assertEqual(
                hint["packages"][0]["mirror_command"],
                "mkdir -p /tmp/app/node_modules && "
                "cp -as /deps/app/node_modules/. /tmp/app/node_modules/",
            )
            self.assertNotIn("node_writable_modules_hint", report)

            py_repo = base / "example-org-py"
            py_repo.mkdir()
            (py_repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
            prepare_audit_sandbox.prepare_audit_sandbox(
                run_dir=base / "run-py",
                repo_path=py_repo,
                skip_deps=True,
                sandbox_runner=_passing_sandbox_runner,
            )
            py_config = json.loads(
                (base / "run-py" / "env" / "sandbox-config.json").read_text("utf-8")
            )
            self.assertNotIn("node_module_paths", py_config)
            self.assertNotIn("node_writable_modules_hint", py_config)

    def test_sa_sandbox_runtime_contract_is_not_changed_by_the_hint(self) -> None:
        argv, _ = sa_sandbox.build_docker_command(
            ecosystem="node-npm",
            repo_path=Path(tempfile.gettempdir()),
            command=["true"],
            deps_dir=None,
            container_name="sa-hint-check",
        )
        self.assertIn("--read-only", argv)
        self.assertIn(sa_sandbox.TMPFS_TMP_SPEC, argv)
        self.assertFalse(any("/tmp/" in a and "node_modules" in a for a in argv))


@unittest.skipUnless(_docker_node_image_available(), "Docker or node:22-slim not available")
class RealNodeMirrorHintTests(unittest.TestCase):
    """Run the recorded mirror and source-copy commands in the real sandbox."""

    def test_recorded_commands_give_a_writable_mirror_while_deps_stay_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "example-org-web"
            (repo / "app").mkdir(parents=True)
            (repo / "app" / "vite.config.js").write_text("export default {}\n", "utf-8")
            deps = base / "deps"
            pkg = deps / "app" / "node_modules" / "example-tool"
            pkg.mkdir(parents=True)
            (pkg / "index.js").write_text("module.exports = 'EXAMPLE_TOOL_LOADED';\n", "utf-8")
            for path in (base, repo, repo / "app", deps, deps / "app", pkg.parent, pkg):
                os.chmod(path, 0o755)
            os.chmod(repo / "app" / "vite.config.js", 0o644)
            os.chmod(pkg / "index.js", 0o644)
            _, hint = prepare_audit_sandbox.build_node_writable_modules_hint(["app"])
            entry = hint["packages"][0]
            script = " && ".join(
                [
                    entry["mirror_command"],
                    entry["copy_source_command"],
                    f"cd {entry['run_from']}",
                    "mkdir node_modules/.vite-temp",
                    "touch vite.config.js.timestamp-1.mjs",
                    "node -e \"console.log(require('example-tool'))\"",
                    "if touch /deps/app/node_modules/x 2>/dev/null; then echo DEPS_WRITABLE; "
                    "else echo MIRROR_OK; fi",
                ]
            )
            result = sa_sandbox.run_sandbox(
                run_dir=base / "run",
                repo_path=repo,
                ecosystem="node-npm",
                command=["sh", "-c", script],
                deps_dir=deps,
                lock_dir=base / "locks",
                stage_artifacts=False,
                timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("EXAMPLE_TOOL_LOADED", result.stdout)
            self.assertIn("MIRROR_OK", result.stdout)
            self.assertNotIn("DEPS_WRITABLE", result.stdout)


if __name__ == "__main__":
    unittest.main()
