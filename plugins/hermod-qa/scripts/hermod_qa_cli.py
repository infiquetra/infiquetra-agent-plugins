#!/usr/bin/env python3
"""hermod-qa: onboard a repository to team-hermod, hand it a QA request, and replay a repro.

Run from the hermod-qa package root (or with the full path to this file):

    python3 scripts/hermod_qa_cli.py manifest init --repository infiquetra/NAME --archetype web
    python3 scripts/hermod_qa_cli.py manifest validate [--allowlist FILE]... .qa/manifest.yaml
    python3 scripts/hermod_qa_cli.py dispatch --request request.json [--manifest PATH]
    python3 scripts/hermod_qa_cli.py repro verify manifest.json --bundle DIR
    python3 scripts/hermod_qa_cli.py repro stage manifest.json --bundle DIR --into DIR
    python3 scripts/hermod_qa_cli.py repro run manifest.json --bundle DIR --into DIR

Nothing here touches the network, GitHub or AWS. ``dispatch`` prints an issue envelope for the
caller to file; ``repro`` reads a bundle that is already on disk.

Exit status
    manifest validate / init: 0 valid, 1 invalid, 2 setup error (team-hermod's validator's codes).
    dispatch: 0 envelope printed, 1 request refused, 2 setup error.
    repro: 0 verified (``run``: the repro passed in every run, so the defect is gone), 1 (``run``
    only) the repro reproduced in at least one run, 2 rejected before anything was staged or run.

Contracts this file follows, pinned to infiquetra/team-hermod at 3853f28:

- ``schemas/qa-manifest.v1.json`` (team-hermod#58), vendored byte for byte as
  ``references/qa-manifest.v1.json`` with its SHA-256 pinned below. The rule checks are ported
  from ``tools/cartographer/manifest_validator.py``. One difference: team-hermod checks hosts
  against its exact nonprod host allowlist, which lives in that repository. Here the exact
  allowlist is checked only when one is given (``--allowlist`` or ``HERMOD_SCOPE_ALLOWLIST``);
  without it hosts still need a nonprod marker label and may not carry a production marker,
  and team-hermod's intake check remains the authority.
- The intake issue shape in ``docs/intake/README.md`` (Path A2) and the ``Bench tags:`` line in
  ``docs/intake/verify-handoff-contract.md``.
- The signed repro manifest in ``tools/repro/clean_reset_runner.py`` (team-hermod#60): the same
  canonical payload, HMAC-SHA256 signature block, trusted origins and rejection codes. Keys come
  from ``HERMOD_REPRO_SIGNING_KEY`` (hex, at least 32 bytes) and ``HERMOD_REPRO_SIGNING_KEY_ID``.
  The hygiene scrubber team-hermod runs before signing is not repeated: the signature covers
  every digest, so a verified file is byte for byte what team-hermod checked.

``manifest`` needs PyYAML and jsonschema. ``dispatch`` needs PyYAML only with ``--manifest``.
``repro`` uses the standard library only.
"""

from __future__ import annotations

import argparse
import errno
import functools
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import stat
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

UPSTREAM = "infiquetra/team-hermod@3853f28"
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = PACKAGE_ROOT / "references" / "qa-manifest.v1.json"
SCHEMA_SHA256 = "4dd6e0dcd4176ad8ca41d39e3e990c5a3957d7da287ae0310b9423ffac6d0f0c"
ALLOWLIST_ENV = "HERMOD_SCOPE_ALLOWLIST"

# ---------------------------------------------------------------------- shared contract values
# Copied from team-hermod tools/cartographer/__init__.py; a test keeps them in step with the
# vendored schema.

ARCHETYPES: tuple[str, ...] = (
    "web",
    "api",
    "ios",
    "ipados",
    "android",
    "wearos",
    "garmin-ciq",
    "macos-gpui",
    "tui-cli",
    "bevy-game",
    "unity-game",
    "voice-audio",
    "vision-ai",
    "llm-eval",
    "library-contract",
)
BENCH_TAGS: tuple[str, ...] = (
    "env:web-box",
    "env:linux-runner",
    "env:aws-nonprod",
    "env:ios-sim",
    "env:ios-device",
    "env:ipados-device",
    "env:android-pixel",
    "env:mac-safari",
    "env:audio-mic",
    "env:macos-intel",
    "env:liquid-visual",
    "env:utm-macos",
)
PHYSICAL_TAGS = frozenset(
    {"env:ios-device", "env:ipados-device", "env:android-pixel", "env:audio-mic", "env:macos-intel"}
)
TAG_RUNTIMES: dict[str, frozenset[str]] = {
    "env:web-box": frozenset({"browser"}),
    "env:mac-safari": frozenset({"browser"}),
    "env:linux-runner": frozenset({"host-native", "http", "offline"}),
    "env:aws-nonprod": frozenset({"http"}),
    "env:ios-sim": frozenset({"simulator"}),
    "env:liquid-visual": frozenset({"simulator"}),
    "env:utm-macos": frozenset({"vm-guest"}),
    **{tag: frozenset({"physical-device"}) for tag in sorted(PHYSICAL_TAGS)},
}
ARCHETYPE_TARGETS: dict[str, tuple[tuple[str, str], ...]] = {
    "web": (("env:web-box", "browser"),),
    "api": (("env:linux-runner", "http"),),
    "ios": (("env:ios-sim", "simulator"), ("env:ios-device", "physical-device")),
    "ipados": (("env:ios-sim", "simulator"), ("env:ipados-device", "physical-device")),
    "android": (("env:android-pixel", "physical-device"),),
    "wearos": (("env:linux-runner", "offline"),),
    "garmin-ciq": (("env:linux-runner", "offline"),),
    "macos-gpui": (("env:utm-macos", "vm-guest"),),
    "tui-cli": (("env:linux-runner", "host-native"),),
    "bevy-game": (("env:linux-runner", "host-native"),),
    "unity-game": (("env:utm-macos", "vm-guest"),),
    "voice-audio": (("env:audio-mic", "physical-device"), ("env:linux-runner", "offline")),
    "vision-ai": (("env:linux-runner", "offline"),),
    "llm-eval": (("env:linux-runner", "offline"),),
    "library-contract": (("env:linux-runner", "offline"),),
}
SEED_RESET_PRESETS = ("fixture-registry", "npm-script", "make-target", "just-recipe", "cargo-xtask")
SEED_RESET_NAME_FIELD = {
    "npm-script": "script",
    "make-target": "target",
    "just-recipe": "recipe",
    "cargo-xtask": "task",
}

# ------------------------------------------------------------------------- validator constants

MAX_MANIFEST_BYTES = 256 * 1024
MAX_ALLOWLIST_BYTES = 64 * 1024
MAX_YAML_DEPTH = 24
MAX_DIAGNOSTICS = 200
MAX_MESSAGE_CHARS = 300
MAX_ECHO_CHARS = 200
NONPROD_MARKERS = frozenset({"nonprod", "dev", "qa", "test", "sandbox", "uat"})
PROD_MARKERS = frozenset({"prod", "production", "prd", "live"})
LOCAL_SUFFIXES = (".localhost", ".local", ".localdomain", ".internal", ".lan", ".home.arpa")
HOSTNAME_RE = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+"
)
URL_PATH_SEGMENT_RE = re.compile(r"[A-Za-z0-9._~-]+")
REPO_PATH_SEGMENT_RE = re.compile(r"[A-Za-z0-9._@+-]+")
MAX_REPO_PATH = 256
EMBEDDED_URL_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]{0,30})://([^\s\"'<>()\[\]{}\\`]*)")
SCHEME_RELATIVE_RE = re.compile(r"(?<![:/A-Za-z0-9])//([^\s/?#\"'<>()\[\]{}\\`]+)")
BARE_SCHEME_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9+.-])(javascript|vbscript|data|file|mailto|tel|sms|blob|ftp|wss?|https?"
    r"|view-source|jar|intent|filesystem):"
)
ALWAYS_REFUSED_SCHEMES = frozenset({"javascript", "vbscript"})
URL_TRAILING_PUNCTUATION = ".,;:!?"
NAMESPACE_PREFIX_RE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+){0,5}")
TASK_NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:[:_-][a-z0-9]+)*")
TASK_WORD_SPLIT = re.compile(r"[:_-]")
RESET_WORDS = frozenset({"seed", "reset", "reseed"})
FORBIDDEN_TASK_WORDS = frozenset(
    {"prod", "production", "prd", "live", "deploy", "release", "publish"}
)
SEED_RESET_STEP_KEYS = frozenset(
    {
        "preset",
        "namespace_prefix",
        "package_manager",
        "script",
        "target",
        "recipe",
        "task",
        "workdir",
    }
)
SHELL_METACHARACTERS = frozenset(";&|$`<>(){}[]*?!~#\\'\"")
COMMAND_KEY_RE = re.compile(r"cmd|command|shell|exec|hook|bash|^sh$|^run$", re.IGNORECASE)
SECRET_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
        r"\bgh[pousr]_[A-Za-z0-9]{30,}",
        r"\bgithub_pat_[A-Za-z0-9_]{30,}",
        r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{10,}",
        r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
        r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
        r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}",
        r"(?i)\b(?:password|passwd|secret|api[_-]?key|token)\b\s*[:=]\s*\S{6,}",
        r"(?i)\bbearer\s+(?:\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|[A-Za-z0-9._~+/=-]{16,})",
        r"\$\{?[A-Za-z_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY)[A-Za-z0-9_]*\}?",
    )
)
SEED_RESET_HINT = (
    "seed_reset takes declarative presets only ("
    + ", ".join(SEED_RESET_PRESETS)
    + ") and never a command line"
)
URL_FIELDS = (("environments", "nonprod", "base_url"), ("environments", "nonprod", "api_base_url"))
NEEDS_BASE_URL = "environments.nonprod.base_url"
_STR_TAG = "tag:yaml.org,2002:str"
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")

