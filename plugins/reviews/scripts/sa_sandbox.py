#!/usr/bin/env python3
"""Hardened polyglot offline Docker sandbox runner for multi-agent security audits.

Runs untrusted target code or test harnesses inside an ephemeral, zero-egress
Docker container (`--network none --read-only --cap-drop ALL`) with OS-enforced
cgroup memory, CPU, PID, and file-size limits, 6 host-wide concurrency slots,
read-only peer repository mounts, and kernel-bounded writable space only
(`/tmp` 128 MiB, `/out` 16 MiB, plus `/work-exec` 512 MiB for rust-cargo). No
writable host directory is ever bind-mounted.

`/out` is a 16 MiB tmpfs. When a predeclared artifact allowlist is given, `/out`
is an ephemeral Docker tmpfs volume kept mounted by a read-only holder container;
after the target exits and is removed, each allowlisted file alone is inspected,
streamed out with `docker cp`, verified as a single regular tar member, staged in
a parent-owned 0700 scratch directory, and promoted through descriptor-relative
`O_NOFOLLOW` checks with a post-read `fstat` identity and size comparison.

Standard library only. Requires no credentials to answer `--help`.
"""

from __future__ import annotations

import argparse
import dataclasses
import errno
import fcntl
import json
import os
import re
import secrets
import selectors
import shutil
import stat
import io
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

SUPPORTED_ECOSYSTEMS: tuple[str, ...] = (
    "python-uv",
    "rust-cargo",
    "node-pnpm",
    "node-npm",
)

DEFAULT_IMAGES: dict[str, str] = {
    "python-uv": "python:3.13-slim",
    "rust-cargo": "rust:1.85-slim",
    "node-pnpm": "node:22-slim",
    "node-npm": "node:22-slim",
}

SLOT_COUNT: int = 6
LOCK_DIR_ENV_VAR: str = "SA_SANDBOX_LOCK_DIR"
EXIT_SANDBOX_BUSY: int = 75
EXIT_TIMEOUT: int = 124
EXIT_OUTPUT_LIMIT: int = 138
# Host-side cap on what is read from each of the target's stdout and stderr pipes.
MAX_OUTPUT_BYTES: int = 1024 * 1024
PIPE_READ_CHUNK: int = 65536
DOCKER_CLI_STDERR_MAX_BYTES: int = 64 * 1024

MAX_ARTIFACT_FILE_BYTES: int = 256 * 1024  # 256 KiB per promoted file
MAX_AGENT_ARTIFACTS_BYTES: int = 4 * 1024 * 1024  # 4 MiB cumulative per agent

DOCKER_USER: str = "65534:65534"
# Every `docker run` uses only an image already on the host: a missing image fails
# closed (exit 125) instead of reaching a registry.
PULL_POLICY: str = "never"
PULL_FLAG: str = f"--pull={PULL_POLICY}"
# No Docker daemon log storage for sandbox containers; attached output still streams.
LOG_DRIVER: str = "none"
LOG_DRIVER_FLAG: str = f"--log-driver={LOG_DRIVER}"
DOCKER_MEMORY: str = "1g"
DOCKER_MEMORY_SWAP: str = "1g"
DOCKER_CPUS: str = "1"
DOCKER_PIDS_LIMIT: str = "64"
DOCKER_ULIMIT_FSIZE: str = "fsize=67108864:67108864"
TMPFS_TMP_SPEC: str = "/tmp:rw,noexec,nosuid,nodev,size=128m"
TMPFS_WORK_EXEC_SPEC: str = "/work-exec:rw,exec,nosuid,nodev,size=512m"
TMPFS_OUT_SPEC: str = "/out:rw,noexec,nosuid,nodev,size=16m,mode=1777"

#: Kernel-enforced writable space inside the container, in MiB.
WRITABLE_QUOTAS_MIB: dict[str, int] = {"tmp_mib": 128, "out_mib": 16}
WORK_EXEC_QUOTA_MIB: int = 512

#: `o=` options for the ephemeral `/out` tmpfs volume used with an artifact allowlist.
OUT_VOLUME_OPTIONS: str = "size=16m,noexec,nosuid,nodev,mode=1777"
#: The holder only runs `sleep` plus short `stat` execs. `--pids-limit 4` leaves too
#: little headroom for `docker exec` to start (runc reports "procReady not received"),
#: so 8 is the smallest tested value that works.
HOLDER_MEMORY: str = "32m"
HOLDER_PIDS_LIMIT: str = "8"
HOLDER_SLEEP_SECONDS: str = "3600"
DOCKER_CLI_TIMEOUT: float = 60.0
DOCKER_CP_TIMEOUT: float = 60.0
#: Tar header, PAX, and record padding allowance on top of the per-file byte limit.
TAR_OVERHEAD_BYTES: int = 64 * 1024
MAX_ARTIFACT_PATH_DEPTH: int = 8
MAX_ALLOWLIST_ENTRIES: int = 64
SAFE_DOCKER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SAFE_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")

#: Known macOS root system firmlinks where standard temp paths (`/var/folders/...`)
#: resolve through `/private/...`. Only these system prefixes are normalized on
#: Darwin anchors; symlinks inside `run_dir` are never followed.
MACOS_FIRMLINK_PREFIXES: tuple[tuple[str, str], ...] = (
    ("/var", "/private/var"),
    ("/tmp", "/private/tmp"),
    ("/etc", "/private/etc"),
)

#: Inert default environment passed inside `env -i`. Contains zero host variables,
#: zero real credentials, and zero organization-specific endpoints or profiles.
DUMMY_ENV: dict[str, str] = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": "/tmp",
    "TMPDIR": "/tmp",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "TZ": "UTC",
    "NO_PROXY": "*",
    "HTTP_PROXY": "",
    "HTTPS_PROXY": "",
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_REGION": "us-east-1",
    "AWS_EC2_METADATA_DISABLED": "true",
    "AWS_ACCESS_KEY_ID": "example-inert-access-key",
    "AWS_SECRET_ACCESS_KEY": "example-inert-secret-value",
    "AWS_SESSION_TOKEN": "example-inert-session-value",
}


class SandboxError(RuntimeError):
    """Base error for audit sandbox validation and runtime failures."""


class SandboxBusyError(SandboxError):
    """Raised when all host concurrency slots are held."""


class ArtifactPromotionError(SandboxError):
    """Raised when an artifact violates any descriptor-relative promotion invariant."""


class ArtifactMissingError(ArtifactPromotionError):
    """Raised when a declared artifact (or one of its parent directories) does not exist."""


@dataclasses.dataclass(frozen=True)
class SandboxResult:
    """Outcome of one hardened sandbox execution."""

    returncode: int
    stdout: str
    stderr: str
    container_name: str
    command: list[str]
    timed_out: bool = False
    slot_index: int | None = None
    promoted_artifacts: tuple[Path, ...] = ()
    duration_seconds: float = 0.0
    out_volume: str = ""
    holder_container: str = ""
    output_limit_exceeded: bool = False


def validate_safe_identifier(value: str, *, label: str) -> str:
    """Validate an agent identifier or peer repository slug."""
    if not isinstance(value, str) or not SAFE_ID_RE.fullmatch(value):
        raise SandboxError(
            f"invalid {label} {value!r}: must match {SAFE_ID_RE.pattern} "
            "(no slashes, traversal, or leading dots)"
        )
    if value in {".", ".."}:
        raise SandboxError(f"invalid {label} {value!r}: traversal segments are forbidden")
    return value


def validate_safe_filename(name: str) -> str:
    """Validate a single relative artifact filename without traversal or separators."""
    if not isinstance(name, str) or not name:
        raise ArtifactPromotionError("artifact filename must be a non-empty string")
    if "\x00" in name or "/" in name or "\\" in name:
        raise ArtifactPromotionError(
            f"artifact filename {name!r} contains forbidden path separator or NUL byte"
        )
    if name in {".", ".."} or ".." in name:
        raise ArtifactPromotionError(
            f"artifact filename {name!r} contains forbidden traversal segment"
        )
    if not SAFE_FILENAME_RE.fullmatch(name):
        raise ArtifactPromotionError(
            f"artifact filename {name!r} does not match allowed pattern {SAFE_FILENAME_RE.pattern}"
        )
    return name


