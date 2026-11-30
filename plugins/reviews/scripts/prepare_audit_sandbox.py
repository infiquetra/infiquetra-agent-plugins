#!/usr/bin/env python3
"""Pre-Phase-1 bootstrapper and OS-limit calibrator for offline security-audit sandboxes.

Detects the repository ecosystem from its lockfile (`uv.lock`, `Cargo.lock`,
`pnpm-lock.yaml`, `package-lock.json`) at the root or, failing that, in bounded
subdirectories (multi-package repos such as `app/` + `infra/`), stages offline dependencies with zero
host package build/install hook execution, runs 10 OS-enforced calibration probes
inside `sa_sandbox.py` (`smoke`, `mem`, `pids`, `sleep`, `disk`, `disk_quota`,
`cpu`, `deps_ro`, `env`, `output`), and writes `<run-dir>/env/SANDBOX_READY` ONLY when
every probe passes.

Standard library only. Requires no credentials to answer `--help`.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import urllib.parse
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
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
    "disk_quota",
    "cpu",
    "deps_ro",
    "env",
    "output",
)

#: Bytes the `output` probe writes to stdout (6 MiB), well above the 1 MiB host cap.
OUTPUT_FLOOD_BYTES: int = 96 * 65536

#: Benign host-side canary set in the parent environment during the `env` probe;
#: it must never appear inside the container.
HOST_ENV_CANARY_NAME: str = "SA_HOST_ENV_CANARY"
HOST_ENV_CANARY_VALUE: str = "host-canary-do-not-leak"

#: Values the `env` probe requires verbatim inside the container.
REQUIRED_CONTAINER_ENV: dict[str, str] = {
    "HOME": "/tmp",
    "TMPDIR": "/tmp",
    "NO_PROXY": "*",
    "HTTP_PROXY": "",
    "HTTPS_PROXY": "",
    "AWS_EC2_METADATA_DISABLED": "true",
}

WHEEL_PLATFORM_BY_ARCH: dict[str, str] = {
    "x86_64": "manylinux2014_x86_64",
    "amd64": "manylinux2014_x86_64",
    "aarch64": "manylinux2014_aarch64",
    "arm64": "manylinux2014_aarch64",
}

DEFAULT_PYTHON_VERSION: str = "3.13"

# Container start right after staging tens of thousands of dependency files can take
# well over a minute while the host filesystem flushes; the OS limits under test are
# enforced inside the container, so a longer start budget does not weaken them.
DEFAULT_PROBE_TIMEOUT: float = 120.0

# Directories never searched for nested lockfiles (vendored, build, cache, VCS).
LOCKFILE_DISCOVERY_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "target",
        "dist",
        "build",
        ".next",
        ".nuxt",
        ".turbo",
        ".cache",
        "vendor",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".saga",
    }
)

# Package directory names are joined into NODE_PATH (`:`-separated) and shell probes,
# so nested discovery only accepts conservative path components.
SAFE_PACKAGE_DIR_COMPONENT_RE = re.compile(r"^[A-Za-z0-9._@+-]+$")

# Top-level names inside deps_dir used by staging itself; nested packages may not use them.
RESERVED_DEPS_DIR_NAMES: frozenset[str] = frozenset(
    {"stage", "npm-cache", "pnpm-store", "node_modules", "site-packages", "wheels"}
)

NODE_DEPENDENCY_FIELDS: tuple[str, ...] = (
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "peerDependencies",
)

_PNPM_FILE_REF_RE = re.compile(r"file:([^\s'\"(),}\]]+)")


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

    Root-level lockfiles win. When the root has none, bounded subdirectories are
    searched (see `discover_lockfiles`) and the first nested lockfile is returned.
    Fails closed with a clear diagnostic when the expected lockfile is missing
    or unreadable.
    """
    ecosystem, lockfiles = discover_lockfiles(repo_path, explicit=explicit)
    return ecosystem, lockfiles[0]


def _safe_dir_component(name: str) -> bool:
    return bool(SAFE_PACKAGE_DIR_COMPONENT_RE.fullmatch(name)) and name not in (".", "..")


def _scan_nested_lockfiles(resolved_repo: Path, *, max_depth: int) -> list[Path]:
    """Find supported lockfiles at depth 1..`max_depth` without following symlinks."""
    lock_names = set(LOCKFILE_BY_ECOSYSTEM.values())
    found: list[Path] = []
    frontier: list[Path] = [resolved_repo]
    for _depth in range(1, max_depth + 1):
        next_frontier: list[Path] = []
        for directory in frontier:
            try:
                entries = sorted(os.scandir(directory), key=lambda e: e.name)
            except OSError:
                continue
            for entry in entries:
                if entry.name in LOCKFILE_DISCOVERY_SKIP_DIRS:
                    continue
                if not _safe_dir_component(entry.name):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                subdir = Path(entry.path)
                next_frontier.append(subdir)
                for lock_name in sorted(lock_names):
                    candidate = subdir / lock_name
                    try:
                        if candidate.is_symlink() or not candidate.is_file():
                            continue
                    except OSError:
                        continue
                    found.append(candidate)
        frontier = next_frontier
    return sorted(found, key=lambda p: p.relative_to(resolved_repo).as_posix())