Path_ = tuple[Any, ...]


class SetupError(Exception):
    """The command cannot run (missing dependency, bad allowlist, unreadable input)."""


class ManifestReadError(Exception):
    """A file could not be read as a small regular file."""


@dataclass(frozen=True, order=True)
class Diagnostic:
    line: int
    column: int
    path: str
    message: str

    def render(self, source: str) -> str:
        return f"{source}:{self.line}:{self.column}: {self.message} [{self.path}]"


# -------------------------------------------------------------------------------- hosts, URLs


def host_problem(host: str, allowed_hosts: frozenset[str] | None) -> str | None:
    """Why ``host`` may not be tested, or None. ``allowed_hosts`` None skips the exact list."""
    if not host:
        return "empty host name"
    if not host.isascii() or any(ch.isspace() for ch in host):
        return "non-ASCII or whitespace in the host name"
    bare = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    try:
        ipaddress.ip_address(bare)
    except ValueError:
        pass
    else:
        return "IP address literals are never allowed"
    if host == "localhost" or host.endswith(LOCAL_SUFFIXES):
        return "localhost and internal names are never allowed"
    if len(host) > 253 or not HOSTNAME_RE.fullmatch(host):
        return "malformed host name (lowercase DNS labels only, no trailing dot)"
    last_label = host.rsplit(".", 1)[-1]
    if last_label.isdigit() or re.fullmatch(r"0x[0-9a-f]*", last_label):
        return "a numeric host name is an IP address literal and is never allowed"
    words = {word for label in host.split(".")[:-2] for word in label.split("-")}
    if words & PROD_MARKERS:
        return "the host carries a production marker"
    if not words & NONPROD_MARKERS:
        markers = ", ".join(sorted(NONPROD_MARKERS))
        return f"the host has no explicit nonprod marker label ({markers})"
    if allowed_hosts is not None and host not in allowed_hosts:
        return "the host is not on the exact nonprod host allowlist"
    return None


def _netloc_and_path_problem(
    url: str, netloc: str, path: str, query: str, fragment: str
) -> str | None:
    if "@" in netloc:
        return "user info is not allowed in URLs"
    if netloc.startswith("["):
        return "IP address literals are never allowed"
    if ":" in netloc:
        return "ports are not allowed in URLs"
    if query or fragment or "?" in url or "#" in url:
        return "query strings and fragments (including redirect parameters) are not allowed"
    if not netloc:
        return "the URL has no host"
    if netloc != netloc.lower():
        return "host names must be lowercase"
    segments = path.split("/")[1:] if path else []
    for index, segment in enumerate(segments):
        if segment in (".", ".."):
            return "'.' and '..' path segments are not allowed"
        if not segment and index != len(segments) - 1:
            return "empty path segments are not allowed"
        if segment and not URL_PATH_SEGMENT_RE.fullmatch(segment):
            return "unsupported characters in the URL path"
    return None


def _url_shape_problem(url: str) -> tuple[str | None, str]:
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in url) or "\\" in url:
        return "whitespace, control characters and backslashes are not allowed in URLs", ""
    if not url.isascii():
        return "non-ASCII URLs are not allowed", ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "malformed URL (for example an unclosed or invalid IPv6 literal)", ""
    if parts.scheme != "https":
        return "only https URLs are allowed", ""
    netloc = parts.netloc
    return _netloc_and_path_problem(url, netloc, parts.path, parts.query, parts.fragment), netloc


def url_problem(url: str, allowed_hosts: frozenset[str] | None) -> str | None:
    problem, netloc = _url_shape_problem(url)
    return problem or host_problem(netloc, allowed_hosts)


def _embedded_url_problem(
    scheme: str, rest: str, allowed_hosts: frozenset[str] | None
) -> str | None:
    if scheme.lower() != "https":
        return f"only https URLs to nonprod hosts may appear here; found a {scheme.lower()!r} URL"
    url = f"{scheme}://{rest}".rstrip(URL_TRAILING_PUNCTUATION)
    problem, netloc = _url_shape_problem(url)
    if problem:
        return f"URL {_short(url)} refused: {problem}"
    reason = host_problem(netloc, allowed_hosts)
    return f"URL host {_short(netloc)} refused: {reason}" if reason else None


def reference_problems(value: str, allowed_hosts: frozenset[str] | None) -> list[str]:
    """Why each URL-like reference in free text is refused (empty when none is)."""
    problems: list[str] = []
    for match in EMBEDDED_URL_RE.finditer(value):
        reason = _embedded_url_problem(match.group(1), match.group(2), allowed_hosts)
        if reason:
            problems.append(reason)
    for match in SCHEME_RELATIVE_RE.finditer(value):
        authority = match.group(1)
        if any(ch in authority for ch in ".:@[") or authority.lower() == "localhost":
            problems.append(
                f"scheme-relative reference {_short('//' + authority)} is not allowed; write the "
                "full https URL of a nonprod host"
            )
    for match in BARE_SCHEME_RE.finditer(value):
        scheme = match.group(1).lower()
        after = value[match.end() : match.end() + 2]
        if after == "//":
            continue
        if scheme in ALWAYS_REFUSED_SCHEMES or (after and not after[0].isspace()):
            problems.append(
                f"a {scheme + ':'!r} reference is not allowed; only https URLs to nonprod hosts "
                "may appear here"
            )
    return problems


def load_allowlist(
    extra_files: Iterable[Path] = (), *, environ: Mapping[str, str] | None = None
) -> frozenset[str] | None:
    """Exact hosts from ``HERMOD_SCOPE_ALLOWLIST`` files and ``extra_files``; None when none."""
    env = os.environ if environ is None else environ
    files = [Path(item) for item in env.get(ALLOWLIST_ENV, "").split(":") if item]
    files += [Path(item) for item in extra_files]
    if not files:
        return None
    hosts: set[str] = set()
    for path in files:
        try:
            raw = read_regular_file(path, MAX_ALLOWLIST_BYTES, follow_symlinks=True)
        except ManifestReadError as exc:
            raise SetupError(f"allowlist {path}: {exc}") from None
        for number, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
            entry = line.split("#", 1)[0].strip().lower()
            if not entry:
                continue
            if not HOSTNAME_RE.fullmatch(entry):
                raise SetupError(f"allowlist {path}:{number}: not one exact host name")
            hosts.add(entry)
    return frozenset(hosts)


# ------------------------------------------------------------------------------- small checks


def repo_path_problem(value: str) -> str | None:
    if value == ".":
        return None
    if not value or "\\" in value or "\x00" in value:
        return "empty paths, backslashes and NUL are not allowed; paths stay inside the repository"
    if value.startswith(("/", "~")):
        return "absolute and home-relative paths are not allowed; paths stay inside the repository"
    if any(part in ("", ".", "..") for part in value.split("/")):
        return "'.', '..' and empty segments are not allowed; paths stay inside the repository"
    if len(value) > MAX_REPO_PATH:
        return f"repository paths are at most {MAX_REPO_PATH} characters"
    if not all(REPO_PATH_SEGMENT_RE.fullmatch(part) for part in value.split("/")):
        return (
            "repository paths use only letters, digits and . _ @ + - (no whitespace, shell "
            "metacharacters or control characters)"
        )
    return None


def task_name_problem(name: str) -> str | None:
    if not 3 <= len(name) <= 64 or not TASK_NAME_RE.fullmatch(name):
        return (
            f"reset task name {_short(name)} must be lowercase words joined by ':', '_' or '-' "
            "(3 to 64 characters)"
        )
    words = set(TASK_WORD_SPLIT.split(name))
    if words & FORBIDDEN_TASK_WORDS:
        forbidden = ", ".join(sorted(FORBIDDEN_TASK_WORDS))
        return (
            f"reset task name {_short(name)} carries a forbidden word ({forbidden}); seed_reset "
            "never runs deploy, release or production tasks"
        )
    if not words & RESET_WORDS:
        return f"reset task name {_short(name)} must contain a seed, reset or reseed word"
    return None


def _shell_character(value: str) -> str | None:
    for ch in value:
        if ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ch in SHELL_METACHARACTERS:
            return ch
    return None


def _hidden_character(value: str) -> str | None:
    for ch in value:
        if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp"):
            return ch
    return None


