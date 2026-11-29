#!/usr/bin/env python3
"""Hardened polyglot offline Docker sandbox runner for multi-agent security audits.

Runs untrusted target code or test harnesses inside an ephemeral, zero-egress
Docker container (`--network none --read-only --cap-drop ALL`) with OS-enforced
cgroup memory, CPU, PID, and file-size limits, 6 host-wide concurrency slots,
read-only peer repository mounts, and 11-step descriptor-relative `O_NOFOLLOW`
artifact promotion.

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
import shutil
import stat
import subprocess
import sys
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

MAX_ARTIFACT_FILE_BYTES: int = 256 * 1024  # 256 KiB per promoted file
MAX_AGENT_ARTIFACTS_BYTES: int = 4 * 1024 * 1024  # 4 MiB cumulative per agent

DOCKER_USER: str = "65534:65534"
DOCKER_MEMORY: str = "1g"
DOCKER_MEMORY_SWAP: str = "1g"
DOCKER_CPUS: str = "1"
DOCKER_PIDS_LIMIT: str = "64"
DOCKER_ULIMIT_FSIZE: str = "fsize=67108864:67108864"
TMPFS_TMP_SPEC: str = "/tmp:rw,noexec,nosuid,nodev,size=128m"
TMPFS_WORK_EXEC_SPEC: str = "/work-exec:rw,exec,nosuid,nodev,size=512m"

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


def promote_artifact(
    run_dir: Path,
    agent_id: str,
    source_dir: Path,
    rel_name: str,
    *,
    platform_name: str | None = None,
    max_file_bytes: int = MAX_ARTIFACT_FILE_BYTES,
    max_agent_bytes: int = MAX_AGENT_ARTIFACTS_BYTES,
) -> Path:
    """Promote one staging file into `<run-dir>/agents/<agent-id>/artifacts/<rel-name>`.

    Enforces all 11 descriptor-relative `O_NOFOLLOW` promotion invariants:
      1. Validate `agent_id` and single-component `rel_name` (no traversal/separators).
      2. Normalize macOS root firmlink anchor (`/var -> /private/var`) and open
         `run_dir` with `O_DIRECTORY | O_NOFOLLOW`.
      3. Open/create `agents`, `<agent_id>`, and `artifacts` strictly descriptor-relative
         with `O_DIRECTORY | O_NOFOLLOW` (rejects symlinked `agents/<id>`).
      4. Normalize and open `source_dir` with `O_DIRECTORY | O_NOFOLLOW`.
      5. Open `rel_name` relative to `source_dir` with `O_RDONLY | O_NOFOLLOW | O_NONBLOCK`.
      6. `os.fstat(src_fd)` must be a regular file (`stat.S_ISREG`).
      7. `st_nlink == 1` (rejects hardlinks).
      8. Per-file size cap (`<= 256 KiB` checked via `fstat` and bounded read).
      9. Cumulative per-agent artifacts cap (`<= 4 MiB` across `artifacts` dir).
     10. Atomic duplicate rejection (`O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW`).
     11. Write verified bytes, `os.fsync`, post-write `fstat` verification, and
         descriptor cleanup in `finally`.
    """
    # Step 1: Validate agent identifier and single-component relative filename.
    try:
        validate_safe_identifier(agent_id, label="agent_id")
    except SandboxError as exc:
        raise ArtifactPromotionError(str(exc)) from exc
    validate_safe_filename(rel_name)

    # Step 2: Normalize macOS firmlink anchor and open run_dir without following symlinks.
    norm_run_dir = normalize_firmlink_anchor(run_dir, platform_name=platform_name)
    norm_source_dir = normalize_firmlink_anchor(source_dir, platform_name=platform_name)

    run_fd: int | None = None
    agents_fd: int | None = None
    agent_fd: int | None = None
    artifacts_fd: int | None = None
    src_dir_fd: int | None = None
    src_fd: int | None = None
    dst_fd: int | None = None
    dst_created = False

    try:
        try:
            run_fd = os.open(os.fspath(norm_run_dir), _dir_open_flags())
        except OSError as exc:
            raise ArtifactPromotionError(
                f"run_dir {norm_run_dir} could not be opened without following symlinks: {exc}"
            ) from exc
        if not stat.S_ISDIR(os.fstat(run_fd).st_mode):
            raise ArtifactPromotionError(f"run_dir {norm_run_dir} is not a directory")

        # Step 3: Descriptor-relative O_NOFOLLOW walk for agents/<agent_id>/artifacts.
        agents_fd = _open_or_create_subdir_nofollow(run_fd, "agents")
        agent_fd = _open_or_create_subdir_nofollow(agents_fd, agent_id)
        artifacts_fd = _open_or_create_subdir_nofollow(agent_fd, "artifacts")

        # Step 4: Open source_dir with O_DIRECTORY | O_NOFOLLOW (descriptor-relative when under run_dir).
        try:
            if norm_source_dir == norm_run_dir:
                src_dir_fd = os.dup(run_fd)
            elif norm_source_dir.is_relative_to(norm_run_dir):
                rel_parts = norm_source_dir.relative_to(norm_run_dir).parts
                cur_fd = os.dup(run_fd)
                try:
                    for part in rel_parts:
                        nxt_fd = os.open(part, _dir_open_flags(), dir_fd=cur_fd)
                        os.close(cur_fd)
                        cur_fd = nxt_fd
                    src_dir_fd = cur_fd
                    cur_fd = None
                finally:
                    if cur_fd is not None:
                        os.close(cur_fd)
            else:
                src_dir_fd = os.open(os.fspath(norm_source_dir), _dir_open_flags())
        except OSError as exc:
            raise ArtifactPromotionError(
                f"source_dir {norm_source_dir} could not be opened without following symlinks: {exc}"
            ) from exc
        if not stat.S_ISDIR(os.fstat(src_dir_fd).st_mode):
            raise ArtifactPromotionError(f"source_dir {norm_source_dir} is not a directory")

        # Step 5: Open source file descriptor-relative with O_NOFOLLOW | O_NONBLOCK.
        src_flags = os.O_RDONLY | os.O_NOFOLLOW
        if hasattr(os, "O_NONBLOCK"):
            src_flags |= os.O_NONBLOCK
        try:
            src_fd = os.open(rel_name, src_flags, dir_fd=src_dir_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.EMLINK):
                raise ArtifactPromotionError(
                    f"refused symlink artifact {rel_name!r} in {norm_source_dir}"
                ) from exc
            raise ArtifactPromotionError(
                f"failed to open artifact {rel_name!r}: {exc}"
            ) from exc

        # Step 6: Regular file only (via fstat on opened descriptor).
        src_stat = os.fstat(src_fd)
        if not stat.S_ISREG(src_stat.st_mode):
            raise ArtifactPromotionError(
                f"refused non-regular artifact {rel_name!r} (mode={oct(src_stat.st_mode)})"
            )

        # Step 7: No hardlinks (st_nlink must equal 1).
        if src_stat.st_nlink != 1:
            raise ArtifactPromotionError(
                f"refused hardlinked artifact {rel_name!r} (st_nlink={src_stat.st_nlink})"
            )

        # Step 8: Enforce 256 KiB per-file limit via fstat and bounded read.
        if src_stat.st_size > max_file_bytes:
            raise ArtifactPromotionError(
                f"artifact {rel_name!r} exceeds per-file limit "
                f"({src_stat.st_size} > {max_file_bytes} bytes)"
            )
        chunks: list[bytes] = []
        total_read = 0
        while True:
            chunk = os.read(src_fd, min(65536, max_file_bytes + 1 - total_read))
            if not chunk:
                break
            total_read += len(chunk)
            if total_read > max_file_bytes:
                raise ArtifactPromotionError(
                    f"artifact {rel_name!r} exceeded per-file limit during read "
                    f"(>{max_file_bytes} bytes)"
                )
            chunks.append(chunk)
        payload = b"".join(chunks)

        # Step 9: Enforce 4 MiB cumulative per-agent cap across artifacts/.
        existing_bytes = 0
        for existing_name in os.listdir(artifacts_fd):
            existing_stat = os.stat(existing_name, dir_fd=artifacts_fd, follow_symlinks=False)
            if not stat.S_ISREG(existing_stat.st_mode):
                raise ArtifactPromotionError(
                    f"unexpected non-regular entry {existing_name!r} inside artifacts directory"
                )
            existing_bytes += existing_stat.st_size
        if existing_bytes + len(payload) > max_agent_bytes:
            raise ArtifactPromotionError(
                f"promoting {rel_name!r} ({len(payload)} bytes) would exceed cumulative "
                f"per-agent cap ({existing_bytes + len(payload)} > {max_agent_bytes} bytes)"
            )

        # Step 10: Atomic destination creation rejecting duplicates and symlinks.
        dst_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        try:
            dst_fd = os.open(rel_name, dst_flags, mode=0o600, dir_fd=artifacts_fd)
            dst_created = True
        except FileExistsError as exc:
            raise ArtifactPromotionError(
                f"refused duplicate artifact {rel_name!r}: destination already exists"
            ) from exc
        except OSError as exc:
            raise ArtifactPromotionError(
                f"failed to create destination artifact {rel_name!r}: {exc}"
            ) from exc

        # Step 11: Write verified payload, fsync, and verify destination fstat.
        view = memoryview(payload)
        written = 0
        while written < len(payload):
            n = os.write(dst_fd, view[written:])
            if n <= 0:
                raise ArtifactPromotionError(f"short write while promoting {rel_name!r}")
            written += n
        os.fsync(dst_fd)
        dst_stat = os.fstat(dst_fd)
        if not stat.S_ISREG(dst_stat.st_mode) or dst_stat.st_nlink != 1 or dst_stat.st_size != len(payload):
            raise ArtifactPromotionError(
                f"post-write verification failed for promoted artifact {rel_name!r}"
            )

        return norm_run_dir / "agents" / agent_id / "artifacts" / rel_name
    except Exception:
        if dst_created and artifacts_fd is not None:
            try:
                os.unlink(rel_name, dir_fd=artifacts_fd)
            except OSError:
                pass
        raise
    finally:
        for fd in (dst_fd, src_fd, src_dir_fd, artifacts_fd, agent_fd, agents_fd, run_fd):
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
) -> list[Path]:
    """Promote every file inside `source_dir` through the 11-step promoter."""
    norm_source = normalize_firmlink_anchor(source_dir, platform_name=platform_name)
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
    staging_out_dir: Path | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> tuple[list[str], str]:
    """Assemble the hardened `docker run` argv for one offline sandbox invocation."""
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

    argv.extend(["-v", f"{resolved_repo}:/src:ro"])

    has_deps = False
    node_paths: list[str] | None = None
    if deps_dir is not None:
        resolved_deps = Path(deps_dir).expanduser().resolve()
        if resolved_deps.is_dir():
            has_deps = True
            mount_target = "/cargo-vendor" if ecosystem == "rust-cargo" else "/deps"
            argv.extend(["-v", f"{resolved_deps}:{mount_target}:ro"])
            if ecosystem in ("node-npm", "node-pnpm"):
                node_paths = discover_node_module_paths(resolved_deps) or None

    for slug, host_path in sorted((peer_repos or {}).items()):
        validate_safe_identifier(slug, label="peer-repo slug")
        resolved_peer = Path(host_path).expanduser().resolve()
        if not resolved_peer.is_dir():
            raise SandboxError(
                f"peer-repo {slug!r} path is not an existing directory: {resolved_peer}"
            )
        argv.extend(["-v", f"{resolved_peer}:/peers/{slug}:ro"])

    if staging_out_dir is not None:
        resolved_out = Path(staging_out_dir).expanduser().resolve()
        argv.extend(["-v", f"{resolved_out}:/out:rw"])

    argv.extend(["-w", "/src", chosen_image, "env", "-i"])
    argv.extend(
        build_container_env(
            ecosystem, has_deps=has_deps, extra_env=extra_env, node_paths=node_paths
        )
    )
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


def _kill_and_reap(proc: subprocess.Popen[str], *, timeout: float = 30.0) -> tuple[str, str]:
    """Kill the `docker run` client and collect its output before container cleanup."""
    try:
        proc.kill()
    except OSError:
        pass
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return "", ""
    return stdout or "", stderr or ""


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
) -> SandboxResult:
    """Execute one command inside the hardened offline Docker sandbox.

    Acquires one of `slot_count` host slot locks BEFORE creating any directory or
    file under `scratch/` or `artifacts/`. On slot exhaustion, returns exit 75
    without writing anything to `scratch/` or `artifacts/`. On timeout, kills and
    reaps the `docker run` client first, then removes the named container via
    `docker rm -f` (retried once) and returns exit 124.
    """
    validate_safe_identifier(agent_id, label="agent_id")
    if timeout <= 0:
        raise SandboxError(f"timeout must be positive, got {timeout!r}")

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

    staging_root: Path | None = None
    staging_out: Path | None = None
    container_name = f"sa-sandbox-{agent_id}-{os.getpid()}-{secrets.token_hex(4)}"
    proc: subprocess.Popen[str] | None = None
    timed_out = False
    container_removed = False
    started = time.monotonic()

    try:
        if stage_artifacts:
            scratch_parent = norm_run_dir / "scratch"
            scratch_parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            staging_root = scratch_parent / f"{agent_id}-{secrets.token_hex(6)}"
            staging_root.mkdir(mode=0o700, exist_ok=False)
            staging_out = staging_root / "out"
            staging_out.mkdir(mode=0o777, exist_ok=False)
            # Container runs as 65534:65534 and writes to bind-mounted /out.
            os.chmod(staging_out, 0o777)

        cmd, container_name = build_docker_command(
            ecosystem=ecosystem,
            repo_path=repo_path,
            command=command,
            image=image,
            container_name=container_name,
            deps_dir=deps_dir,
            peer_repos=peer_repos,
            staging_out_dir=staging_out,
            extra_env=extra_env,
        )

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
            returncode = proc.returncode if proc.returncode is not None else 1
        except subprocess.TimeoutExpired:
            timed_out = True
            stdout, stderr = _kill_and_reap(proc)
            container_removed = _force_remove_container(container_name)
            returncode = EXIT_TIMEOUT

        promoted: tuple[Path, ...] = ()
        if staging_out is not None and not timed_out:
            promoted = tuple(
                promote_directory(
                    norm_run_dir,
                    agent_id,
                    staging_out,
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
        )
    finally:
        proc_running = proc is not None and proc.poll() is None
        if proc_running and proc is not None:
            _kill_and_reap(proc, timeout=5)
        if (timed_out or proc_running) and not container_removed:
            _force_remove_container(container_name)
        if staging_root is not None and staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)
        release_slot_lock(lock_fd)


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser (requires no credentials or Docker access)."""
    parser = argparse.ArgumentParser(
        prog="sa_sandbox.py",
        description=(
            "Run a target command inside a hardened, offline (--network none, --read-only) "
            "polyglot Docker audit sandbox with 6 host slot locks and O_NOFOLLOW artifact promotion."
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
        help="Do not bind-mount a writable /out staging directory for artifact promotion.",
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

    image = args.image or (config.get("image") if isinstance(config.get("image"), str) else None)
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
        )
    except SandboxError as exc:
        sys.stderr.write(f"sa_sandbox error: {exc}\n")
        return 2

    if result.stdout:
        sys.stdout.write(result.stdout)
    if result.stderr:
        sys.stderr.write(result.stderr)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