def validate_artifact_relpath(rel_path: str) -> tuple[str, ...]:
    """Validate one declared scratch-relative artifact path and return its segments.

    Accepts clean relative paths such as `result.json` or `sub/result.json`. Rejects
    absolute or empty paths, empty segments, `.`/`..`, NUL bytes, backslashes, and
    any segment that fails `validate_safe_filename` (including leading dots).
    """
    if not isinstance(rel_path, str) or not rel_path:
        raise ArtifactPromotionError("artifact path must be a non-empty string")
    if "\x00" in rel_path or "\\" in rel_path:
        raise ArtifactPromotionError(
            f"artifact path {rel_path!r} contains a NUL byte or backslash"
        )
    if rel_path.startswith("/"):
        raise ArtifactPromotionError(f"artifact path {rel_path!r} must be relative")
    parts = rel_path.split("/")
    if len(parts) > MAX_ARTIFACT_PATH_DEPTH:
        raise ArtifactPromotionError(
            f"artifact path {rel_path!r} is deeper than {MAX_ARTIFACT_PATH_DEPTH} segments"
        )
    for part in parts:
        if not part:
            raise ArtifactPromotionError(f"artifact path {rel_path!r} has an empty segment")
        validate_safe_filename(part)
    return tuple(parts)


def validate_artifact_allowlist(allowlist: Sequence[str] | None) -> tuple[str, ...]:
    """Validate a predeclared artifact allowlist; returns normalized relative paths.

    Rejects invalid paths, duplicates, more than `MAX_ALLOWLIST_ENTRIES` entries, and
    entries where one path is a parent directory of another.
    """
    if allowlist is None:
        return ()
    if isinstance(allowlist, (str, bytes)):
        raise ArtifactPromotionError("artifact allowlist must be a sequence of paths, not a string")
    entries: list[str] = []
    for raw in allowlist:
        normalized = "/".join(validate_artifact_relpath(raw))
        if normalized in entries:
            raise ArtifactPromotionError(f"duplicate artifact allowlist entry {normalized!r}")
        entries.append(normalized)
    if len(entries) > MAX_ALLOWLIST_ENTRIES:
        raise ArtifactPromotionError(
            f"artifact allowlist has {len(entries)} entries; limit is {MAX_ALLOWLIST_ENTRIES}"
        )
    for outer in entries:
        for inner in entries:
            if inner != outer and inner.startswith(outer + "/"):
                raise ArtifactPromotionError(
                    f"artifact allowlist entry {outer!r} is a parent directory of {inner!r}"
                )
    return tuple(entries)


def normalize_firmlink_anchor(path: Path, *, platform_name: str | None = None) -> Path:
    """Normalize macOS `/var -> /private/var` (and `/tmp`, `/etc`) root firmlinks.

    Only rewrites the known Darwin system root prefix so temporary directories
    returned by `tempfile` under `/var/folders/...` normalize consistently with
    `/private/var/folders/...` without following symlinks inside `run_dir`.
    """
    plat = platform_name if platform_name is not None else sys.platform
    raw = Path(os.path.abspath(os.fspath(path))) if not path.is_absolute() else path
    if ".." in raw.parts:
        raise ArtifactPromotionError(f"anchor path {path!s} must not contain '..' segments")
    text = raw.as_posix()
    if plat == "darwin":
        for alias, canonical in MACOS_FIRMLINK_PREFIXES:
            if text == alias:
                return Path(canonical)
            if text.startswith(alias + "/"):
                return Path(canonical + text[len(alias) :])
    return raw


def parse_peer_repo(spec: str) -> tuple[str, Path]:
    """Parse a `--peer-repo <slug>=<path>` flag into a validated `(slug, Path)`."""
    if "=" not in spec:
        raise SandboxError(
            f"invalid --peer-repo value {spec!r}: expected <slug>=<host-directory-path>"
        )
    slug, raw_path = spec.split("=", 1)
    validate_safe_identifier(slug, label="peer-repo slug")
    if not raw_path:
        raise SandboxError(f"invalid --peer-repo {spec!r}: host path is empty")
    host_path = Path(raw_path).expanduser().resolve()
    if not host_path.is_dir():
        raise SandboxError(
            f"invalid --peer-repo {spec!r}: host path {host_path} is not an existing directory"
        )
    return slug, host_path


def parse_peer_repos(specs: Sequence[str] | None) -> dict[str, Path]:
    """Parse and deduplicate repeatable `--peer-repo` flags."""
    peers: dict[str, Path] = {}
    for spec in specs or ():
        slug, host_path = parse_peer_repo(spec)
        if slug in peers:
            raise SandboxError(f"duplicate --peer-repo slug {slug!r}")
        peers[slug] = host_path
    return peers


def _dir_open_flags() -> int:
    flags = os.O_RDONLY | os.O_NOFOLLOW
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    return flags


