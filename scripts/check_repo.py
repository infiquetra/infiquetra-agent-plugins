#!/usr/bin/env python3
"""Validate the public repository baseline and future plugin packages.

Standard library only, and no network access. This validator is the repository's
hermetic baseline: it must keep passing when a package index is unreachable, so
it never imports a third-party module and never fetches a schema. The published
Agent Plugins 1.0 specification requires the same of a client (section 5.2), so
the canonical ``$schema`` identifier is compared as a literal rather than
resolved.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote


REQUIRED_PATHS = (
    "README.md",
    "AGENTS.md",
    "CLAUDE.md",
    ".gitignore",
    "llms.txt",
    ".github/CODEOWNERS",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".github/copilot-instructions.md",
    ".github/ISSUE_TEMPLATE/config.yml",
    ".github/ISSUE_TEMPLATE/capability.yml",
    ".github/ISSUE_TEMPLATE/enhancement.yml",
    ".github/ISSUE_TEMPLATE/defect.yml",
    ".github/ISSUE_TEMPLATE/exploration.yml",
    ".github/ISSUE_TEMPLATE/context-update.yml",
    ".github/workflows/ci.yml",
    "docs/README.md",
    "docs/public-safe-summary.md",
    "docs/cross-vendor-plugin-architecture-brief.md",
    "docs/engineering-journal/README.md",
    "docs/engineering-journal/LEARNINGS.md",
    "docs/engineering-journal/DECISIONS.md",
    "docs/engineering-journal/QUEUED.md",
    "docs/engineering-journal/ARCHIVE.md",
    "docs/engineering-journal/narratives/_template.md",
    "docs/engineering-journal/audits/_template.md",
)

# Root files this repository must not carry. AGENTS.md is the one authored repository
# instruction file. GEMINI.md is retired: Antigravity reads AGENTS.md natively and Gemini CLI
# is no longer in the fleet. A reintroduced file is reported with a pointer to AGENTS.md, not
# as a missing-file gap.
FORBIDDEN_ROOT_PATHS = ("GEMINI.md",)

# The root CLAUDE.md is the one allowed second file, and only as an import stub. Its first line
# is exactly this, which Claude Code expands into the contents of AGENTS.md. That keeps
# AGENTS.md reachable on every account and machine without a Claude Code setting.
CLAUDE_MD_IMPORT_LINE = "@AGENTS.md"
# An optional section for notes that are true only of Claude Code may follow the import line.
CLAUDE_MD_ONLY_HEADING = "## Claude Code only"

MARKDOWN_LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
EXTERNAL_PREFIXES = ("http://", "https://", "mailto:", "tel:")
PLUGIN_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"

# Agent Plugins 1.0 requires exactly two manifest fields: `$schema` and `name`.
# This repository additionally requires `version` and `description`. That extra
# strictness is deliberate and repository-local: every package published from
# this catalog carries a real release lifecycle, so a manifest with no version
# or no description is a defect here even though the specification tolerates
# one. Recording the distinction in code keeps the repository rule from being
# mistaken for a specification rule by a later reader.
SPECIFICATION_REQUIRED_MANIFEST_FIELDS = ("name",)
REPOSITORY_REQUIRED_MANIFEST_FIELDS = ("name", "version", "description")

# Presentation metadata (who wrote the package, where it lives, how it is
# licensed, what it is about) is authored in the portable manifest, and the
# marketplace generator reads it from there. `claude plugin validate --strict`
# requires `author` in `.claude-plugin/plugin.json` (`stage_muse_plugin` strips
# it when staging for Muse), while `repository`, `keywords`, `homepage`, and
# `license` are forbidden in `.claude-plugin/plugin.json`.
CLAUDE_PRESENTATION_FIELDS = ("repository", "keywords", "homepage", "license")
PORTABLE_PRESENTATION_FIELDS = ("author", "repository", "license", "keywords")
CLAUDE_MANIFEST_RELATIVE = Path(".claude-plugin") / "plugin.json"

# The provenance manifest a synchronization script writes beside a derived
# package. It records where the bytes came from and what may be done to each
# path on the next synchronization.
PROVENANCE_FILENAME = "PROVENANCE.json"
PROVENANCE_REQUIRED_FIELDS = ("source_repository", "source_commit")

# The only files inside a derived package that its manifest is not required to
# classify: the manifest itself, which cannot record its own digest, and
# interpreter artifacts, which are never committed. Everything else must be
# accounted for, in both directions.
#
# The bytecode exemption is about *placement*, not about the suffix. Keyed on
# the suffix alone it exempted those suffixes anywhere in the tree at any depth,
# so `plugins/unifi/skills/unifi-network/scripts/smuggled.pyo` could hold
# arbitrary text and pass this gate unlisted. See `_is_interpreter_bytecode`.
PROVENANCE_UNMANAGED_NAMES = (PROVENANCE_FILENAME,)
PROVENANCE_UNMANAGED_DIRECTORY_NAMES = ("__pycache__",)
PROVENANCE_BYTECODE_SUFFIXES = (".pyc", ".pyo")

# Every path in a derived tree is exactly one of these three kinds.
BYTE_COPY = "upstream-byte-copy"
TRANSFORM = "deterministic-transform"
TARGET_OWNED = "target-owned"
PATH_CLASSIFICATIONS = (BYTE_COPY, TRANSFORM, TARGET_OWNED)

# The two kinds whose text was written upstream. A file of either kind that
# still has the digest its manifest records is third-party prose this repository
# may not edit, so three checks that judge how *this* repository writes do not
# apply to it. See `verified_upstream_files`.
UPSTREAM_CLASSIFICATIONS = (BYTE_COPY, TRANSFORM)

# Generated, read-only bundles live under this directory name inside a
# consuming package. Each carries a stamp block, and the digest recorded in
# that block covers the file with the stamp block itself removed, because a
# digest can never be computed over bytes that contain it.
BUNDLE_DIRECTORY_NAME = "_bundled"
BUNDLE_STAMP_BEGIN = "# --- generated bundle stamp: do not edit ---"
BUNDLE_STAMP_END = "# --- end generated bundle stamp ---"
BUNDLE_OUTPUT_DIGEST_FIELD = "output-sha256"
BUNDLE_SOURCE_DIGEST_FIELD = "source-sha256"
BUNDLE_SOURCE_PATH_FIELD = "source-path"
BUNDLE_GENERATED_BY_FIELD = "generated-by"
BUNDLE_SOURCE_VERSION_FIELD = "source-version"
BUNDLE_SOURCE_COMMIT_FIELD = "source-commit"

# Every field the bundler writes into a stamp is required here. Any one of them
# left optional can simply be deleted by hand, which disables the comparison it
# feeds while this gate still reports green: without `source-path` and
# `source-sha256` there is no comparison with Fleet Core at all, and without
# `source-version` and `source-commit` nothing records which upstream release
# the bytes came from.
BUNDLE_REQUIRED_STAMP_FIELDS = (
    BUNDLE_GENERATED_BY_FIELD,
    BUNDLE_SOURCE_VERSION_FIELD,
    BUNDLE_SOURCE_COMMIT_FIELD,
    BUNDLE_SOURCE_PATH_FIELD,
    BUNDLE_SOURCE_DIGEST_FIELD,
    BUNDLE_OUTPUT_DIGEST_FIELD,
)
FLEET_CORE_PLUGIN_NAME = "fleet-core"
FLEET_BUNDLE_FILENAME = "fleet-bundle.json"

# Catalog frontmatter includes Claude's per-skill invocation switch. See the
# 2026-10-13 and 2026-12-02 decisions for the exceptions to the portable schema.
SKILL_FRONTMATTER_FIELDS = (
    "name",
    "description",
    "license",
    "metadata",
    "allowed-tools",
    "disable-model-invocation",
)
SKILL_DOCUMENT_NAME = "SKILL.md"
MAX_SKILL_LINES = 400
MAX_GLOBAL_LISTING_CHARS = 6000  # Exclusive.
SIBLING_WORKFLOWS = ("ideate", "brainstorm", "plan", "strategy", "doc-review")
SIBLING_WORKFLOW_NAME = re.compile(
    r"(?<![A-Za-z0-9_-])/?(" + "|".join(map(re.escape, SIBLING_WORKFLOWS)) + r")(?![A-Za-z0-9_-])",
    re.IGNORECASE | re.ASCII,
)

FRONTMATTER_DELIMITER = "---"
FRONTMATTER_KEY = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*):(?:[ \t]+(.*))?$")

# Credential detection by value rather than by field name. Every other guard in
# this repository rejects credential-shaped field *names*; a real key, password,
# or bearer token pasted into an allowed free-text value — a profile's `notes`,
# `description`, or `ownership` string — passes all of them. These two families
# close that gap. A bare high-entropy scan was rejected as the third family: a
# provenance manifest is nothing but sha256 digests, so bare entropy would fire
# on every package in the catalog and the gate would be turned off within a day.
#
# Family one: literal formats that are credentials wherever they appear. Matched
# in every text file of a package, source included, because a real key committed
# into source is a leak regardless of what the surrounding code does with it.
CREDENTIAL_FORMATS = (
    ("AWS access key id", re.compile(r"\b(?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("GitHub fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}\b")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b")),
    ("Stripe secret key", re.compile(r"\bsk_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{24,}\b")),
    ("OpenAI API key", re.compile(r"\bsk-[A-Za-z0-9]{32,}\b")),
    (
        "JSON web token",
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    ),
    ("private key block", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----")),
    ("credential embedded in a URL", re.compile(r"://[^/\s:@]+:[^/\s@]{3,}@")),
)

# Family two: a credential-shaped key assigned a value that carries real entropy.
# Applied only to data and documentation files, never to source. Source that
# *handles* a credential legitimately names one on almost every line
# (`api_key = (api_key or "").strip()`, `"X-Api-Key": self.api_key`), and firing
# there produces nothing but false positives; a literal key in source is family
# one's job.
CREDENTIAL_VALUE_DATA_SUFFIXES = (
    ".cfg",
    ".conf",
    ".env",
    ".ini",
    ".json",
    ".md",
    ".properties",
    ".toml",
    ".txt",
    ".yaml",
    ".yml",
)
# Mirrors ``site_profile.CREDENTIAL_NAME_FRAGMENTS``. The strict in-text key set
# is derived from it rather than spelled out a second time, which is what stops
# the gate and the two loaders drifting into separate dialects of one rule.
CREDENTIAL_NAME_FRAGMENTS = (
    "apikey",
    "authorization",
    "bearer",
    "credential",
    "passphrase",
    "passwd",
    "password",
    "privatekey",
    "secret",
    "token",
)

# Mirrors ``site_profile.CREDENTIAL_KEY_EXACT_IN_TEXT``. Short and compound
# spellings that occur inside free text but never as a schema property name.
# Matched whole, so a field called ``author`` is not mistaken for ``auth``.
CREDENTIAL_KEY_EXACT_IN_TEXT = ("auth", "accesskey", "clientsecret")

# Mirrors ``site_profile.CREDENTIAL_ASSIGNMENT_IN_TEXT``. The value is captured
# by lookahead so the match itself ends at the delimiter.
# Consuming the value instead let an innocent key swallow a strict one standing
# inside it: in ``"notes": "controller password=hunter2"`` the scan matched
# ``notes``, found it harmless, and resumed *after* the password it had eaten.#
# An assignment is one line, and "one line" has to mean the same thing here as it
# does in the gate, which reads a line with ``str.splitlines()``. Naming only
# ``\n`` was the first repair of this defect and fixed one instance of it: nine
# other boundaries still diverged and eight were fail-open in the loader.
#: Every boundary ``str.splitlines()`` recognises, which is the definition the
#: repository gate reads a line by. ``\r\n`` needs no separate entry: both of its
#: characters are here, so neither can be consumed as horizontal whitespace and
#: neither can appear inside a value.
CREDENTIAL_LINE_BREAKS = "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"

#: The same set as a regular-expression character-class body, built from the
#: string above so the two cannot disagree.
_LINE_BREAK_CLASS = "".join(
    f"\\x{ord(character):02x}" if ord(character) < 0x100 else f"\\u{ord(character):04x}"
    for character in CREDENTIAL_LINE_BREAKS
)

CREDENTIAL_ASSIGNMENT_IN_TEXT = re.compile(
    r"(?i)(?:^|[^A-Za-z0-9_-])([A-Za-z][A-Za-z0-9_-]{1,31})[\"']?"
    rf"[^\S{_LINE_BREAK_CLASS}]*[:=][^\S{_LINE_BREAK_CLASS}]*"
    rf"[\"']?(?=([^\"',;{_LINE_BREAK_CLASS}]{{1,200}}))"
)

# Mirrors ``site_profile.CREDENTIAL_SCHEME_WORDS``. An auth scheme word sits
# between the key and the credential in ``authorization: Bearer <token>``, so
# scheme words and placeholders are stepped over and the literal standing behind
# them is what gets graded.
CREDENTIAL_SCHEME_WORDS = frozenset(
    {"bearer", "basic", "digest", "token", "apikey", "hmac", "negotiate"}
)

# Mirrors ``site_profile.CREDENTIAL_TEMPLATE_EXPRESSION``. A reference written in
# several whitespace-separated pieces is collapsed to one placeholder before the
# value is split, so a bare inner word is never graded as the candidate.
CREDENTIAL_TEMPLATE_EXPRESSION = re.compile(
    r"\$\{[^}]*\}|\{\{[^}]*\}\}|\{%[^%]*%\}|%\([^)]*\)s?|\$[A-Za-z_][A-Za-z0-9_]*"
)

# Values that name a secret rather than being one. A profile is expected to point
# at where the credential lives, so these must never be reported.
CREDENTIAL_PLACEHOLDER = re.compile(
    r"(?i)^(?:redacted|removed|omitted|none|null|true|false|unset|empty|"
    r"change[_-]?me|example|placeholder|your[_-].*|my[_-].*|"
    r"x{3,}|\*{3,}|\.{3,}|-{3,}|_{3,})$"
)
CREDENTIAL_REFERENCE_PREFIX = re.compile(
    r"(?i)^(?:env|vault|op|aws|gcp|azure|secretref|ref)[:/]"
)

# A machine-specific home directory baked into a portable path. This repository
# ships to any operator's machine, not just the one a package was authored or
# captured on, so an absolute path naming a *real* user's home directory is a
# defect wherever it appears: at best it is a broken path on every other
# machine, at worst it names the author by their account name. Matched with a
# lookbehind so a substring inside a longer word (``SubUsers/``) is never
# mistaken for the path separator that starts a home directory.
MACHINE_SPECIFIC_PATH = re.compile(r"(?<![A-Za-z0-9_])/(?:Users|home)/([^/\s\"'()<>]+)/")

# The usernames each of ``/Users/`` and ``/home/`` may name without being a
# real machine. ``operator`` is the placeholder this repository's own fixtures
# and generated examples use on purpose. ``example``, ``op``, and ``test`` are
# documentation placeholders three existing fixtures already used before this
# check existed (a shipped installer example, and two test fixtures) -- names
# nobody would mistake for a real account, unlike an invented username that
# merely happens not to be anyone's. Nothing else is inert: an invented
# username still reads as somebody's real home directory to a reader who does
# not already know it is fake, which is exactly the ambiguity this set exists
# to remove without growing without bound.
INERT_HOME_DIRECTORY_USERS = frozenset({"operator", "example", "op", "test"})

# Directories this check scans. ``docs/`` is deliberately excluded: historical
# evidence and narratives are allowed to quote a real path as part of the
# record they preserve (see the 2026-09-22 custody-move decision item 6,
# "Captured fixture transcripts keep the machine paths they recorded").
MACHINE_SPECIFIC_PATH_SCAN_DIRECTORIES = ("plugins", "scripts", "ports", "schemas", "tests")

# Every suffix Claude Code loads as a hooks module (a "mod"). The engine treats
# each of them as an ES module whatever the suffix, so a ``.js`` mod is as
# Claude-specific as a ``.ts`` one, and all eight are held to the same place.
ENGINE_MODULE_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")

# The only directory a module source may sit in: a package's Claude adapter.
CLAUDE_ADAPTER_DIRECTORY_NAME = "com.infiquetra.claude"

# Semgrep rule-test targets are scan data, not module source, and Semgrep pairs
# each target with the rule file beside it, so they cannot live anywhere else.
# A TypeScript or JavaScript file here is accepted only when its stem names a
# rule file in the same directory; anything unpaired is still refused.
SEMGREP_RULE_TEST_DIRECTORY = (
    ("plugins", "reviews", "references", "semgrep"),
)

# When the repository is a git work tree, the module-source check takes its
# candidates from git (tracked files plus untracked files ``.gitignore`` does not
# exclude), so ``.gitignore`` stays the one authority on what can be committed.
# Without git it walks the tree and prunes these directory names instead: git's
# own data, and the cache, build and local agent-state directories the
# repository's ``.gitignore`` keeps out of every commit
# (``ModuleSourceFallbackTests`` checks the list against ``.gitignore``). A
# ``node_modules`` directory is not ignored and is walked, because a committed
# dependency directory is as misplaced as any other module source. Other
# dot-directories are walked too, because several of them are committed and
# ship: ``.claude-plugin/``, ``.codex-plugin/``, ``.github/`` and ``.agents/``.
MODULE_SOURCE_PRUNED_DIRECTORY_NAMES = frozenset(
    {
        ".git",
        "__pycache__",
        "venv",
        ".venv",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "htmlcov",
        "dist",
        "build",
        ".claude",
        ".saga",
        ".serena",
        ".hermes",
        ".qwen",
        "memories",
        "sessions",
    }
)

# The one committed-looking path the check also skips: the API declarations
# ``claude --plugin-dir`` writes into ``<package>/.claude-plugin/types/``. That
# directory carries its own ``.gitignore`` and never ships.
ENGINE_WRITTEN_TYPES_DIRECTORY = (".claude-plugin", "types")

# The other file ``claude --plugin-dir`` writes when a package has a hooks
# module: ``<package>/tsconfig.json``, pointing at the engine-written types. It
# is Claude-only, so it must never be committed at the portable package root;
# the repository ``.gitignore`` ignores it and this check refuses it.
ENGINE_WRITTEN_PACKAGE_TSCONFIG = "tsconfig.json"


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_path(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def plugin_directories(root: Path) -> list[Path]:
    plugins = root / "plugins"
    if not plugins.is_dir():
        return []
    return sorted(path for path in plugins.iterdir() if path.is_dir())


def check_required_paths(root: Path) -> list[str]:
    return [f"missing required path: {path}" for path in REQUIRED_PATHS if not (root / path).exists()]


def check_forbidden_root_paths(root: Path) -> list[str]:
    return [
        f"{path} must not exist at the repository root: put repository instructions in AGENTS.md"
        for path in FORBIDDEN_ROOT_PATHS
        if (root / path).exists() or (root / path).is_symlink()
    ]


def check_root_claude_md(root: Path) -> list[str]:
    """Allow a root CLAUDE.md only as a regular file that imports AGENTS.md.

    The first line must be exactly ``@AGENTS.md``. It may be followed by a blank line and a
    ``## Claude Code only`` section; nothing else may follow the import line. A symlink, a
    different first line, or any other trailing content is refused.
    """
    path = root / "CLAUDE.md"
    if not (path.exists() or path.is_symlink()):
        return []
    advice = (
        f"CLAUDE.md at the repository root must be a regular file whose first line is exactly "
        f"{CLAUDE_MD_IMPORT_LINE!r}, optionally followed by a {CLAUDE_MD_ONLY_HEADING!r} "
        "section: put repository instructions in AGENTS.md"
    )
    if path.is_symlink() or not path.is_file():
        return [advice]
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return [advice]
    if not lines or lines[0] != CLAUDE_MD_IMPORT_LINE:
        return [advice]
    rest = [line for line in lines[1:] if line.strip()]
    if rest and rest[0] != CLAUDE_MD_ONLY_HEADING:
        return [advice]
    return []


def _link_target(raw_target: str) -> str:
    target = raw_target.strip()
    if target.startswith("<") and ">" in target:
        target = target[1 : target.index(">")]
    else:
        target = target.split(maxsplit=1)[0]
    return unquote(target.split("#", 1)[0])


def _crosses_symlink(base: Path, relative: Path) -> bool:
    """True when `relative`, or any directory on the way to it from `base`, is a symbolic link.

    `base` itself is not inspected. Testing only the last component is not
    enough: a real file reached through a linked directory is as much another
    file's bytes as a linked file is.
    """
    current = base
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _is_derived_package(root: Path, name: str) -> bool:
    """True when the package's port descriptor says its files come from an upstream.

    An authored package has no upstream, so a ``PROVENANCE.json`` found in one is
    a leftover and proves nothing. A package with no descriptor, or one that does
    not validate, is not derived as far as this check can tell.
    """
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import port_config  # noqa: PLC0415  (local by design; port_config imports nothing from here)

    try:
        return not port_config.load(name, root).is_authored
    except port_config.PortConfigError:
        return False


def _verified_upstream_entries(plugin_dir: Path, payload: object) -> set[str]:
    """Package-relative paths one provenance manifest proves are upstream text."""
    if not isinstance(payload, dict):
        return set()
    for field in PROVENANCE_REQUIRED_FIELDS:
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            return set()
    entries = payload.get("files")
    if not isinstance(entries, list):
        return set()

    listed: dict[str, int] = {}
    candidates: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        path_value = entry.get("path")
        if not isinstance(path_value, str) or not path_value.strip():
            continue
        candidate = Path(path_value)
        if candidate.is_absolute() or ".." in candidate.parts:
            continue
        normalized = candidate.as_posix()
        listed[normalized] = listed.get(normalized, 0) + 1
        recorded = entry.get("sha256")
        if entry.get("classification") in UPSTREAM_CLASSIFICATIONS and isinstance(recorded, str):
            candidates[normalized] = recorded

    verified: set[str] = set()
    for normalized, recorded in candidates.items():
        # A path listed twice has two classifications, so neither is trusted.
        if listed[normalized] != 1:
            continue
        target = plugin_dir / normalized
        if _crosses_symlink(plugin_dir, Path(normalized)) or not target.is_file():
            continue
        if sha256_path(target) == recorded:
            verified.add(normalized)
    return verified


def verified_upstream_files(root: Path) -> frozenset[str]:
    """Repository-relative files that a provenance manifest proves are upstream text.

    A derived package carries third-party files this repository copies and may
    not edit. Three checks judge how this repository writes rather than whether
    a file is dangerous, and upstream prose fails them for reasons nobody here
    can repair: ``check_markdown_links`` (Swift's ``^[text](inflect: true)`` is
    link-shaped), the credential *assignment* heuristic in
    ``check_secret_free_values`` (documentation shows ``password=...`` examples),
    and ``check_machine_specific_paths`` (examples name a home directory). Those
    three skip the files returned here.

    A file is returned only when all of this holds: its package's port
    descriptor is a derived one; the package has a readable ``PROVENANCE.json``
    naming a source repository and commit; exactly one entry names the file;
    that entry classifies it ``upstream-byte-copy`` or
    ``deterministic-transform``; the file on disk is a regular file whose
    SHA-256 is the digest the entry records; and no component of the path from
    the repository root to the file, or to the manifest, is a symbolic link. An
    edited file therefore loses the exemption at once, and so does a
    ``target-owned`` file, a file in a package without a manifest, a file in an
    authored package that still carries an old manifest, and everything outside
    ``plugins/``.

    What stays enforced on every file, upstream or not: the literal credential
    formats in ``CREDENTIAL_FORMATS`` (provider keys, tokens, private key
    blocks), the provenance closed set and digests, the skill frontmatter
    rules, and the module source rules.

    The manifest is trusted as written. Proving that the recorded digest is the
    upstream digest is ``scripts/sync_vendor_source.py --check``'s job, against
    the pinned commit in ``schemas/vendor-pins.json``; this function proves only
    that the file has not changed since the manifest was written.
    """
    root = root.resolve()
    verified: set[str] = set()
    for plugin_dir in plugin_directories(root):
        manifest = plugin_dir / PROVENANCE_FILENAME
        package = plugin_dir.relative_to(root)
        if _crosses_symlink(root, package / PROVENANCE_FILENAME) or not manifest.is_file():
            continue
        if not _is_derived_package(root, plugin_dir.name):
            continue
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        verified.update(
            (package / relative).as_posix()
            for relative in _verified_upstream_entries(plugin_dir, payload)
        )
    return frozenset(verified)


def check_markdown_links(root: Path) -> list[str]:
    errors: list[str] = []
    root = root.resolve()
    upstream = verified_upstream_files(root)
    for document in sorted(root.rglob("*.md")):
        relative_document = document.relative_to(root)
        if any(part in MODULE_SOURCE_PRUNED_DIRECTORY_NAMES for part in relative_document.parts):
            continue
        if relative_document.as_posix() in upstream:
            # Upstream prose: its links are upstream's, and so is link-shaped
            # text that is not a link at all.
            continue
        text = document.read_text(encoding="utf-8")
        for match in MARKDOWN_LINK.finditer(text):
            raw = match.group(1).strip()
            if raw.startswith(EXTERNAL_PREFIXES) or raw.startswith("#"):
                continue
            target = _link_target(raw)
            if not target or "{" in target or "}" in target:
                continue
            destination = (document.parent / target).resolve()
            if not destination.is_relative_to(root):
                errors.append(f"local link escapes repository root in {relative_document}: {raw}")
            elif not destination.exists():
                errors.append(f"broken local link in {relative_document}: {raw}")
    return errors


def check_plugin_manifests(root: Path) -> list[str]:
    errors: list[str] = []
    for plugin_dir in plugin_directories(root):
        manifest = plugin_dir / "plugin.json"
        relative = manifest.relative_to(root)
        if not manifest.is_file():
            # A consumer may land its build declaration (U3) before the
            # portable Agent Plugins manifest is synchronized (U10). That
            # directory is not yet a plugin package, so a missing manifest
            # is not a defect while the declaration is present.
            if (plugin_dir / FLEET_BUNDLE_FILENAME).is_file():
                continue
            errors.append(f"missing plugin manifest: {relative}")
            continue
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"invalid plugin manifest {relative}: {exc}")
            continue
        if payload.get("$schema") != PLUGIN_SCHEMA:
            errors.append(f"unexpected or missing $schema in {relative}")
        for field in REPOSITORY_REQUIRED_MANIFEST_FIELDS:
            value = payload.get(field)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"missing non-empty {field} in {relative}")
        errors.extend(_portable_presentation_errors(payload, relative))
        errors.extend(_claude_presentation_errors(plugin_dir, root))
    errors.extend(_muse_staging_errors(root))
    return errors


def _portable_presentation_errors(payload: dict[str, object], relative: Path) -> list[str]:
    """One error per field of ``PORTABLE_PRESENTATION_FIELDS`` the manifest lacks or states badly.

    ``author`` is an object with a non-empty ``name``, ``keywords`` a non-empty
    list of non-empty strings, and every other field a non-empty string.
    """
    errors: list[str] = []
    for field in PORTABLE_PRESENTATION_FIELDS:
        value = payload.get(field)
        if field == "author":
            name = value.get("name") if isinstance(value, dict) else None
            valid = isinstance(name, str) and bool(name.strip())
            expected = "author with a non-empty name"
        elif field == "keywords":
            valid = (
                isinstance(value, list)
                and bool(value)
                and all(isinstance(word, str) and bool(word.strip()) for word in value)
            )
            expected = "non-empty keywords list of strings"
        else:
            valid = isinstance(value, str) and bool(value.strip())
            expected = f"non-empty {field}"
        if not valid:
            errors.append(f"missing {expected} in {relative}")
    return errors


def _claude_presentation_errors(plugin_dir: Path, root: Path) -> list[str]:
    manifest = plugin_dir / CLAUDE_MANIFEST_RELATIVE
    if not manifest.is_file():
        return []
    relative = manifest.relative_to(root)
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"invalid Claude plugin manifest {relative}: {exc}"]
    if not isinstance(payload, dict):
        return [f"invalid Claude plugin manifest {relative}: expected a JSON object"]
    portable = (plugin_dir / "plugin.json").relative_to(root)
    return [
        f"{relative} must not carry {field}: put presentation metadata in the "
        f"portable {portable}, which the marketplace generator reads"
        for field in CLAUDE_PRESENTATION_FIELDS
        if field in payload
    ]


def _muse_staging_errors(root: Path) -> list[str]:
    """Staging the Muse catalog must succeed and leave no competing manifest behind.

    Muse reports a root `plugin.json` or a `.codex-plugin/` directory beside the
    Claude manifest as `multiple-manifests`, so a staged package carrying either
    would validate as the wrong thing. The import is local, matching the other
    generated-artifact checks in this file.
    """
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from sync_marketplace import MarketplaceError, stage_muse_marketplace  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as scratch:
        try:
            staged = stage_muse_marketplace(root, Path(scratch) / "muse-marketplace")
        except (MarketplaceError, OSError) as exc:
            return [f"Muse staging failed: {exc}"]
        errors: list[str] = []
        for package in sorted((staged / "plugins").iterdir()):
            for competing in ("plugin.json", ".codex-plugin"):
                if (package / competing).exists():
                    errors.append(
                        f"Muse staging left {competing} in the staged package {package.name}"
                    )
        return errors


def _relative_path_error(relative_manifest: Path, index: int, path_value: object) -> str | None:
    if not isinstance(path_value, str) or not path_value.strip():
        return f"provenance entry {index} in {relative_manifest} has no path"
    candidate = Path(path_value)
    if candidate.is_absolute() or ".." in candidate.parts:
        return f"provenance entry {index} in {relative_manifest} has an unsafe path: {path_value}"
    return None


def _check_provenance_entry(
    root: Path,
    plugin_dir: Path,
    relative_manifest: Path,
    index: int,
    entry: object,
) -> list[str]:
    if not isinstance(entry, dict):
        return [f"provenance entry {index} in {relative_manifest} is not an object"]

    path_value = entry.get("path")
    path_error = _relative_path_error(relative_manifest, index, path_value)
    if path_error is not None:
        return [path_error]

    assert isinstance(path_value, str)
    target = plugin_dir / path_value
    relative_target = target.relative_to(root)

    errors: list[str] = []
    classification = entry.get("classification")
    if classification not in PATH_CLASSIFICATIONS:
        errors.append(
            f"unknown provenance classification for {relative_target} in "
            f"{relative_manifest}: {classification!r}"
        )

    if not target.is_file():
        errors.append(f"provenance file missing: {relative_target}")
        return errors

    recorded = entry.get("sha256")
    if classification == TARGET_OWNED:
        # Target-owned source has no upstream counterpart and is never
        # overwritten by synchronization, so pinning its digest here would only
        # make an ordinary edit to it look like tampering.
        if recorded is not None:
            errors.append(
                f"target-owned provenance entry must not record a digest: {relative_target} "
                f"in {relative_manifest}"
            )
        return errors

    if classification == TRANSFORM:
        for field in ("source_sha256", "transform_version"):
            value = entry.get(field)
            if not isinstance(value, str) or not value.strip():
                errors.append(
                    f"transform provenance entry missing {field}: {relative_target} "
                    f"in {relative_manifest}"
                )

    if not isinstance(recorded, str) or not recorded.strip():
        errors.append(f"provenance entry missing sha256: {relative_target} in {relative_manifest}")
        return errors

    actual = sha256_path(target)
    if actual != recorded:
        errors.append(
            f"provenance digest mismatch: {relative_target} "
            f"(manifest {recorded}, content {actual})"
        )
    return errors


def _is_interpreter_bytecode(plugin_dir: Path, relative: Path) -> bool:
    """Compiled bytecode sitting where the interpreter actually writes it.

    CPython writes bytecode in exactly two places (PEP 3147): under a
    ``__pycache__`` directory, and — in the legacy sourceless layout — beside
    the ``.py`` file it was compiled from. Those two shapes are checkout noise
    and stay exempt from the closed set.

    A bytecode suffix anywhere else names an ordinary package file wearing a
    costume, and the manifest has to classify it. Exempting the suffix at any
    depth is what let a file named ``smuggled.pyo``, holding plain text, pass
    this gate without appearing in any provenance manifest.
    """
    if relative.suffix not in PROVENANCE_BYTECODE_SUFFIXES:
        return False
    if any(part in PROVENANCE_UNMANAGED_DIRECTORY_NAMES for part in relative.parts):
        return True
    return (plugin_dir / relative).with_suffix(".py").is_file()


def _managed_package_files(plugin_dir: Path) -> list[str]:
    """Every file inside a package that its provenance manifest must classify."""
    found: list[str] = []
    for path in sorted(plugin_dir.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(plugin_dir)
        if any(part in PROVENANCE_UNMANAGED_DIRECTORY_NAMES for part in relative.parts):
            continue
        if relative.name in PROVENANCE_UNMANAGED_NAMES:
            continue
        if _is_interpreter_bytecode(plugin_dir, relative):
            continue
        found.append(relative.as_posix())
    return found


def _closed_set_errors(
    root: Path,
    plugin_dir: Path,
    relative_manifest: Path,
    entries: list[object],
) -> list[str]:
    """Report the manifest and the package tree disagreeing on which files exist.

    ``_check_provenance_entry`` verifies only what the manifest already lists, so
    on its own it stays green after a managed entry is deleted from the manifest
    and after an unlisted executable is added to the package. Both directions are
    the same defect — the manifest has stopped describing the tree — so both are
    errors here, together with a path listed twice, which would otherwise let one
    file carry two different classifications and break the package's promise that
    every path has exactly one.

    Entries with an unusable path are skipped rather than counted as listed:
    ``_check_provenance_entry`` has already reported them by name.
    """
    listed: set[str] = set()
    duplicates: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        path_value = entry.get("path")
        if not isinstance(path_value, str) or not path_value.strip():
            continue
        candidate = Path(path_value)
        if candidate.is_absolute() or ".." in candidate.parts:
            continue
        normalized = candidate.as_posix()
        if normalized in listed:
            if normalized not in duplicates:
                duplicates.append(normalized)
            continue
        listed.add(normalized)

    errors = [
        f"duplicate provenance entry for {(plugin_dir / path).relative_to(root)} "
        f"in {relative_manifest}"
        for path in duplicates
    ]
    errors.extend(
        f"unlisted package file: {(plugin_dir / path).relative_to(root)} is not "
        f"classified by {relative_manifest}"
        for path in _managed_package_files(plugin_dir)
        if path not in listed
    )
    return errors


def check_provenance_manifests(root: Path) -> list[str]:
    """Verify each derived package against its own provenance manifest.

    The check is pure local computation: it recomputes the digest of every file
    the manifest lists and compares it to the recorded value. A package with no
    manifest is not an error here, because a package authored in this
    repository has no upstream to pin.

    The manifest is also closed over the package tree. Recomputing listed digests
    says nothing about a file the manifest never mentions, so ``_closed_set_errors``
    compares the two sets in both directions and rejects duplicate entries.
    """
    errors: list[str] = []
    for plugin_dir in plugin_directories(root):
        manifest = plugin_dir / PROVENANCE_FILENAME
        if not manifest.is_file():
            continue
        relative = manifest.relative_to(root)
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"invalid provenance manifest {relative}: {exc}")
            continue
        if not isinstance(payload, dict):
            errors.append(f"invalid provenance manifest {relative}: expected an object")
            continue
        for field in PROVENANCE_REQUIRED_FIELDS:
            value = payload.get(field)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"missing non-empty {field} in {relative}")
        entries = payload.get("files")
        if not isinstance(entries, list):
            errors.append(f"missing files list in {relative}")
            continue
        for index, entry in enumerate(entries):
            errors.extend(_check_provenance_entry(root, plugin_dir, relative, index, entry))
        errors.extend(_closed_set_errors(root, plugin_dir, relative, entries))
    return errors


def split_bundle_stamp(text: str) -> tuple[list[str] | None, str]:
    """Split a generated bundle into its stamp block and its remaining bytes.

    Returns ``(None, text)`` when the file carries no stamp block. The second
    element is what the recorded output digest covers, so the stamp is never
    inside the bytes it describes.
    """
    lines = text.splitlines(keepends=True)
    begin: int | None = None
    end: int | None = None
    for index, line in enumerate(lines):
        stripped = line.strip()
        if begin is None:
            if stripped == BUNDLE_STAMP_BEGIN:
                begin = index
        elif stripped == BUNDLE_STAMP_END:
            end = index
            break
    if begin is None or end is None:
        return None, text
    return lines[begin : end + 1], "".join(lines[:begin] + lines[end + 1 :])


def parse_bundle_stamp(stamp_lines: list[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in stamp_lines:
        body = line.strip().lstrip("#").strip()
        key, separator, value = body.partition(":")
        if not separator:
            continue
        key = key.strip()
        if key and key not in fields:
            fields[key] = value.strip()
    return fields


def bundle_output_digest(text: str) -> str:
    """Digest of a generated bundle with its own stamp block excluded."""
    _, payload = split_bundle_stamp(text)
    return sha256_text(payload)


def _bundled_files(root: Path) -> list[Path]:
    plugins = root / "plugins"
    if not plugins.is_dir():
        return []
    found: list[Path] = []
    for path in sorted(plugins.rglob("*")):
        if not path.is_file():
            continue
        parts = path.relative_to(root).parts
        if BUNDLE_DIRECTORY_NAME not in parts or "__pycache__" in parts:
            continue
        found.append(path)
    return found


def check_bundled_files(root: Path) -> list[str]:
    """Reject a generated bundle that is stale against its source or hand-edited.

    Two digest domains, because a stamp cannot hash the bytes that contain it.
    The generated-output digest (``output-sha256``) covers the file with the
    stamp excluded and fails as ``stale bundle`` when the body was edited. The
    source-payload digest (``source-sha256``) covers the live Fleet Core module
    and fails as ``stale source`` when that module moved and the bundle was not
    regenerated. The two signals are independent.

    Every field in ``BUNDLE_REQUIRED_STAMP_FIELDS`` is required and reported by
    name when absent. An optional field is a comparison that can be switched off
    by deleting one line, which is the same as not having the comparison.
    """
    errors: list[str] = []
    for path in _bundled_files(root):
        relative = path.relative_to(root)
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"unreadable generated bundle {relative}: {exc}")
            continue
        stamp_lines, payload = split_bundle_stamp(text)
        if stamp_lines is None:
            if path.suffix != ".py":
                fleet_core = root / "plugins" / FLEET_CORE_PLUGIN_NAME
                source_file = fleet_core / "scripts" / "fleet_commons" / path.name
                if not source_file.is_file():
                    errors.append(
                        f"stale source: {path.name} in {relative}: source file missing: "
                        f"{source_file.relative_to(root) if source_file.is_relative_to(root) else source_file}"
                    )
                    continue
                try:
                    actual_bytes = path.read_bytes()
                    source_bytes = source_file.read_bytes()
                except OSError as exc:
                    errors.append(f"unreadable generated bundle {relative}: {exc}")
                    continue
                if actual_bytes != source_bytes:
                    actual_digest = sha256_bytes(actual_bytes)
                    source_digest = sha256_bytes(source_bytes)
                    errors.append(
                        f"stale source: {path.name} in {relative} "
                        f"(bundle {actual_digest}, source {source_digest})"
                    )
                continue
            errors.append(f"unstamped generated bundle: {relative}")
            continue
        stamp = parse_bundle_stamp(stamp_lines)
        for field in BUNDLE_REQUIRED_STAMP_FIELDS:
            if not stamp.get(field, "").strip():
                errors.append(f"generated bundle stamp missing {field}: {relative}")
        recorded = stamp.get(BUNDLE_OUTPUT_DIGEST_FIELD)
        if recorded:
            actual = sha256_text(payload)
            if actual != recorded:
                errors.append(
                    f"stale bundle: {relative} (stamp {recorded}, content {actual})"
                )
        errors.extend(_check_bundle_source_freshness(root, relative, stamp))
    return errors


def _check_bundle_source_freshness(
    root: Path,
    relative: Path,
    stamp: dict[str, str],
) -> list[str]:
    """Compare the stamp's source-payload digest to the live Fleet Core module.

    Both stamp fields this reads are required by ``check_bundled_files``, so a
    stamp missing either has already been reported there by name; returning
    nothing here only avoids naming the same omission twice. The comparison
    itself is skipped when the tree carries no portable Fleet Core package,
    because there is then no live module to compare against. The two digest
    domains are independent, so a hand-edited body still reports as a stale
    bundle even when the source digest still matches.
    """
    source_rel = stamp.get(BUNDLE_SOURCE_PATH_FIELD)
    recorded = stamp.get(BUNDLE_SOURCE_DIGEST_FIELD)
    if not source_rel or not recorded:
        return []

    candidate = Path(source_rel)
    if candidate.is_absolute() or ".." in candidate.parts:
        return [f"generated bundle stamp has an unsafe source-path: {relative}"]

    fleet_core = root / "plugins" / FLEET_CORE_PLUGIN_NAME
    if not fleet_core.is_dir():
        return []

    module = candidate.stem
    source_file = fleet_core / candidate
    if not source_file.is_file():
        return [
            f"stale source: {module} in {relative}: source file missing: "
            f"{source_file.relative_to(root)}"
        ]

    actual = sha256_path(source_file)
    if actual == recorded:
        return []
    return [
        f"stale source: {module} in {relative} (stamp {recorded}, source {actual})"
    ]


def check_fleet_bundle_declarations(root: Path) -> list[str]:
    """Validate each consumer's closed Fleet Core build declaration.

    The declaration cannot live in the Agent Plugins manifest, whose schema
    forbids assigning semantics to unrecognized top-level fields. Checking it
    here keeps continuous integration hermetic: no network, no extra tool.
    """
    errors: list[str] = []
    # Lazy import: the bundler imports this module for stamp helpers, so a
    # top-level import would cycle while this file is still loading.
    from bundle_fleet_module import validate_declaration_file

    for plugin_dir in plugin_directories(root):
        declaration = plugin_dir / FLEET_BUNDLE_FILENAME
        if not declaration.is_file():
            continue
        relative = str(declaration.relative_to(root))
        errors.extend(validate_declaration_file(declaration, origin=relative))
    return errors


def check_fleet_bundle_outputs(root: Path) -> list[str]:
    """Verify the build declaration and the generated tree name the same files.

    ``check_bundled_files`` reads the bundles that are on disk, so it cannot see
    a bundle that was never generated at all. That blind spot is what let this
    package ship two client scripts importing a module nothing had written: the
    declaration named it, the tree did not carry it, and every validator passed.
    A declared module with no generated bundle, and a generated bundle no
    declaration accounts for, are both reported here.
    """
    # Lazy import for the same reason as the declaration check above: the
    # bundler imports this module for its stamp helpers.
    from bundle_fleet_module import BundleError, plan_copies, presence_errors
    from bundle_fleet_module import validate_declaration_file

    errors: list[str] = []
    for plugin_dir in plugin_directories(root):
        declaration = plugin_dir / FLEET_BUNDLE_FILENAME
        if not declaration.is_file():
            continue
        relative = str(declaration.relative_to(root))
        if validate_declaration_file(declaration, origin=relative):
            # A payload that fails its own schema cannot be planned from, and
            # check_fleet_bundle_declarations has already named the field.
            continue
        try:
            planned = plan_copies(root, plugin_dir)
        except BundleError as exc:
            errors.append(f"unusable fleet-bundle declaration {relative}: {exc}")
            continue
        errors.extend(presence_errors(root, plugin_dir, planned))
    return errors


def check_fleet_consumers_and_retirements(root: Path) -> list[str]:
    from bundle_fleet_module import BundleError, load_declaration

    errors = []
    if (root / "plugins/saga").exists():
        errors.append("retired package plugins/saga is present")
    consumers = set()
    for path in (root / "plugins").glob(f"*/{FLEET_BUNDLE_FILENAME}"):
        try:
            declaration = load_declaration(path, origin=str(path.relative_to(root)))
        except BundleError:
            continue  # check_fleet_bundle_declarations reports the invalid declaration.
        consumers.update(module["name"] for module in declaration["modules"])
    modules = root / "plugins/fleet-core/scripts/fleet_commons"
    for path in sorted(modules.glob("*.py")):
        if path.stem != "__init__" and path.stem not in consumers:
            errors.append(f"{path.relative_to(root)} has no fleet-bundle consumer")
    return errors


def read_frontmatter(text: str) -> dict[str, str] | None:
    """Read the top-level scalar keys of a YAML frontmatter block.

    Deliberately minimal, because this validator stays standard-library-only
    and Python ships no YAML parser. Read top-level scalar fields, folding
    description lines for the skill index. Keep booleans distinct from
    quoted strings and ignore nested metadata. Return ``None`` for a
    missing or unterminated block.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != FRONTMATTER_DELIMITER:
        return None
    fields: dict[str, str] = {}
    key = ""
    for line in lines[1:]:
        if line.rstrip() == FRONTMATTER_DELIMITER:
            if "description" in fields:
                fields["description"] = " ".join(_frontmatter_scalar(fields["description"]).split())
            return fields
        if key == "description" and line.startswith((" ", "\t")):
            fields[key] += " " + line.strip()
            continue
        if not line.strip() or line[0] in " \t-#":
            continue
        match = FRONTMATTER_KEY.match(line)
        if match:
            key, raw = match.groups()
            value = (raw or "").strip()
            if key == "description":
                fields[key] = "" if value in {">", ">-", ">+", "|", "|-", "|+"} else value
            elif key == "disable-model-invocation":
                # Keep quotes: "true" is a YAML string, not a boolean.
                fields[key] = re.split(r"\s+#", value, maxsplit=1)[0]
            else:
                fields[key] = _frontmatter_scalar(value)
    return None


