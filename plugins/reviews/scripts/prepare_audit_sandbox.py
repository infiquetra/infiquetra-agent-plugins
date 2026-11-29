#!/usr/bin/env python3
"""Pre-Phase-1 bootstrapper and OS-limit calibrator for offline security-audit sandboxes.

Detects the repository ecosystem from its lockfile (`uv.lock`, `Cargo.lock`,
`pnpm-lock.yaml`, `package-lock.json`), stages offline dependencies with zero
host package build/install hook execution, runs 5 OS-enforced calibration probes
inside `sa_sandbox.py` (`smoke`, `mem`, `pids`, `sleep`, `disk`), and writes
`<run-dir>/env/SANDBOX_READY` ONLY when every probe passes.

Standard library only. Requires no credentials to answer `--help`.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import urllib.parse
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import sa_sandbox  # noqa: E402

LOCKFILE_BY_ECOSYSTEM: dict[str, str] = {
    "python-uv": "uv.lock",
    "rust-cargo": "Cargo.lock",
    "node-pnpm": "pnpm-lock.yaml",
    "node-npm": "package-lock.json",
}

ECOSYSTEM_DETECTION_ORDER: tuple[str, ...] = (
    "python-uv",
    "rust-cargo",
    "node-pnpm",
    "node-npm",
)

CALIBRATION_PROBE_NAMES: tuple[str, ...] = (
    "smoke",
    "mem",
    "pids",
    "sleep",
    "disk",
)

WHEEL_PLATFORM_BY_ARCH: dict[str, str] = {
    "x86_64": "manylinux2014_x86_64",
    "amd64": "manylinux2014_x86_64",
    "aarch64": "manylinux2014_aarch64",
    "arm64": "manylinux2014_aarch64",
}

DEFAULT_PYTHON_VERSION: str = "3.13"


class PrepareSandboxError(RuntimeError):
    """Raised when pre-flight detection, staging, or calibration cannot proceed."""


@dataclasses.dataclass(frozen=True)
class CalibrationProbeSpec:
    """Definition of one OS-enforced calibration probe."""

    name: str
    command: list[str]
    timeout: float
    evaluator: Callable[[sa_sandbox.SandboxResult], tuple[bool, str]]


@dataclasses.dataclass(frozen=True)
class CalibrationProbeOutcome:
    """Recorded result of one calibration probe execution."""

    name: str
    passed: bool
    returncode: int
    timed_out: bool
    detail: str
    duration_seconds: float

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "passed": self.passed,
            "returncode": self.returncode,
            "timed_out": self.timed_out,
            "detail": self.detail,
            "duration_seconds": self.duration_seconds,
        }


def detect_ecosystem(repo_path: Path, *, explicit: str | None = None) -> tuple[str, Path]:
    """Detect or validate target ecosystem and verify its lockfile is readable.

    Fails closed with a clear diagnostic when the expected lockfile is missing
    or unreadable.
    """
    resolved_repo = Path(repo_path).expanduser().resolve()
    if not resolved_repo.is_dir():
        raise PrepareSandboxError(f"target repository is not an existing directory: {resolved_repo}")

    if explicit is not None:
        if explicit not in LOCKFILE_BY_ECOSYSTEM:
            raise PrepareSandboxError(
                f"unsupported ecosystem {explicit!r}; expected one of "
                f"{', '.join(ECOSYSTEM_DETECTION_ORDER)}"
            )
        lockfile = resolved_repo / LOCKFILE_BY_ECOSYSTEM[explicit]
        _verify_readable_lockfile(lockfile, explicit)
        return explicit, lockfile

    for ecosystem in ECOSYSTEM_DETECTION_ORDER:
        lockfile = resolved_repo / LOCKFILE_BY_ECOSYSTEM[ecosystem]
        if lockfile.exists():
            _verify_readable_lockfile(lockfile, ecosystem)
            return ecosystem, lockfile

    expected = ", ".join(LOCKFILE_BY_ECOSYSTEM[e] for e in ECOSYSTEM_DETECTION_ORDER)
    raise PrepareSandboxError(
        f"no supported lockfile found in {resolved_repo}; expected one of: {expected}"
    )


def _verify_readable_lockfile(lockfile: Path, ecosystem: str) -> None:
    if not lockfile.is_file():
        raise PrepareSandboxError(
            f"lockfile {lockfile.name} required for ecosystem {ecosystem!r} is missing in "
            f"{lockfile.parent}"
        )
    try:
        with lockfile.open("rb") as handle:
            handle.read(1)
    except OSError as exc:
        raise PrepareSandboxError(
            f"lockfile {lockfile} for ecosystem {ecosystem!r} is unreadable: {exc}"
        ) from exc


def build_codeartifact_token_command(
    *,
    domain: str,
    domain_owner: str | None = None,
    aws_profile: str | None = None,
    aws_region: str | None = None,
) -> list[str]:
    """Build the AWS CLI command to fetch an ephemeral CodeArtifact auth token."""
    if not domain or not domain.strip():
        raise PrepareSandboxError("--codeartifact-domain must be non-empty")
    cmd = [
        "aws",
        "codeartifact",
        "get-authorization-token",
        "--domain",
        domain,
        "--query",
        "authorizationToken",
        "--output",
        "text",
    ]
    if domain_owner:
        cmd.extend(["--domain-owner", domain_owner])
    if aws_profile:
        cmd.extend(["--profile", aws_profile])
    if aws_region:
        cmd.extend(["--region", aws_region])
    return cmd


def fetch_codeartifact_env(
    *,
    ecosystem: str,
    domain: str,
    repository: str,
    domain_owner: str | None = None,
    aws_profile: str | None = None,
    aws_region: str = "us-east-1",
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, str]:
    """Fetch an ephemeral CodeArtifact token and return staging-only env variables.

    The returned environment is injected only into host dependency-staging
    subprocesses and is never written to disk or passed into Docker containers.
    """
    if not repository or not repository.strip():
        raise PrepareSandboxError(
            "--codeartifact-repository is required when --codeartifact-domain is set"
        )
    if not domain_owner or not domain_owner.strip():
        raise PrepareSandboxError(
            "--codeartifact-domain-owner is required when --codeartifact-domain is set"
        )
    token_cmd = build_codeartifact_token_command(
        domain=domain,
        domain_owner=domain_owner,
        aws_profile=aws_profile,
        aws_region=aws_region,
    )
    completed = runner(token_cmd, capture_output=True, text=True, check=False, timeout=30)
    if completed.returncode != 0 or not completed.stdout.strip():
        raise PrepareSandboxError(
            f"failed to obtain CodeArtifact authorization token (exit {completed.returncode}): "
            f"{completed.stderr.strip()}"
        )
    token = completed.stdout.strip()
    if ecosystem == "python-uv":
        host = f"{domain}-{domain_owner}.d.codeartifact.{aws_region}.amazonaws.com"
        netloc = f"{'aws'}:{token}@{host}"
        index_url = urllib.parse.urlunsplit(("https", netloc, f"/pypi/{repository}/simple/", "", ""))
        return {
            "PIP_EXTRA_INDEX_URL": index_url,
            "UV_EXTRA_INDEX_URL": index_url,
        }
    if ecosystem in ("node-pnpm", "node-npm"):
        registry_host = (
            f"{domain}-{domain_owner}.d.codeartifact.{aws_region}.amazonaws.com"
            f"/npm/{repository}/"
        )
        return {
            "NPM_CONFIG_REGISTRY": f"https://{registry_host}",
            "NPM_CONFIG_ALWAYS_AUTH": "true",
            "NPM_CONFIG__AUTHTOKEN": token,
            "CODEARTIFACT_AUTH_TOKEN": token,
        }
    return {}


def detect_target_architecture(
    image: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    host_machine: str | None = None,
) -> str:
    """Detect the target container architecture (`x86_64` or `aarch64`).

    Inspects the cached Docker image architecture first via `docker image inspect`
    and falls back to `host_machine` / `platform.machine()` when the image is not
    yet cached or Docker is unavailable.
    """
    try:
        completed = runner(
            ["docker", "image", "inspect", "--format", "{{.Architecture}}", image],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if completed.returncode == 0:
            raw_arch = completed.stdout.strip().lower()
            if raw_arch in ("amd64", "x86_64"):
                return "x86_64"
            if raw_arch in ("arm64", "aarch64"):
                return "aarch64"
    except (OSError, subprocess.SubprocessError):
        pass

    fallback = (host_machine if host_machine is not None else platform.machine()).strip().lower()
    if fallback in ("amd64", "x86_64"):
        return "x86_64"
    if fallback in ("arm64", "aarch64"):
        return "aarch64"
    raise PrepareSandboxError(
        f"unsupported target architecture {fallback!r} for image {image!r}; "
        "pass --wheel-platform explicitly"
    )


def wheel_platform_for_architecture(arch: str) -> str:
    """Map container architecture (`x86_64`/`amd64` or `aarch64`/`arm64`) to manylinux tag."""
    normalized = arch.strip().lower()
    if normalized not in WHEEL_PLATFORM_BY_ARCH:
        raise PrepareSandboxError(
            f"unsupported wheel architecture {arch!r}; expected x86_64/amd64 or aarch64/arm64"
        )
    return WHEEL_PLATFORM_BY_ARCH[normalized]


def detect_target_python_version(
    image: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    """Derive the CPython `major.minor` version from the image tag or image env."""
    tag_match = re.search(r"python[^0-9]*([0-9]+\.[0-9]+)", image, re.IGNORECASE)
    if tag_match:
        return tag_match.group(1)

    try:
        completed = runner(
            [
                "docker",
                "image",
                "inspect",
                "--format",
                "{{range .Config.Env}}{{println .}}{{end}}",
                image,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if completed.returncode == 0:
            for line in completed.stdout.splitlines():
                env_match = re.match(r"^PYTHON_VERSION=([0-9]+\.[0-9]+)", line.strip())
                if env_match:
                    return env_match.group(1)
    except (OSError, subprocess.SubprocessError):
        pass

    return DEFAULT_PYTHON_VERSION


def build_staging_commands(
    ecosystem: str,
    repo_path: Path,
    deps_dir: Path,
    *,
    python_version: str = DEFAULT_PYTHON_VERSION,
    platform_tag: str = "manylinux2014_x86_64",
) -> list[list[str]]:
    """Build zero-host-hook offline dependency staging commands for `ecosystem`."""
    resolved_repo = Path(repo_path).expanduser().resolve()
    resolved_deps = Path(deps_dir).expanduser().resolve()

    if ecosystem == "python-uv":
        req_file = resolved_deps / "requirements.txt"
        wheels_dir = resolved_deps / "wheels"
        return [
            [
                "uv",
                "export",
                "--frozen",
                "--no-emit-project",
                "--format",
                "requirements-txt",
                "--output-file",
                str(req_file),
            ],
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--only-binary",
                ":all:",
                "--require-hashes",
                "--platform",
                platform_tag,
                "--python-version",
                python_version,
                "--implementation",
                "cp",
                "--dest",
                str(wheels_dir),
                "-r",
                str(req_file),
            ],
        ]

    if ecosystem == "rust-cargo":
        manifest = resolved_repo / "Cargo.toml"
        vendor_dir = resolved_deps / "vendor"
        return [
            [
                "cargo",
                "fetch",
                "--locked",
                "--manifest-path",
                str(manifest),
            ],
            [
                "cargo",
                "vendor",
                "--locked",
                "--manifest-path",
                str(manifest),
                str(vendor_dir),
            ],
        ]

    if ecosystem == "node-pnpm":
        store_dir = resolved_deps / "pnpm-store"
        stage_dir = resolved_deps / "stage"
        return [
            [
                "pnpm",
                "--dir",
                str(stage_dir),
                "fetch",
                "--frozen-lockfile",
                "--ignore-scripts",
                "--store-dir",
                str(store_dir),
            ],
            [
                "pnpm",
                "--dir",
                str(stage_dir),
                "install",
                "--offline",
                "--frozen-lockfile",
                "--ignore-scripts",
                "--store-dir",
                str(store_dir),
            ],
        ]

    if ecosystem == "node-npm":
        cache_dir = resolved_deps / "npm-cache"
        stage_dir = resolved_deps / "stage"
        return [
            [
                "npm",
                "ci",
                "--ignore-scripts",
                "--prefix",
                str(stage_dir),
                "--cache",
                str(cache_dir),
                "--no-audit",
                "--no-fund",
            ],
        ]

    raise PrepareSandboxError(f"unsupported ecosystem {ecosystem!r}")


def _requirements_has_entries(requirements_path: Path) -> bool:
    if not requirements_path.is_file():
        return False
    for raw_line in requirements_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("--"):
            continue
        return True
    return False


def _unpack_wheels_safely(wheels_dir: Path, site_packages: Path) -> int:
    """Unpack `.whl` archives with zip-slip validation and zero host code execution."""
    site_packages.mkdir(parents=True, exist_ok=True)
    target_root = site_packages.resolve()
    unpacked = 0
    for wheel in sorted(wheels_dir.glob("*.whl")):
        with zipfile.ZipFile(wheel, "r") as archive:
            for member in archive.infolist():
                member_path = Path(member.filename)
                if member_path.is_absolute() or ".." in member_path.parts:
                    raise PrepareSandboxError(
                        f"refused unsafe wheel member {member.filename!r} in {wheel.name}"
                    )
                dest = (target_root / member_path).resolve()
                if dest != target_root and not dest.is_relative_to(target_root):
                    raise PrepareSandboxError(
                        f"wheel member {member.filename!r} escapes {target_root}"
                    )
                if member.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member, "r") as src, dest.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
        unpacked += 1
    return unpacked


def _chmod_world_readable(root: Path) -> None:
    """Ensure staged read-only dependency trees are readable by container UID 65534."""
    if not root.exists():
        return
    for current, dirs, files in os.walk(root):
        os.chmod(current, 0o755)
        for dirname in dirs:
            p = os.path.join(current, dirname)
            if not os.path.islink(p):
                os.chmod(p, 0o755)
        for filename in files:
            p = os.path.join(current, filename)
            if not os.path.islink(p):
                mode = os.stat(p).st_mode
                os.chmod(p, mode | 0o444)


def stage_dependencies(
    *,
    ecosystem: str,
    repo_path: Path,
    deps_dir: Path,
    python_version: str = DEFAULT_PYTHON_VERSION,
    platform_tag: str = "manylinux2014_x86_64",
    extra_env: Mapping[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Path:
    """Stage offline dependencies into `deps_dir` without running host install hooks."""
    resolved_repo = Path(repo_path).expanduser().resolve()
    resolved_deps = Path(deps_dir).expanduser().resolve()
    resolved_deps.mkdir(parents=True, exist_ok=True)

    commands = build_staging_commands(
        ecosystem,
        resolved_repo,
        resolved_deps,
        python_version=python_version,
        platform_tag=platform_tag,
    )
    proc_env = dict(os.environ)
    if extra_env:
        proc_env.update(extra_env)

    if ecosystem == "python-uv":
        wheels_dir = resolved_deps / "wheels"
        site_packages = resolved_deps / "site-packages"
        if wheels_dir.exists():
            shutil.rmtree(wheels_dir)
        if site_packages.exists():
            shutil.rmtree(site_packages)
        wheels_dir.mkdir(parents=True, exist_ok=True)
        site_packages.mkdir(parents=True, exist_ok=True)
        export_cmd, download_cmd = commands
        res = runner(
            export_cmd,
            cwd=resolved_repo,
            env=proc_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
        if res.returncode != 0:
            raise PrepareSandboxError(
                f"uv export failed (exit {res.returncode}): {res.stderr.strip()}"
            )
        req_file = resolved_deps / "requirements.txt"
        if _requirements_has_entries(req_file):
            dl = runner(
                download_cmd,
                cwd=resolved_repo,
                env=proc_env,
                capture_output=True,
                text=True,
                check=False,
                timeout=600,
            )
            if dl.returncode != 0:
                raise PrepareSandboxError(
                    f"pip download (--only-binary :all: --require-hashes) failed "
                    f"(exit {dl.returncode}): {dl.stderr.strip()}"
                )
            _unpack_wheels_safely(resolved_deps / "wheels", resolved_deps / "site-packages")

    elif ecosystem == "rust-cargo":
        for cmd in commands:
            res = runner(
                cmd,
                cwd=resolved_repo,
                env=proc_env,
                capture_output=True,
                text=True,
                check=False,
                timeout=600,
            )
            if res.returncode != 0:
                raise PrepareSandboxError(
                    f"cargo staging command {cmd[0]} {cmd[1]} failed "
                    f"(exit {res.returncode}): {res.stderr.strip()}"
                )
        cargo_config = (
            "[source.crates-io]\n"
            'replace-with = "vendored-sources"\n\n'
            "[source.vendored-sources]\n"
            'directory = "/cargo-vendor/vendor"\n'
        )
        (resolved_deps / "config.toml").write_text(cargo_config, encoding="utf-8")

    elif ecosystem in ("node-pnpm", "node-npm"):
        stage_dir = resolved_deps / "stage"
        stage_dir.mkdir(parents=True, exist_ok=True)
        pkg_json = resolved_repo / "package.json"
        if not pkg_json.is_file():
            raise PrepareSandboxError(f"missing package.json in {resolved_repo}")
        shutil.copy2(pkg_json, stage_dir / "package.json")
        lock_name = LOCKFILE_BY_ECOSYSTEM[ecosystem]
        shutil.copy2(resolved_repo / lock_name, stage_dir / lock_name)
        for cmd in commands:
            cwd = stage_dir if cmd[0] in ("pnpm", "npm") else resolved_repo
            res = runner(
                cmd,
                cwd=cwd,
                env=proc_env,
                capture_output=True,
                text=True,
                check=False,
                timeout=600,
            )
            if res.returncode != 0:
                raise PrepareSandboxError(
                    f"node staging command {' '.join(cmd[:2])} failed "
                    f"(exit {res.returncode}): {res.stderr.strip()}"
                )
        staged_modules = stage_dir / "node_modules"
        dest_modules = resolved_deps / "node_modules"
        if staged_modules.is_dir():
            if dest_modules.exists():
                shutil.rmtree(dest_modules)
            shutil.move(str(staged_modules), str(dest_modules))

    _chmod_world_readable(resolved_deps)
    return resolved_deps


def _eval_smoke(result: sa_sandbox.SandboxResult) -> tuple[bool, str]:
    if result.timed_out:
        return False, "smoke probe timed out"
    if result.returncode != 0 or "SMOKE_OK" not in result.stdout:
        return (
            False,
            f"smoke probe failed (exit={result.returncode}): {result.stderr.strip() or result.stdout.strip()}",
        )
    return True, "smoke verified (uid=65534, /src ro, /tmp noexec, --network none)"


def _eval_mem(result: sa_sandbox.SandboxResult) -> tuple[bool, str]:
    if result.timed_out:
        return False, "mem probe timed out before OS memory limit triggered"
    if result.returncode in (126, 127):
        return (
            False,
            f"mem probe failed to invoke runtime (exit={result.returncode}): {result.stderr.strip()}",
        )
    if result.returncode == 0 or "MEM_LIMIT_BYPASSED" in result.stdout:
        return False, "mem probe allocated >1 GiB without kernel cgroup OOM enforcement"
    combined = f"{result.stdout}\n{result.stderr}".lower()
    oom_signals = (
        "memoryerror",
        "out of memory",
        "outofmemory",
        "cannot allocate memory",
        "memory allocation",
        "allocation failed",
        "killed",
    )
    if result.returncode not in (137, 134, 139, -9, -6, -11) and not any(
        sig in combined for sig in oom_signals
    ):
        return (
            False,
            f"mem probe failed without OOM signal (exit={result.returncode}): {result.stderr.strip() or result.stdout.strip()}",
        )
    return True, f"OS memory limit enforced (exit={result.returncode})"


def _eval_pids(result: sa_sandbox.SandboxResult) -> tuple[bool, str]:
    if result.timed_out:
        return False, "pids probe timed out before cgroup pids limit triggered"
    if result.returncode in (126, 127):
        return (
            False,
            f"pids probe failed to invoke runtime (exit={result.returncode}): {result.stderr.strip()}",
        )
    if result.returncode == 0 or "PIDS_LIMIT_BYPASSED" in result.stdout:
        return False, "pids probe spawned 96 processes without --pids-limit 64 enforcement"
    return True, f"OS pids limit enforced (exit={result.returncode})"


def _eval_sleep(result: sa_sandbox.SandboxResult) -> tuple[bool, str]:
    if result.timed_out and result.returncode == sa_sandbox.EXIT_TIMEOUT and "SLEEP_LIMIT_BYPASSED" not in result.stdout:
        return True, f"timeout + docker rm -f enforced (exit={result.returncode})"
    return (
        False,
        f"sleep probe did not trigger timeout enforcement (timed_out={result.timed_out}, exit={result.returncode})",
    )


def _eval_disk(result: sa_sandbox.SandboxResult) -> tuple[bool, str]:
    if result.timed_out:
        return False, "disk probe timed out before ulimit fsize triggered"
    if result.returncode in (126, 127):
        return (
            False,
            f"disk probe failed to invoke runtime (exit={result.returncode}): {result.stderr.strip()}",
        )
    if result.returncode == 0 or "DISK_LIMIT_BYPASSED" in result.stdout:
        return False, "disk probe wrote 72 MiB without 64 MiB ulimit fsize enforcement"
    return True, f"OS fsize limit enforced (exit={result.returncode})"


def build_calibration_probes(
    ecosystem: str,
    *,
    lockfile_name: str | None = None,
    has_deps: bool = False,
    peer_slugs: Sequence[str] = (),
    probe_timeout: float = 60.0,
    sleep_timeout: float = 5.0,
) -> list[CalibrationProbeSpec]:
    """Build the 5 OS-enforced calibration probes (`smoke`, `mem`, `pids`, `sleep`, `disk`)."""
    if ecosystem not in sa_sandbox.SUPPORTED_ECOSYSTEMS:
        raise PrepareSandboxError(f"unsupported ecosystem {ecosystem!r}")

    smoke_parts = [
        'test "$(id -u)" = "65534"',
        'test "$(id -g)" = "65534"',
        "test -r /src && ls /src >/dev/null",
        "! touch /src/.sa_ro_probe 2>/dev/null",
        'printf "#!/bin/sh\\necho EXEC_BAD\\n" > /tmp/noexec_probe.sh',
        "chmod +x /tmp/noexec_probe.sh",
        "! /tmp/noexec_probe.sh 2>/dev/null",
        'net="$(ls /sys/class/net | tr "\\n" ",")"',
        'test "$net" = "lo,"',
    ]
    if lockfile_name:
        quoted_lock = shlex.quote(f"/src/{lockfile_name}")
        smoke_parts.append(f"test -r {quoted_lock} && head -c 1 {quoted_lock} >/dev/null")
    if has_deps:
        deps_mount = "/cargo-vendor" if ecosystem == "rust-cargo" else "/deps"
        smoke_parts.append(f"test -r {deps_mount} && ls {deps_mount} >/dev/null")
    for slug in sorted(peer_slugs):
        sa_sandbox.validate_safe_identifier(slug, label="peer-repo slug")
        quoted_peer = shlex.quote(f"/peers/{slug}")
        smoke_parts.append(f"test -r {quoted_peer} && ls {quoted_peer} >/dev/null")
    if ecosystem == "rust-cargo":
        smoke_parts.extend(
            [
                "command -v rustc >/dev/null",
                "command -v cargo >/dev/null",
                'printf "#!/bin/sh\\necho WORK_EXEC_OK\\n" > /work-exec/exec_probe.sh',
                "chmod +x /work-exec/exec_probe.sh",
                'test "$(/work-exec/exec_probe.sh)" = "WORK_EXEC_OK"',
            ]
        )
    smoke_parts.append("echo SMOKE_OK")
    smoke_cmd = ["sh", "-c", " && ".join(smoke_parts)]

    if ecosystem == "python-uv":
        mem_cmd = [
            "python3",
            "-c",
            (
                "buf = bytearray(1280 * 1024 * 1024); "
                "buf[::4096] = b'\\x01' * (len(buf) // 4096); "
                "print('MEM_LIMIT_BYPASSED')"
            ),
        ]
    elif ecosystem in ("node-pnpm", "node-npm"):
        mem_cmd = [
            "node",
            "--max-old-space-size=2048",
            "-e",
            (
                "const a = []; "
                "for (let i = 0; i < 80; i++) a.push(Buffer.alloc(16 * 1024 * 1024, 1)); "
                "console.log('MEM_LIMIT_BYPASSED');"
            ),
        ]
    else:  # rust-cargo
        mem_cmd = [
            "sh",
            "-c",
            (
                'printf \'fn main(){let v=vec![1u8;1342177280];'
                'println!("MEM_LIMIT_BYPASSED {}",v[0]);}\\n\' > /work-exec/mem_probe.rs '
                "&& rustc /work-exec/mem_probe.rs -o /work-exec/mem_probe "
                "&& /work-exec/mem_probe"
            ),
        ]

    pids_cmd = [
        "sh",
        "-c",
        'i=0; while [ "$i" -lt 96 ]; do sleep 5 & i=$((i+1)); done; wait; echo PIDS_LIMIT_BYPASSED',
    ]
    sleep_cmd = ["sh", "-c", "sleep 120; echo SLEEP_LIMIT_BYPASSED"]
    disk_cmd = [
        "sh",
        "-c",
        "dd if=/dev/zero of=/tmp/disk_probe.bin bs=1048576 count=72 2>&1 && echo DISK_LIMIT_BYPASSED",
    ]

    return [
        CalibrationProbeSpec("smoke", smoke_cmd, probe_timeout, _eval_smoke),
        CalibrationProbeSpec("mem", mem_cmd, probe_timeout, _eval_mem),
        CalibrationProbeSpec("pids", pids_cmd, probe_timeout, _eval_pids),
        CalibrationProbeSpec("sleep", sleep_cmd, sleep_timeout, _eval_sleep),
        CalibrationProbeSpec("disk", disk_cmd, probe_timeout, _eval_disk),
    ]


def run_calibration_probes(
    *,
    run_dir: Path,
    repo_path: Path,
    ecosystem: str,
    lockfile_name: str | None = None,
    image: str | None = None,
    deps_dir: Path | None = None,
    peer_repos: Mapping[str, Path] | None = None,
    lock_dir: Path | None = None,
    probe_timeout: float = 60.0,
    sleep_timeout: float = 5.0,
    sandbox_runner: Callable[..., sa_sandbox.SandboxResult] = sa_sandbox.run_sandbox,
) -> list[CalibrationProbeOutcome]:
    """Run all 5 OS-enforced calibration probes via `sa_sandbox` and return outcomes."""
    probes = build_calibration_probes(
        ecosystem,
        lockfile_name=lockfile_name,
        has_deps=deps_dir is not None and deps_dir.is_dir(),
        peer_slugs=tuple(sorted((peer_repos or {}).keys())),
        probe_timeout=probe_timeout,
        sleep_timeout=sleep_timeout,
    )
    outcomes: list[CalibrationProbeOutcome] = []
    for probe in probes:
        call_kwargs: dict[str, object] = {
            "run_dir": run_dir,
            "repo_path": repo_path,
            "ecosystem": ecosystem,
            "command": probe.command,
            "agent_id": "calibration",
            "image": image,
            "timeout": probe.timeout,
            "deps_dir": deps_dir,
            "peer_repos": peer_repos,
            "stage_artifacts": False,
        }
        if lock_dir is not None:
            call_kwargs["lock_dir"] = lock_dir
        result = sandbox_runner(**call_kwargs)
        passed, detail = probe.evaluator(result)
        outcomes.append(
            CalibrationProbeOutcome(
                name=probe.name,
                passed=passed,
                returncode=result.returncode,
                timed_out=result.timed_out,
                detail=detail,
                duration_seconds=result.duration_seconds,
            )
        )
    return outcomes


def prepare_audit_sandbox(
    *,
    run_dir: Path,
    repo_path: Path,
    ecosystem: str | None = None,
    image: str | None = None,
    peer_repos: Mapping[str, Path] | None = None,
    aws_profile: str | None = None,
    codeartifact_domain: str | None = None,
    codeartifact_domain_owner: str | None = None,
    codeartifact_repository: str | None = None,
    aws_region: str = "us-east-1",
    wheel_platform: str | None = None,
    python_version: str | None = None,
    lock_dir: Path | None = None,
    skip_deps: bool = False,
    probe_timeout: float = 60.0,
    sleep_timeout: float = 5.0,
    staging_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    sandbox_runner: Callable[..., sa_sandbox.SandboxResult] = sa_sandbox.run_sandbox,
) -> dict[str, object]:
    """Detect ecosystem, stage offline dependencies, run 5 probes, and gate `SANDBOX_READY`."""
    resolved_run = Path(run_dir).expanduser().resolve()
    resolved_repo = Path(repo_path).expanduser().resolve()
    env_dir = resolved_run / "env"
    env_dir.mkdir(parents=True, exist_ok=True)
    ready_file = env_dir / "SANDBOX_READY"
    if ready_file.exists():
        ready_file.unlink()

    detected_ecosystem, lockfile = detect_ecosystem(resolved_repo, explicit=ecosystem)
    chosen_image = image or sa_sandbox.DEFAULT_IMAGES[detected_ecosystem]
    deps_dir = env_dir / "deps"

    resolved_wheel_platform: str | None = None
    resolved_python_version: str | None = None
    if detected_ecosystem == "python-uv":
        if wheel_platform:
            resolved_wheel_platform = wheel_platform
        else:
            arch = detect_target_architecture(chosen_image, runner=staging_runner)
            resolved_wheel_platform = wheel_platform_for_architecture(arch)
        resolved_python_version = (
            python_version
            if python_version
            else detect_target_python_version(chosen_image, runner=staging_runner)
        )

    extra_stage_env: dict[str, str] = {}
    if codeartifact_domain:
        extra_stage_env = fetch_codeartifact_env(
            ecosystem=detected_ecosystem,
            domain=codeartifact_domain,
            repository=codeartifact_repository or "",
            domain_owner=codeartifact_domain_owner,
            aws_profile=aws_profile,
            aws_region=aws_region,
            runner=staging_runner,
        )

    if not skip_deps:
        stage_dependencies(
            ecosystem=detected_ecosystem,
            repo_path=resolved_repo,
            deps_dir=deps_dir,
            python_version=resolved_python_version or DEFAULT_PYTHON_VERSION,
            platform_tag=resolved_wheel_platform or "manylinux2014_x86_64",
            extra_env=extra_stage_env,
            runner=staging_runner,
        )
    else:
        deps_dir.mkdir(parents=True, exist_ok=True)
        _chmod_world_readable(deps_dir)

    outcomes = run_calibration_probes(
        run_dir=resolved_run,
        repo_path=resolved_repo,
        ecosystem=detected_ecosystem,
        lockfile_name=lockfile.name,
        image=chosen_image,
        deps_dir=deps_dir if deps_dir.is_dir() else None,
        peer_repos=peer_repos,
        lock_dir=lock_dir,
        probe_timeout=probe_timeout,
        sleep_timeout=sleep_timeout,
        sandbox_runner=sandbox_runner,
    )

    all_passed = len(outcomes) == len(CALIBRATION_PROBE_NAMES) and all(o.passed for o in outcomes)
    timestamp = dt.datetime.now(dt.timezone.utc).isoformat()

    calibration_payload: dict[str, object] = {
        "calibrated_at": timestamp,
        "ecosystem": detected_ecosystem,
        "lockfile": lockfile.name,
        "image": chosen_image,
        "ready": all_passed,
        "probes": [o.to_dict() for o in outcomes],
    }
    if resolved_wheel_platform:
        calibration_payload["wheel_platform"] = resolved_wheel_platform
    if resolved_python_version:
        calibration_payload["python_version"] = resolved_python_version
    (env_dir / "calibration.json").write_text(
        json.dumps(calibration_payload, indent=2) + "\n",
        encoding="utf-8",
    )

    config_payload: dict[str, object] = {
        "ecosystem": detected_ecosystem,
        "image": chosen_image,
        "repo_path": str(resolved_repo),
        "deps_dir": str(deps_dir),
        "peer_repos": {slug: str(path) for slug, path in sorted((peer_repos or {}).items())},
        "ready": all_passed,
        "calibrated_at": timestamp,
    }
    if resolved_wheel_platform:
        config_payload["wheel_platform"] = resolved_wheel_platform
    if resolved_python_version:
        config_payload["python_version"] = resolved_python_version
    (env_dir / "sandbox-config.json").write_text(
        json.dumps(config_payload, indent=2) + "\n",
        encoding="utf-8",
    )

    if all_passed:
        ready_tmp = env_dir / ".SANDBOX_READY.tmp"
        ready_tmp.write_text(
            json.dumps(
                {
                    "status": "READY",
                    "calibrated_at": timestamp,
                    "ecosystem": detected_ecosystem,
                    "image": chosen_image,
                    "probes": [o.name for o in outcomes],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(ready_tmp, ready_file)

    return calibration_payload


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser (answers `--help` without credentials)."""
    parser = argparse.ArgumentParser(
        prog="prepare_audit_sandbox.py",
        description=(
            "Pre-Phase-1 bootstrapper for offline security-audit sandboxes. Detects "
            "python-uv / rust-cargo / node-pnpm / node-npm, stages dependencies with "
            "zero host install hooks, runs 5 OS-enforced calibration probes, and "
            "writes <run-dir>/env/SANDBOX_READY only when all 5 pass."
        ),
    )
    parser.add_argument(
        "--run-dir",
        type=Path,
        required=True,
        help="Audit run directory where env/deps, env/sandbox-config.json, and env/SANDBOX_READY are written.",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=None,
        help="Target repository root directory (defaults to current working directory).",
    )
    parser.add_argument(
        "--ecosystem",
        choices=ECOSYSTEM_DETECTION_ORDER,
        default=None,
        help="Explicit ecosystem override (auto-detected from lockfile when omitted).",
    )
    parser.add_argument(
        "--image",
        default=None,
        help="Override Docker image for the target ecosystem.",
    )
    parser.add_argument(
        "--peer-repo",
        action="append",
        default=[],
        metavar="SLUG=PATH",
        help="Repeatable read-only sibling repository mount mapped to /peers/<slug>:ro.",
    )
    parser.add_argument(
        "--aws-profile",
        default=None,
        help="Optional AWS CLI profile name for ephemeral CodeArtifact token lookup.",
    )
    parser.add_argument(
        "--codeartifact-domain",
        default=None,
        help="Optional AWS CodeArtifact domain name for staging private packages.",
    )
    parser.add_argument(
        "--codeartifact-domain-owner",
        default=None,
        help="Optional AWS account ID owning the CodeArtifact domain.",
    )
    parser.add_argument(
        "--codeartifact-repository",
        default=None,
        help="Optional AWS CodeArtifact repository name.",
    )
    parser.add_argument(
        "--aws-region",
        default="us-east-1",
        help="AWS region for optional CodeArtifact lookup (default: us-east-1).",
    )
    parser.add_argument(
        "--wheel-platform",
        default=None,
        help=(
            "Override manylinux wheel platform tag for python-uv staging "
            "(auto-detected from container architecture or host machine when omitted)."
        ),
    )
    parser.add_argument(
        "--python-version",
        default=None,
        help=(
            "Override target CPython major.minor ABI version for python-uv wheel staging "
            "(auto-detected from --image tag/env when omitted)."
        ),
    )
    parser.add_argument(
        "--lock-dir",
        type=Path,
        default=None,
        help=(
            "Override host-wide 6-slot lock directory passed to sa_sandbox "
            f"(defaults to ${sa_sandbox.LOCK_DIR_ENV_VAR} or per-UID system temp dir)."
        ),
    )
    parser.add_argument(
        "--skip-deps",
        action="store_true",
        help="Skip host dependency staging and run calibration probes directly.",
    )
    parser.add_argument(
        "--probe-timeout",
        type=float,
        default=60.0,
        help="Timeout in seconds for smoke/mem/pids/disk calibration probes (default: 60).",
    )
    parser.add_argument(
        "--sleep-probe-timeout",
        type=float,
        default=5.0,
        help="Timeout in seconds for the sleep timeout-enforcement probe (default: 5).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the calibration report JSON to stdout.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    repo_path = args.repo if args.repo is not None else Path.cwd()

    try:
        peers = sa_sandbox.parse_peer_repos(args.peer_repo)
        report = prepare_audit_sandbox(
            run_dir=args.run_dir,
            repo_path=repo_path,
            ecosystem=args.ecosystem,
            image=args.image,
            peer_repos=peers,
            aws_profile=args.aws_profile,
            codeartifact_domain=args.codeartifact_domain,
            codeartifact_domain_owner=args.codeartifact_domain_owner,
            codeartifact_repository=args.codeartifact_repository,
            aws_region=args.aws_region,
            wheel_platform=args.wheel_platform,
            python_version=args.python_version,
            lock_dir=args.lock_dir,
            skip_deps=args.skip_deps,
            probe_timeout=args.probe_timeout,
            sleep_timeout=args.sleep_probe_timeout,
        )
    except (PrepareSandboxError, sa_sandbox.SandboxError) as exc:
        sys.stderr.write(f"prepare_audit_sandbox error: {exc}\n")
        return 2

    if args.json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        status = "READY" if report["ready"] else "FAILED"
        sys.stdout.write(
            f"sandbox calibration {status}: ecosystem={report['ecosystem']} image={report['image']}\n"
        )
        for probe in report["probes"]:  # type: ignore[union-attr]
            mark = "PASS" if probe["passed"] else "FAIL"
            sys.stdout.write(f"  [{mark}] {probe['name']}: {probe['detail']}\n")

    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