def _open_or_create_subdir_nofollow(parent_fd: int, name: str, *, mode: int = 0o700) -> int:
    """Open or create a direct child directory strictly without following symlinks."""
    try:
        os.mkdir(name, mode=mode, dir_fd=parent_fd)
    except FileExistsError:
        pass
    try:
        child_fd = os.open(name, _dir_open_flags(), dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
            raise ArtifactPromotionError(
                f"refused to traverse non-directory or symlink segment {name!r}"
            ) from exc
        raise ArtifactPromotionError(
            f"failed to open directory segment {name!r}: {exc}"
        ) from exc
    child_stat = os.fstat(child_fd)
    if not stat.S_ISDIR(child_stat.st_mode):
        os.close(child_fd)
        raise ArtifactPromotionError(f"segment {name!r} is not a directory")
    return child_fd


def _walk_existing_dirs_nofollow(base_fd: int, parts: Sequence[str]) -> int:
    """Return a new fd for `base_fd/<parts...>`, opening each segment no-follow, never creating."""
    cur_fd = os.dup(base_fd)
    try:
        for part in parts:
            try:
                nxt_fd = os.open(part, _dir_open_flags(), dir_fd=cur_fd)
            except FileNotFoundError as exc:
                raise ArtifactMissingError(f"artifact parent directory {part!r} does not exist") from exc
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
                    raise ArtifactPromotionError(
                        f"refused symlink or non-directory path segment {part!r}"
                    ) from exc
                raise ArtifactPromotionError(f"failed to open path segment {part!r}: {exc}") from exc
            os.close(cur_fd)
            cur_fd = nxt_fd
            if not stat.S_ISDIR(os.fstat(cur_fd).st_mode):
                raise ArtifactPromotionError(f"path segment {part!r} is not a directory")
        result, cur_fd = cur_fd, -1
        return result
    finally:
        if cur_fd >= 0:
            os.close(cur_fd)


def _walk_or_create_dirs_nofollow(base_fd: int, parts: Sequence[str], *, mode: int = 0o700) -> int:
    """Return a new fd for `base_fd/<parts...>`, creating missing segments exclusively."""
    cur_fd = os.dup(base_fd)
    try:
        for part in parts:
            nxt_fd = _open_or_create_subdir_nofollow(cur_fd, part, mode=mode)
            os.close(cur_fd)
            cur_fd = nxt_fd
        result, cur_fd = cur_fd, -1
        return result
    finally:
        if cur_fd >= 0:
            os.close(cur_fd)


def _tree_regular_bytes(dir_fd: int, *, depth: int = 0) -> int:
    """Sum regular-file bytes under `dir_fd` without following links; reject other types."""
    total = 0
    for name in sorted(os.listdir(dir_fd)):
        entry = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if stat.S_ISREG(entry.st_mode):
            total += entry.st_size
        elif stat.S_ISDIR(entry.st_mode):
            if depth >= MAX_ARTIFACT_PATH_DEPTH:
                raise ArtifactPromotionError("artifacts directory is nested too deeply")
            child_fd = os.open(name, _dir_open_flags(), dir_fd=dir_fd)
            try:
                total += _tree_regular_bytes(child_fd, depth=depth + 1)
            finally:
                os.close(child_fd)
        else:
            raise ArtifactPromotionError(
                f"unexpected non-regular entry {name!r} inside artifacts directory"
            )
    return total


def _fstat_identity(st: os.stat_result) -> tuple[int, int, int, int, int]:
    return (st.st_dev, st.st_ino, st.st_mode, st.st_nlink, st.st_size)


def _open_source_dir_fd(norm_run_dir: Path, run_fd: int | None, norm_source_dir: Path) -> int:
    """Open `source_dir` no-follow, descriptor-relative from `run_fd` when it lies under run_dir."""
    try:
        if run_fd is not None and norm_source_dir == norm_run_dir:
            return os.dup(run_fd)
        if run_fd is not None and norm_source_dir.is_relative_to(norm_run_dir):
            rel_parts = norm_source_dir.relative_to(norm_run_dir).parts
            cur_fd = os.dup(run_fd)
            try:
                for part in rel_parts:
                    nxt_fd = os.open(part, _dir_open_flags(), dir_fd=cur_fd)
                    os.close(cur_fd)
                    cur_fd = nxt_fd
                result, cur_fd = cur_fd, -1
                return result
            finally:
                if cur_fd >= 0:
                    os.close(cur_fd)
        return os.open(os.fspath(norm_source_dir), _dir_open_flags())
    except OSError as exc:
        raise ArtifactPromotionError(
            f"source_dir {norm_source_dir} could not be opened without following symlinks: {exc}"
        ) from exc


def promote_artifact(
    run_dir: Path,
    agent_id: str,
    source_dir: Path | None,
    rel_name: str,
    *,
    platform_name: str | None = None,
    max_file_bytes: int = MAX_ARTIFACT_FILE_BYTES,
    max_agent_bytes: int = MAX_AGENT_ARTIFACTS_BYTES,
    allowlist: Sequence[str] | None = None,
    src_dir_fd: int | None = None,
    artifacts_fd: int | None = None,
) -> Path:
    """Promote one staging file into `<run-dir>/agents/<agent-id>/artifacts/<rel-name>`.

    Without `allowlist`, `rel_name` must be a single safe filename (legacy callers).
    With `allowlist`, `rel_name` must be one of its predeclared entries and may be a
    nested safe relative path. `src_dir_fd` / `artifacts_fd` are optional retained
    trusted directory descriptors; they are used as roots and are never closed here.

    Invariants (SKILL.md write isolation steps 1-11):
      1. Validate `agent_id` and the declared relative path (no absolute, empty,
         `.`, `..`, separators-in-name, or symlinked components).
      2. Walk source parents from the scratch-root descriptor no-follow, never by path.
      3. Open the leaf `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`.
      4. `fstat`: regular file, `st_nlink == 1`, within the per-file and cumulative limits.
      5. Enforce the per-file limit again while reading.
      6. Repeat `fstat` after the read and reject a changed device, inode, mode,
         link count, or size, or a byte count different from the verified size.
      7. Walk destination parents from the artifacts-root descriptor no-follow,
         creating missing directories exclusively and re-verifying them.
      8. Create the leaf `O_CREAT | O_EXCL | O_NOFOLLOW`, verify it is a regular file
         with one link, write, `fsync`, and verify size; remove it on any failure.
    """
    # Step 1: validate identifiers and the declared path.
    try:
        validate_safe_identifier(agent_id, label="agent_id")
    except SandboxError as exc:
        raise ArtifactPromotionError(str(exc)) from exc
    if allowlist is None:
        parts: tuple[str, ...] = (validate_safe_filename(rel_name),)
    else:
        allowed = validate_artifact_allowlist(allowlist)
        parts = validate_artifact_relpath(rel_name)
        if "/".join(parts) not in allowed:
            raise ArtifactPromotionError(
                f"artifact {rel_name!r} is not in the predeclared allowlist"
            )
    rel_posix = "/".join(parts)
    leaf = parts[-1]

    norm_run_dir = normalize_firmlink_anchor(run_dir, platform_name=platform_name)

    owned_fds: list[int] = []
    run_fd: int | None = None
    artifacts_root_fd: int
    src_root_fd: int
    src_parent_fd: int | None = None
    src_fd: int | None = None
    dst_parent_fd: int | None = None
    dst_fd: int | None = None
    dst_created = False

    try:
        if artifacts_fd is None or src_dir_fd is None:
            try:
                run_fd = os.open(os.fspath(norm_run_dir), _dir_open_flags())
            except OSError as exc:
                raise ArtifactPromotionError(
                    f"run_dir {norm_run_dir} could not be opened without following symlinks: {exc}"
                ) from exc
            owned_fds.append(run_fd)
            if not stat.S_ISDIR(os.fstat(run_fd).st_mode):
                raise ArtifactPromotionError(f"run_dir {norm_run_dir} is not a directory")

        if artifacts_fd is None:
            assert run_fd is not None
            agents_fd = _open_or_create_subdir_nofollow(run_fd, "agents")
            owned_fds.append(agents_fd)
            agent_fd = _open_or_create_subdir_nofollow(agents_fd, agent_id)
            owned_fds.append(agent_fd)
            artifacts_root_fd = _open_or_create_subdir_nofollow(agent_fd, "artifacts")
            owned_fds.append(artifacts_root_fd)
        else:
            if not stat.S_ISDIR(os.fstat(artifacts_fd).st_mode):
                raise ArtifactPromotionError("retained artifacts descriptor is not a directory")
            artifacts_root_fd = artifacts_fd

        if src_dir_fd is None:
            if source_dir is None:
                raise ArtifactPromotionError("source_dir or src_dir_fd is required")
            norm_source_dir = normalize_firmlink_anchor(source_dir, platform_name=platform_name)
            src_root_fd = _open_source_dir_fd(norm_run_dir, run_fd, norm_source_dir)
            owned_fds.append(src_root_fd)
        else:
            src_root_fd = src_dir_fd
        if not stat.S_ISDIR(os.fstat(src_root_fd).st_mode):
            raise ArtifactPromotionError("artifact source root is not a directory")

        # Steps 2-3: walk source parents and open the leaf no-follow, nonblocking.
        src_parent_fd = _walk_existing_dirs_nofollow(src_root_fd, parts[:-1])
        src_flags = os.O_RDONLY | os.O_NOFOLLOW
        if hasattr(os, "O_NONBLOCK"):
            src_flags |= os.O_NONBLOCK
        try:
            src_fd = os.open(leaf, src_flags, dir_fd=src_parent_fd)
        except FileNotFoundError as exc:
            raise ArtifactMissingError(f"artifact {rel_posix!r} does not exist") from exc
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EMLINK):
                raise ArtifactPromotionError(f"refused symlink artifact {rel_posix!r}") from exc
            raise ArtifactPromotionError(f"failed to open artifact {rel_posix!r}: {exc}") from exc

        # Step 4: fstat type, link count, and limits before reading.
        pre_stat = os.fstat(src_fd)
        if not stat.S_ISREG(pre_stat.st_mode):
            raise ArtifactPromotionError(
                f"refused non-regular artifact {rel_posix!r} (mode={oct(pre_stat.st_mode)})"
            )
        if pre_stat.st_nlink != 1:
            raise ArtifactPromotionError(
                f"refused hardlinked artifact {rel_posix!r} (st_nlink={pre_stat.st_nlink})"
            )
        if pre_stat.st_size > max_file_bytes:
            raise ArtifactPromotionError(
                f"artifact {rel_posix!r} exceeds per-file limit "
                f"({pre_stat.st_size} > {max_file_bytes} bytes)"
            )
        existing_bytes = _tree_regular_bytes(artifacts_root_fd)
        if existing_bytes + pre_stat.st_size > max_agent_bytes:
            raise ArtifactPromotionError(
                f"promoting {rel_posix!r} ({pre_stat.st_size} bytes) would exceed cumulative "
                f"per-agent cap ({existing_bytes + pre_stat.st_size} > {max_agent_bytes} bytes)"
            )

        # Step 5: bounded read from the verified descriptor.
        chunks: list[bytes] = []
        total_read = 0
        while True:
            chunk = os.read(src_fd, min(65536, max_file_bytes + 1 - total_read))
            if not chunk:
                break
            total_read += len(chunk)
            if total_read > max_file_bytes:
                raise ArtifactPromotionError(
                    f"artifact {rel_posix!r} exceeded per-file limit during read "
                    f"(>{max_file_bytes} bytes)"
                )
            chunks.append(chunk)
        payload = b"".join(chunks)

        # Step 6: post-read fstat identity and exact-size verification.
        post_stat = os.fstat(src_fd)
        if _fstat_identity(post_stat) != _fstat_identity(pre_stat):
            raise ArtifactPromotionError(
                f"artifact {rel_posix!r} changed identity, type, link count, or size during read"
            )
        if len(payload) != pre_stat.st_size:
            raise ArtifactPromotionError(
                f"artifact {rel_posix!r} read {len(payload)} bytes but fstat verified "
                f"{pre_stat.st_size}"
            )

        # Step 7: walk/create destination parents from the artifacts root descriptor.
        dst_parent_fd = _walk_or_create_dirs_nofollow(artifacts_root_fd, parts[:-1])

        # Step 8: exclusive no-follow leaf creation, verification, write, fsync.
        dst_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        try:
            dst_fd = os.open(leaf, dst_flags, mode=0o600, dir_fd=dst_parent_fd)
            dst_created = True
        except FileExistsError as exc:
            raise ArtifactPromotionError(
                f"refused duplicate artifact {rel_posix!r}: destination already exists"
            ) from exc
        except OSError as exc:
            raise ArtifactPromotionError(
                f"failed to create destination artifact {rel_posix!r}: {exc}"
            ) from exc
        created_stat = os.fstat(dst_fd)
        if not stat.S_ISREG(created_stat.st_mode) or created_stat.st_nlink != 1:
            raise ArtifactPromotionError(
                f"destination artifact {rel_posix!r} is not a single-link regular file"
            )
        view = memoryview(payload)
        written = 0
        while written < len(payload):
            n = os.write(dst_fd, view[written:])
            if n <= 0:
                raise ArtifactPromotionError(f"short write while promoting {rel_posix!r}")
            written += n
        os.fsync(dst_fd)
        dst_stat = os.fstat(dst_fd)
        if (
            not stat.S_ISREG(dst_stat.st_mode)
            or dst_stat.st_nlink != 1
            or dst_stat.st_size != len(payload)
        ):
            raise ArtifactPromotionError(
                f"post-write verification failed for promoted artifact {rel_posix!r}"
            )

        return norm_run_dir / "agents" / agent_id / "artifacts" / Path(*parts)
    except Exception:
        if dst_created and dst_parent_fd is not None:
            try:
                os.unlink(leaf, dir_fd=dst_parent_fd)
            except OSError:
                pass
        raise
    finally:
        for fd in (dst_fd, src_fd, src_parent_fd, dst_parent_fd, *reversed(owned_fds)):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass


def promote_directory(
    run_dir: Path,
    agent_id: str,
    source_dir: Path,
    *,
    platform_name: str | None = None,
    max_file_bytes: int = MAX_ARTIFACT_FILE_BYTES,
    max_agent_bytes: int = MAX_AGENT_ARTIFACTS_BYTES,
    allowlist: Sequence[str] | None = None,
) -> list[Path]:
    """Promote files from `source_dir` through the descriptor-relative promoter.

    With `allowlist`, ONLY the predeclared entries are promoted (missing ones are
    skipped) and every other file in `source_dir` is ignored. Without it, every
    top-level file is promoted (legacy behaviour; `run_sandbox` never uses this).
    """
    norm_source = normalize_firmlink_anchor(source_dir, platform_name=platform_name)
    if allowlist is not None:
        allowed = validate_artifact_allowlist(allowlist)
        promoted_allowed: list[Path] = []
        for rel in allowed:
            try:
                promoted_allowed.append(
                    promote_artifact(
                        run_dir,
                        agent_id,
                        norm_source,
                        rel,
                        platform_name=platform_name,
                        max_file_bytes=max_file_bytes,
                        max_agent_bytes=max_agent_bytes,
                        allowlist=allowed,
                    )
                )
            except ArtifactMissingError:
                continue
        return promoted_allowed

    src_fd = os.open(os.fspath(norm_source), _dir_open_flags())
    try:
        names = sorted(os.listdir(src_fd))
    finally:
        os.close(src_fd)
    promoted: list[Path] = []
    for name in names:
        promoted.append(
            promote_artifact(
                run_dir,
                agent_id,
                norm_source,
                name,
                platform_name=platform_name,
                max_file_bytes=max_file_bytes,
                max_agent_bytes=max_agent_bytes,
            )
        )
    return promoted


def default_lock_dir(*, platform_name: str | None = None) -> Path:
    """Return the host-wide per-user 6-slot lock directory.

    Uses `SA_SANDBOX_LOCK_DIR` when set; otherwise defaults to a per-UID
    directory under the system temporary root so concurrent audit runs with
    distinct `--run-dir` values contend on the same 6 host slots.
    """
    override = os.environ.get(LOCK_DIR_ENV_VAR, "").strip()
    if override:
        return normalize_firmlink_anchor(Path(override).expanduser(), platform_name=platform_name)
    return normalize_firmlink_anchor(
        Path(tempfile.gettempdir()) / f"sa-sandbox-slots-{os.getuid()}",
        platform_name=platform_name,
    )