def discover_lockfiles(
    repo_path: Path,
    *,
    explicit: str | None = None,
    max_depth: int = 2,
) -> tuple[str, list[Path]]:
    """Discover the target ecosystem and every lockfile that belongs to it.

    Root-level lockfiles keep priority and return a single-element list. Without a
    root lockfile, subdirectories at depth 1..`max_depth` are searched (skipping
    vendored/build/cache directories and never following symlinks). The first
    ecosystem in `ECOSYSTEM_DETECTION_ORDER` (or `explicit`) with any nested match
    wins, and ALL of its lockfiles are returned sorted by repo-relative POSIX path.
    """
    resolved_repo = Path(repo_path).expanduser().resolve()
    if not resolved_repo.is_dir():
        raise PrepareSandboxError(f"target repository is not an existing directory: {resolved_repo}")

    if explicit is not None and explicit not in LOCKFILE_BY_ECOSYSTEM:
        raise PrepareSandboxError(
            f"unsupported ecosystem {explicit!r}; expected one of "
            f"{', '.join(ECOSYSTEM_DETECTION_ORDER)}"
        )
    candidates = (explicit,) if explicit is not None else ECOSYSTEM_DETECTION_ORDER

    for ecosystem in candidates:
        lockfile = resolved_repo / LOCKFILE_BY_ECOSYSTEM[ecosystem]
        if lockfile.exists():
            _verify_readable_lockfile(lockfile, ecosystem)
            return ecosystem, [lockfile]

    nested = _scan_nested_lockfiles(resolved_repo, max_depth=max_depth)
    for ecosystem in candidates:
        lock_name = LOCKFILE_BY_ECOSYSTEM[ecosystem]
        matches = [p for p in nested if p.name == lock_name]
        if matches:
            for match in matches:
                _verify_readable_lockfile(match, ecosystem)
            return ecosystem, matches

    if explicit is not None:
        _verify_readable_lockfile(resolved_repo / LOCKFILE_BY_ECOSYSTEM[explicit], explicit)
    expected = ", ".join(LOCKFILE_BY_ECOSYSTEM[e] for e in ECOSYSTEM_DETECTION_ORDER)
    raise PrepareSandboxError(
        f"no supported lockfile found in {resolved_repo} or its subdirectories "
        f"(depth <= {max_depth}); expected one of: {expected}"
    )


def lockfile_relpath(repo_path: Path, lockfile: Path) -> str:
    """Return the repo-relative POSIX path of `lockfile` (e.g. `app/package-lock.json`)."""
    resolved_repo = Path(repo_path).expanduser().resolve()
    return Path(lockfile).relative_to(resolved_repo).as_posix()


def package_reldir(repo_path: Path, lockfile: Path) -> str:
    """Return the repo-relative POSIX directory holding `lockfile` (`.` for the root)."""
    rel_parent = Path(lockfile_relpath(repo_path, lockfile)).parent.as_posix()
    return rel_parent or "."


NODE_MIRROR_COMMAND_TEMPLATE: str = (
    "mkdir -p /tmp/<pkg>/node_modules && cp -as /deps/<pkg>/node_modules/. /tmp/<pkg>/node_modules/"
)


def build_node_writable_modules_hint(
    package_rels: Sequence[str],
) -> tuple[list[str], dict[str, object]]:
    """Return (`node_module_paths`, `node_writable_modules_hint`) for a node run.

    Vite and Vitest write `<config>.timestamp-*.mjs` beside `vite.config.*` and
    create `node_modules/.vite-temp`, so they fail with `EROFS` against the
    read-only `/src` and `/deps`. Verified in the sandbox: mirroring the staged
    `node_modules` into `/tmp` as a symlink tree (`cp -as`), copying the package
    source beside it, and running from the `/tmp` copy works on the first attempt
    while `/deps` stays read-only. A mirror alone, run from `/src`, still fails,
    which is why the hint carries both commands. `sa_sandbox.py` is unchanged.

    The `/tmp` layout repeats the `/deps` layout: the root package mirrors to
    `/tmp/node_modules`, and a nested package `apps/web` to `/tmp/apps/web/node_modules`.
    """
    ordered = sorted(set(package_rels), key=lambda rel: (rel != ".", rel))
    module_paths: list[str] = []
    packages: list[dict[str, str]] = []
    for rel in ordered:
        suffix = "" if rel == "." else "/" + rel
        deps_modules = f"/deps{suffix}/node_modules"
        mirror_dir = f"/tmp{suffix}" if suffix else "/tmp"
        source_dir = f"/src{suffix}"
        tar_excludes = (
            "--exclude=./node_modules --exclude=./.git"
            if rel == "."
            else "--exclude=./node_modules"
        )
        module_paths.append(deps_modules)
        packages.append(
            {
                "package": rel,
                "deps_node_modules": deps_modules,
                "mirror_dir": mirror_dir,
                "mirror_command": (
                    f"mkdir -p {shlex.quote(mirror_dir + '/node_modules')} && cp -as "
                    f"{shlex.quote(deps_modules + '/.')} {shlex.quote(mirror_dir + '/node_modules/')}"
                ),
                "copy_source_command": (
                    f"(cd {shlex.quote(source_dir)} && tar -cf - {tar_excludes} .)"
                    f" | tar -xf - -C {shlex.quote(mirror_dir)}"
                ),
                "run_from": mirror_dir,
            }
        )
    hint: dict[str, object] = {
        "reason": (
            "Vite/Vitest write <config>.timestamp-*.mjs beside vite.config.* and "
            "node_modules/.vite-temp; /src and /deps are read-only, so run them from a "
            "/tmp copy of the package whose node_modules is a symlink mirror of /deps."
        ),
        "command_template": NODE_MIRROR_COMMAND_TEMPLATE,
        "writable_root": "/tmp",
        "tmp_quota_mib": sa_sandbox.WRITABLE_QUOTAS_MIB["tmp_mib"],
        "example": (
            "<mirror_command> && <copy_source_command> && cd <run_from> && "
            "./node_modules/.bin/vitest run <test-file>"
        ),
        "notes": (
            "The mirror is symlinks, so it costs little of the /tmp quota; the source copy "
            "costs its full size. For a large package copy only the config files, src/, and "
            "the files the test imports. /tmp is noexec, but node and the symlinked "
            ".bin tools run from /deps."
        ),
        "packages": packages,
    }
    return module_paths, hint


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