def _frontmatter_scalar(raw: str | None) -> str:
    value = (raw or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def check_skill_frontmatter(root: Path) -> list[str]:
    """Check portable skills against the open Agent Skills specification.

    Only the portable skills tree at a package root is checked. A client
    extension directory carries that client's own conventions and is out of
    scope for the portable rules.
    """
    import port_config

    errors: list[str] = []
    tier1: list[tuple[str, str]] = []
    for plugin_dir in plugin_directories(root):
        skills = plugin_dir / "skills"
        if not skills.is_dir():
            continue
        try:
            scope = port_config.package_installation_scope(root, plugin_dir.name)
            explicit = port_config.package_explicit_only_skills(root, plugin_dir.name)
        except port_config.PortConfigError as exc:
            errors.append(str(exc))
            continue
        for skill_dir in sorted(path for path in skills.iterdir() if path.is_dir()):
            document = skill_dir / SKILL_DOCUMENT_NAME
            relative = document.relative_to(root)
            if not document.is_file():
                errors.append(f"missing skill document: {relative}")
                continue
            try:
                text = document.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                errors.append(f"unreadable skill document {relative}: {exc}")
                continue
            limit = 250 if plugin_dir.name == "mission-control" else MAX_SKILL_LINES
            if len(text.splitlines()) > limit:
                errors.append(f"{relative} exceeds {limit} lines")
            fields = read_frontmatter(text)
            if fields is None:
                errors.append(f"missing or unterminated frontmatter in {relative}")
                continue
            for field in fields:
                if field == "compatibility":
                    errors.append(
                        f"disallowed skill frontmatter field in {relative}: compatibility "
                        "is not accepted at the top level; declare it as "
                        "metadata.compatibility"
                    )
                elif field not in SKILL_FRONTMATTER_FIELDS:
                    errors.append(f"disallowed skill frontmatter field in {relative}: {field}")
            switch = fields.get("disable-model-invocation", "false")
            if switch not in {"true", "false"}:
                errors.append(f"{relative}: disable-model-invocation must be true or false")
            elif (switch == "true") != (skill_dir.name in explicit):
                errors.append(
                    f"{relative}: disable-model-invocation disagrees with explicit_only_skills"
                )
            description = fields.get("description", "")
            if not description:
                errors.append(f"missing frontmatter description in {relative}")
            if scope != "repo" and skill_dir.name not in explicit:
                tier1.append((skill_dir.name, description))
                # The frozen investigate skill routes design questions to /brainstorm.
                if (plugin_dir.name, skill_dir.name) != ("investigate", "investigate"):
                    slugs = {slug.lower() for slug in SIBLING_WORKFLOW_NAME.findall(description)}
                    for slug in sorted(slugs - {skill_dir.name}):
                        errors.append(f"{relative}: description names sibling skill {slug!r}")
            name = fields.get("name")
            if name is None:
                errors.append(f"missing frontmatter name in {relative}")
            elif name != skill_dir.name:
                errors.append(
                    f"skill name mismatch in {relative}: frontmatter name {name!r} "
                    f"does not match directory {skill_dir.name!r}"
                )
    size = implicit_listing_size(tier1)
    if size >= MAX_GLOBAL_LISTING_CHARS:
        errors.append(
            f"global implicit skill listing has {size} characters, must be < {MAX_GLOBAL_LISTING_CHARS}"
        )
    return errors


def implicit_listing_size(tier1: list[tuple[str, str]]) -> int:
    return len("\n".join(f"- {name}: {desc}" for name, desc in sorted(tier1)))


def _names_a_secret(value: str) -> bool:
    """True when the value points at where a credential lives instead of being one."""
    if CREDENTIAL_PLACEHOLDER.match(value):
        return True
    if CREDENTIAL_REFERENCE_PREFIX.match(value):
        return True
    if value.startswith(("$", "<", "{{", "{%", "%(")) or value.endswith(">"):
        return True
    if "${" in value or "{{" in value:
        return True
    return len(set(value)) <= 2 or value.isdigit()


def _is_strict_credential_key(key: str) -> bool:
    """Mirrors ``site_profile._is_strict_credential_key``."""
    normalized = "".join(character for character in key.lower() if character.isalnum())
    if any(fragment in normalized for fragment in CREDENTIAL_NAME_FRAGMENTS):
        return True
    return normalized in CREDENTIAL_KEY_EXACT_IN_TEXT


def _substantive_tokens(assigned: str) -> list[str]:
    """Mirrors ``site_profile._substantive_tokens``."""
    collapsed = CREDENTIAL_TEMPLATE_EXPRESSION.sub(" <redacted> ", assigned)
    return [
        token
        for token in collapsed.split()
        if token.lower() not in CREDENTIAL_SCHEME_WORDS and not _names_a_secret(token)
    ]


def credential_findings(text: str, *, include_assignments: bool) -> list[str]:
    """Describe every credential-shaped *value* in ``text``, by line.

    ``include_assignments`` turns on the credential-key-plus-entropy family. Pass
    it for data and documentation, not for source: see the note above
    ``CREDENTIAL_VALUE_DATA_SUFFIXES``.
    """
    findings: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for label, pattern in CREDENTIAL_FORMATS:
            if pattern.search(line):
                findings.append(f"line {number}: {label}")
        if not include_assignments:
            continue
        for match in CREDENTIAL_ASSIGNMENT_IN_TEXT.finditer(line):
            key, value = match.group(1), match.group(2)
            if not _is_strict_credential_key(key):
                continue
            tokens = _substantive_tokens(value)
            if len(tokens) != 1:
                # No substantive token is a placeholder, a reference or a bare
                # scheme word. Several of them is a sentence about a credential,
                # and every file this gate reads is prose or source, so the
                # descriptive reading applies throughout.
                continue
            findings.append(
                f"line {number}: {key!r} is assigned a credential-shaped value"
            )
    return findings


def check_secret_free_values(root: Path) -> list[str]:
    """Reject a credential written as a *value* anywhere inside a package.

    The repository's other guards — the site profile loader, its schema, and the
    compatibility matrix redaction check — all inspect field *names*. A password,
    API key, or bearer token pasted into an allowed free-text value such as
    ``notes``, ``description``, or ``ownership`` satisfies every one of them, so
    an operator told that validation excludes credentials can still ship one.

    Scoped to ``plugins/`` on purpose. These are the trees that leave this
    repository and land on an operator's machine, and it is the same scope every
    other package check here uses. Widening it to the whole repository would also
    make ``docs/reviews/`` a failure surface, and those reviewer reports are
    immutable evidence that quote credential-shaped text on purpose.
    """
    errors: list[str] = []
    root = root.resolve()
    plugins = root / "plugins"
    if not plugins.is_dir():
        return errors
    upstream = verified_upstream_files(root)
    for path in sorted(plugins.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            # Not text, so there is no value to read. A binary blob in a package
            # is check_provenance_manifests' problem, not this check's.
            continue
        relative = path.relative_to(root)
        # Verified upstream text keeps the literal credential formats and loses
        # only the assignment heuristic, which reads documentation examples such
        # as ``password=...`` as a credential.
        include = (
            path.suffix.lower() in CREDENTIAL_VALUE_DATA_SUFFIXES
            and relative.as_posix() not in upstream
        )
        for finding in credential_findings(text, include_assignments=include):
            errors.append(f"credential value in {relative}, {finding}")
    return errors


def check_machine_specific_paths(root: Path) -> list[str]:
    """Refuse a real home directory baked into a shipping-scoped text file.

    Scoped to ``plugins/``, ``scripts/``, ``ports/``, ``schemas/``, and
    ``tests/`` -- the trees a package or its tooling actually ships or is
    validated by. ``docs/`` is excluded: it carries historical evidence and
    narratives that are allowed to quote a real path as part of the record they
    preserve, and scrubbing those would falsify the history rather than protect
    an operator.

    Walked the same way ``check_secret_free_values`` walks ``plugins/``: every
    regular file under the scanned directories, skipping interpreter cache
    directories, which are never committed and never ship.
    """
    errors: list[str] = []
    root = root.resolve()
    upstream = verified_upstream_files(root)
    for directory_name in MACHINE_SPECIFIC_PATH_SCAN_DIRECTORIES:
        directory = root / directory_name
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            relative = path.relative_to(root).as_posix()
            if relative in upstream:
                # Upstream text names whatever example path its author chose.
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                # Not text, so there is no path literal to read.
                continue
            found = sorted(
                {
                    match.group(0)
                    for match in MACHINE_SPECIFIC_PATH.finditer(text)
                    if match.group(1) not in INERT_HOME_DIRECTORY_USERS
                }
            )
            for fragment in found:
                errors.append(
                    f"{relative}: names the machine-specific path {fragment!r}; use the inert "
                    "placeholder /Users/operator/ or /home/operator/ instead"
                )
    return errors


def _git_candidate_files(root: Path) -> list[str] | None:
    """Every file git would let a commit carry under *root*, or None without git.

    Tracked files plus untracked files ``.gitignore`` does not exclude. None when
    git is missing, fails, or *root* is not the top of its own work tree (a
    temporary directory inside some other checkout must not borrow its files).
    """
    try:
        top = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=False,
        )
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != root.resolve():
            return None
        listed = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    if listed.returncode != 0:
        return None
    return sorted({name for name in listed.stdout.decode("utf-8").split("\0") if name})


def _walked_candidate_files(root: Path) -> list[str]:
    """The fallback without git: walk *root*, pruning what ``.gitignore`` excludes."""
    found: list[str] = []
    for current, directories, files in os.walk(root):
        relative_directory = Path(current).relative_to(root)
        directories[:] = sorted(
            name for name in directories if name not in MODULE_SOURCE_PRUNED_DIRECTORY_NAMES
        )
        found.extend((relative_directory / name).as_posix() for name in files)
    return sorted(found)


def check_claude_module_sources(root: Path) -> list[str]:
    """Refuse a TypeScript or JavaScript module, or Claude's tsconfig, outside a Claude adapter.

    Claude Code mods are TypeScript modules the Claude CLI loads from a
    package's hooks file, and nothing but Claude runs them. The portable core
    must stay vendor-neutral (AGENTS.md, "Rules"), so a module source belongs
    under ``plugins/<package>/com.infiquetra.claude/`` and nowhere else: one at a
    package root, under ``skills/`` or ``scripts/``, or anywhere outside
    ``plugins/`` would be read as portable material by every other harness that
    reads the package. The same holds for the ``tsconfig.json`` the engine
    writes at a package root when it loads a hooks module.

    The check covers the whole repository rather than ``plugins/`` alone,
    because a module dropped in ``scripts/`` or ``tests/`` is just as misplaced.
    It includes committed dot-directories such as ``.claude-plugin/``, which
    holds distribution metadata only (DECISIONS.md, 2026-08-25). In a git work
    tree the candidates are the files git would let a commit carry; otherwise a
    walk prunes what ``.gitignore`` excludes. Either way the engine-written
    ``.claude-plugin/types/`` is skipped, because it ignores itself in git, and
    a Semgrep rule-test target beside its rule file is skipped, because it is
    scan data Semgrep requires beside the rule.
    """
    candidates = _git_candidate_files(root)
    if candidates is None:
        candidates = _walked_candidate_files(root)
    errors: list[str] = []
    for relative in candidates:
        parts = tuple(relative.split("/"))
        if len(parts) >= 3 and parts[0] == "plugins" and parts[2] == CLAUDE_ADAPTER_DIRECTORY_NAME:
            continue
        if any(
            parts[index : index + 2] == ENGINE_WRITTEN_TYPES_DIRECTORY
            for index in range(len(parts) - 2)
        ):
            continue
        if tuple(parts[:4]) in SEMGREP_RULE_TEST_DIRECTORY and (
            root / Path(*parts[:-1]) / (Path(parts[-1]).stem + ".yaml")
        ).is_file():
            continue
        at_package_root = len(parts) == 3 and parts[0] == "plugins"
        if at_package_root and parts[2] == ENGINE_WRITTEN_PACKAGE_TSCONFIG:
            errors.append(
                f"{relative}: the tsconfig Claude Code writes when it loads a hooks module; it "
                "is Claude-only and must not be committed at the portable package root"
            )
            continue
        if not parts[-1].lower().endswith(ENGINE_MODULE_SUFFIXES):
            continue
        errors.append(
            f"{relative}: TypeScript/JavaScript module source outside a Claude adapter; "
            f"Claude Code mods belong under plugins/<package>/{CLAUDE_ADAPTER_DIRECTORY_NAME}/"
        )
    return errors


def check_port_descriptors(root: Path) -> list[str]:
    """Every port descriptor loads, and names a package tree that exists.

    The descriptors under ``ports/`` are what `sync_vendor_source.py` overwrites
    a tree from and what `check_compatibility_matrix.py` binds a matrix to. A
    descriptor that does not load takes both of those tools down at the moment
    they are used, so it is caught by the repository gate instead — where the
    failure is one line naming the field, rather than a traceback in the middle
    of a synchronization.

    The import is local because this module is the one piece of tooling in the
    repository that must stay importable on its own: `sync_vendor_source.py`
    imports *it*, and a module-scope import back would be a cycle.
    """
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import port_config  # noqa: PLC0415  (local by design; see the docstring)

    errors: list[str] = []
    for name in port_config.available(root):
        try:
            config = port_config.load(name, root)
        except port_config.PortConfigError as error:
            errors.append(f"port descriptor: {error}")
            continue
        if not config.package_directory.is_dir():
            errors.append(
                f"port descriptor {name}: package_root {config.package_root} is not a directory"
            )
            continue
        if not config.manifest_path.is_file():
            errors.append(
                f"port descriptor {name}: names manifest {config.package_manifest}, which "
                f"{config.package_root} does not carry"
            )
        for relative in config.assessment.entrypoints:
            # An entrypoint that is only syntactically a path reaches the
            # interpreter, exits non-zero because the file is not there, and is
            # graded as the package failing -- a descriptor typo charged to the
            # package.
            if not (config.package_directory / relative).is_file():
                errors.append(
                    f"port descriptor {name}: assessment.entrypoints names {relative}, which "
                    f"{config.package_root} does not carry"
                )
    return errors


def check_marketplace_manifest(root: Path) -> list[str]:
    """The Claude marketplace must match what the package manifests describe.

    The file is generated by ``scripts/sync_marketplace.py``. A stale one is not
    a cosmetic drift: it is either a package this repository ships and nobody
    can install, or an entry whose install ends in "No manifest found in
    directory". Both are discovered by a person trying to install something,
    which is the worst place to discover either.

    The import is local, matching the bundler checks below: that module imports
    nothing from here, but keeping every generated-artifact check on the same
    pattern is what stops the next one from being a module-scope cycle.
    """
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from sync_marketplace import check_marketplace  # noqa: PLC0415  (local by design)

    return check_marketplace(root)


def check_codex_packaging_manifest(root: Path) -> list[str]:
    """The Codex marketplace and plugin manifests must match the generator.

    Codex looks for ``.agents/plugins/marketplace.json`` at the repository
    root and ``.codex-plugin/plugin.json`` in each plugin directory. Both are
    produced by ``scripts/sync_codex_packaging.py``. A stale copy is a package
    the catalog ships and Codex cannot install.
    """
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from sync_codex_packaging import check_codex_packaging  # noqa: PLC0415  (local by design)

    return check_codex_packaging(root)


def check_review_calibration(root: Path) -> list[str]:
    """The calibration file's format, and its fingerprint once a corpus run is recorded.

    The import is local, matching the generated-artifact checks above: the reviews
    module stays out of this file's module scope, and this file stays on the
    standard library. PyYAML is not imported here.
    """
    scripts_dir = str(Path(__file__).resolve().parents[1] / "plugins" / "reviews" / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import review_calibration  # noqa: PLC0415  (local by design)

    return review_calibration.check(root)


def check_repo(root: Path) -> list[str]:
    return [
        *check_required_paths(root),
        *check_forbidden_root_paths(root),
        *check_root_claude_md(root),
        *check_port_descriptors(root),
        *check_marketplace_manifest(root),
        *check_codex_packaging_manifest(root),
        *check_markdown_links(root),
        *check_plugin_manifests(root),
        *check_provenance_manifests(root),
        *check_bundled_files(root),
        *check_fleet_bundle_declarations(root),
        *check_fleet_bundle_outputs(root),
        *check_fleet_consumers_and_retirements(root),
        *check_skill_frontmatter(root),
        *check_secret_free_values(root),
        *check_machine_specific_paths(root),
        *check_claude_module_sources(root),
        *check_review_calibration(root),
    ]


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    errors = check_repo(root)
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    print("Repository validation passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