def _redact(text: str) -> str:
    for pattern in SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text


def _truncate(text: str, limit: int) -> str:
    text = _redact(text)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _short(value: Any, limit: int = 60) -> str:
    return _truncate(repr(value), limit)


def looks_secret(text: str) -> bool:
    return any(pattern.search(text) for pattern in SECRET_PATTERNS)


def _clean(message: str) -> str:
    message = "".join(ch if ch.isprintable() else "?" for ch in message)
    return _truncate(message, MAX_MESSAGE_CHARS)


def _jsonpath(path: Path_) -> str:
    out = "$"
    for part in path:
        if isinstance(part, int):
            out += f"[{part}]"
            continue
        text = _truncate(str(part), 60)
        out += f".{text}" if _IDENTIFIER.fullmatch(text) else f"[{json.dumps(text)}]"
    return out


def _strings(value: Any, path: Path_ = ()) -> Iterator[tuple[Path_, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _strings(item, (*path, index))


def _numbers(value: Any, path: Path_ = ()) -> Iterator[tuple[Path_, float]]:
    if isinstance(value, float):
        yield path, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _numbers(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _numbers(item, (*path, index))


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def read_regular_file(path: Path, limit: int, *, follow_symlinks: bool = False) -> bytes:
    """Read at most ``limit`` bytes of a regular file; never follow a symlink unless asked."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    if not follow_symlinks:
        flags |= getattr(os, "O_NOFOLLOW", 0)
        if os.path.islink(path):
            raise ManifestReadError("is a symlink; refusing to follow it")
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if not follow_symlinks and exc.errno == errno.ELOOP:
            raise ManifestReadError("is a symlink; refusing to follow it") from None
        raise ManifestReadError(f"cannot open ({exc.strerror})") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ManifestReadError("not a regular file")
        if info.st_size > limit:
            raise ManifestReadError(f"larger than {limit} bytes")
        chunks: list[bytes] = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > limit:
            raise ManifestReadError(f"larger than {limit} bytes")
        return data
    finally:
        os.close(fd)


# ------------------------------------------------------------------------------------- YAML


def _yaml() -> Any:
    try:
        import yaml  # noqa: PLC0415  (only the manifest commands need it)
    except ImportError:
        raise SetupError("the PyYAML package is required: python3 -m pip install pyyaml") from None
    return yaml


_Marks = dict[Path_, tuple[int, int]]


@functools.lru_cache(maxsize=1)
def _loader_class() -> Any:
    yaml = _yaml()

    class ManifestLoader(yaml.SafeLoader):  # type: ignore[misc, name-defined]
        """The safe loader, recording every anchored node: anchors are refused even unused."""

        def __init__(self, stream: str) -> None:
            super().__init__(stream)
            self.anchored: set[int] = set()

        def compose_node(self, parent: Any, index: Any) -> Any:
            event = self.peek_event()
            anchored = not isinstance(event, yaml.AliasEvent) and getattr(event, "anchor", None)
            node = super().compose_node(parent, index)
            if anchored:
                self.anchored.add(id(node))
            return node

    return ManifestLoader


def _index_node(
    node: Any,
    path: Path_,
    marks: _Marks,
    problems: list[Diagnostic],
    seen: set[int],
    depth: int,
    anchored: frozenset[int],
) -> None:
    yaml = _yaml()
    mark = node.start_mark
    here = (mark.line + 1, mark.column + 1)
    marks.setdefault(path, here)
    if id(node) in anchored and id(node) not in seen:
        problems.append(Diagnostic(*here, _jsonpath(path), "YAML anchors are not allowed"))
    if id(node) in seen:
        problems.append(Diagnostic(*here, _jsonpath(path), "YAML aliases are not allowed"))
        return
    seen.add(id(node))
    if depth > MAX_YAML_DEPTH:
        problems.append(Diagnostic(*here, _jsonpath(path), "nesting is too deep"))
        return
    if isinstance(node, yaml.MappingNode):
        first_line: dict[str, int] = {}
        for key_node, value_node in node.value:
            key_mark = key_node.start_mark
            line, column = key_mark.line + 1, key_mark.column + 1
            if not (isinstance(key_node, yaml.ScalarNode) and key_node.tag == _STR_TAG):
                problems.append(
                    Diagnostic(line, column, _jsonpath(path), "mapping keys must be plain strings")
                )
                continue
            key = key_node.value
            if key in first_line:
                message = f"duplicate key {_short(key)} (first defined on line {first_line[key]})"
                problems.append(Diagnostic(line, column, _jsonpath((*path, key)), message))
                continue
            first_line[key] = line
            marks[(*path, key)] = (line, column)
            _index_node(value_node, (*path, key), marks, problems, seen, depth + 1, anchored)
    elif isinstance(node, yaml.SequenceNode):
        for index, item in enumerate(node.value):
            _index_node(item, (*path, index), marks, problems, seen, depth + 1, anchored)


def _load_yaml(text: str) -> tuple[Any, _Marks, list[Diagnostic]]:
    yaml = _yaml()
    marks: _Marks = {}
    problems: list[Diagnostic] = []
    loader = None
    try:
        loader = _loader_class()(text)
        node = loader.get_single_node()
        if node is None:
            return None, marks, [Diagnostic(1, 1, "$", "the manifest is empty")]
        _index_node(node, (), marks, problems, set(), 0, frozenset(loader.anchored))
        if problems:
            return None, marks, problems
        return loader.construct_document(node), marks, []
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        line, column = (mark.line + 1, mark.column + 1) if mark else (1, 1)
        problem = exc.problem or exc.context or "malformed YAML"
        return None, marks, [Diagnostic(line, column, "$", f"YAML error: {problem}")]
    except yaml.reader.ReaderError as exc:
        line = text[: exc.position].count("\n") + 1
        column = exc.position - (text.rfind("\n", 0, exc.position) + 1) + 1
        message = f"YAML error: unacceptable character U+{exc.character:04X}"
        return None, marks, [Diagnostic(line, column, "$", message)]
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError) as exc:
        return None, marks, [Diagnostic(1, 1, "$", f"YAML error: {type(exc).__name__}")]
    finally:
        if loader is not None:
            loader.dispose()


def _locate(path: Path_, marks: _Marks) -> tuple[int, int]:
    for end in range(len(path), -1, -1):
        hit = marks.get(tuple(path[:end]))
        if hit:
            return hit
    return (1, 1)


# ------------------------------------------------------------------------------------ schema


@functools.lru_cache(maxsize=1)
def _schema_validator() -> Any:
    try:
        from jsonschema import Draft202012Validator  # noqa: PLC0415
    except ImportError:
        raise SetupError(
            "the jsonschema package is required: python3 -m pip install jsonschema"
        ) from None
    raw = SCHEMA_PATH.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SCHEMA_SHA256:
        raise SetupError(f"{SCHEMA_PATH.name} does not match the pinned {UPSTREAM} schema")
    schema = json.loads(raw)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _unknown_key_message(path: Path_, key: Any) -> str:
    message = f"unknown key {_short(key)}"
    if "seed_reset" in path or (isinstance(key, str) and COMMAND_KEY_RE.search(key)):
        message += f"; {SEED_RESET_HINT}"
    return message


_GENERIC_SCHEMA_MESSAGES = {
    "maxLength": "is longer than the schema allows",
    "maxItems": "has more items than the schema allows",
    "pattern": "does not match the required pattern",
    "type": "has the wrong type",
}


def _schema_message(error: Any, secrets: set[str]) -> str:
    instance = error.instance
    if len(repr(instance)) <= MAX_ECHO_CHARS and not any(
        value in secrets for _path, value in _strings(instance)
    ):
        return str(error.message)
    generic = _GENERIC_SCHEMA_MESSAGES.get(error.validator, f"fails the {error.validator!r} rule")
    return f"{generic} (value not shown)"


def _schema_findings(data: Any, secrets: set[str]) -> list[tuple[Path_, str]]:
    findings: list[tuple[Path_, str]] = []
    for error in _schema_validator().iter_errors(data):
        path = tuple(error.absolute_path)
        if "propertyNames" in error.absolute_schema_path:
            findings.append(((*path, error.instance), _unknown_key_message(path, error.instance)))
        elif error.validator == "additionalProperties" and isinstance(error.instance, dict):
            known = error.schema.get("properties", {})
            for key in sorted((k for k in error.instance if k not in known), key=str):
                findings.append(((*path, key), _unknown_key_message(path, key)))
        else:
            findings.append((path, _schema_message(error, secrets)))
    return findings


# -------------------------------------------------------------------------------------- rules

_Finding = tuple[Path_, str, bool]  # (path, message, supersedes schema findings at that path)


def _rule_findings(data: Any, allowed: frozenset[str] | None) -> tuple[list[_Finding], set[str]]:
    findings: list[_Finding] = []
    secrets: set[str] = set()
    for path, value in _strings(data):
        hidden = _hidden_character(value)
        if hidden is not None:
            findings.append(
                (
                    path,
                    "control, invisible formatting and line-separator characters are not allowed "
                    f"in manifest strings (found U+{ord(hidden):04X})",
                    True,
                )
            )
        if looks_secret(value):
            secrets.add(value)
            findings.append(
                (
                    path,
                    "looks like a secret or credential; secrets never belong in a manifest",
                    True,
                )
            )
        if path in URL_FIELDS or path[:3] == ("environments", "nonprod", "hosts"):
            continue
        for reason in reference_problems(value, allowed):
            findings.append((path, reason, False))
    for path, number in _numbers(data):
        if not math.isfinite(number):
            findings.append((path, "NaN and infinity are not allowed", True))
    if isinstance(data, dict):
        _environment_rules(data, allowed, findings)
        _target_rules(data, findings)
        _reference_rules(data, findings)
        _path_rules(data, findings)
        _seed_reset_rules(data, findings)
        _auth_rules(data, findings)
    return findings, secrets


def _environment_rules(
    data: dict[str, Any], allowed: frozenset[str] | None, out: list[_Finding]
) -> None:
    env = _dict(_dict(data.get("environments")).get("nonprod"))
    for path in URL_FIELDS:
        value = env.get(path[-1])
        if isinstance(value, str):
            reason = url_problem(value, allowed)
            if reason:
                out.append((path, f"{path[-1]} refused: {reason}", True))
    for index, host in enumerate(_list(env.get("hosts"))):
        if isinstance(host, str):
            reason = host_problem(host, allowed)
            if reason:
                out.append(
                    (
                        ("environments", "nonprod", "hosts", index),
                        f"host {_short(host)} refused: {reason}",
                        True,
                    )
                )
    surfaces = [_dict(item) for item in _list(data.get("surfaces"))]
    needs = {
        field_name
        for item in _list(data.get("needs_info"))
        if isinstance(field_name := _dict(item).get("field"), str)
    }
    wants_url = any(item.get("archetype") == "api" for item in surfaces) or any(
        _dict(target).get("runtime") == "browser"
        for item in surfaces
        for target in _list(item.get("targets"))
    )
    has_url = any(isinstance(env.get(path[-1]), str) for path in URL_FIELDS)
    if wants_url and not has_url and NEEDS_BASE_URL not in needs:
        out.append(
            (
                ("environments", "nonprod"),
                "a browser or API surface needs environments.nonprod.base_url or api_base_url; "
                f"when it is not known yet, list field {NEEDS_BASE_URL!r} in needs_info",
                False,
            )
        )


def _tag_problem(tag: Any) -> str | None:
    if isinstance(tag, str) and tag not in BENCH_TAGS:
        return (
            f"unknown bench tag {_short(tag)}; only the twelve canonical tags in "
            "team-hermod docs/intake/verify-handoff-contract.md are allowed"
        )
    return None


def _target_rules(data: dict[str, Any], out: list[_Finding]) -> None:
    for s_index, surface in enumerate(_list(data.get("surfaces"))):
        for t_index, target in enumerate(_list(_dict(surface).get("targets"))):
            target = _dict(target)
            base = ("surfaces", s_index, "targets", t_index)
            tag, runtime = target.get("bench_tag"), target.get("runtime")
            problem = _tag_problem(tag)
            if problem:
                out.append(((*base, "bench_tag"), problem, True))
                continue
            if not isinstance(tag, str) or not isinstance(runtime, str):
                continue
            if runtime not in TAG_RUNTIMES[tag]:
                if tag in PHYSICAL_TAGS:
                    message = (
                        f"{tag} is physical-only: its runtime must be 'physical-device', never "
                        f"{_short(runtime)}; a Simulator, emulator or virtual machine never "
                        "satisfies a physical-only tag"
                    )
                else:
                    allowed = ", ".join(sorted(TAG_RUNTIMES[tag]))
                    message = f"{tag} cannot run on runtime {_short(runtime)} (allowed: {allowed})"
                out.append(((*base, "runtime"), message, True))
    for j_index, journey in enumerate(_list(data.get("critical_journeys"))):
        problem = _tag_problem(_dict(journey).get("bench_tag"))
        if problem:
            out.append((("critical_journeys", j_index, "bench_tag"), problem, True))


def _unique_ids(items: list[Any], collection: str, out: list[_Finding]) -> dict[str, Any]:
    seen: dict[str, Any] = {}
    for index, item in enumerate(items):
        ident = _dict(item).get("id")
        if not isinstance(ident, str):
            continue
        if ident in seen:
            out.append(((collection, index, "id"), f"duplicate id {_short(ident)}", False))
        else:
            seen[ident] = item
    return seen


def _reference_rules(data: dict[str, Any], out: list[_Finding]) -> None:
    surfaces = _unique_ids(_list(data.get("surfaces")), "surfaces", out)
    personas = _unique_ids(_list(data.get("personas")), "personas", out)
    for collection in ("critical_journeys", "domain_invariants", "eval_corpora"):
        _unique_ids(_list(data.get(collection)), collection, out)
    surface_tags = {
        ident: {
            tag
            for target in _list(_dict(s).get("targets"))
            if isinstance(tag := _dict(target).get("bench_tag"), str)
        }
        for ident, s in surfaces.items()
    }
    for collection in ("personas", "domain_invariants"):
        for index, item in enumerate(_list(data.get(collection))):
            for ref_index, ref in enumerate(_list(_dict(item).get("surfaces"))):
                if isinstance(ref, str) and ref not in surfaces:
                    path = (collection, index, "surfaces", ref_index)
                    out.append((path, f"unknown surface {_short(ref)}", False))
    for index, journey in enumerate(_list(data.get("critical_journeys"))):
        journey = _dict(journey)
        persona_id, surface_id = journey.get("persona"), journey.get("surface")
        tag = journey.get("bench_tag")
        base = ("critical_journeys", index)
        if isinstance(persona_id, str) and persona_id not in personas:
            out.append(((*base, "persona"), f"unknown persona {_short(persona_id)}", False))
        if isinstance(surface_id, str) and surface_id not in surfaces:
            out.append(((*base, "surface"), f"unknown surface {_short(surface_id)}", False))
            continue
        if isinstance(surface_id, str) and isinstance(tag, str) and tag in BENCH_TAGS:
            if tag not in surface_tags.get(surface_id, set()):
                message = f"bench tag {tag} is not a target of surface {_short(surface_id)}"
                out.append(((*base, "bench_tag"), message, False))
        persona = _dict(personas.get(persona_id)) if isinstance(persona_id, str) else {}
        covered = persona.get("surfaces")
        if isinstance(covered, list) and isinstance(surface_id, str) and surface_id not in covered:
            message = f"persona {_short(persona_id)} does not cover surface {_short(surface_id)}"
            out.append(((*base, "persona"), message, False))


def _path_rules(data: dict[str, Any], out: list[_Finding]) -> None:
    candidates: list[tuple[Path_, Any]] = []
    for index, surface in enumerate(_list(data.get("surfaces"))):
        candidates.append((("surfaces", index, "path"), _dict(surface).get("path")))
    for index, corpus in enumerate(_list(data.get("eval_corpora"))):
        candidates.append((("eval_corpora", index, "path"), _dict(corpus).get("path")))
    for index, step in enumerate(_list(_dict(data.get("seed_reset")).get("steps"))):
        candidates.append((("seed_reset", "steps", index, "workdir"), _dict(step).get("workdir")))
    for path, value in candidates:
        if isinstance(value, str):
            problem = repo_path_problem(value)
            if problem:
                out.append((path, problem, True))


def _seed_reset_rules(data: dict[str, Any], out: list[_Finding]) -> None:
    if "seed_reset" not in data:
        return
    name_fields = set(SEED_RESET_NAME_FIELD.values())
    for path, value in _strings(data["seed_reset"], ("seed_reset",)):
        if len(path) > 3 and isinstance(path[-1], str) and path[-1] not in SEED_RESET_STEP_KEYS:
            continue  # an unknown key: the schema reports it with the presets-only hint
        bad = _shell_character(value)
        if bad is not None:
            message = (
                f"shell metacharacter or whitespace {bad!r} in a seed_reset value; "
                f"{SEED_RESET_HINT}"
            )
            out.append((path, message, True))
            continue
        if path[-1] in name_fields:
            problem = task_name_problem(value)
            if problem:
                out.append((path, problem, True))


def _auth_rules(data: dict[str, Any], out: list[_Finding]) -> None:
    if data.get("auth_strategy") != "none":
        return
    for index, persona in enumerate(_list(data.get("personas"))):
        if _dict(persona).get("authenticated") is True:
            path = ("personas", index, "authenticated")
            out.append((path, "auth_strategy is 'none', so no persona can be authenticated", False))


def validate_text(text: str, *, allowed_hosts: frozenset[str] | None = None) -> list[Diagnostic]:
    """Validate one manifest document; an empty list means valid."""
    if len(text.encode("utf-8", errors="replace")) > MAX_MANIFEST_BYTES:
        return [Diagnostic(1, 1, "$", f"the manifest is larger than {MAX_MANIFEST_BYTES} bytes")]
    data, marks, problems = _load_yaml(text)
    if problems:
        return [
            Diagnostic(d.line, d.column, _clean(d.path), _clean(d.message))
            for d in sorted(set(problems))[:MAX_DIAGNOSTICS]
        ]
    try:
        rule_findings, secrets = _rule_findings(data, allowed_hosts)
        superseded = {path for path, _message, supersedes in rule_findings if supersedes}
        raw = [(p, m) for p, m in _schema_findings(data, secrets) if p not in superseded]
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError) as exc:
        message = f"the manifest could not be checked ({type(exc).__name__}); it is invalid"
        return [Diagnostic(1, 1, "$", message)]
    raw += [(path, message) for path, message, _supersedes in rule_findings]
    located = sorted({(*_locate(path, marks), _jsonpath(path), message) for path, message in raw})
    out = [
        Diagnostic(line, column, _clean(path), _clean(message))
        for line, column, path, message in located[:MAX_DIAGNOSTICS]
    ]
    if len(located) > MAX_DIAGNOSTICS:
        rest = len(located) - MAX_DIAGNOSTICS
        out.append(Diagnostic(out[-1].line, out[-1].column, "$", f"{rest} more problems not shown"))
    return out


def validate_file(path: Path, *, allowed_hosts: frozenset[str] | None = None) -> list[Diagnostic]:
    """Validate a manifest file; symlinked, oversized or non-UTF-8 files are invalid."""
    if path.parent.name == ".qa" and path.parent.is_symlink():
        return [Diagnostic(1, 1, "$", "cannot read the manifest: its .qa directory is a symlink")]
    try:
        raw = read_regular_file(path, MAX_MANIFEST_BYTES)
    except ManifestReadError as exc:
        return [Diagnostic(1, 1, "$", f"cannot read the manifest: {exc}")]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        line = raw[: exc.start].count(b"\n") + 1
        return [Diagnostic(line, 1, "$", "the manifest is not valid UTF-8")]
    return validate_text(text, allowed_hosts=allowed_hosts)


def load_manifest(path: Path, allowed_hosts: frozenset[str] | None) -> dict[str, Any]:
    """Parse a manifest that validates cleanly, or raise SetupError naming the first problem."""
    if path.parent.name == ".qa" and path.parent.is_symlink():
        raise SetupError(f"{path}: its .qa directory is a symlink")
    try:
        text = read_regular_file(path, MAX_MANIFEST_BYTES).decode("utf-8")
    except (ManifestReadError, UnicodeDecodeError) as exc:
        raise SetupError(f"cannot read the manifest {path}: {exc}") from None
    problems = validate_text(text, allowed_hosts=allowed_hosts)
    if problems:
        raise SetupError(f"{path} is not a valid manifest: {problems[0].render(str(path))}")
    data, _marks, _problems = _load_yaml(text)
    return _dict(data)


# ---------------------------------------------------------------------------------- authoring


def starter_manifest(
    repository: str, archetypes: Sequence[str], base_url: str | None = None
) -> dict[str, Any]:
    """A cold-start manifest: one surface per archetype, every unknown listed in needs_info."""
    surfaces = []
    for archetype in archetypes:
        if archetype not in ARCHETYPE_TARGETS:
            raise ValueError(f"unknown archetype {archetype!r}")
        targets = [{"bench_tag": t, "runtime": r} for t, r in ARCHETYPE_TARGETS[archetype]]
        surfaces.append({"id": archetype, "archetype": archetype, "path": ".", "targets": targets})
    if not surfaces or len({s["id"] for s in surfaces}) != len(surfaces):
        raise ValueError("each archetype may appear once")
    nonprod: dict[str, Any] = {"tier": "nonprod"}
    needs = [
        {"field": "project_board", "reason": "Name the owning GitHub Projects board."},
        {"field": "personas", "reason": "Replace the visitor persona with the real roles."},
        {"field": "critical_journeys", "reason": "Replace the smoke journey with Tier-1 journeys."},
    ]
    if base_url:
        nonprod["base_url"] = base_url
    else:
        needs.insert(1, {"field": NEEDS_BASE_URL, "reason": "The nonprod entry URL is not known."})
    first = surfaces[0]
    return {
        "schema_version": 1,
        "repository": repository,
        "project_board": None,
        "surfaces": surfaces,
        "environments": {"nonprod": nonprod},
        "auth_strategy": "none",
        "personas": [
            {
                "id": "visitor",
                "name": "Visitor",
                "authenticated": False,
                "surfaces": [s["id"] for s in surfaces],
            }
        ],
        "domain_invariants": [],
        "seed_reset": {"steps": []},
        "critical_journeys": [
            {
                "id": "T1-01",
                "title": "Smoke check",
                "tier": 1,
                "persona": "visitor",
                "surface": first["id"],
                "bench_tag": first["targets"][0]["bench_tag"],
                "steps": ["Open the surface under test."],
                "expected": "It opens with no error.",
            }
        ],
        "budgets": {},
        "eval_corpora": [],
        "needs_info": needs,
    }


def write_new_file(path: Path, text: str) -> None:
    """Create ``path`` (and a missing parent) without following links or overwriting."""
    if path.parent.is_symlink():
        raise SetupError(f"{path.parent} is a symlink; refusing to write through it")
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o644)
    except FileExistsError:
        raise SetupError(f"{path} already exists; refusing to overwrite it") from None
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


# ----------------------------------------------------------------------------------- dispatch

INTAKE_REPOSITORY = "infiquetra/team-hermod"
PRIORITIES = ("P0", "P1", "P2", "P3")
MAX_FIELD_CHARS = 600
MAX_LIST_ITEMS = 30
SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,63}$")
REPOSITORY_RE = re.compile(r"^infiquetra/[A-Za-z0-9._-]{1,100}$")
FINDING_REF_RE = re.compile(
    r"^(?:[A-Za-z0-9._-]+/[A-Za-z0-9._-]+)?#[0-9]{1,7}$|^[A-Z][A-Z0-9-]{0,15}$"
)


@dataclass(frozen=True)
class DispatchType:
    labels: tuple[str, ...]
    title: str
    required: tuple[str, ...]
    headings: Mapping[str, str]  # request field -> form heading


# Each type's headings, in the order its issue form shows them (team-hermod
# .github/ISSUE_TEMPLATE/*.yml); the request field names follow docs/intake/job-payload.schema.json.
DISPATCH_TYPES: dict[str, DispatchType] = {
    "engagement": DispatchType(
        ("qa:engagement",),
        "[QA engagement]: {system} — {title}",
        (
            "system",
            "environment",
            "desired_outcomes",
            "in_scope",
            "out_of_scope",
            "acceptance_bar",
            "findings_repo",
        ),
        {
            "system": "System / product",
            "urls": "Entry URL(s)",
            "environment": "Environment",
            "build": "Build / version / commit under test",
            "desired_outcomes": "Desired outcomes",
            "personas": "System-specific personas / roles",
            "tracks": "QA tracks requested",
            "in_scope": "In scope",
            "out_of_scope": "Out of scope",
            "acceptance_bar": "Acceptance bar / exit criteria",
            "priority": "Priority",
            "deadline": "Deadline",
            "spec_links": "Specs, handoffs, prior reports",
            "findings_repo": "Where should findings be filed?",
            "requester": "Requester / point of contact",
            "notes": "Notes",
        },
    ),
    "e2e": DispatchType(
        ("qa:e2e",),
        "[E2E scenarios]: {system} — {title}",
        ("system", "environment", "desired_outcomes"),
        {
            "system": "System / product",
            "urls": "Entry URL(s)",
            "environment": "Environment",
            "desired_outcomes": "Desired outcomes",
            "deliverable": "Deliverable",
            "target_issues": "Product issues to attach scenarios to",
            "personas": "Personas / roles involved",
            "spec_links": "Specs / references",
            "priority": "Priority",
            "deadline": "Deadline",
            "findings_repo": "Where should findings be filed?",
            "notes": "Notes",
        },
    ),
    "retest": DispatchType(
        ("qa:retest",),
        "[Retest]: {system} — {title}",
        ("system", "environment", "findings_to_retest", "build"),
        {
            "system": "System / product",
            "findings_to_retest": "Findings to retest",
            "urls": "Entry URL",
            "environment": "Environment",
            "build": "Build containing the fix",
            "fix_notes": "What changed",
            "priority": "Priority",
            "deadline": "Deadline",
            "notes": "Notes",
        },
    ),
    "security": DispatchType(
        ("qa:security", "qa:privacy"),
        "[Security/privacy]: {system} — {title}",
        ("system", "environment", "target_hosts", "data_sensitivity", "scope_owner"),
        {
            "system": "System / product",
            "target_hosts": "Target nonprod hosts / base URLs",
            "environment": "Environment",
            "data_sensitivity": "Data sensitivity",
            "exclusions": "Exclusions / rate limits / quiet hours",
            "scope_owner": "Scope owner (who can approve and stop the test)",
            "priority": "Priority",
            "findings_repo": "Where should findings be filed?",
            "notes": "Notes",
        },
    ),
}
LIST_FIELDS = frozenset(
    {
        "urls",
        "desired_outcomes",
        "personas",
        "tracks",
        "spec_links",
        "target_issues",
        "findings_to_retest",
        "target_hosts",
    }
)
# Sections the team-hermod intake Action treats as references: hosts there are not test targets.
REFERENCE_FIELDS = frozenset(
    {
        "spec_links",
        "target_issues",
        "findings_to_retest",
        "findings_repo",
        "requester",
        "scope_owner",
    }
)
REQUEST_KEYS = frozenset(
    {"type", "title", "submitted_by", "bench_tags", "repository"}
    | {key for kind in DISPATCH_TYPES.values() for key in kind.headings}
)


class RequestRefused(Exception):
    pass


def _text_value(
    name: str, value: Any, allowed: frozenset[str] | None, *, reference: bool = False
) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RequestRefused(f"{name}: must be non-empty text")
    value = value.strip()
    if len(value) > MAX_FIELD_CHARS:
        raise RequestRefused(f"{name}: longer than {MAX_FIELD_CHARS} characters")
    if looks_secret(value):
        raise RequestRefused(f"{name}: looks like a secret or credential (value not shown)")
    if _hidden_character(value) is not None or "\n" in value or "\r" in value:
        raise RequestRefused(f"{name}: one line of printable text only")
    leading = (">", "-", "*", "|", "=") if reference else ("#", ">", "-", "*", "|", "=")
    if value.startswith(leading) or re.match(r"^\d+[.)]\s", value):
        raise RequestRefused(
            f"{name}: may not start with Markdown structure (heading, list, quote)"
        )
    for token in ("<", ">", "`", "[", "]", "\\"):
        if token in value:
            raise RequestRefused(f"{name}: HTML, code and link markup are not allowed ({token!r})")
    if name not in REFERENCE_FIELDS:
        problems = reference_problems(value, allowed)
        if problems:
            raise RequestRefused(f"{name}: {_clean(problems[0])}")
    return value


def build_envelope(
    request: Mapping[str, Any],
    *,
    manifest: Mapping[str, Any] | None = None,
    allowed_hosts: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Render a data-only team-hermod intake issue: title, labels and ``### Heading`` body."""
    if not isinstance(request, Mapping):
        raise RequestRefused("the request must be a JSON object")
    unknown = sorted(set(request) - REQUEST_KEYS)
    if unknown:
        raise RequestRefused(f"unknown request keys: {', '.join(map(_short, unknown))}")
    kind_name = request.get("type")
    if kind_name not in DISPATCH_TYPES:
        raise RequestRefused(f"type must be one of {', '.join(DISPATCH_TYPES)}")
    kind = DISPATCH_TYPES[kind_name]
    misplaced = sorted(
        set(request)
        - set(kind.headings)
        - {"type", "title", "submitted_by", "bench_tags", "repository"}
    )
    if misplaced:
        raise RequestRefused(f"keys that a {kind_name} request has no section for: {misplaced}")
    if request.get("environment") != "nonprod":
        raise RequestRefused("environment must be 'nonprod'; team-hermod never tests anything else")
    priority = request.get("priority", "P2")
    if priority not in PRIORITIES:
        raise RequestRefused(f"priority must be one of {', '.join(PRIORITIES)}")
    session = request.get("submitted_by")
    if not isinstance(session, str) or not SESSION_RE.fullmatch(session):
        raise RequestRefused(
            "submitted_by must name the sending session (letters, digits, . _ / -)"
        )
    title = _text_value("title", request.get("title"), allowed_hosts)
    system = _text_value("system", request.get("system"), allowed_hosts)
    if len(title) + len(system) > 200:
        raise RequestRefused("system and title together must stay under 200 characters")

    sections: dict[str, list[str]] = {}
    for name in kind.headings:
        if name not in request or name in ("environment", "priority"):
            continue
        value = request[name]
        if name in LIST_FIELDS:
            if not isinstance(value, list) or not value or len(value) > MAX_LIST_ITEMS:
                raise RequestRefused(f"{name}: a list of 1 to {MAX_LIST_ITEMS} entries")
            items = [
                _text_value(
                    f"{name}[{i}]", item, allowed_hosts, reference=name == "findings_to_retest"
                )
                for i, item in enumerate(value)
            ]
        else:
            items = [_text_value(name, value, allowed_hosts)]
        if name == "findings_to_retest" and not all(FINDING_REF_RE.match(i) for i in items):
            raise RequestRefused(
                "findings_to_retest: issue references (#123, owner/repo#123) or IDs"
            )
        if name == "target_hosts":
            for item in items:
                problem = (
                    url_problem(item, allowed_hosts)
                    if "://" in item
                    else host_problem(item, allowed_hosts)
                )
                if problem:
                    raise RequestRefused(f"target_hosts: {_short(item)} refused: {problem}")
        sections[name] = items
    sections["environment"] = ["nonprod"]
    sections["priority"] = [priority]
    missing = [kind.headings[name] for name in kind.required if name not in sections]
    if missing:
        raise RequestRefused(f"missing required sections: {', '.join(missing)}")

    tags = request.get("bench_tags")
    manifest_tags: set[str] = set()
    if manifest is not None:
        manifest_tags = {
            tag
            for surface in _list(manifest.get("surfaces"))
            for target in _list(_dict(surface).get("targets"))
            if isinstance(tag := _dict(target).get("bench_tag"), str)
        }
        repository = request.get("repository", manifest.get("repository"))
        if repository != manifest.get("repository"):
            raise RequestRefused("repository does not match the manifest's repository")
        if tags is None:
            tags = sorted(
                {
                    tag
                    for journey in _list(manifest.get("critical_journeys"))
                    if isinstance(tag := _dict(journey).get("bench_tag"), str)
                }
            )
    else:
        repository = request.get("repository")
    if repository is not None and (
        not isinstance(repository, str) or not REPOSITORY_RE.fullmatch(repository)
    ):
        raise RequestRefused("repository must be infiquetra/<name>")
    if not isinstance(tags, list) or not tags or len(tags) > len(BENCH_TAGS):
        raise RequestRefused("bench_tags: a list of canonical env:* bench tags")
    for tag in tags:
        if tag not in BENCH_TAGS:
            raise RequestRefused(f"bench_tags: unknown bench tag {_short(tag)}")
        if manifest is not None and tag not in manifest_tags:
            raise RequestRefused(
                f"bench_tags: {tag} is not a target of any surface in the manifest"
            )
    tags = sorted(set(tags), key=BENCH_TAGS.index)

    body = [f"Bench tags: {', '.join(tags)}", ""]
    if repository:
        body += ["### Repository", "", repository, ""]
    for name, heading in kind.headings.items():
        if name in sections:
            items = sections[name]
            text = items[0] if name not in LIST_FIELDS else "\n".join(f"- {i}" for i in items)
            body += [f"### {heading}", "", text, ""]
    body += ["### Submitted by", "", f"agent ({session})", ""]
    body += ["### Hygiene", "", "No secrets, codes or token links in this issue.", ""]
    labels = [
        "qa:intake",
        *kind.labels,
        "status:triage",
        f"priority:{priority}",
        "env:nonprod",
        "source:agent",
    ]
    envelope = {
        "repository": INTAKE_REPOSITORY,
        "title": kind.title.format(system=system, title=title),
        "labels": labels,
        "body": "\n".join(body).rstrip() + "\n",
    }
    rendered = json.dumps(envelope)
    if looks_secret(rendered) or "<!--" in rendered:
        raise RequestRefused("the rendered envelope failed the data-only check")
    return envelope


# ------------------------------------------------------------------------------------- repro

EVIDENCE_SCHEMA = "team-hermod/evidence-manifest/v1"
BUNDLE_KIND = "team-hermod/repro-bundle/v1"
SIGNATURE_VERSION = 1
SIGNATURE_ALG = "hmac-sha256"
TRUSTED_BUCKET = "infiquetra-qa-artifacts-477152411873"
TRUSTED_S3_PREFIX = f"s3://{TRUSTED_BUCKET}/"
TRUSTED_REPO_PREFIX = "tests/"
MANIFEST_NAME = "manifest.json"
MIN_KEY_BYTES = 32
MAX_REPRO_MANIFEST_BYTES = 1024 * 1024
RUNS = 3
RUN_TIMEOUT_SECONDS = 900
PLAYWRIGHT_ENTRY = re.compile(r"\.(?:spec|test)\.[cm]?[jt]s$")
RUN_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "CI", "PLAYWRIGHT_BROWSERS_PATH")
RUN_ENV_PREFIX = "QA_FIXTURE_"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_KEY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+=@-]{0,127}$")


class ReproManifestRejected(Exception):
    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class SigningKey:
    key_id: str
    secret: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if not _KEY_ID.match(self.key_id):
            raise ReproManifestRejected("missing_key", "signing key id is malformed")
        if len(self.secret) < MIN_KEY_BYTES:
            raise ReproManifestRejected(
                "missing_key", f"signing key must be at least {MIN_KEY_BYTES} bytes"
            )

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> SigningKey:
        secret = environ.get("HERMOD_REPRO_SIGNING_KEY")
        key_id = environ.get("HERMOD_REPRO_SIGNING_KEY_ID")
        if not secret or not key_id:
            raise ReproManifestRejected(
                "missing_key", "set HERMOD_REPRO_SIGNING_KEY (hex) and HERMOD_REPRO_SIGNING_KEY_ID"
            )
        try:
            return cls(key_id, bytes.fromhex(secret))
        except ValueError:
            raise ReproManifestRejected(
                "missing_key", "HERMOD_REPRO_SIGNING_KEY is not hex"
            ) from None


def safe_relative_path(path: object) -> str:
    """``path`` if it is a plain bundle-relative POSIX path, else ReproManifestRejected."""
    if not isinstance(path, str) or not path:
        raise ReproManifestRejected("path_traversal", "empty or non-text path")
    if "\\" in path or "\x00" in path or path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        raise ReproManifestRejected("path_traversal", f"not a relative POSIX path: {path!r}")
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ReproManifestRejected("path_traversal", f"path escapes or is not normal: {path!r}")
    if not all(_SAFE_SEGMENT.match(part) for part in parts):
        raise ReproManifestRejected("path_traversal", f"unsafe characters in path: {path!r}")
    return str(PurePosixPath(path))


def check_source_uri(uri: object) -> str:
    if not isinstance(uri, str) or not uri:
        raise ReproManifestRejected("untrusted_origin", "source_uri is missing")
    if uri.startswith(TRUSTED_S3_PREFIX):
        rest = uri[len(TRUSTED_S3_PREFIX) :]
        if rest and not any(c in rest for c in "?#"):
            safe_relative_path(rest.rstrip("/"))
            return uri
    elif (
        uri.startswith(TRUSTED_REPO_PREFIX)
        and uri.rstrip("/") != TRUSTED_REPO_PREFIX.rstrip("/")
        and not any(c in uri for c in "?#:")
    ):
        safe_relative_path(uri.rstrip("/"))
        return uri
    raise ReproManifestRejected(
        "untrusted_origin",
        f"source_uri must start with {TRUSTED_S3_PREFIX} or be a repository path under "
        f"{TRUSTED_REPO_PREFIX}",
    )


def canonical_payload(pairs: list[tuple[str, str]], entry_point: str, source_uri: str) -> bytes:
    """The exact bytes team-hermod signs (tools/repro/clean_reset_runner.py)."""
    payload = {
        "entry_point": entry_point,
        "files": [[path, digest] for path, digest in sorted(pairs)],
        "source_uri": source_uri,
        "v": SIGNATURE_VERSION,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def sign_payload(payload: bytes, key: SigningKey) -> str:
    return hmac.new(key.secret, payload, hashlib.sha256).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _bundle_files(root: Path) -> list[str]:
    files = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise ReproManifestRejected("path_traversal", f"symlink in bundle: {rel}")
        if path.is_file() and rel != MANIFEST_NAME:
            files.append(rel)
    return files


@dataclass(frozen=True)
class VerifiedBundle:
    entry_point: str
    source_uri: str
    key_id: str
    files: dict[str, str]  # path -> sha256


def _checked_structure(manifest: object) -> tuple[list[tuple[str, str]], str, str, dict[str, Any]]:
    if not isinstance(manifest, Mapping):
        raise ReproManifestRejected("malformed", "manifest is not an object")
    if manifest.get("schema") != EVIDENCE_SCHEMA or manifest.get("kind") != BUNDLE_KIND:
        raise ReproManifestRejected("malformed", "not a team-hermod repro bundle manifest")
    block = manifest.get("signature")
    if not isinstance(block, Mapping) or not block.get("signature"):
        raise ReproManifestRejected("unsigned", "manifest has no signature block")
    if block.get("version") != SIGNATURE_VERSION:
        raise ReproManifestRejected("signature_version", "unsupported signature version")
    if block.get("signature_alg") != SIGNATURE_ALG:
        raise ReproManifestRejected("signature_alg", "unsupported signature algorithm")
    if not isinstance(block.get("signature"), str) or not _HEX64.match(block["signature"]):
        raise ReproManifestRejected("bad_signature", "signature is not 64 hex characters")
    source_uri = check_source_uri(manifest.get("source_uri"))
    entry_point = safe_relative_path(manifest.get("entry_point"))
    entries = manifest.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ReproManifestRejected("malformed", "manifest has no entries")
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ReproManifestRejected("malformed", "entry is not an object")
        path = safe_relative_path(entry.get("path"))
        digest = entry.get("sha256")
        if not isinstance(digest, str) or not _HEX64.match(digest):
            raise ReproManifestRejected("malformed", f"{path}: sha256 is not 64 hex characters")
        if path in seen or path == MANIFEST_NAME:
            raise ReproManifestRejected("duplicate_path", f"{path} is listed twice or reserved")
        seen.add(path)
        pairs.append((path, digest))
    if entry_point not in seen:
        raise ReproManifestRejected("entry_point", "entry_point is not a listed file")
    return pairs, entry_point, source_uri, dict(block)


def verify_signed_manifest(
    manifest: object, root: str | Path, keys: Mapping[str, bytes]
) -> VerifiedBundle:
    """team-hermod's verification, check for check: signature first, then every file."""
    pairs, entry_point, source_uri, block = _checked_structure(manifest)
    key_id = block.get("key_id")
    if not isinstance(key_id, str) or not key_id:
        raise ReproManifestRejected("missing_key", "signature block has no key_id")
    secret = keys.get(key_id)
    if not secret:
        raise ReproManifestRejected("missing_key", f"no trusted key for key_id {key_id!r}")
    expected = hmac.new(
        secret, canonical_payload(pairs, entry_point, source_uri), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, block["signature"]):
        raise ReproManifestRejected("bad_signature", "signature does not match the payload")
    root = Path(root)
    if not root.is_dir():
        raise ReproManifestRejected("missing_file", "bundle directory not found")
    resolved_root = root.resolve()
    listed = {path for path, _ in pairs}
    for path, digest in pairs:
        full = root / path
        if not full.is_file():
            raise ReproManifestRejected("missing_file", f"{path} is not in the bundle")
        if full.is_symlink() or resolved_root not in full.resolve().parents:
            raise ReproManifestRejected("path_traversal", f"{path} resolves outside the bundle")
        if _sha256_file(full) != digest:
            raise ReproManifestRejected("digest_mismatch", f"{path} changed after signing")
    extra = sorted(set(_bundle_files(root)) - listed)
    if extra:
        raise ReproManifestRejected("unlisted_file", f"files not in the manifest: {extra}")
    return VerifiedBundle(entry_point, source_uri, key_id, dict(pairs))


def build_signed_manifest(
    root: Path,
    entry_point: str,
    source_uri: str,
    key: SigningKey,
    *,
    build: str,
    persona: str,
    model: str,
    run_label: str,
    captured_at: str,
) -> dict[str, Any]:
    """Sign a local bundle the way team-hermod does. For tests and repository-held repros."""
    entry_point = safe_relative_path(entry_point)
    check_source_uri(source_uri)
    entries = []
    for rel in _bundle_files(root):
        safe_relative_path(rel)
        full = root / rel
        entries.append(
            {
                "path": rel,
                "sha256": _sha256_file(full),
                "bytes": full.stat().st_size,
                "build": build,
                "timestamp": captured_at,
                "persona": persona,
                "model": model,
                "journey": None,
            }
        )
    if entry_point not in {entry["path"] for entry in entries}:
        raise ReproManifestRejected("entry_point", "entry_point is not a file in the bundle")
    pairs = [(entry["path"], entry["sha256"]) for entry in entries]
    return {
        "schema": EVIDENCE_SCHEMA,
        "kind": BUNDLE_KIND,
        "run_label": run_label,
        "created": captured_at,
        "evidence_root": source_uri,
        "entry_point": entry_point,
        "source_uri": source_uri,
        "entries": entries,
        "signature": {
            "version": SIGNATURE_VERSION,
            "signature_alg": SIGNATURE_ALG,
            "key_id": key.key_id,
            "signature": sign_payload(canonical_payload(pairs, entry_point, source_uri), key),
        },
    }


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ReproManifestRejected("malformed", f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def _no_constants(name: str) -> Any:
    raise ReproManifestRejected("malformed", f"{name} is not valid JSON")


def read_repro_manifest(path: Path) -> Any:
    """Parse ``manifest.json`` strictly: a small regular file, no duplicate keys, no NaN."""
    try:
        raw = read_regular_file(path, MAX_REPRO_MANIFEST_BYTES)
    except ManifestReadError as exc:
        raise ReproManifestRejected("malformed", f"manifest {exc}") from None
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_no_constants,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise ReproManifestRejected("malformed", "manifest is not valid UTF-8 JSON") from None


def _prepare_staging(staging: Path, bundle: Path) -> None:
    if staging.is_symlink():
        raise ReproManifestRejected("path_traversal", "staging directory is a symlink")
    resolved = staging.resolve()
    bundle_root = bundle.resolve()
    if resolved == bundle_root or bundle_root in resolved.parents:
        raise ReproManifestRejected("malformed", "staging directory is inside the bundle")
    if staging.exists() and (not staging.is_dir() or any(staging.iterdir())):
        raise ReproManifestRejected("malformed", "staging directory is not an empty directory")


def stage_verified_bundle(
    manifest: object, bundle: str | Path, staging: str | Path, keys: Mapping[str, bytes]
) -> VerifiedBundle:
    """Verify, then copy only listed files into an empty directory, re-hashing every copy.

    Nothing is created until the whole bundle has verified. Each file is read once, without
    following a link, and the bytes written are the bytes whose digest matched.
    """
    bundle, staging = Path(bundle), Path(staging)
    verified = verify_signed_manifest(manifest, bundle, keys)
    _prepare_staging(staging, bundle)
    contents: dict[str, bytes] = {}
    for path, digest in verified.files.items():
        try:
            data = read_regular_file(bundle / path, 1 << 31)
        except ManifestReadError as exc:
            raise ReproManifestRejected("path_traversal", f"{path} {exc}") from None
        if hashlib.sha256(data).hexdigest() != digest:
            raise ReproManifestRejected("digest_mismatch", f"{path} changed while staging")
        contents[path] = data
    staging.mkdir(parents=True, exist_ok=True)
    for path, data in contents.items():
        target = staging / path
        target.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags, 0o644)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    return verified


def keys_from_env(environ: Mapping[str, str]) -> dict[str, bytes]:
    key = SigningKey.from_env(environ)
    return {key.key_id: key.secret}


def repro_argv(entry: Path) -> list[str]:
    return ["npx", "--no-install", "playwright", "test", str(entry), "--reporter=line"]


def repro_env(environ: Mapping[str, str]) -> dict[str, str]:
    """Only what Playwright needs and the QA fixture variables; never the signing key."""
    env = {key: environ[key] for key in RUN_ENV_KEYS if key in environ}
    env.update({k: v for k, v in environ.items() if k.startswith(RUN_ENV_PREFIX)})
    return env


Runner = Callable[..., Any]


def run_staged(
    verified: VerifiedBundle,
    staging: Path,
    *,
    cwd: Path,
    environ: Mapping[str, str],
    runner: Runner = subprocess.run,
    runs: int = RUNS,
) -> int:
    """Run the staged entry point ``runs`` times; return how many runs reproduced (failed)."""
    entry = (staging / verified.entry_point).resolve()
    reproduced = 0
    for _ in range(runs):
        completed = runner(
            repro_argv(entry),
            cwd=str(cwd),
            env=repro_env(environ),
            timeout=RUN_TIMEOUT_SECONDS,
            check=False,
        )
        reproduced += completed.returncode != 0
    return reproduced


# ---------------------------------------------------------------------------------------- CLI


def _cmd_manifest_validate(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    allowed = load_allowlist([Path(p) for p in args.allowlist], environ=environ)
    status = 0
    for name in args.manifests:
        problems = validate_file(Path(name), allowed_hosts=allowed)
        for problem in problems:
            print(problem.render(name))
        if problems:
            status = 1
        else:
            print(f"{name}: valid")
    if allowed is None:
        print(
            "note: hosts were checked for nonprod and production markers only; no exact host "
            "allowlist was given (--allowlist), so team-hermod's intake check is the authority.",
            file=sys.stderr,
        )
    return status


def _cmd_manifest_init(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    yaml = _yaml()
    allowed = load_allowlist([Path(p) for p in args.allowlist], environ=environ)
    if not REPOSITORY_RE.fullmatch(args.repository):
        print("REFUSED: --repository must be infiquetra/<name>", file=sys.stderr)
        return 1
    try:
        data = starter_manifest(args.repository, args.archetype, args.base_url)
    except ValueError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=False)
    problems = validate_text(text, allowed_hosts=allowed)
    if problems:
        for problem in problems:
            print(problem.render(args.output))
        return 1
    write_new_file(Path(args.output), text)
    print(f"wrote {args.output}; fill in each needs_info entry, then run manifest validate")
    return 0


def _cmd_dispatch(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    allowed = load_allowlist([Path(p) for p in args.allowlist], environ=environ)
    try:
        raw = read_regular_file(Path(args.request), MAX_MANIFEST_BYTES)
        request = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_no_duplicate_keys, parse_constant=_no_constants
        )
    except (ManifestReadError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SetupError(f"cannot read the request: {_clean(str(exc))}") from None
    except ReproManifestRejected as exc:
        print(f"REFUSED: {exc.detail}", file=sys.stderr)
        return 1
    manifest = load_manifest(Path(args.manifest), allowed) if args.manifest else None
    try:
        envelope = build_envelope(request, manifest=manifest, allowed_hosts=allowed)
    except RequestRefused as exc:
        print(f"REFUSED: {_clean(str(exc))}", file=sys.stderr)
        return 1
    if args.format == "markdown":
        sys.stdout.write(envelope["body"])
    else:
        print(json.dumps(envelope, indent=2, ensure_ascii=False))
    return 0


def _cmd_repro(args: argparse.Namespace, environ: Mapping[str, str], runner: Runner) -> int:
    try:
        keys = keys_from_env(environ)
        manifest = read_repro_manifest(Path(args.manifest))
        if args.repro_cmd == "verify":
            verified = verify_signed_manifest(manifest, args.bundle, keys)
            print(f"OK: {len(verified.files)} files, entry point {verified.entry_point}")
            return 0
        if args.repro_cmd == "run":
            entry = _checked_structure(manifest)[1]
            if not PLAYWRIGHT_ENTRY.search(entry):
                raise ReproManifestRejected(
                    "entry_point", f"{entry} is not a Playwright spec; run it by hand"
                )
        staging = Path(args.into)
        verified = stage_verified_bundle(manifest, args.bundle, staging, keys)
    except (ReproManifestRejected, OSError) as exc:
        print(f"REJECTED: {_clean(str(exc))}", file=sys.stderr)
        return 2
    entry = staging / verified.entry_point
    if args.repro_cmd == "stage":
        print(f"STAGED: {len(verified.files)} verified files in {staging}")
        print("fail-first: " + " ".join(repro_argv(entry)))
        return 0
    reproduced = run_staged(
        verified, staging, cwd=Path(args.cwd), environ=environ, runner=runner, runs=args.runs
    )
    print(f"score {reproduced}/{args.runs} reproduced ({entry})")
    return 1 if reproduced else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hermod_qa_cli.py",
        description="Onboard a repository to team-hermod, build a QA request, replay a repro.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    manifest = sub.add_parser("manifest", help="author and validate .qa/manifest.yaml")
    msub = manifest.add_subparsers(dest="manifest_cmd", required=True)
    validate = msub.add_parser("validate", help="validate manifests (0 valid, 1 invalid)")
    validate.add_argument("manifests", nargs="+")
    validate.add_argument("--allowlist", action="append", default=[], help="exact host list")
    init = msub.add_parser("init", help="write a cold-start manifest; never overwrites")
    init.add_argument("--repository", required=True, help="infiquetra/<name>")
    init.add_argument("--archetype", action="append", required=True, choices=ARCHETYPES)
    init.add_argument("--base-url", help="nonprod https entry URL, if known")
    init.add_argument("--output", default=".qa/manifest.yaml")
    init.add_argument("--allowlist", action="append", default=[], help="exact host list")

    dispatch = sub.add_parser("dispatch", help="print a team-hermod intake issue envelope")
    dispatch.add_argument("--request", required=True, help="request JSON file (data only)")
    dispatch.add_argument("--manifest", help="the repository's .qa/manifest.yaml")
    dispatch.add_argument("--allowlist", action="append", default=[], help="exact host list")
    dispatch.add_argument("--format", choices=("json", "markdown"), default="json")

    repro = sub.add_parser("repro", help="verify, stage and run a signed 3/3 repro bundle")
    rsub = repro.add_subparsers(dest="repro_cmd", required=True)
    for name, text in (
        ("verify", "verify the signature and every digest (0 ok, 2 rejected)"),
        ("stage", "verify, then copy the verified files into an empty directory"),
        ("run", "verify, stage, then run the Playwright repro three times"),
    ):
        command = rsub.add_parser(name, help=text)
        command.add_argument("manifest", help="the bundle's manifest.json")
        command.add_argument("--bundle", required=True, help="local bundle directory")
        if name != "verify":
            command.add_argument("--into", required=True, help="empty staging directory")
        if name == "run":
            command.add_argument("--cwd", default=".", help="directory to run Playwright from")
            command.add_argument("--runs", type=int, default=RUNS, choices=range(1, 11))
    return parser


def main(
    argv: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    runner: Runner = subprocess.run,
) -> int:
    env = dict(os.environ) if environ is None else environ
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "manifest":
            if args.manifest_cmd == "validate":
                return _cmd_manifest_validate(args, env)
            return _cmd_manifest_init(args, env)
        if args.cmd == "dispatch":
            return _cmd_dispatch(args, env)
        return _cmd_repro(args, env, runner)
    except SetupError as exc:
        print(f"ERROR: {_clean(str(exc))}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