def resolve_local_image_id(
    image: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str | None:
    """Return the local image ID (`sha256:...`) for `image`, or None when it cannot be read.

    Read-only: `docker image inspect` never pulls. With `--pull=never` the sandbox
    runs only this locally cached image, so recording its ID pins what was calibrated.
    """
    try:
        completed = runner(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0 or not isinstance(completed.stdout, str):
        return None
    image_id = completed.stdout.strip()
    return image_id if re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) else None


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
    stage_dir: Path | None = None,
) -> list[list[str]]:
    """Build zero-host-hook offline dependency staging commands for `ecosystem`.

    `stage_dir` overrides the node staging directory (default `<deps_dir>/stage`),
    which nested multi-package staging uses to isolate each package.
    """
    resolved_repo = Path(repo_path).expanduser().resolve()
    resolved_deps = Path(deps_dir).expanduser().resolve()
    node_stage_dir = (
        Path(stage_dir).expanduser().resolve() if stage_dir is not None else resolved_deps / "stage"
    )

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
        return [
            [
                "pnpm",
                "--dir",
                str(node_stage_dir),
                "fetch",
                "--frozen-lockfile",
                "--ignore-scripts",
                "--store-dir",
                str(store_dir),
            ],
            [
                "pnpm",
                "--dir",
                str(node_stage_dir),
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
        return [
            [
                "npm",
                "ci",
                "--ignore-scripts",
                "--prefix",
                str(node_stage_dir),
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


def _ensure_mode(path: str, *, is_dir: bool) -> None:
    """chmod `path` only when world read (and, where needed, execute) bits are missing."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return
    mode = stat.S_IMODE(st.st_mode)
    if is_dir:
        desired = mode | 0o555
    else:
        desired = mode | 0o444
        if mode & 0o100:
            desired |= 0o111
    if desired != mode:
        os.chmod(path, desired)


def _chmod_world_readable(root: Path) -> None:
    """Ensure staged read-only dependency trees are usable by container UID 65534.

    Directories become world-readable and traversable; files become world-readable,
    and files the owner can execute (for example `node_modules/.bin` targets) also
    become world-executable. Each path is checked once and chmod is called only when
    bits are missing, because a fresh `npm ci` tree already satisfies this and forced
    metadata writes on tens of thousands of inodes stall the host filesystem.
    """
    if not root.exists() or root.is_symlink():
        return
    _ensure_mode(str(root), is_dir=True)
    for current, dirs, files in os.walk(root):
        for dirname in dirs:
            _ensure_mode(os.path.join(current, dirname), is_dir=True)
        for filename in files:
            _ensure_mode(os.path.join(current, filename), is_dir=False)


def _strip_file_scheme(spec: str) -> str | None:
    if not spec.startswith("file:"):
        return None
    value = spec[len("file:") :]
    if value.startswith("//"):
        value = value[2:]
    return value


def _collect_file_specs(value: object, out: list[str]) -> None:
    """Recursively collect `file:` specifier strings from a package.json-style mapping."""
    if isinstance(value, str):
        stripped = _strip_file_scheme(value)
        if stripped is not None:
            out.append(stripped)
    elif isinstance(value, Mapping):
        for nested in value.values():
            _collect_file_specs(nested, out)


def _load_json_mapping(path: Path) -> Mapping[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PrepareSandboxError(f"cannot parse {path}: {exc}") from exc
    if not isinstance(data, Mapping):
        raise PrepareSandboxError(f"{path} must contain a JSON object")
    return data


def collect_local_file_references(
    package_dir: Path,
    *,
    ecosystem: str,
) -> list[tuple[Path, str]]:
    """List local `file:` dependency references for one node package.

    Returns `(base_dir, raw_relative_path)` pairs: each raw path is interpreted
    relative to `base_dir`. Sources are package.json dependency fields and
    `overrides`, plus the lockfile (`package-lock.json` resolved/link entries and
    workspace specifiers, or `file:` tokens in `pnpm-lock.yaml`).
    """
    refs: list[tuple[Path, str]] = []

    def _add_specs(base: Path, manifest: Mapping[str, object]) -> None:
        specs: list[str] = []
        for field in NODE_DEPENDENCY_FIELDS:
            _collect_file_specs(manifest.get(field), specs)
        _collect_file_specs(manifest.get("overrides"), specs)
        refs.extend((base, spec) for spec in specs)

    pkg_json = package_dir / "package.json"
    if pkg_json.is_file():
        _add_specs(package_dir, _load_json_mapping(pkg_json))

    lockfile = package_dir / LOCKFILE_BY_ECOSYSTEM[ecosystem]
    if ecosystem == "node-npm" and lockfile.is_file():
        lock = _load_json_mapping(lockfile)
        packages = lock.get("packages")
        if isinstance(packages, Mapping):
            for key, entry in packages.items():
                if not isinstance(entry, Mapping):
                    continue
                resolved = entry.get("resolved")
                if isinstance(resolved, str):
                    stripped = _strip_file_scheme(resolved)
                    if stripped is not None:
                        refs.append((package_dir, stripped))
                    elif entry.get("link") is True:
                        refs.append((package_dir, resolved))
                if not isinstance(key, str) or "node_modules" in key.split("/"):
                    continue
                if key:
                    refs.append((package_dir, key))
                _add_specs(package_dir / key if key else package_dir, entry)

        def _walk_v1(deps: object) -> None:
            if not isinstance(deps, Mapping):
                return
            for entry in deps.values():
                if not isinstance(entry, Mapping):
                    continue
                for field in ("version", "resolved"):
                    raw = entry.get(field)
                    if isinstance(raw, str):
                        stripped = _strip_file_scheme(raw)
                        if stripped is not None:
                            refs.append((package_dir, stripped))
                _walk_v1(entry.get("dependencies"))

        _walk_v1(lock.get("dependencies"))
    elif ecosystem == "node-pnpm" and lockfile.is_file():
        text = lockfile.read_text(encoding="utf-8")
        for match in _PNPM_FILE_REF_RE.finditer(text):
            raw = match.group(1).rstrip(":")
            if raw:
                refs.append((package_dir, raw))

    deduped: list[tuple[Path, str]] = []
    seen: set[tuple[str, str]] = set()
    for base, raw in refs:
        marker = (str(base), raw)
        if marker not in seen:
            seen.add(marker)
            deduped.append((base, raw))
    return deduped


def _validate_local_reference(
    resolved_repo: Path,
    package_dir: Path,
    base_dir: Path,
    raw: str,
) -> tuple[Path, Path]:
    """Validate one `file:` reference and return `(source_path, repo_relative_path)`.

    The lexical path and the symlink-resolved path must both stay inside
    `resolved_repo`; the reference may not be the repo root or an ancestor of the
    package directory.
    """
    if not raw or "\x00" in raw:
        raise PrepareSandboxError(f"refused empty or invalid local file reference {raw!r}")
    raw_path = Path(raw)
    lexical = Path(os.path.normpath(raw_path if raw_path.is_absolute() else base_dir / raw_path))
    if lexical != resolved_repo and not lexical.is_relative_to(resolved_repo):
        raise PrepareSandboxError(
            f"refused local file reference {raw!r} from {package_dir}: escapes repository "
            f"{resolved_repo}"
        )
    try:
        real = lexical.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise PrepareSandboxError(
            f"local file reference {raw!r} from {package_dir} does not exist: {exc}"
        ) from exc
    if real != resolved_repo and not real.is_relative_to(resolved_repo):
        raise PrepareSandboxError(
            f"refused local file reference {raw!r} from {package_dir}: symlink resolves outside "
            f"repository {resolved_repo}"
        )
    if lexical == resolved_repo or package_dir.is_relative_to(lexical) or real == resolved_repo:
        raise PrepareSandboxError(
            f"refused local file reference {raw!r} from {package_dir}: points at the repository "
            "root or an ancestor of the package"
        )
    return real, lexical.relative_to(resolved_repo)


def _copy_local_tree(resolved_repo: Path, source: Path, dest: Path) -> None:
    """Copy a local directory dependency without executing code or following escapes."""
    dest.mkdir(parents=True, exist_ok=True)
    for current, dirs, files in os.walk(source):
        current_path = Path(current)
        rel = current_path.relative_to(source)
        dirs[:] = sorted(d for d in dirs if d not in ("node_modules", ".git"))
        for dirname in list(dirs):
            if (current_path / dirname).is_symlink():
                raise PrepareSandboxError(
                    f"refused symlinked directory {current_path / dirname} inside local file "
                    "dependency"
                )
            (dest / rel / dirname).mkdir(parents=True, exist_ok=True)
        for filename in sorted(files):
            src_file = current_path / filename
            real = src_file.resolve()
            if real != resolved_repo and not real.is_relative_to(resolved_repo):
                raise PrepareSandboxError(
                    f"refused symlink {src_file} inside local file dependency: resolves outside "
                    f"repository {resolved_repo}"
                )
            if not real.is_file():
                continue
            shutil.copyfile(real, dest / rel / filename)


def copy_local_file_dependencies(
    *,
    repo_path: Path,
    package_dir: Path,
    stage_base: Path,
    ecosystem: str,
) -> list[str]:
    """Copy validated local `file:` dependencies of one package into `stage_base`.

    `stage_base` mirrors the repository layout: a reference to `<repo>/app/vendor/x.tgz`
    lands at `<stage_base>/app/vendor/x.tgz`, so relative specifiers keep working
    from the staged package directory. Returns the repo-relative POSIX paths copied.
    """
    resolved_repo = Path(repo_path).expanduser().resolve()
    resolved_pkg = Path(package_dir).expanduser().resolve()
    resolved_stage = Path(stage_base).expanduser().resolve()
    copied: list[str] = []
    for base_dir, raw in collect_local_file_references(resolved_pkg, ecosystem=ecosystem):
        source, rel = _validate_local_reference(resolved_repo, resolved_pkg, base_dir, raw)
        dest = resolved_stage / rel
        if source.is_dir():
            _copy_local_tree(resolved_repo, source, dest)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        rel_posix = rel.as_posix()
        if rel_posix not in copied:
            copied.append(rel_posix)
    return copied


def _stage_node_package(
    *,
    ecosystem: str,
    repo_path: Path,
    lockfile: Path,
    deps_dir: Path,
    proc_env: Mapping[str, str],
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> Path:
    """Stage one node package in isolation and return its final node_modules location."""
    rel_dir = package_reldir(repo_path, lockfile)
    package_dir = lockfile.parent
    stage_base = deps_dir / "stage"
    if rel_dir == ".":
        stage_dir = stage_base
        dest_modules = deps_dir / "node_modules"
    else:
        parts = Path(rel_dir).parts
        if parts[0] in RESERVED_DEPS_DIR_NAMES or not all(_safe_dir_component(p) for p in parts):
            raise PrepareSandboxError(
                f"nested package directory {rel_dir!r} collides with a reserved staging name "
                "or contains unsafe characters"
            )
        stage_dir = stage_base / rel_dir
        dest_modules = deps_dir / rel_dir / "node_modules"
    stage_dir.mkdir(parents=True, exist_ok=True)

    pkg_json = package_dir / "package.json"
    if not pkg_json.is_file():
        raise PrepareSandboxError(f"missing package.json in {package_dir}")
    shutil.copy2(pkg_json, stage_dir / "package.json")
    shutil.copy2(lockfile, stage_dir / lockfile.name)
    copy_local_file_dependencies(
        repo_path=repo_path,
        package_dir=package_dir,
        stage_base=stage_base,
        ecosystem=ecosystem,
    )

    commands = build_staging_commands(ecosystem, repo_path, deps_dir, stage_dir=stage_dir)
    for cmd in commands:
        res = runner(
            cmd,
            cwd=stage_dir,
            env=dict(proc_env),
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
        if res.returncode != 0:
            raise PrepareSandboxError(
                f"node staging command {' '.join(cmd[:2])} failed for package {rel_dir!r} "
                f"(exit {res.returncode}): {res.stderr.strip()}"
            )
    staged_modules = stage_dir / "node_modules"
    if staged_modules.is_dir():
        if dest_modules.exists():
            shutil.rmtree(dest_modules)
        dest_modules.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staged_modules), str(dest_modules))
    return dest_modules


def stage_dependencies(
    *,
    ecosystem: str,
    repo_path: Path,
    deps_dir: Path,
    python_version: str = DEFAULT_PYTHON_VERSION,
    platform_tag: str = "manylinux2014_x86_64",
    extra_env: Mapping[str, str] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    lockfiles: Sequence[Path] | None = None,
) -> Path:
    """Stage offline dependencies into `deps_dir` without running host install hooks.

    `lockfiles` (from `discover_lockfiles`) defaults to the root lockfile. A root
    node package stages into `<deps_dir>/node_modules`; nested node packages stage
    separately into `<deps_dir>/<rel_dir>/node_modules`. python-uv and rust-cargo
    support exactly one (root or nested) lockfile.
    """
    if ecosystem not in LOCKFILE_BY_ECOSYSTEM:
        raise PrepareSandboxError(f"unsupported ecosystem {ecosystem!r}")
    resolved_repo = Path(repo_path).expanduser().resolve()
    resolved_deps = Path(deps_dir).expanduser().resolve()
    resolved_deps.mkdir(parents=True, exist_ok=True)

    if lockfiles is None:
        resolved_locks = [resolved_repo / LOCKFILE_BY_ECOSYSTEM[ecosystem]]
    else:
        resolved_locks = [Path(lf).expanduser().resolve() for lf in lockfiles]
    if not resolved_locks:
        raise PrepareSandboxError("no lockfiles supplied for dependency staging")
    for lf in resolved_locks:
        if not lf.is_relative_to(resolved_repo):
            raise PrepareSandboxError(f"lockfile {lf} is outside repository {resolved_repo}")

    proc_env = dict(os.environ)
    if extra_env:
        proc_env.update(extra_env)

    if ecosystem in ("python-uv", "rust-cargo"):
        if len(resolved_locks) != 1:
            rels = ", ".join(lockfile_relpath(resolved_repo, lf) for lf in resolved_locks)
            raise PrepareSandboxError(
                f"{ecosystem} staging supports exactly one lockfile; found {rels}"
            )
        # A nested single package stages from its own directory.
        resolved_repo = resolved_locks[0].parent

    commands = build_staging_commands(
        ecosystem,
        resolved_repo,
        resolved_deps,
        python_version=python_version,
        platform_tag=platform_tag,
    )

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
        for lf in sorted(resolved_locks, key=lambda p: lockfile_relpath(resolved_repo, p)):
            _stage_node_package(
                ecosystem=ecosystem,
                repo_path=resolved_repo,
                lockfile=lf,
                deps_dir=resolved_deps,
                proc_env=proc_env,
                runner=runner,
            )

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


def _ordered_lockfile_names(primary: str | None, others: Sequence[str]) -> list[str]:
    """Merge and validate repo-relative lockfile paths, primary first, without duplicates."""
    ordered: list[str] = []
    for name in ([primary] if primary else []) + list(others):
        posix = Path(name).as_posix()
        if Path(posix).is_absolute() or ".." in Path(posix).parts:
            raise PrepareSandboxError(f"lockfile path {name!r} must be repo-relative")
        if posix not in ordered:
            ordered.append(posix)
    return ordered


def _eval_marker(
    name: str, ok_marker: str
) -> Callable[[sa_sandbox.SandboxResult], tuple[bool, str]]:
    """Evaluator for probes that print `ok_marker` and exit 0 only when the limit held."""

    def _evaluate(result: sa_sandbox.SandboxResult) -> tuple[bool, str]:
        if result.timed_out:
            return False, f"{name} probe timed out"
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        last = lines[-1] if lines else ""
        if result.returncode != 0 or not last.startswith(ok_marker):
            return (
                False,
                f"{name} probe failed (exit={result.returncode}): "
                f"{last or result.stderr.strip()}",
            )
        return True, last

    return _evaluate


def _eval_output(result: sa_sandbox.SandboxResult) -> tuple[bool, str]:
    captured = len(result.stdout)
    if (
        result.output_limit_exceeded
        and result.returncode == sa_sandbox.EXIT_OUTPUT_LIMIT
        and not result.timed_out
        and captured <= sa_sandbox.MAX_OUTPUT_BYTES
        and len(result.stderr) <= sa_sandbox.MAX_OUTPUT_BYTES
        and "OUTPUT_LIMIT_BYPASSED" not in result.stdout
    ):
        return True, (
            f"output cap enforced: {OUTPUT_FLOOD_BYTES}-byte flood stopped at {captured} captured "
            f"bytes (cap {sa_sandbox.MAX_OUTPUT_BYTES}), exit={result.returncode}"
        )
    return False, (
        "output flood was not capped "
        f"(output_limit_exceeded={result.output_limit_exceeded}, exit={result.returncode}, "
        f"timed_out={result.timed_out}, captured_stdout={captured})"
    )


def _make_env_evaluator(
    expected_assignments: Sequence[str],
) -> Callable[[sa_sandbox.SandboxResult], tuple[bool, str]]:
    """Evaluator requiring the container env to equal the allowlist exactly, canary absent."""
    expected = dict(item.split("=", 1) for item in expected_assignments)

    def _evaluate(result: sa_sandbox.SandboxResult) -> tuple[bool, str]:
        if result.timed_out:
            return False, "env probe timed out"
        if result.returncode != 0:
            return False, f"env probe failed (exit={result.returncode}): {result.stderr.strip()}"
        combined = f"{result.stdout}\n{result.stderr}"
        if HOST_ENV_CANARY_VALUE in combined or HOST_ENV_CANARY_NAME in combined:
            return False, f"host canary {HOST_ENV_CANARY_NAME} leaked into the container"
        seen: dict[str, str] = {}
        for line in result.stdout.splitlines():
            if not line:
                continue
            if "=" not in line:
                return False, "env probe printed a line that is not NAME=value"
            key, value = line.split("=", 1)
            seen[key] = value
        extra = sorted(set(seen) - set(expected))
        missing = sorted(set(expected) - set(seen))
        changed = sorted(k for k in set(seen) & set(expected) if seen[k] != expected[k])
        if extra or missing or changed:
            return (
                False,
                f"container env differs from allowlist (extra={extra}, missing={missing}, "
                f"changed={changed})",
            )
        for key, value in REQUIRED_CONTAINER_ENV.items():
            if seen.get(key) != value:
                return False, f"container env {key} is not the required safe value"
        for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
            if not seen.get(key, "").startswith("example-inert"):
                return False, f"container env {key} is not an inert dummy value"
        return True, f"env equals the {len(seen)}-variable allowlist; host canary absent"

    return _evaluate


def build_calibration_probes(
    ecosystem: str,
    *,
    lockfile_name: str | None = None,
    lockfile_names: Sequence[str] = (),
    has_deps: bool = False,
    peer_slugs: Sequence[str] = (),
    probe_timeout: float = DEFAULT_PROBE_TIMEOUT,
    sleep_timeout: float = 5.0,
    expected_env: Sequence[str] | None = None,
) -> list[CalibrationProbeSpec]:
    """Build the 10 OS-enforced calibration probes (see `CALIBRATION_PROBE_NAMES`).

    `disk_quota` proves the 16 MiB `/out` tmpfs fills (ENOSPC) across files that are
    each below the 64 MiB fsize limit, and that `/out` is noexec and `/tmp` is a
    128 MiB tmpfs. `cpu` proves the cgroup CPU quota is at most one CPU and that
    two busy workers are throttled. `deps_ro` proves `/`, `/src`, and the deps mount
    are read-only and `/out` is noexec. `env` proves the container environment is
    exactly `expected_env` (default: `build_container_env(ecosystem, has_deps=...)`).
    `output` floods 6 MiB to stdout and proves the host stops reading at
    `MAX_OUTPUT_BYTES`, kills the container, and returns exit 138.

    `lockfile_name` and `lockfile_names` are repo-relative POSIX paths (for example
    `package-lock.json` or `app/package-lock.json`); the smoke probe verifies each
    one is readable at `/src/<path>`.
    """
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
    for rel_lock in _ordered_lockfile_names(lockfile_name, lockfile_names):
        quoted_lock = shlex.quote(f"/src/{rel_lock}")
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

    disk_quota_cmd = [
        "sh",
        "-c",
        "\n".join(
            [
                "o=$(awk '$2==\"/out\"{print $3\" \"$4}' /proc/mounts | tail -n 1)",
                "t=$(awk '$2==\"/tmp\"{print $3\" \"$4}' /proc/mounts | tail -n 1)",
                'case "$o" in tmpfs\\ *) ;; *) echo "DISK_QUOTA_PROBE_FAILED out-not-tmpfs:$o"; exit 3;; esac',
                'case "$t" in tmpfs\\ *) ;; *) echo "DISK_QUOTA_PROBE_FAILED tmp-not-tmpfs:$t"; exit 3;; esac',
                'oo=",${o#* },"; to=",${t#* },"',
                'case "$oo" in *,noexec,*) ;; *) echo "DISK_QUOTA_PROBE_FAILED out-not-noexec"; exit 3;; esac',
                'case "$oo" in *,size=16384k,*) ;; *) echo "DISK_QUOTA_PROBE_FAILED out-size:$oo"; exit 3;; esac',
                'case "$to" in *,size=131072k,*) ;; *) echo "DISK_QUOTA_PROBE_FAILED tmp-size:$to"; exit 3;; esac',
                'hit=""',
                "for i in 1 2 3; do",
                "  if ! dd if=/dev/zero of=/out/sa_quota_$i.bin bs=1048576 count=8 2>/tmp/sa_quota.err; then",
                '    grep -q "No space left" /tmp/sa_quota.err && hit=$i',
                "    break",
                "  fi",
                "done",
                "rm -f /out/sa_quota_*.bin /tmp/sa_quota.err",
                'if [ -n "$hit" ]; then echo "DISK_QUOTA_ENFORCED enospc_on_8MiB_file=$hit of 3 (out=16MiB, tmp=128MiB, out noexec)"; exit 0; fi',
                "echo DISK_QUOTA_BYPASSED",
                "exit 1",
            ]
        ),
    ]
    cpu_cmd = [
        "sh",
        "-c",
        "\n".join(
            [
                "if [ -r /sys/fs/cgroup/cpu.max ]; then",
                "  read q p < /sys/fs/cgroup/cpu.max; sf=/sys/fs/cgroup/cpu.stat",
                "elif [ -r /sys/fs/cgroup/cpu/cpu.cfs_quota_us ]; then",
                "  q=$(cat /sys/fs/cgroup/cpu/cpu.cfs_quota_us); p=$(cat /sys/fs/cgroup/cpu/cpu.cfs_period_us)",
                "  sf=/sys/fs/cgroup/cpu/cpu.stat",
                'else echo "CPU_PROBE_FAILED no cgroup cpu quota files"; exit 3; fi',
                'case "$q" in max|-1|"") echo "CPU_QUOTA_UNLIMITED quota=$q"; exit 1;; esac',
                'if [ "$q" -gt "$p" ]; then echo "CPU_QUOTA_ABOVE_ONE quota=$q period=$p"; exit 1; fi',
                "b=$(awk '$1==\"nr_throttled\"{print $2}' \"$sf\")",
                "timeout 1 sh -c 'while :; do :; done' &",
                "timeout 1 sh -c 'while :; do :; done' &",
                "wait",
                "a=$(awk '$1==\"nr_throttled\"{print $2}' \"$sf\")",
                'if [ "${a:-0}" -gt "${b:-0}" ]; then echo "CPU_QUOTA_ENFORCED quota=$q period=$p nr_throttled=${b:-0}->$a"; exit 0; fi',
                'echo "CPU_THROTTLE_NOT_OBSERVED quota=$q period=$p nr_throttled=${b:-0}->${a:-0}"',
                "exit 1",
            ]
        ),
    ]
    ro_targets = ["/", "/src"]
    if has_deps:
        ro_targets.append("/cargo-vendor" if ecosystem == "rust-cargo" else "/deps")
    deps_ro_cmd = [
        "sh",
        "-c",
        "\n".join(
            [
                'fail=""',
                f"for d in {' '.join(ro_targets)}; do",
                '  f="${d%/}/.sa_ro_probe"',
                '  if touch "$f" 2>/dev/null; then rm -f "$f"; fail="$fail writable:$d"; fi',
                "  opts=$(awk -v m=\"$d\" '$2==m{print $4}' /proc/mounts | tail -n 1)",
                '  case ",$opts," in *,ro,*) ;; *) fail="$fail mount-not-ro:$d";; esac',
                "done",
                'printf "#!/bin/sh\\necho OUT_EXEC_BAD\\n" > /out/.sa_exec_probe',
                "chmod +x /out/.sa_exec_probe",
                'if /out/.sa_exec_probe >/dev/null 2>&1; then fail="$fail out-exec"; fi',
                "rm -f /out/.sa_exec_probe",
                f'if [ -z "$fail" ]; then echo "DEPS_RO_ENFORCED {" ".join(ro_targets)} read-only, /out noexec"; exit 0; fi',
                'echo "DEPS_RO_VIOLATION$fail"',
                "exit 1",
            ]
        ),
    ]
    env_cmd = ["env"]
    output_cmd = [
        "sh",
        "-c",
        f"dd if=/dev/zero bs=65536 count={OUTPUT_FLOOD_BYTES // 65536} 2>/dev/null | tr '\\0' A; "
        "echo OUTPUT_LIMIT_BYPASSED",
    ]
    env_expected = (
        list(expected_env)
        if expected_env is not None
        else sa_sandbox.build_container_env(ecosystem, has_deps=has_deps)
    )

    return [
        CalibrationProbeSpec("smoke", smoke_cmd, probe_timeout, _eval_smoke),
        CalibrationProbeSpec("mem", mem_cmd, probe_timeout, _eval_mem),
        CalibrationProbeSpec("pids", pids_cmd, probe_timeout, _eval_pids),
        CalibrationProbeSpec("sleep", sleep_cmd, sleep_timeout, _eval_sleep),
        CalibrationProbeSpec("disk", disk_cmd, probe_timeout, _eval_disk),
        CalibrationProbeSpec(
            "disk_quota", disk_quota_cmd, probe_timeout, _eval_marker("disk_quota", "DISK_QUOTA_ENFORCED")
        ),
        CalibrationProbeSpec("cpu", cpu_cmd, probe_timeout, _eval_marker("cpu", "CPU_QUOTA_ENFORCED")),
        CalibrationProbeSpec(
            "deps_ro", deps_ro_cmd, probe_timeout, _eval_marker("deps_ro", "DEPS_RO_ENFORCED")
        ),
        CalibrationProbeSpec("env", env_cmd, probe_timeout, _make_env_evaluator(env_expected)),
        CalibrationProbeSpec("output", output_cmd, probe_timeout, _eval_output),
    ]


@contextlib.contextmanager
def _host_env_canary() -> Iterator[None]:
    """Temporarily set the benign host canary in the parent environment."""
    previous = os.environ.get(HOST_ENV_CANARY_NAME)
    os.environ[HOST_ENV_CANARY_NAME] = HOST_ENV_CANARY_VALUE
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(HOST_ENV_CANARY_NAME, None)
        else:
            os.environ[HOST_ENV_CANARY_NAME] = previous


def run_calibration_probes(
    *,
    run_dir: Path,
    repo_path: Path,
    ecosystem: str,
    lockfile_name: str | None = None,
    lockfile_names: Sequence[str] = (),
    image: str | None = None,
    deps_dir: Path | None = None,
    peer_repos: Mapping[str, Path] | None = None,
    lock_dir: Path | None = None,
    probe_timeout: float = DEFAULT_PROBE_TIMEOUT,
    sleep_timeout: float = 5.0,
    sandbox_runner: Callable[..., sa_sandbox.SandboxResult] = sa_sandbox.run_sandbox,
) -> list[CalibrationProbeOutcome]:
    """Run all 10 OS-enforced calibration probes via `sa_sandbox` and return outcomes."""
    has_deps = deps_dir is not None and deps_dir.is_dir()
    probes = build_calibration_probes(
        ecosystem,
        lockfile_name=lockfile_name,
        lockfile_names=lockfile_names,
        has_deps=has_deps,
        expected_env=sa_sandbox.container_env_assignments(
            ecosystem, deps_dir if has_deps else None
        ),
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
        if probe.name == "env":
            with _host_env_canary():
                result = sandbox_runner(**call_kwargs)
        else:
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
    probe_timeout: float = DEFAULT_PROBE_TIMEOUT,
    sleep_timeout: float = 5.0,
    staging_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    sandbox_runner: Callable[..., sa_sandbox.SandboxResult] = sa_sandbox.run_sandbox,
) -> dict[str, object]:
    """Detect ecosystem, stage offline dependencies, run 10 probes, and gate `SANDBOX_READY`."""
    resolved_run = Path(run_dir).expanduser().resolve()
    resolved_repo = Path(repo_path).expanduser().resolve()
    env_dir = resolved_run / "env"
    env_dir.mkdir(parents=True, exist_ok=True)
    ready_file = env_dir / "SANDBOX_READY"
    if ready_file.exists():
        ready_file.unlink()

    detected_ecosystem, lockfiles = discover_lockfiles(resolved_repo, explicit=ecosystem)
    lockfile_rels = [lockfile_relpath(resolved_repo, lf) for lf in lockfiles]
    package_rels = [package_reldir(resolved_repo, lf) for lf in lockfiles]
    primary_lockfile = lockfile_rels[0]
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
            lockfiles=lockfiles,
        )
    else:
        deps_dir.mkdir(parents=True, exist_ok=True)
        _chmod_world_readable(deps_dir)

    image_id = resolve_local_image_id(chosen_image, runner=staging_runner)

    outcomes = run_calibration_probes(
        run_dir=resolved_run,
        repo_path=resolved_repo,
        ecosystem=detected_ecosystem,
        lockfile_name=primary_lockfile,
        lockfile_names=lockfile_rels,
        image=image_id or chosen_image,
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
        "lockfile": primary_lockfile,
        "lockfiles": lockfile_rels,
        "packages": package_rels,
        "image": chosen_image,
        "pull_policy": sa_sandbox.PULL_POLICY,
        "log_driver": sa_sandbox.LOG_DRIVER,
        "max_output_bytes": sa_sandbox.MAX_OUTPUT_BYTES,
        "ready": all_passed,
        "probes": [o.to_dict() for o in outcomes],
    }
    if image_id:
        calibration_payload["image_id"] = image_id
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
        "pull_policy": sa_sandbox.PULL_POLICY,
        "log_driver": sa_sandbox.LOG_DRIVER,
        "max_output_bytes": sa_sandbox.MAX_OUTPUT_BYTES,
        "repo_path": str(resolved_repo),
        "lockfile": primary_lockfile,
        "lockfiles": lockfile_rels,
        "packages": package_rels,
        "deps_dir": str(deps_dir),
        "peer_repos": {slug: str(path) for slug, path in sorted((peer_repos or {}).items())},
        "ready": all_passed,
        "calibrated_at": timestamp,
    }
    writable_quotas: dict[str, int] = dict(sa_sandbox.WRITABLE_QUOTAS_MIB)
    if detected_ecosystem == "rust-cargo":
        writable_quotas["work_exec_mib"] = sa_sandbox.WORK_EXEC_QUOTA_MIB
    if image_id:
        config_payload["image_id"] = image_id
    if detected_ecosystem in ("node-npm", "node-pnpm"):
        node_module_paths, node_hint = build_node_writable_modules_hint(package_rels)
        config_payload["node_module_paths"] = node_module_paths
        config_payload["node_writable_modules_hint"] = node_hint
    config_payload["writable_quotas"] = writable_quotas
    config_payload["artifact_promotion"] = {
        "predeclared_allowlist_required": True,
        "post_read_fstat_verified": True,
        "per_file_max_bytes": sa_sandbox.MAX_ARTIFACT_FILE_BYTES,
        "per_agent_max_bytes": sa_sandbox.MAX_AGENT_ARTIFACTS_BYTES,
        "host_writable_bind_mounts": 0,
        "out_mount": "tmpfs",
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
            "zero host install hooks, runs 10 OS-enforced calibration probes, and "
            "writes <run-dir>/env/SANDBOX_READY only when all 10 pass."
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
        default=DEFAULT_PROBE_TIMEOUT,
        help=(
            "Timeout in seconds for smoke/mem/pids/disk calibration probes "
            f"(default: {DEFAULT_PROBE_TIMEOUT:g})."
        ),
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