def acquire_slot_lock(lock_dir: Path, *, slot_count: int = SLOT_COUNT) -> tuple[int, int]:
    """Try to acquire one of `slot_count` non-blocking host `fcntl.flock` locks.

    Raises `SandboxBusyError` if all slots are held. Never touches `scratch/`
    or `artifacts/`. Creates `lock_dir` mode 0700 and refuses symlinked or
    foreign-owned lock directories.
    """
    try:
        lock_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    except OSError as exc:
        raise SandboxError(f"failed to create host slot lock directory {lock_dir}: {exc}") from exc

    st = os.lstat(lock_dir)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise SandboxError(f"host slot lock directory {lock_dir} must be a real directory, not a symlink")
    if st.st_uid != os.getuid():
        raise SandboxError(
            f"host slot lock directory {lock_dir} is owned by uid {st.st_uid}, expected {os.getuid()}"
        )
    if stat.S_IMODE(st.st_mode) & 0o077:
        os.chmod(lock_dir, 0o700)

    for slot_index in range(slot_count):
        lock_path = lock_dir / f"slot-{slot_index}.lock"
        fd = os.open(os.fspath(lock_path), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return slot_index, fd
        except BlockingIOError:
            os.close(fd)
        except Exception:
            os.close(fd)
            raise
    raise SandboxBusyError(f"sandbox busy: all {slot_count} host slots are currently held")


def release_slot_lock(fd: int) -> None:
    """Release and close an acquired host slot lock descriptor."""
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


NODE_DEPS_RESERVED_DIRS: frozenset[str] = frozenset({"stage", "npm-cache", "pnpm-store"})
_SAFE_NODE_PATH_COMPONENT_RE = re.compile(r"^[A-Za-z0-9._@+-]+$")


def discover_node_module_paths(deps_dir: Path, *, max_depth: int = 2) -> list[str]:
    """Return container `/deps/.../node_modules` paths staged under `deps_dir`.

    The root `/deps/node_modules` comes first when present, then nested
    `<rel>/node_modules` directories (depth 1..`max_depth`) sorted by path.
    Symlinks, staging scratch directories, and unsafe names are skipped.
    """
    root = Path(deps_dir)
    if not root.is_dir():
        return []
    paths: list[str] = []
    root_modules = root / "node_modules"
    if root_modules.is_dir() and not root_modules.is_symlink():
        paths.append("/deps/node_modules")
    nested: list[str] = []
    frontier: list[tuple[Path, tuple[str, ...]]] = [(root, ())]
    for _depth in range(1, max_depth + 1):
        next_frontier: list[tuple[Path, tuple[str, ...]]] = []
        for directory, rel in frontier:
            try:
                entries = sorted(os.scandir(directory), key=lambda e: e.name)
            except OSError:
                continue
            for entry in entries:
                if entry.name == "node_modules" or not _SAFE_NODE_PATH_COMPONENT_RE.fullmatch(
                    entry.name
                ):
                    continue
                if not rel and entry.name in NODE_DEPS_RESERVED_DIRS:
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                child_rel = rel + (entry.name,)
                candidate = Path(entry.path) / "node_modules"
                if candidate.is_dir() and not candidate.is_symlink():
                    nested.append("/deps/" + "/".join(child_rel) + "/node_modules")
                next_frontier.append((Path(entry.path), child_rel))
        frontier = next_frontier
    paths.extend(sorted(nested))
    return paths


def build_container_env(
    ecosystem: str,
    *,
    has_deps: bool = False,
    extra_env: Mapping[str, str] | None = None,
    node_paths: Sequence[str] | None = None,
) -> list[str]:
    """Build the inert `env -i` key=value assignments for the target ecosystem.

    For node ecosystems with staged deps, `node_paths` (from
    `discover_node_module_paths`) sets a multi-entry NODE_PATH; it defaults to the
    single root `/deps/node_modules`.
    """
    if ecosystem not in SUPPORTED_ECOSYSTEMS:
        raise SandboxError(
            f"unsupported ecosystem {ecosystem!r}; expected one of {', '.join(SUPPORTED_ECOSYSTEMS)}"
        )
    env: dict[str, str] = dict(DUMMY_ENV)
    if ecosystem == "python-uv":
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        env["PIP_NO_INDEX"] = "1"
        env["UV_OFFLINE"] = "1"
        env["PYTHONPATH"] = "/deps/site-packages:/src" if has_deps else "/src"
    elif ecosystem == "rust-cargo":
        env["PATH"] = f"/usr/local/cargo/bin:{env['PATH']}"
        env["CARGO_TARGET_DIR"] = "/work-exec/target"
        env["CARGO_HOME"] = "/cargo-vendor" if has_deps else "/tmp/cargo-home"
        env["CARGO_NET_OFFLINE"] = "true"
        env["RUSTUP_HOME"] = "/usr/local/rustup"
    elif ecosystem == "node-pnpm":
        env["NPM_CONFIG_OFFLINE"] = "true"
        env["COREPACK_ENABLE_NETWORK"] = "0"
        env["PNPM_HOME"] = "/tmp/pnpm-home"
        if has_deps:
            env["NODE_PATH"] = _node_path_value(node_paths)
    elif ecosystem == "node-npm":
        env["NPM_CONFIG_OFFLINE"] = "true"
        env["NPM_CONFIG_CACHE"] = "/tmp/npm-cache"
        if has_deps:
            env["NODE_PATH"] = _node_path_value(node_paths)

    if extra_env:
        for key, value in sorted(extra_env.items()):
            if not SAFE_ENV_KEY_RE.fullmatch(key):
                raise SandboxError(f"invalid container environment variable name {key!r}")
            env[key] = str(value)

    return [f"{key}={env[key]}" for key in sorted(env)]


def container_env_assignments(
    ecosystem: str,
    deps_dir: Path | None,
    *,
    extra_env: Mapping[str, str] | None = None,
) -> list[str]:
    """Return the exact `env -i` assignments `build_docker_command` uses for these deps."""
    has_deps = False
    node_paths: list[str] | None = None
    if deps_dir is not None:
        resolved_deps = Path(deps_dir).expanduser().resolve()
        if resolved_deps.is_dir():
            has_deps = True
            if ecosystem in ("node-npm", "node-pnpm"):
                node_paths = discover_node_module_paths(resolved_deps) or None
    return build_container_env(
        ecosystem, has_deps=has_deps, extra_env=extra_env, node_paths=node_paths
    )


def _node_path_value(node_paths: Sequence[str] | None) -> str:
    if not node_paths:
        return "/deps/node_modules"
    for entry in node_paths:
        if ":" in entry or not entry.startswith("/deps/") or ".." in entry.split("/"):
            raise SandboxError(f"invalid NODE_PATH entry {entry!r}")
    return ":".join(node_paths)


def build_docker_command(
    *,
    ecosystem: str,
    repo_path: Path,
    command: Sequence[str],
    image: str | None = None,
    container_name: str | None = None,
    deps_dir: Path | None = None,
    peer_repos: Mapping[str, Path] | None = None,
    out_volume: str | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> tuple[list[str], str]:
    """Assemble the hardened `docker run` argv for one offline sandbox invocation.

    `/out` is always kernel-bounded: a 16 MiB `--tmpfs` by default, or the named
    ephemeral 16 MiB tmpfs volume `out_volume`. No writable host path is mounted.
    """
    if ecosystem not in SUPPORTED_ECOSYSTEMS:
        raise SandboxError(
            f"unsupported ecosystem {ecosystem!r}; expected one of {', '.join(SUPPORTED_ECOSYSTEMS)}"
        )
    if not command:
        raise SandboxError("container command must not be empty")
    resolved_repo = Path(repo_path).expanduser().resolve()
    if not resolved_repo.is_dir():
        raise SandboxError(f"target repo path does not exist or is not a directory: {resolved_repo}")

    chosen_image = image or DEFAULT_IMAGES[ecosystem]
    cname = container_name or f"sa-sandbox-{os.getpid()}-{secrets.token_hex(6)}"

    argv: list[str] = [
        "docker",
        "run",
        PULL_FLAG,
        LOG_DRIVER_FLAG,
        "--rm",
        "--name",
        cname,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        DOCKER_USER,
        "--memory",
        DOCKER_MEMORY,
        "--memory-swap",
        DOCKER_MEMORY_SWAP,
        "--cpus",
        DOCKER_CPUS,
        "--pids-limit",
        DOCKER_PIDS_LIMIT,
        "--ulimit",
        DOCKER_ULIMIT_FSIZE,
        "--tmpfs",
        TMPFS_TMP_SPEC,
    ]

    # Separate bounded exec tmpfs strictly for rust-cargo so `cargo test --offline`
    # can execute compiled test binaries while /tmp stays noexec and /src + /cargo-vendor stay :ro.
    if ecosystem == "rust-cargo":
        argv.extend(["--tmpfs", TMPFS_WORK_EXEC_SPEC])

    if out_volume is None:
        argv.extend(["--tmpfs", TMPFS_OUT_SPEC])
    else:
        if not SAFE_DOCKER_NAME_RE.fullmatch(out_volume):
            raise SandboxError(f"invalid /out volume name {out_volume!r}")
        argv.extend(["-v", f"{out_volume}:/out:rw"])

    argv.extend(["-v", f"{resolved_repo}:/src:ro"])

    if deps_dir is not None:
        resolved_deps = Path(deps_dir).expanduser().resolve()
        if resolved_deps.is_dir():
            mount_target = "/cargo-vendor" if ecosystem == "rust-cargo" else "/deps"
            argv.extend(["-v", f"{resolved_deps}:{mount_target}:ro"])

    for slug, host_path in sorted((peer_repos or {}).items()):
        validate_safe_identifier(slug, label="peer-repo slug")
        resolved_peer = Path(host_path).expanduser().resolve()
        if not resolved_peer.is_dir():
            raise SandboxError(
                f"peer-repo {slug!r} path is not an existing directory: {resolved_peer}"
            )
        argv.extend(["-v", f"{resolved_peer}:/peers/{slug}:ro"])

    argv.extend(["-w", "/src", chosen_image, "env", "-i"])
    argv.extend(container_env_assignments(ecosystem, deps_dir, extra_env=extra_env))
    argv.extend(list(command))
    return argv, cname


DOCKER_RM_TIMEOUT: float = 30.0


def _force_remove_container(
    container_name: str,
    *,
    timeout: float = DOCKER_RM_TIMEOUT,
    attempts: int = 2,
    retry_delay: float = 1.0,
) -> bool:
    """Force-remove a container by name; best-effort cleanup for timeout/finally paths.

    Returns True when the container is gone (removed, or Docker reports no such
    container). Any other failure, including a hung `docker rm -f`, is retried up to
    `attempts` times in total.
    """
    for attempt in range(attempts):
        try:
            completed = subprocess.run(
                ["docker", "rm", "-f", container_name],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError):
            completed = None
        if completed is not None and (
            completed.returncode == 0 or "no such container" in (completed.stderr or "").lower()
        ):
            return True
        if attempt + 1 < attempts:
            time.sleep(retry_delay)
    return False


@dataclasses.dataclass(frozen=True)
class _BoundedOutput:
    stdout: bytes
    stderr: bytes
    timed_out: bool
    overflow: bool


def _close_pipes(proc: subprocess.Popen[bytes]) -> None:
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def _drain_bounded(
    proc: subprocess.Popen[bytes],
    *,
    deadline: float,
    max_stdout: int,
    max_stderr: int,
) -> _BoundedOutput:
    """Read the child's stdout and stderr incrementally, never holding more than the caps.

    Stops at EOF on both pipes, at the monotonic `deadline` (`timed_out`), or as soon
    as either stream produces more than its cap (`overflow`; the kept prefix is the
    cap). Never calls `communicate()`. Both pipes are closed before returning.
    """
    stdout_buf = bytearray()
    stderr_buf = bytearray()
    buffers: dict[int, bytearray] = {}
    caps: dict[int, int] = {}
    selector = selectors.DefaultSelector()
    timed_out = overflow = False
    try:
        for stream, buf, cap in (
            (proc.stdout, stdout_buf, max_stdout),
            (proc.stderr, stderr_buf, max_stderr),
        ):
            if stream is None:
                continue
            fd = stream.fileno()
            os.set_blocking(fd, False)
            buffers[fd] = buf
            caps[fd] = cap
            selector.register(fd, selectors.EVENT_READ)
        while selector.get_map() and not overflow:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            for key, _ in selector.select(timeout=min(remaining, 0.5)):
                fd = int(key.fd)
                try:
                    chunk = os.read(fd, PIPE_READ_CHUNK)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""
                if not chunk:
                    selector.unregister(fd)
                    continue
                buf = buffers[fd]
                room = caps[fd] - len(buf)
                if len(chunk) > room:
                    buf += chunk[: max(room, 0)]
                    overflow = True
                    break
                buf += chunk
    finally:
        selector.close()
        _close_pipes(proc)
    return _BoundedOutput(
        stdout=bytes(stdout_buf), stderr=bytes(stderr_buf), timed_out=timed_out, overflow=overflow
    )


def _kill_and_reap(proc: subprocess.Popen[bytes], *, timeout: float = 30.0) -> None:
    """Close the pipes, kill the `docker run` client, and reap it with a bounded wait.

    Never calls `communicate()`: a client still holding a flooding container's output
    must not be read into host memory.
    """
    _close_pipes(proc)
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        pass


def _force_remove_volume(
    volume_name: str,
    *,
    timeout: float = DOCKER_RM_TIMEOUT,
    attempts: int = 2,
    retry_delay: float = 1.0,
) -> bool:
    """Force-remove an ephemeral volume (`docker volume rm -f`), retrying once."""
    for attempt in range(attempts):
        try:
            completed = subprocess.run(
                ["docker", "volume", "rm", "-f", volume_name],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError):
            completed = None
        if completed is not None and (
            completed.returncode == 0 or "no such volume" in (completed.stderr or "").lower()
        ):
            return True
        if attempt + 1 < attempts:
            time.sleep(retry_delay)
    return False


def _docker_checked(argv: Sequence[str], *, what: str, timeout: float = DOCKER_CLI_TIMEOUT) -> str:
    """Run a trusted docker CLI step and raise `SandboxError` on failure."""
    try:
        completed = subprocess.run(
            list(argv), capture_output=True, text=True, check=False, timeout=timeout
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SandboxError(f"failed to {what}: {exc}") from exc
    if completed.returncode != 0:
        raise SandboxError(
            f"failed to {what} (exit {completed.returncode}): {completed.stderr.strip()}"
        )
    return completed.stdout


def build_out_volume_create_command(volume_name: str) -> list[str]:
    """Build the `docker volume create` argv for the ephemeral 16 MiB `/out` tmpfs volume."""
    if not SAFE_DOCKER_NAME_RE.fullmatch(volume_name):
        raise SandboxError(f"invalid /out volume name {volume_name!r}")
    return [
        "docker",
        "volume",
        "create",
        "--driver",
        "local",
        "--opt",
        "type=tmpfs",
        "--opt",
        "device=tmpfs",
        "--opt",
        f"o={OUT_VOLUME_OPTIONS}",
        volume_name,
    ]


def build_holder_command(holder_name: str, volume_name: str, image: str) -> list[str]:
    """Build the inert read-only holder that keeps the `/out` tmpfs mounted after target exit."""
    for value, label in ((holder_name, "holder container"), (volume_name, "/out volume")):
        if not SAFE_DOCKER_NAME_RE.fullmatch(value):
            raise SandboxError(f"invalid {label} name {value!r}")
    return [
        "docker",
        "run",
        PULL_FLAG,
        LOG_DRIVER_FLAG,
        "-d",
        "--rm",
        "--name",
        holder_name,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        DOCKER_USER,
        "--memory",
        HOLDER_MEMORY,
        "--pids-limit",
        HOLDER_PIDS_LIMIT,
        "-v",
        f"{volume_name}:/out:ro",
        image,
        "sleep",
        HOLDER_SLEEP_SECONDS,
    ]


def inspect_holder_artifact(
    holder_name: str,
    parts: Sequence[str],
    *,
    max_file_bytes: int = MAX_ARTIFACT_FILE_BYTES,
) -> int | None:
    """Inspect one allowlisted `/out` path inside the read-only holder with `stat` (no follow).

    Returns the verified size, or None when the path (or a parent) does not exist.
    Rejects symlinked or non-directory parent segments, a non-regular leaf, a link
    count other than one, and a size above `max_file_bytes`.
    """
    paths = ["/out/" + "/".join(parts[: idx + 1]) for idx in range(len(parts))]
    try:
        completed = subprocess.run(
            [
                "docker",
                "exec",
                "--user",
                DOCKER_USER,
                "--env",
                "LC_ALL=C",
                holder_name,
                "stat",
                "-c",
                "%n|%F|%h|%s",
                "--",
                *paths,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=DOCKER_CLI_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ArtifactPromotionError(f"could not inspect {paths[-1]} in holder: {exc}") from exc
    info: dict[str, tuple[str, int, int]] = {}
    for line in completed.stdout.splitlines():
        fields = line.rsplit("|", 3)
        if len(fields) != 4:
            raise ArtifactPromotionError(f"unparseable holder stat output {line!r}")
        name, kind, nlink, size = fields
        try:
            info[name] = (kind, int(nlink), int(size))
        except ValueError as exc:
            raise ArtifactPromotionError(f"unparseable holder stat output {line!r}") from exc
    if completed.returncode != 0 and "no such file or directory" not in completed.stderr.lower():
        raise ArtifactPromotionError(
            f"holder inspection of {paths[-1]} failed (exit {completed.returncode}): "
            f"{completed.stderr.strip()}"
        )
    for idx, path in enumerate(paths):
        if path not in info:
            return None
        kind, nlink, size = info[path]
        if idx < len(paths) - 1:
            if kind != "directory":
                raise ArtifactPromotionError(
                    f"refused {paths[-1]}: path segment {path} is a {kind}, not a directory"
                )
            continue
        if kind not in ("regular file", "regular empty file"):
            raise ArtifactPromotionError(f"refused {path}: {kind} is not a regular file")
        if nlink != 1:
            raise ArtifactPromotionError(f"refused {path}: link count {nlink} is not 1")
        if size > max_file_bytes:
            raise ArtifactPromotionError(
                f"refused {path}: {size} bytes exceeds per-file limit {max_file_bytes}"
            )
        return size
    return None


def _read_bounded_stream(argv: Sequence[str], *, limit: int, timeout: float) -> tuple[int, bytes, str]:
    """Run `argv`, reading at most `limit` bytes of stdout; kill on overflow or deadline."""
    proc = subprocess.Popen(
        list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    deadline = time.monotonic() + timeout
    try:
        captured = _drain_bounded(
            proc, deadline=deadline, max_stdout=limit, max_stderr=DOCKER_CLI_STDERR_MAX_BYTES
        )
        if captured.overflow or captured.timed_out:
            _kill_and_reap(proc, timeout=DOCKER_CLI_TIMEOUT)
        else:
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                _kill_and_reap(proc, timeout=DOCKER_CLI_TIMEOUT)
    finally:
        if proc.poll() is None:
            _kill_and_reap(proc, timeout=DOCKER_CLI_TIMEOUT)
    if captured.overflow:
        raise ArtifactPromotionError(f"docker cp stream exceeded {limit} bytes")
    returncode = proc.returncode if proc.returncode is not None else 1
    return returncode, captured.stdout, captured.stderr.decode("utf-8", "replace")


def extract_single_regular_file(
    tar_bytes: bytes,
    *,
    expected_name: str,
    expected_size: int,
    max_file_bytes: int = MAX_ARTIFACT_FILE_BYTES,
) -> bytes:
    """Parse a `docker cp` tar stream in memory; return the bytes of its single regular file.

    Rejects any archive that is not exactly one regular-file member named
    `expected_name` of `expected_size` bytes (symlinks, hardlinks, directories,
    devices, FIFOs, or extra members). Nothing is written to disk.
    """
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as archive:
            members = archive.getmembers()
            if len(members) != 1:
                raise ArtifactPromotionError(
                    f"docker cp stream for {expected_name!r} has {len(members)} members, expected 1"
                )
            member = members[0]
            if not member.isreg() or member.islnk() or member.issym():
                raise ArtifactPromotionError(
                    f"docker cp member for {expected_name!r} is not a regular file (type={member.type!r})"
                )
            if member.name != expected_name:
                raise ArtifactPromotionError(
                    f"docker cp member name {member.name!r} does not match {expected_name!r}"
                )
            if member.size != expected_size or member.size > max_file_bytes:
                raise ArtifactPromotionError(
                    f"docker cp member {expected_name!r} size {member.size} does not match the "
                    f"inspected size {expected_size} or exceeds {max_file_bytes}"
                )
            handle = archive.extractfile(member)
            if handle is None:
                raise ArtifactPromotionError(f"docker cp member {expected_name!r} has no data")
            payload = handle.read(max_file_bytes + 1)
    except tarfile.TarError as exc:
        raise ArtifactPromotionError(f"invalid docker cp tar stream for {expected_name!r}: {exc}") from exc
    if len(payload) != expected_size:
        raise ArtifactPromotionError(
            f"docker cp member {expected_name!r} yielded {len(payload)} bytes, expected {expected_size}"
        )
    return payload


def _write_scratch_file(scratch_fd: int, parts: Sequence[str], payload: bytes) -> None:
    """Stage `payload` at `<scratch>/<parts...>` descriptor-relative, exclusive, mode 0600."""
    parent_fd = _walk_or_create_dirs_nofollow(scratch_fd, parts[:-1])
    try:
        fd = os.open(
            parts[-1],
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            mode=0o600,
            dir_fd=parent_fd,
        )
        try:
            view = memoryview(payload)
            written = 0
            while written < len(payload):
                n = os.write(fd, view[written:])
                if n <= 0:
                    raise ArtifactPromotionError("short write while staging artifact")
                written += n
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        os.close(parent_fd)


def _open_promotion_roots(norm_run_dir: Path, agent_id: str) -> tuple[Path, int, int]:
    """Create and retain non-inheritable no-follow fds for a fresh scratch dir and artifacts root."""
    norm_run_dir.mkdir(parents=True, exist_ok=True)
    opened: list[int] = []
    retained: list[int] = []
    scratch_path: Path | None = None
    succeeded = False
    try:
        run_fd = os.open(os.fspath(norm_run_dir), _dir_open_flags())
        opened.append(run_fd)
        scratch_parent_fd = _open_or_create_subdir_nofollow(run_fd, "scratch")
        opened.append(scratch_parent_fd)
        scratch_name = f"{agent_id}-{secrets.token_hex(6)}"
        os.mkdir(scratch_name, mode=0o700, dir_fd=scratch_parent_fd)
        scratch_path = norm_run_dir / "scratch" / scratch_name
        retained.append(os.open(scratch_name, _dir_open_flags(), dir_fd=scratch_parent_fd))
        agents_fd = _open_or_create_subdir_nofollow(run_fd, "agents")
        opened.append(agents_fd)
        agent_fd = _open_or_create_subdir_nofollow(agents_fd, agent_id)
        opened.append(agent_fd)
        retained.append(_open_or_create_subdir_nofollow(agent_fd, "artifacts"))
        for fd in retained:
            os.set_inheritable(fd, False)
        scratch_fd, artifacts_fd = retained
        retained = []
        succeeded = True
        return scratch_path, scratch_fd, artifacts_fd
    except OSError as exc:
        raise SandboxError(f"failed to open promotion roots under {norm_run_dir}: {exc}") from exc
    finally:
        for fd in opened + retained:
            os.close(fd)
        if not succeeded and scratch_path is not None:
            shutil.rmtree(scratch_path, ignore_errors=True)


def promote_allowlisted_from_holder(
    *,
    run_dir: Path,
    agent_id: str,
    holder_name: str,
    allowlist: Sequence[str],
    scratch_fd: int,
    artifacts_fd: int,
    scratch_dir: Path,
    max_file_bytes: int = MAX_ARTIFACT_FILE_BYTES,
    max_agent_bytes: int = MAX_AGENT_ARTIFACTS_BYTES,
    platform_name: str | None = None,
) -> list[Path]:
    """Inspect, extract, stage, and promote ONLY the predeclared allowlist from the holder."""
    allowed = validate_artifact_allowlist(allowlist)
    promoted: list[Path] = []
    for rel in allowed:
        parts = validate_artifact_relpath(rel)
        size = inspect_holder_artifact(holder_name, parts, max_file_bytes=max_file_bytes)
        if size is None:
            continue
        returncode, tar_bytes, err = _read_bounded_stream(
            ["docker", "cp", f"{holder_name}:/out/{rel}", "-"],
            limit=max_file_bytes + TAR_OVERHEAD_BYTES,
            timeout=DOCKER_CP_TIMEOUT,
        )
        if returncode != 0:
            raise ArtifactPromotionError(
                f"docker cp of allowlisted artifact {rel!r} failed (exit {returncode}): {err.strip()}"
            )
        payload = extract_single_regular_file(
            tar_bytes,
            expected_name=parts[-1],
            expected_size=size,
            max_file_bytes=max_file_bytes,
        )
        _write_scratch_file(scratch_fd, parts, payload)
        promoted.append(
            promote_artifact(
                run_dir,
                agent_id,
                scratch_dir,
                rel,
                platform_name=platform_name,
                max_file_bytes=max_file_bytes,
                max_agent_bytes=max_agent_bytes,
                allowlist=allowed,
                src_dir_fd=scratch_fd,
                artifacts_fd=artifacts_fd,
            )
        )
    return promoted


IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def calibrated_image(config: Mapping[str, object]) -> str | None:
    """Image to run when `--image` is omitted: the calibrated local `image_id` when it is
    a valid `sha256:` ID (digest-pinned, immune to tag moves), else the `image` tag."""
    image_id = config.get("image_id")
    if isinstance(image_id, str) and IMAGE_ID_RE.fullmatch(image_id):
        return image_id
    image = config.get("image")
    return image if isinstance(image, str) and image else None


def load_sandbox_config(run_dir: Path) -> dict[str, object]:
    """Load `<run-dir>/env/sandbox-config.json` if present."""
    config_path = run_dir / "env" / "sandbox-config.json"
    if not config_path.is_file():
        return {}
    return json.loads(config_path.read_text(encoding="utf-8"))


def run_sandbox(
    *,
    run_dir: Path,
    repo_path: Path,
    ecosystem: str,
    command: Sequence[str],
    agent_id: str = "verifier",
    image: str | None = None,
    timeout: float = 120.0,
    deps_dir: Path | None = None,
    peer_repos: Mapping[str, Path] | None = None,
    lock_dir: Path | None = None,
    slot_count: int = SLOT_COUNT,
    stage_artifacts: bool = True,
    extra_env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
    allowlist: Sequence[str] | None = None,
    max_file_bytes: int = MAX_ARTIFACT_FILE_BYTES,
    max_agent_bytes: int = MAX_AGENT_ARTIFACTS_BYTES,
) -> SandboxResult:
    """Execute one command inside the hardened offline Docker sandbox.

    Acquires one of `slot_count` host slot locks BEFORE creating any directory or
    file under `scratch/` or `artifacts/`. On slot exhaustion, returns exit 75
    without writing anything. `/out` is a 16 MiB tmpfs; nothing is promoted unless
    a predeclared `allowlist` is given, in which case `/out` is an ephemeral tmpfs
    volume held by a read-only holder container and only allowlisted files are
    promoted after the target exits and is removed. Each of stdout and stderr is read
    incrementally and capped at `MAX_OUTPUT_BYTES`; output beyond the cap, or the
    deadline, kills and reaps the `docker run` client, removes the container, and
    returns exit 138 (output limit) or 124 (timeout) with nothing promoted. Docker
    keeps no daemon-side log (`--log-driver=none`). Containers, the volume, retained
    descriptors, and scratch are always cleaned up in `finally`.
    """
    validate_safe_identifier(agent_id, label="agent_id")
    if timeout <= 0:
        raise SandboxError(f"timeout must be positive, got {timeout!r}")
    allowed = validate_artifact_allowlist(allowlist)
    if allowed and not stage_artifacts:
        raise SandboxError("an artifact allowlist requires stage_artifacts=True")

    norm_run_dir = normalize_firmlink_anchor(run_dir, platform_name=platform_name)
    effective_lock_dir = (
        normalize_firmlink_anchor(lock_dir, platform_name=platform_name)
        if lock_dir is not None
        else default_lock_dir(platform_name=platform_name)
    )

    try:
        slot_index, lock_fd = acquire_slot_lock(effective_lock_dir, slot_count=slot_count)
    except SandboxBusyError as exc:
        return SandboxResult(
            returncode=EXIT_SANDBOX_BUSY,
            stdout="",
            stderr=f"{exc}\n",
            container_name="",
            command=[],
            timed_out=False,
            slot_index=None,
        )

    suffix = f"{os.getpid()}-{secrets.token_hex(4)}"
    container_name = f"sa-sandbox-{agent_id}-{suffix}"
    volume_name = ""
    holder_name = ""
    staging_root: Path | None = None
    scratch_fd: int | None = None
    artifacts_fd: int | None = None
    proc: subprocess.Popen[bytes] | None = None
    timed_out = False
    output_limit_exceeded = False
    container_removed = False
    started = time.monotonic()

    try:
        if allowed:
            # Retain trusted no-follow descriptors BEFORE any target execution.
            staging_root, scratch_fd, artifacts_fd = _open_promotion_roots(norm_run_dir, agent_id)
            volume_name = f"sa-out-{agent_id}-{suffix}"
            holder_name = f"sa-holder-{agent_id}-{suffix}"
            _docker_checked(
                build_out_volume_create_command(volume_name), what="create the /out tmpfs volume"
            )
            _docker_checked(
                build_holder_command(holder_name, volume_name, image or DEFAULT_IMAGES[ecosystem]),
                what="start the /out holder container",
            )

        cmd, container_name = build_docker_command(
            ecosystem=ecosystem,
            repo_path=repo_path,
            command=command,
            image=image,
            container_name=container_name,
            deps_dir=deps_dir,
            peer_repos=peer_repos,
            out_volume=volume_name or None,
            extra_env=extra_env,
        )

        deadline = time.monotonic() + timeout
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        captured = _drain_bounded(
            proc, deadline=deadline, max_stdout=MAX_OUTPUT_BYTES, max_stderr=MAX_OUTPUT_BYTES
        )
        returncode = 1
        if captured.overflow:
            output_limit_exceeded = True
        elif captured.timed_out:
            timed_out = True
        else:
            try:
                waited = proc.wait(timeout=max(0.0, deadline - time.monotonic()))
                returncode = waited if waited is not None else 1
            except subprocess.TimeoutExpired:
                timed_out = True
        if output_limit_exceeded or timed_out:
            _kill_and_reap(proc)
            container_removed = _force_remove_container(container_name)
            returncode = EXIT_OUTPUT_LIMIT if output_limit_exceeded else EXIT_TIMEOUT
        stdout = captured.stdout.decode("utf-8", "replace")
        stderr = captured.stderr.decode("utf-8", "replace")

        promoted: tuple[Path, ...] = ()
        if allowed and not timed_out and not output_limit_exceeded:
            # The target must be gone before anything is read out of /out.
            if not _force_remove_container(container_name):
                raise SandboxError(
                    f"target container {container_name} could not be removed before promotion"
                )
            container_removed = True
            assert scratch_fd is not None and artifacts_fd is not None and staging_root is not None
            promoted = tuple(
                promote_allowlisted_from_holder(
                    run_dir=norm_run_dir,
                    agent_id=agent_id,
                    holder_name=holder_name,
                    allowlist=allowed,
                    scratch_fd=scratch_fd,
                    artifacts_fd=artifacts_fd,
                    scratch_dir=staging_root,
                    max_file_bytes=max_file_bytes,
                    max_agent_bytes=max_agent_bytes,
                    platform_name=platform_name,
                )
            )

        return SandboxResult(
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            container_name=container_name,
            command=cmd,
            timed_out=timed_out,
            slot_index=slot_index,
            promoted_artifacts=promoted,
            duration_seconds=round(time.monotonic() - started, 3),
            out_volume=volume_name,
            holder_container=holder_name,
            output_limit_exceeded=output_limit_exceeded,
        )
    finally:
        proc_running = proc is not None and proc.poll() is None
        if proc_running and proc is not None:
            _kill_and_reap(proc, timeout=5)
        needs_removal = timed_out or output_limit_exceeded or proc_running
        if (needs_removal or (allowed and proc is not None)) and not container_removed:
            _force_remove_container(container_name)
        if holder_name:
            _force_remove_container(holder_name)
        if volume_name:
            _force_remove_volume(volume_name)
        for fd in (scratch_fd, artifacts_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if staging_root is not None and staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)
        release_slot_lock(lock_fd)


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser (requires no credentials or Docker access)."""
    parser = argparse.ArgumentParser(
        prog="sa_sandbox.py",
        description=(
            "Run a target command inside a hardened, offline (--network none, --read-only) "
            "polyglot Docker audit sandbox with 6 host slot locks, kernel-bounded tmpfs "
            "writable space, and allowlist-only O_NOFOLLOW artifact promotion."
        ),
    )
    parser.add_argument(
        "--run-dir",
        type=Path,
        required=True,
        help="Audit run root directory containing env/, locks/, scratch/, and agents/.",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=None,
        help="Target repository path to mount read-only at /src:ro (defaults to sandbox-config.json).",
    )
    parser.add_argument(
        "--ecosystem",
        choices=SUPPORTED_ECOSYSTEMS,
        default=None,
        help="Target ecosystem profile (defaults to sandbox-config.json).",
    )
    parser.add_argument(
        "--agent-id",
        default="verifier",
        help="Safe agent identifier owning promoted artifacts under agents/<id>/artifacts/.",
    )
    parser.add_argument(
        "--image",
        default=None,
        help="Override Docker image (defaults to ecosystem image or sandbox-config.json).",
    )
    parser.add_argument(
        "--deps-dir",
        type=Path,
        default=None,
        help="Optional staged offline dependency directory mounted read-only.",
    )
    parser.add_argument(
        "--peer-repo",
        action="append",
        default=[],
        metavar="SLUG=PATH",
        help="Repeatable read-only sibling repository mount mapped to /peers/<slug>:ro.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Hard wall-clock timeout in seconds before docker rm -f cleanup (default: 120).",
    )
    parser.add_argument(
        "--lock-dir",
        type=Path,
        default=None,
        help=(
            "Override host-wide 6-slot lock directory "
            f"(defaults to ${LOCK_DIR_ENV_VAR} or a per-UID directory in the system temp dir)."
        ),
    )
    parser.add_argument(
        "--no-stage-artifacts",
        action="store_true",
        help="Disable artifact promotion entirely (/out stays a discarded 16 MiB tmpfs).",
    )
    parser.add_argument(
        "--allow-artifact",
        action="append",
        default=[],
        metavar="RELPATH",
        help=(
            "Repeatable predeclared /out-relative artifact path to promote (for example "
            "result.json or sub/result.json). Nothing is promoted without one."
        ),
    )
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Command to execute inside the container (prefix with -- to separate flags).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)

    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("a container command is required after '--'")
    if args.allow_artifact and args.no_stage_artifacts:
        parser.error("--allow-artifact cannot be combined with --no-stage-artifacts")

    config = load_sandbox_config(args.run_dir)
    ecosystem = args.ecosystem or config.get("ecosystem")
    if not isinstance(ecosystem, str) or ecosystem not in SUPPORTED_ECOSYSTEMS:
        parser.error(
            "--ecosystem is required when <run-dir>/env/sandbox-config.json does not specify one"
        )

    repo_raw = args.repo or config.get("repo_path")
    if not repo_raw:
        parser.error(
            "--repo is required when <run-dir>/env/sandbox-config.json does not specify repo_path"
        )
    repo_path = Path(str(repo_raw))

    image = args.image or calibrated_image(config)
    deps_raw = args.deps_dir or config.get("deps_dir")
    deps_dir = Path(str(deps_raw)) if deps_raw else None

    peers: dict[str, Path] = {}
    config_peers = config.get("peer_repos")
    if isinstance(config_peers, dict):
        for slug, host_path in config_peers.items():
            peers[str(slug)] = Path(str(host_path))
    peers.update(parse_peer_repos(args.peer_repo))

    try:
        result = run_sandbox(
            run_dir=args.run_dir,
            repo_path=repo_path,
            ecosystem=ecosystem,
            command=command,
            agent_id=args.agent_id,
            image=image,
            timeout=args.timeout,
            deps_dir=deps_dir,
            peer_repos=peers,
            lock_dir=args.lock_dir,
            stage_artifacts=not args.no_stage_artifacts,
            allowlist=args.allow_artifact or None,
        )
    except SandboxError as exc:
        sys.stderr.write(f"sa_sandbox error: {exc}\n")
        return 2

    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.stderr:
        sys.stderr.write(result.stderr)
    if result.output_limit_exceeded:
        sys.stderr.write(
            f"\nsa_sandbox: target output exceeded {MAX_OUTPUT_BYTES} bytes on one stream; "
            "container killed and nothing promoted\n"
        )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
