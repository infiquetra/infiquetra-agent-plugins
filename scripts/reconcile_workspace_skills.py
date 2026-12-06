#!/usr/bin/env python3
"""Reconcile repo-local shadow skills in a workspace with this catalog.

Product checkouts collected skill directories by hand before the catalog
carried repo-scoped packages. ``scripts/install_client.py --workspace`` rightly
refuses to replace any of them. This script is the step that runs first: it
reads ``schemas/shadow-skill-migrations.json``, which names every audited
repository and skill pair and one action for each, and it does only what that
file declares.

``purge``
    Move a retired or wrong-stack copy out of the checkout.
``adopt-to-catalog``
    Move an unmanaged copy out of the way so the installer can place the
    catalog's copy of the same skill.
``normalize-1p-symlinks``
    Keep a first-party skill at ``.agents/skills/<skill>`` and make
    ``.claude/skills/<skill>`` and ``.cursor/skills/<skill>`` relative links to
    it, relocating the copy first when it sits only under one of those two.
``report-manual-review`` and ``preserve``
    Never changed. The first is reported so a person can decide.

Nothing is changed unless ``--execute`` is passed; the default prints the plan
and stops. Nothing is deleted outright either. Every directory ``--execute``
removes is moved to ``<checkout>/.agents/.reconcile-backup/<run-id>/`` beside a
``backup-manifest.json`` that lists each step and records each step's progress.
``--restore <run-id>`` reverses the steps that ran and puts the original
directories and links back. It replays only steps the migration manifest still
declares for that repository, and it moves a directory only after checking the
digest the journal recorded for it. Restore also removes a catalog copy or link
the installer placed afterwards, when the whole copy still matches
``--catalog``; a copy with anything added to it is kept and reported. It does
not edit ``.claude/settings.json``.

The installer validates every destination in a checkout before it changes any,
so one occupied destination fails all of them. No adoption in a checkout is
staged unless every destination of every package that targets the checkout
would be free afterwards.

A copy is left alone, with a warning, when its ``SKILL.md`` frontmatter name is
not the one the manifest expects, when a declared marker string is missing
from it, or when the checkout is a git checkout, ``git status`` reports changed
or untracked files under the copy, and ``--allow-dirty-shadow`` was not passed.
The same git rule covers every directory or link a first-party repair moves or
replaces. A warning does not
fail ``--execute``; ``--check`` keeps exiting 1 until the copy is dealt with. A
name the manifest does not list is never touched. A declared path that passes
through a symbolic link, or a link that resolves outside its checkout, stops
the whole run before anything changes.

Exit codes: 0 when the mode finished and, for ``--check``, nothing is left to
do; 1 when work remains or a step failed; 2 when the run was refused.

Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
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
from dataclasses import dataclass, field
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_repo  # noqa: E402
import install_client  # noqa: E402
import port_config  # noqa: E402

try:
    import fcntl
except ImportError:  # Planning still works on a host without directory locking.
    fcntl = None

REPOSITORY_ROOT = SCRIPTS_DIR.parent
DEFAULT_MANIFEST = REPOSITORY_ROOT / "schemas" / "shadow-skill-migrations.json"
MANIFEST_SCHEMA_VERSION = "1"

CANONICAL_DIR = ".agents/skills"
LINK_DIRS = (".claude/skills", ".cursor/skills")
HARNESS_DIRS = (CANONICAL_DIR, *LINK_DIRS)
SKILL_DOCUMENT = "SKILL.md"

BACKUP_ROOT = ".agents/.reconcile-backup"
BACKUP_MANIFEST = "backup-manifest.json"
BACKUP_SCHEMA = "infiquetra-reconcile-backup.v1"
BACKUP_IGNORE = ".gitignore"
BACKUP_IGNORE_TEXT = "*\n"
PAYLOAD_DIR = "payload"

PURGE = "purge"
ADOPT = "adopt-to-catalog"
NORMALIZE = "normalize-1p-symlinks"
MANUAL_REVIEW = "report-manual-review"
PRESERVE = "preserve"
ACTIONS = (PURGE, ADOPT, NORMALIZE, MANUAL_REVIEW, PRESERVE)
REMOVING_ACTIONS = (PURGE, ADOPT)
ACTING_ACTIONS = (PURGE, ADOPT, NORMALIZE)

# Entry states. PENDING, SKIPPED, and BLOCKED all mean work remains.
DONE = "done"
PENDING = "pending"
APPLIED = "applied"
SKIPPED = "skipped"
BLOCKED = "blocked"
FAILED = "failed"
REPORTED = "reported"
UNFINISHED = (PENDING, SKIPPED, BLOCKED, FAILED)

OP_STAGE = "stage"
OP_UNLINK = "unlink"
OP_ABSENT = "note-absent"
OP_RELOCATE = "relocate"
OP_LINK = "link"
OP_MKDIR = "mkdir"
OPERATIONS = (OP_STAGE, OP_UNLINK, OP_ABSENT, OP_RELOCATE, OP_LINK, OP_MKDIR)

SETTINGS_FILE = ".claude/settings.json"

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
RUN_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}")
SHA256 = re.compile(r"[0-9a-f]{64}")
PLACEMENT_PATH = re.compile(r"\.(?:agents|claude|cursor)/skills/([A-Za-z0-9][A-Za-z0-9._-]{0,99})")
MKDIR_PATHS = frozenset({".agents", ".claude", ".cursor", CANONICAL_DIR, *LINK_DIRS})
STEP_KEYS = frozenset({"op", "path", "target", "payload", "sha256", "catalog_package",
                       "catalog_skill", "frontmatter_name", "skill", "action", "state"})
BACKUP_KEYS = frozenset({"schema", "run_id", "repo_key", "created_at", "status",
                         "created_directories", "created_backup_ignore", "operations"})

# Journal progress for one step. Restore reverses only a step that started.
STEP_PENDING = "pending"
STEP_STARTED = "started"
STEP_APPLIED = "applied"
STEP_STATES = (STEP_PENDING, STEP_STARTED, STEP_APPLIED)

GIT_TIMEOUT = 60

REPOSITORY_KEYS = frozenset({"repo_key", "repo_slug", "repo_dir", "require_git_origin"})
ENTRY_REQUIRED = frozenset({"repo_key", "skill_name", "action", "expected_frontmatter_name"})
ENTRY_OPTIONAL = frozenset({"catalog_package", "catalog_skill", "expected_markers", "note"})
CENSUS_KEYS = frozenset({"generated_at", "repositories", "pairs", "pairs_sha256"})
MANIFEST_KEYS = frozenset({"schema_version", "census", "repositories", "entries"})


class ManifestError(Exception):
    """The migration manifest could not be read, or is not the closed shape."""


class Refusal(Exception):
    """The run must stop before changing anything."""


class StepError(Exception):
    """A step found the checkout in a state the plan did not expect."""


@dataclass(frozen=True)
class Repository:
    key: str
    slug: str | None
    directory: str | None
    require_git_origin: bool


@dataclass(frozen=True)
class Entry:
    repo_key: str
    skill: str
    action: str
    expected_name: str | None
    catalog_package: str | None = None
    catalog_skill: str | None = None
    markers: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class Manifest:
    repositories: tuple[Repository, ...]
    entries: tuple[Entry, ...]

    def entries_for(self, key: str) -> dict[str, Entry]:
        return {entry.skill: entry for entry in self.entries if entry.repo_key == key}


@dataclass(frozen=True)
class Placement:
    """What sits at ``<checkout>/<harness>/<skill>`` without following a link."""

    harness: str
    relative: str
    path: Path
    kind: str  # "absent", "directory", "symlink", "file", or "other"
    target: str = ""


@dataclass
class EntryResult:
    skill: str
    action: str
    state: str
    detail: str
    operations: list[dict] = field(default_factory=list)


@dataclass
class CheckoutPlan:
    path: Path
    repository: Repository
    slug: str
    results: list[EntryResult] = field(default_factory=list)
    unlisted: list[dict] = field(default_factory=list)
    error: str = ""

    def operations(self) -> list[dict]:
        return [op for result in self.results for op in result.operations]


@dataclass(frozen=True)
class Options:
    allow_dirty: bool = False


@dataclass(frozen=True)
class Catalog:
    root: Path
    packages: dict[str, install_client.Package]
    targets: dict[str, frozenset[str]]

    def skill(self, package: str, skill: str) -> Path | None:
        found = self.packages.get(package)
        if found is None:
            return None
        for path in found.skills:
            if path.name == skill:
                return path
        return None

    def skills_for(self, slug: str) -> dict[str, Path]:
        """Every catalog skill the installer would place in a checkout of ``slug``."""
        result: dict[str, Path] = {}
        for name, targets in self.targets.items():
            if slug and slug in targets:
                for path in self.packages[name].skills:
                    result.setdefault(path.name, path)
        return result


# --------------------------------------------------------------------------
# Migration manifest


def _unique_pairs(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ManifestError(message)


def _closed(value: object, where: str, required: frozenset[str], optional: frozenset[str]) -> dict:
    _require(isinstance(value, dict), f"{where} must be an object")
    assert isinstance(value, dict)
    keys = set(value)
    missing = sorted(required - keys)
    unknown = sorted(keys - required - optional)
    _require(not missing, f"{where} is missing {', '.join(missing)}")
    _require(not unknown, f"{where} has unknown key {', '.join(unknown)}")
    return value


def _name(value: object, where: str) -> str:
    _require(
        isinstance(value, str) and NAME.fullmatch(value) is not None,
        f"{where} must be a single path component of letters, digits, '.', '_' and '-'",
    )
    assert isinstance(value, str)
    return value


def pairs_digest(pairs: list[str]) -> str:
    """The digest that pins the exact set of ``repo_key/skill_name`` pairs."""
    return hashlib.sha256("".join(f"{pair}\n" for pair in sorted(pairs)).encode()).hexdigest()


def _parse_repository(raw: object, index: int) -> Repository:
    where = f"repositories[{index}]"
    value = _closed(raw, where, frozenset({"repo_key", "require_git_origin"}),
                    REPOSITORY_KEYS - {"repo_key", "require_git_origin"})
    key = _name(value["repo_key"], f"{where}.repo_key")
    require_origin = value["require_git_origin"]
    _require(isinstance(require_origin, bool), f"{where}.require_git_origin must be true or false")
    _require(
        ("repo_slug" in value) != ("repo_dir" in value),
        f"{where} must carry exactly one of repo_slug and repo_dir",
    )
    if "repo_slug" in value:
        slug = value["repo_slug"]
        _require(
            isinstance(slug, str) and port_config.GITHUB_SLUG.fullmatch(slug) is not None,
            f"{where}.repo_slug must be a GitHub owner/repository slug",
        )
        _require(require_origin is True, f"{where} matches by repo_slug, so require_git_origin "
                 "must be true")
        return Repository(key, slug, None, True)
    directory = _name(value["repo_dir"], f"{where}.repo_dir")
    _require(require_origin is False, f"{where} matches by repo_dir, so require_git_origin "
             "must be false")
    return Repository(key, None, directory, False)


def _parse_entry(raw: object, index: int, repositories: dict[str, Repository]) -> Entry:
    where = f"entries[{index}]"
    value = _closed(raw, where, ENTRY_REQUIRED, ENTRY_OPTIONAL)
    repo_key = value["repo_key"]
    _require(isinstance(repo_key, str) and repo_key in repositories,
             f"{where}.repo_key names no declared repository")
    skill = _name(value["skill_name"], f"{where}.skill_name")
    where = f"entries[{index}] ({repo_key}/{skill})"
    action = value["action"]
    _require(isinstance(action, str) and action in ACTIONS,
             f"{where}.action must be one of {', '.join(ACTIONS)}")
    expected = value["expected_frontmatter_name"]
    if action in ACTING_ACTIONS:
        _require(isinstance(expected, str) and expected.strip() != "",
                 f"{where}: {action} needs expected_frontmatter_name")
    elif action == MANUAL_REVIEW:
        _require(expected is None, f"{where}: {action} is for a directory with no verified "
                 "frontmatter, so expected_frontmatter_name must be null")
    else:
        _require(expected is None or (isinstance(expected, str) and expected.strip() != ""),
                 f"{where}.expected_frontmatter_name must be a name or null")
    package = value.get("catalog_package")
    catalog_skill = value.get("catalog_skill")
    if action == ADOPT:
        _name(package, f"{where}.catalog_package")
        _name(catalog_skill, f"{where}.catalog_skill")
        _require(catalog_skill == skill, f"{where}: the installer places a catalog skill under "
                 "its own name, so catalog_skill must equal skill_name")
        _require(repositories[repo_key].slug is not None, f"{where}: {action} needs a "
                 "repository matched by repo_slug, because the installer selects by origin")
    else:
        _require(package is None and catalog_skill is None,
                 f"{where}: catalog_package and catalog_skill belong only to {ADOPT}")
    markers = value.get("expected_markers", [])
    if "expected_markers" in value:
        _require(action in REMOVING_ACTIONS,
                 f"{where}: expected_markers belongs only to {PURGE} and {ADOPT}")
        _require(
            isinstance(markers, list) and bool(markers)
            and all(isinstance(marker, str) and marker.strip() != "" for marker in markers),
            f"{where}.expected_markers must be a non-empty list of non-blank strings",
        )
    note = value.get("note", "")
    _require(isinstance(note, str) and ("note" not in value or note.strip() != ""),
             f"{where}.note must be a non-blank string")
    return Entry(repo_key, skill, action, expected, package, catalog_skill, tuple(markers), note)


def parse_manifest(document: object) -> Manifest:
    value = _closed(document, "the manifest", MANIFEST_KEYS, frozenset())
    _require(value["schema_version"] == MANIFEST_SCHEMA_VERSION,
             f'schema_version must be "{MANIFEST_SCHEMA_VERSION}"')
    census = _closed(value["census"], "census", CENSUS_KEYS, frozenset())
    _require(isinstance(census["generated_at"], str) and census["generated_at"].strip() != "",
             "census.generated_at must be a non-blank string")
    raw_repositories = value["repositories"]
    raw_entries = value["entries"]
    _require(isinstance(raw_repositories, list) and bool(raw_repositories),
             "repositories must be a non-empty list")
    _require(isinstance(raw_entries, list) and bool(raw_entries),
             "entries must be a non-empty list")
    repositories: dict[str, Repository] = {}
    slugs: set[str] = set()
    directories: set[str] = set()
    for index, raw in enumerate(raw_repositories):
        repository = _parse_repository(raw, index)
        _require(repository.key not in repositories,
                 f"repository {repository.key} is declared twice")
        if repository.slug is not None:
            _require(repository.slug.lower() not in slugs,
                     f"repo_slug {repository.slug} is declared twice")
            slugs.add(repository.slug.lower())
        if repository.directory is not None:
            _require(repository.directory not in directories,
                     f"repo_dir {repository.directory} is declared twice")
            directories.add(repository.directory)
        repositories[repository.key] = repository
    entries: list[Entry] = []
    seen: set[tuple[str, str]] = set()
    for index, raw in enumerate(raw_entries):
        entry = _parse_entry(raw, index, repositories)
        _require((entry.repo_key, entry.skill) not in seen,
                 f"{entry.repo_key}/{entry.skill} is declared twice")
        seen.add((entry.repo_key, entry.skill))
        entries.append(entry)
    unused = sorted(set(repositories) - {entry.repo_key for entry in entries})
    _require(not unused, f"repository {', '.join(unused)} has no entries")
    _require(census["repositories"] == len(repositories),
             f"census.repositories is {census['repositories']!r} but {len(repositories)} "
             "repositories are declared")
    _require(census["pairs"] == len(entries),
             f"census.pairs is {census['pairs']!r} but {len(entries)} entries are declared")
    digest = pairs_digest([f"{entry.repo_key}/{entry.skill}" for entry in entries])
    _require(census["pairs_sha256"] == digest,
             "census.pairs_sha256 does not match the declared repository and skill pairs; an "
             f"entry was added, removed, or renamed (the pairs now hash to {digest})")
    return Manifest(tuple(repositories.values()), tuple(entries))


def load_manifest(path: Path) -> Manifest:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestError(f"cannot read {path}: {exc}") from exc
    try:
        document = json.loads(text, object_pairs_hook=_unique_pairs)
    except ValueError as exc:
        raise ManifestError(f"{path} is not valid JSON ({exc})") from exc
    try:
        return parse_manifest(document)
    except ManifestError as exc:
        raise ManifestError(f"{path}: {exc}") from exc


# --------------------------------------------------------------------------
# Reading a checkout


def load_catalog(root: Path) -> Catalog:
    try:
        packages = {package.name: package for package in install_client.discover_packages(root)}
        targets = {
            name: frozenset(
                target.lower() for target in port_config.package_target_repos(root, name)
            )
            for name in packages
        }
    except (install_client.InstallError, port_config.PortConfigError, OSError) as exc:
        raise Refusal(f"--catalog {root} cannot be read as a catalog: {exc}") from exc
    return Catalog(root, packages, {name: found for name, found in targets.items() if found})


def contained(repo: Path, path: Path, *, allow_leaf_symlink: bool = False) -> None:
    """``install_client.ensure_contained`` with this script's refusal type."""
    try:
        install_client.ensure_contained(repo, path, allow_leaf_symlink=allow_leaf_symlink)
    except install_client.InstallError as exc:
        raise Refusal(str(exc)) from exc


def _within(repo: Path, path: Path) -> bool:
    root = os.path.realpath(repo)
    resolved = os.path.realpath(path)
    return resolved == root or resolved.startswith(root + os.sep)


def canonical_target(skill: str) -> str:
    return f"../../{CANONICAL_DIR}/{skill}"


def relative_path(harness: str, skill: str) -> str:
    return f"{harness}/{skill}"


def inspect(repo: Path, harness: str, skill: str) -> Placement:
    """Classify one declared placement, refusing a path that leaves the checkout."""
    relative = relative_path(harness, skill)
    path = repo / relative
    contained(repo, path, allow_leaf_symlink=True)
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return Placement(harness, relative, path, "absent")
    if stat.S_ISLNK(mode):
        if not _within(repo, path):
            raise Refusal(
                f"{path} is a symbolic link that resolves to {os.path.realpath(path)}, "
                f"outside {repo}"
            )
        return Placement(harness, relative, path, "symlink", os.readlink(path))
    if stat.S_ISDIR(mode):
        return Placement(harness, relative, path, "directory")
    return Placement(harness, relative, path, "file" if stat.S_ISREG(mode) else "other")


def skill_document(repo: Path, directory: Path) -> tuple[str | None, str, str]:
    """``(frontmatter name, document text, problem)`` for one skill directory.

    A problem means the directory was not verified. The document is never
    read through a symbolic link: a document that is one, or that sits behind
    one, refuses the whole run.
    """
    document = directory / SKILL_DOCUMENT
    contained(repo, document)
    if not document.is_file():
        return None, "", f"{document} is missing"
    try:
        text = document.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return None, "", f"{document} cannot be read ({exc})"
    fields = check_repo.read_frontmatter(text)
    if fields is None:
        return None, text, f"{document} has no frontmatter block"
    name = fields.get("name", "")
    if not name:
        return None, text, f"{document} frontmatter has no name"
    return name, text, ""


def tree_digest(root: Path) -> str:
    """Hash every path, type, permission bit, and byte or link target below ``root``."""
    digest = hashlib.sha256()

    def record(*parts: str) -> None:
        for part in parts:
            data = part.encode("utf-8", errors="surrogateescape")
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)

    def visit(path: Path, relative: str) -> None:
        info = path.lstat()
        mode = f"{stat.S_IMODE(info.st_mode):o}"
        if stat.S_ISLNK(info.st_mode):
            record("link", relative, os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            record("directory", relative, mode)
            for name in sorted(os.listdir(path)):
                visit(path / name, f"{relative}/{name}")
        elif stat.S_ISREG(info.st_mode):
            record("file", relative, mode, hashlib.sha256(path.read_bytes()).hexdigest())
        else:
            raise StepError(f"{path} is not a file, a directory, or a symbolic link")

    visit(root, ".")
    return digest.hexdigest()


def git_changes(repo: Path, relative: str) -> str:
    """Why ``git status`` does not show ``relative`` as clean, or an empty string.

    Untracked files are requested explicitly, because a checkout may set
    ``status.showUntrackedFiles=no``. Optional locks are off so the check never
    rewrites the index, and the file-system monitor is off so a checkout's own
    configuration cannot start a program.
    """
    command = ["git", "-c", "core.fsmonitor=false", "-C", str(repo),
               "status", "--porcelain", "-uall", "--", relative]
    environment = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False,
                                timeout=GIT_TIMEOUT, env=environment)
    except FileNotFoundError:
        return "git is not installed, so the copy could not be compared with its commit"
    except subprocess.TimeoutExpired:
        return f"git status did not finish in {GIT_TIMEOUT} seconds"
    if result.returncode != 0:
        return f"git status failed ({result.stderr.strip() or result.returncode})"
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        return ""
    more = f" and {len(lines) - 1} more" if len(lines) > 1 else ""
    return f"git status reports uncommitted changes ({lines[0].strip()}{more})"


def checkout_slug(child: Path) -> str:
    origin = install_client._enclosing_git(child, exact=True)
    if origin is None or origin[0] != child:
        return ""
    return origin[1].lower()


def match_checkouts(
    workspace: Path, manifest: Manifest
) -> tuple[list[tuple[Path, Repository, str]], list[Repository]]:
    """Pair each workspace child with the repository it is, and list the absent ones."""
    by_slug = {r.slug.lower(): r for r in manifest.repositories if r.slug is not None}
    by_directory = {r.directory: r for r in manifest.repositories if r.directory is not None}
    matched: list[tuple[Path, Repository, str]] = []
    for child in sorted(workspace.iterdir()):
        if child.is_symlink() or not child.is_dir():
            continue
        slug = checkout_slug(child)
        candidates = [found for found in (by_slug.get(slug), by_directory.get(child.name))
                      if found is not None]
        if len(candidates) > 1:
            raise Refusal(
                f"{child} matches two declared repositories ({candidates[0].key} by origin and "
                f"{candidates[1].key} by directory name)"
            )
        if candidates:
            matched.append((child, candidates[0], slug))
    present = {repository.key for _, repository, _ in matched}
    absent = [repository for repository in manifest.repositories if repository.key not in present]
    return matched, absent


# --------------------------------------------------------------------------
# Planning


def _stage(placement: Placement, entry: Entry) -> dict:
    step = {
        "op": OP_STAGE,
        "path": placement.relative,
        "payload": f"{PAYLOAD_DIR}/{placement.relative}",
        "sha256": tree_digest(placement.path),
    }
    if entry.action == ADOPT:
        step["catalog_package"] = entry.catalog_package
        step["catalog_skill"] = entry.catalog_skill
    return step


def _git_problem(repo: Path, relative: str, options: Options) -> str:
    """Why git says ``relative`` must not be moved or replaced, or an empty string."""
    if options.allow_dirty or not (repo / ".git").exists():
        return ""
    changes = git_changes(repo, relative)
    if not changes:
        return ""
    return f"{relative}: {changes}; pass --allow-dirty-shadow to move it anyway"


def _verify_directory(
    repo: Path, entry: Entry, placement: Placement, options: Options, *, moving: bool
) -> str:
    """Why this directory must be left alone, or an empty string.

    ``moving`` is true for a directory the plan moves or replaces, which also
    has to be clean in git.
    """
    name, text, problem = skill_document(repo, placement.path)
    if problem:
        return f"{placement.relative} is not a verified skill ({problem})"
    if name != entry.expected_name:
        return (
            f"{placement.relative} declares frontmatter name {name!r}, not "
            f"{entry.expected_name!r}"
        )
    missing = [marker for marker in entry.markers if marker not in text]
    if missing:
        return (
            f"{placement.relative}/{SKILL_DOCUMENT} lacks the expected marker {missing[0]!r}; "
            "the copy looks customized"
        )
    return _git_problem(repo, placement.relative, options) if moving else ""


def _adoption_block(entry: Entry, slug: str, catalog: Catalog) -> str:
    """Why the catalog cannot replace this skill here, or an empty string."""
    assert entry.catalog_package is not None and entry.catalog_skill is not None
    if entry.catalog_package not in catalog.packages:
        return f"{catalog.root} has no package {entry.catalog_package}"
    if catalog.skill(entry.catalog_package, entry.catalog_skill) is None:
        return f"package {entry.catalog_package} carries no skill {entry.catalog_skill}"
    if slug not in catalog.targets.get(entry.catalog_package, frozenset()):
        checkout = slug or "a checkout with no GitHub origin"
        return (
            f"package {entry.catalog_package} does not target {checkout}, so the installer "
            "would not replace the copy"
        )
    return ""


def _catalog_installed(placements: list[Placement], source: Path) -> bool:
    canonical, *links = placements
    if canonical.kind != "directory":
        return False
    if not install_client.repo_skill_matches(source, canonical.path):
        return False
    target = canonical_target(canonical.path.name)
    return all(
        link.kind == "absent" or (link.kind == "symlink" and link.target == target)
        for link in links
    )


def plan_removal(
    repo: Path, slug: str, entry: Entry, placements: list[Placement],
    catalog: Catalog, options: Options,
) -> EntryResult:
    """Plan a purge or an adoption. Every placement moves, or none does."""
    adopting = entry.action == ADOPT
    if all(placement.kind == "absent" for placement in placements):
        detail = "no unmanaged copy remains" if adopting else "already removed"
        return EntryResult(entry.skill, entry.action, DONE, detail)
    if adopting:
        block = _adoption_block(entry, slug, catalog)
        if block:
            return EntryResult(entry.skill, entry.action, BLOCKED, block)
        source = catalog.skill(entry.catalog_package or "", entry.catalog_skill or "")
        assert source is not None
        if _catalog_installed(placements, source):
            return EntryResult(entry.skill, entry.action, DONE,
                               f"the catalog copy from {entry.catalog_package} is installed")
    steps: list[dict] = []
    for placement in placements:
        if placement.kind == "absent":
            if adopting:
                step = {"op": OP_ABSENT, "path": placement.relative,
                        "catalog_package": entry.catalog_package,
                        "catalog_skill": entry.catalog_skill}
                steps.append(step)
            continue
        if placement.kind == "directory":
            problem = _verify_directory(repo, entry, placement, options, moving=True)
            if problem:
                return EntryResult(entry.skill, entry.action, SKIPPED, problem)
            steps.append(_stage(placement, entry))
            continue
        if (placement.kind == "symlink" and placement.harness != CANONICAL_DIR
                and placement.target == canonical_target(entry.skill)):
            steps.append({"op": OP_UNLINK, "path": placement.relative, "target": placement.target})
            continue
        if placement.kind == "symlink":
            problem = f"{placement.relative} is a symbolic link to {placement.target!r}"
        else:
            problem = f"{placement.relative} is not a directory"
        return EntryResult(entry.skill, entry.action, SKIPPED,
                           f"{problem}; nothing of this skill was moved")
    verb = "move aside for the catalog copy" if adopting else "move out of the checkout"
    return EntryResult(entry.skill, entry.action, PENDING, verb, steps)


def _missing_parents(repo: Path, relative: str) -> list[str]:
    """The directories above ``relative`` that do not exist yet, outermost first."""
    parts = Path(relative).parent.parts
    missing = []
    for count in range(1, len(parts) + 1):
        candidate = "/".join(parts[:count])
        path = repo / candidate
        if not path.exists() and not path.is_symlink():
            missing.append(candidate)
    return missing


def plan_normalize(
    repo: Path, entry: Entry, placements: list[Placement], options: Options
) -> EntryResult:
    """Plan the canonical copy and both relative links for a first-party skill."""
    canonical, *links = placements
    target = canonical_target(entry.skill)

    def skipped(detail: str) -> EntryResult:
        return EntryResult(entry.skill, entry.action, SKIPPED, detail)

    if all(placement.kind == "absent" for placement in placements):
        return EntryResult(entry.skill, entry.action, DONE, "not present in this checkout")
    steps: list[dict] = []
    relocated: Placement | None = None
    if canonical.kind == "directory":
        problem = _verify_directory(repo, entry, canonical, options, moving=False)
        if problem:
            return skipped(problem)
        source = canonical
    elif canonical.kind == "absent":
        copies = [link for link in links if link.kind == "directory"]
        if not copies:
            return skipped(f"no directory holds {entry.skill}; only links or files were found")
        for copy in copies:
            problem = _verify_directory(repo, entry, copy, options, moving=True)
            if problem:
                return skipped(problem)
        relocated = source = copies[0]
        steps.extend({"op": OP_MKDIR, "path": parent}
                     for parent in _missing_parents(repo, canonical.relative))
        steps.append({"op": OP_RELOCATE, "path": relocated.relative, "target": canonical.relative,
                      "sha256": tree_digest(relocated.path),
                      "frontmatter_name": entry.expected_name})
    else:
        return skipped(f"{canonical.relative} is not a directory")
    source_digest = tree_digest(source.path)
    for link in links:
        make_link = {"op": OP_LINK, "path": link.relative, "target": target}
        if link is relocated:
            steps.append(make_link)
        elif link.kind == "absent":
            steps.extend({"op": OP_MKDIR, "path": parent}
                         for parent in _missing_parents(repo, link.relative))
            steps.append(make_link)
        elif link.kind == "symlink":
            if link.target == target:
                continue
            if os.path.realpath(link.path) != os.path.realpath(canonical.path):
                return skipped(f"{link.relative} is a symbolic link to {link.target!r}, which is "
                               f"not {canonical.relative}")
            problem = _git_problem(repo, link.relative, options)
            if problem:
                return skipped(problem)
            steps.append({"op": OP_UNLINK, "path": link.relative, "target": link.target})
            steps.append(make_link)
        elif link.kind == "directory":
            problem = _verify_directory(repo, entry, link, options, moving=True)
            if problem:
                return skipped(problem)
            if tree_digest(link.path) != source_digest:
                return skipped(f"{link.relative} differs from {source.relative}; choose one by "
                               "hand before linking")
            steps.append(_stage(link, entry))
            steps.append(make_link)
        else:
            return skipped(f"{link.relative} is not a directory or a symbolic link")
    if not steps:
        return EntryResult(entry.skill, entry.action, DONE,
                           "the canonical copy and both relative links are in place")
    seen: set[str] = set()
    unique = []
    for step in steps:
        if step["op"] == OP_MKDIR:
            if step["path"] in seen:
                continue
            seen.add(step["path"])
        unique.append(step)
    detail = "relocate and link" if relocated is not None else "link"
    return EntryResult(entry.skill, entry.action, PENDING, detail, unique)


def plan_report(entry: Entry, repo: Path) -> EntryResult:
    """Describe an entry this script never changes. Nothing is read through a link."""
    found = []
    for harness in HARNESS_DIRS:
        path = repo / relative_path(harness, entry.skill)
        if path.is_symlink():
            found.append(f"{harness} (link)")
        elif path.is_dir():
            found.append(f"{harness} (directory)")
        elif path.exists():
            found.append(f"{harness} (file)")
    where = ", ".join(found) if found else "not present"
    if entry.note:
        where = f"{where}; {entry.note}"
    if entry.action == MANUAL_REVIEW:
        return EntryResult(entry.skill, entry.action, REPORTED,
                           f"needs a person to decide; left untouched; {where}")
    return EntryResult(entry.skill, entry.action, REPORTED, f"preserved; {where}")


def _unlisted(repo: Path, slug: str, declared: set[str], catalog: Catalog) -> list[dict]:
    """Names in the three skill directories that the manifest does not declare."""
    available = catalog.skills_for(slug)
    names: dict[str, list[str]] = {}
    for harness in HARNESS_DIRS:
        directory = repo / harness
        if not directory.is_dir():
            continue
        for name in sorted(os.listdir(directory)):
            if name.startswith(".") or name in declared:
                continue
            names.setdefault(name, []).append(harness)
    result = []
    for name, harnesses in sorted(names.items()):
        copy = repo / CANONICAL_DIR / name
        source = available.get(name)
        installed = (
            source is not None and copy.is_dir() and not copy.is_symlink()
            and install_client.repo_skill_matches(source, copy)
        )
        result.append({"name": name, "placements": harnesses,
                       "state": "catalog-installed" if installed else "unlisted"})
    return result


def _installer_settings(repo: Path, catalog: Catalog) -> tuple[dict, str]:
    """``(enabledPlugins, marketplace name)``, or InstallError as the installer raises it."""
    settings = repo / SETTINGS_FILE
    install_client.ensure_contained(repo, settings)
    document = install_client.read_repo_settings(settings)
    markets = document.get("extraKnownMarketplaces", {})
    enabled = document.get("enabledPlugins", {})
    if not isinstance(markets, dict) or not isinstance(enabled, dict):
        raise install_client.InstallError(
            f"{settings}: extraKnownMarketplaces and enabledPlugins must be objects"
        )
    market = install_client.marketplace_name(catalog.root)
    if market in markets and not (
        isinstance(markets[market], dict)
        and install_client.registration_is_catalog(markets[market], catalog.root)
    ):
        raise install_client.InstallError(
            f"{settings}: {market} already names a different marketplace"
        )
    return enabled, market


def installer_blocks(repo: Path, slug: str, catalog: Catalog, steps: list[dict]) -> list[str]:
    """Every reason the installer would refuse this checkout once ``steps`` have run.

    The installer validates every destination of every package that targets a
    checkout before it changes anything, so one occupied destination fails all
    of them. This mirrors ``install_client.repo_install_actions`` against the
    state the planned steps leave behind.
    """
    packages = [catalog.packages[name] for name in sorted(catalog.packages)
                if slug and slug in catalog.targets.get(name, frozenset())]
    if not packages:
        return []
    try:
        enabled, market = _installer_settings(repo, catalog)
    except install_client.InstallError as exc:
        return [str(exc)]
    after: dict[str, str] = {}
    for step in steps:
        if step["op"] in (OP_STAGE, OP_UNLINK):
            after[step["path"]] = "absent"
        elif step["op"] == OP_RELOCATE:
            after[step["path"]] = "absent"
            after[step["target"]] = "occupied"
        elif step["op"] == OP_LINK:
            after[step["path"]] = "link"
    blocks: list[str] = []
    seen: set[str] = set()
    for package in packages:
        for source in package.skills:
            name = source.name
            if name in seen:
                blocks.append(f"more than one package for this checkout carries a skill "
                              f"named {name}")
                continue
            seen.add(name)
            target = canonical_target(name)
            managed_link = False
            for harness in LINK_DIRS:
                relative = relative_path(harness, name)
                path = repo / relative
                state = after.get(relative)
                if state == "absent":
                    continue
                if state == "link" or (path.is_symlink() and os.readlink(path) == target):
                    managed_link = True
                elif _lexists(path):
                    blocks.append(f"{relative} is occupied by something the installer will "
                                  "not replace")
            relative = relative_path(CANONICAL_DIR, name)
            path = repo / relative
            state = after.get(relative)
            if state == "absent" or (state is None and not _lexists(path)):
                continue
            if state is None and _is_real_directory(path):
                if install_client.repo_skill_matches(source, path):
                    continue
                if managed_link and enabled.get(f"{package.name}@{market}") is True:
                    continue
            blocks.append(f"{relative} holds a copy the installer will not replace")
    return blocks


def plan_checkout(
    repo: Path, repository: Repository, slug: str, manifest: Manifest,
    catalog: Catalog, options: Options,
) -> CheckoutPlan:
    """Read one checkout and decide every step. Changes nothing."""
    plan = CheckoutPlan(repo, repository, slug)
    entries = manifest.entries_for(repository.key)
    for harness in HARNESS_DIRS:
        contained(repo, repo / harness)
    planned_directories: set[str] = set()
    for entry in entries.values():
        if entry.action not in ACTING_ACTIONS:
            plan.results.append(plan_report(entry, repo))
            continue
        placements = [inspect(repo, harness, entry.skill) for harness in HARNESS_DIRS]
        try:
            if entry.action == NORMALIZE:
                result = plan_normalize(repo, entry, placements, options)
            else:
                result = plan_removal(repo, slug, entry, placements, catalog, options)
        except StepError as exc:
            result = EntryResult(entry.skill, entry.action, SKIPPED, str(exc))
        kept = []
        for step in result.operations:
            if step["op"] == OP_MKDIR:
                if step["path"] in planned_directories:
                    continue
                planned_directories.add(step["path"])
            kept.append(step)
        result.operations = kept
        plan.results.append(result)
    adoptions = [result for result in plan.results
                 if result.action == ADOPT and result.state == PENDING]
    if adoptions:
        # The installer is all or nothing for a checkout, so the adoptions are too.
        blocks = installer_blocks(repo, slug, catalog, plan.operations())
        if blocks:
            more = f" (and {len(blocks) - 1} more)" if len(blocks) > 1 else ""
            for result in adoptions:
                result.state = BLOCKED
                result.detail = (f"the installer would refuse this checkout: {blocks[0]}{more}; "
                                 "no adoption was staged")
                result.operations = []
    plan.unlisted = _unlisted(repo, slug, set(entries), catalog)
    return plan


# --------------------------------------------------------------------------
# Executing


def new_run_id() -> str:
    return f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{secrets.token_hex(4)}"


def _write_json(path: Path, payload: dict, *, exclusive: bool) -> None:
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if exclusive:
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(text)
        return
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".manifest-", delete=False,
                                     encoding="utf-8") as handle:
        handle.write(text)
        temporary = Path(handle.name)
    try:
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _lexists(path: Path) -> bool:
    return os.path.lexists(path)


def _is_real_directory(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def open_backup(repo: Path, run_id: str, plan: CheckoutPlan) -> tuple[Path, dict]:
    """Create this run's backup directory and write the journal before any step."""
    root = repo / BACKUP_ROOT
    run_directory = root / run_id
    contained(repo, run_directory)
    created = []
    for relative in (".agents", BACKUP_ROOT):
        path = repo / relative
        if not _lexists(path):
            os.mkdir(path)
            created.append(relative)
    ignore = root / BACKUP_IGNORE
    created_ignore = not _lexists(ignore)
    if created_ignore:
        with open(ignore, "x", encoding="utf-8") as handle:
            handle.write(BACKUP_IGNORE_TEXT)
    try:
        os.mkdir(run_directory)
    except FileExistsError as exc:
        raise Refusal(f"{run_directory} already exists") from exc
    steps = []
    for result in plan.results:
        for step in result.operations:
            steps.append({**step, "skill": result.skill, "action": result.action,
                          "state": STEP_PENDING})
    document = {
        "schema": BACKUP_SCHEMA,
        "run_id": run_id,
        "repo_key": plan.repository.key,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "status": "staged",
        "created_directories": created,
        "created_backup_ignore": created_ignore,
        "operations": steps,
    }
    _write_json(run_directory / BACKUP_MANIFEST, document, exclusive=True)
    return run_directory, document


def apply_step(repo: Path, run_directory: Path, step: dict) -> None:
    """Carry out one planned step after checking the checkout still matches the plan."""
    kind = step["op"]
    path = repo / step["path"]
    if kind == OP_MKDIR:
        contained(repo, path)
        if not _lexists(path):
            os.mkdir(path)
        elif not _is_real_directory(path):
            raise StepError(f"{path} is not a directory")
    elif kind == OP_ABSENT:
        contained(repo, path, allow_leaf_symlink=True)
        if _lexists(path):
            raise StepError(f"{path} appeared after the plan was made")
    elif kind == OP_STAGE:
        contained(repo, path)
        destination = run_directory / step["payload"]
        contained(repo, destination)
        if not _is_real_directory(path):
            raise StepError(f"{path} is no longer a directory")
        if tree_digest(path) != step["sha256"]:
            raise StepError(f"{path} changed after the plan was made")
        os.makedirs(destination.parent, exist_ok=True)
        contained(repo, destination)
        os.rename(path, destination)
    elif kind == OP_UNLINK:
        contained(repo, path, allow_leaf_symlink=True)
        if not path.is_symlink() or os.readlink(path) != step["target"]:
            raise StepError(f"{path} is no longer the link the plan recorded")
        os.unlink(path)
    elif kind == OP_RELOCATE:
        destination = repo / step["target"]
        contained(repo, path)
        contained(repo, destination)
        if not _is_real_directory(path):
            raise StepError(f"{path} is no longer a directory")
        if tree_digest(path) != step["sha256"]:
            raise StepError(f"{path} changed after the plan was made")
        if _lexists(destination):
            raise StepError(f"{destination} appeared after the plan was made")
        os.rename(path, destination)
    elif kind == OP_LINK:
        contained(repo, path, allow_leaf_symlink=True)
        if _lexists(path):
            raise StepError(f"{path} appeared after the plan was made")
        os.symlink(step["target"], path)
    else:  # pragma: no cover - the planner emits only the kinds above
        raise StepError(f"unknown step {kind!r}")


def apply_journaled(repo: Path, run_directory: Path, document: dict, record: dict) -> None:
    """Apply one journal record, saving its progress before and after the change.

    A record still ``pending`` never ran. One left ``started`` may or may not
    have run, and restore works that out from the checkout.
    """
    journal = run_directory / BACKUP_MANIFEST
    record["state"] = STEP_STARTED
    _write_json(journal, document, exclusive=False)
    apply_step(repo, run_directory, record)
    record["state"] = STEP_APPLIED
    _write_json(journal, document, exclusive=False)


def execute_plan(plan: CheckoutPlan, run_id: str) -> None:
    """Journal the plan, then apply it. Stops at the first step that fails."""
    if not plan.operations():
        return
    run_directory, document = open_backup(plan.path, run_id, plan)
    records = iter(document["operations"])
    failed = False
    for result in plan.results:
        if not result.operations:
            continue
        mine = [next(records) for _ in result.operations]
        if failed:
            result.state = FAILED
            result.detail = "not attempted because an earlier step failed"
            continue
        try:
            for record in mine:
                apply_journaled(plan.path, run_directory, document, record)
        except (StepError, Refusal, OSError) as exc:
            failed = True
            result.state = FAILED
            result.detail = f"{exc}; restore with --restore {run_id}"
            plan.error = result.detail
            continue
        result.state = APPLIED
    document["status"] = "failed" if failed else "applied"
    _write_json(run_directory / BACKUP_MANIFEST, document, exclusive=False)


class CheckoutLock:
    """Hold the same directory lock the installer takes on a checkout."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.descriptor: int | None = None

    def __enter__(self) -> "CheckoutLock":
        if fcntl is None:
            raise Refusal("changing a checkout requires Unix filesystem locking")
        self.descriptor = os.open(self.repo, os.O_RDONLY)
        fcntl.flock(self.descriptor, fcntl.LOCK_EX)
        return self

    def __exit__(self, *_: object) -> None:
        if self.descriptor is not None:
            os.close(self.descriptor)


# --------------------------------------------------------------------------
# Restoring


# The steps each action may journal, and the skill directories each may touch.
JOURNAL_STEPS = {
    PURGE: {OP_STAGE: HARNESS_DIRS, OP_UNLINK: LINK_DIRS},
    ADOPT: {OP_STAGE: HARNESS_DIRS, OP_UNLINK: LINK_DIRS, OP_ABSENT: HARNESS_DIRS},
    NORMALIZE: {OP_STAGE: LINK_DIRS, OP_UNLINK: LINK_DIRS, OP_RELOCATE: LINK_DIRS,
                OP_LINK: LINK_DIRS, OP_MKDIR: ()},
}


def _backup_field(condition: bool, path: Path, message: str) -> None:
    if not condition:
        raise Refusal(f"{path} cannot be replayed: {message}")


def _placement_field(value: object, path: Path, what: str) -> str:
    _backup_field(isinstance(value, str) and PLACEMENT_PATH.fullmatch(value) is not None,
                  path, f"{what} is not a skill placement")
    assert isinstance(value, str)
    return value


def _declared_step(step: dict, path: Path, repository: Repository,
                   entries: dict[str, Entry]) -> Entry:
    """The manifest entry that licenses ``step``, or a refusal."""
    skill = step.get("skill")
    entry = entries.get(skill) if isinstance(skill, str) else None
    _backup_field(entry is not None, path,
                  f"the migration manifest declares no skill {skill!r} for {repository.key}")
    assert entry is not None
    _backup_field(step.get("action") == entry.action and entry.action in JOURNAL_STEPS, path,
                  f"the migration manifest does not declare {step.get('action')!r} for "
                  f"{repository.key}/{entry.skill}")
    allowed = JOURNAL_STEPS[entry.action]
    _backup_field(step["op"] in allowed, path,
                  f"{entry.action} never journals a {step['op']} step")
    return entry


def load_backup(repo: Path, run_id: str, repository: Repository,
                entries: dict[str, Entry]) -> dict | None:
    """Read and validate one checkout's journal for ``run_id``. None when there is none.

    Every step must be one the active migration manifest declares for this
    repository: the same skill, action, placement, and catalog mapping.
    """
    run_directory = repo / BACKUP_ROOT / run_id
    path = run_directory / BACKUP_MANIFEST
    contained(repo, path)
    if not _lexists(path):
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs)
    except (OSError, ValueError) as exc:
        raise Refusal(f"{path} cannot be read ({exc})") from exc
    _backup_field(isinstance(document, dict), path, "it is not an object")
    _backup_field(set(document) == BACKUP_KEYS, path, "its keys are not the expected set")
    _backup_field(document["schema"] == BACKUP_SCHEMA, path, "the schema differs")
    _backup_field(document["run_id"] == run_id, path, "the run id differs")
    _backup_field(document["repo_key"] == repository.key, path,
                  f"it was written for {document['repo_key']!r}, not {repository.key}")
    _backup_field(isinstance(document["created_backup_ignore"], bool), path,
                  "created_backup_ignore is not true or false")
    _backup_field(document["status"] in ("staged", "applied", "failed"), path,
                  "the status is not recognized")
    created = document["created_directories"]
    _backup_field(
        isinstance(created, list) and all(item in (".agents", BACKUP_ROOT) for item in created),
        path, "created_directories is not valid",
    )
    steps = document["operations"]
    _backup_field(isinstance(steps, list), path, "operations is not a list")
    for step in steps:
        _backup_field(isinstance(step, dict) and step.get("op") in OPERATIONS
                      and set(step) <= STEP_KEYS, path, "an operation is not recognized")
        _backup_field(step.get("state") in STEP_STATES, path, "a step state is not recognized")
        kind = step["op"]
        entry = _declared_step(step, path, repository, entries)
        if kind == OP_MKDIR:
            _backup_field(step.get("path") in MKDIR_PATHS, path, "a created directory is not valid")
            continue
        relative = _placement_field(step.get("path"), path, "an operation path")
        harness, skill = relative.rsplit("/", 1)
        _backup_field(skill == entry.skill and harness in JOURNAL_STEPS[entry.action][kind], path,
                      f"{entry.action} of {entry.skill} never touches {relative}")
        if kind == OP_STAGE:
            _backup_field(step.get("payload") == f"{PAYLOAD_DIR}/{relative}", path,
                          "a payload path is not valid")
        if kind in (OP_STAGE, OP_RELOCATE):
            digest = step.get("sha256")
            _backup_field(isinstance(digest, str) and SHA256.fullmatch(digest) is not None,
                          path, "a digest is not valid")
        if kind == OP_RELOCATE:
            destination = _placement_field(step.get("target"), path, "a relocation target")
            _backup_field(destination == relative_path(CANONICAL_DIR, skill), path,
                          "a relocation target is not the canonical placement")
            _backup_field(step.get("frontmatter_name") == entry.expected_name, path,
                          "a relocation does not record the declared frontmatter name")
        if kind == OP_LINK:
            _backup_field(step.get("target") == canonical_target(skill), path,
                          "a link target is not canonical")
        if kind == OP_UNLINK:
            target = step.get("target")
            _backup_field(isinstance(target, str) and target != "", path,
                          "a recorded link target is not valid")
            resolved = os.path.normpath(os.path.join(repo / Path(relative).parent, target))
            _backup_field(_within(repo, Path(resolved)), path,
                          "a recorded link target resolves outside the checkout")
            _backup_field(entry.action == NORMALIZE or target == canonical_target(skill), path,
                          "a removed link was not the canonical link")
        carries_catalog = entry.action == ADOPT and kind in (OP_STAGE, OP_ABSENT)
        expected = ((entry.catalog_package, entry.catalog_skill) if carries_catalog
                    else (None, None))
        _backup_field((step.get("catalog_package"), step.get("catalog_skill")) == expected, path,
                      f"the catalog mapping for {entry.skill} differs from the migration manifest")
    return document


def _is_canonical_link(path: Path) -> bool:
    return path.is_symlink() and os.readlink(path) == canonical_target(path.name)


def installed_tree_matches(source: Path, installed: Path) -> bool:
    """True when ``installed`` is exactly what the installer copies from ``source``.

    The installer leaves ``__pycache__`` out of its copy, so that name is
    skipped on the catalog side only. Anything extra in the checkout, a
    ``__pycache__`` included, is a difference.
    """
    if source.is_symlink() or installed.is_symlink():
        return (source.is_symlink() and installed.is_symlink()
                and os.readlink(source) == os.readlink(installed))
    if source.is_file():
        return (
            installed.is_file()
            and (source.stat().st_mode & 0o111) == (installed.stat().st_mode & 0o111)
            and source.read_bytes() == installed.read_bytes()
        )
    if not source.is_dir() or not installed.is_dir():
        return False
    names = {name for name in os.listdir(source) if name != "__pycache__"}
    return names == set(os.listdir(installed)) and all(
        installed_tree_matches(source / name, installed / name) for name in names
    )


def _matches_catalog(step: dict, path: Path, catalog: Catalog) -> bool:
    package, skill = step.get("catalog_package"), step.get("catalog_skill")
    if not package or not skill:
        return False
    source = catalog.skill(package, skill)
    return source is not None and installed_tree_matches(source, path)


def _remove_installed_copy(repo: Path, path: Path) -> None:
    contained(repo, path)
    shutil.rmtree(path)


def undo_step(repo: Path, run_directory: Path, step: dict, catalog: Catalog) -> str:
    """Reverse one journaled step, whatever state the checkout is in now.

    Returns a note for the report. Raises StepError when the path now holds
    something this run did not put there and the catalog does not reproduce.
    """
    kind = step["op"]
    path = repo / step["path"]
    if kind == OP_MKDIR or step["state"] == STEP_PENDING:
        return ""
    contained(repo, path, allow_leaf_symlink=True)
    if kind == OP_LINK:
        if path.is_symlink() and os.readlink(path) == step["target"]:
            os.unlink(path)
            return f"removed link {step['path']}"
        if not _lexists(path) or step["state"] == STEP_STARTED:
            return ""
        raise StepError(f"{path} is no longer the link this run created")
    if kind == OP_UNLINK:
        if path.is_symlink() and os.readlink(path) == step["target"]:
            return ""
        if _lexists(path):
            raise StepError(f"{path} is occupied, so the original link cannot be put back")
        os.symlink(step["target"], path)
        return f"restored link {step['path']}"
    if kind == OP_ABSENT:
        if not _lexists(path):
            return ""
        if _is_canonical_link(path):
            os.unlink(path)
            return f"removed installer link {step['path']}"
        if _is_real_directory(path) and _matches_catalog(step, path, catalog):
            _remove_installed_copy(repo, path)
            return f"removed catalog copy {step['path']}"
        return f"left {step['path']} in place: this run did not create it"
    if kind == OP_RELOCATE:
        destination = repo / step["target"]
        contained(repo, destination)
        if not _lexists(destination):
            if _is_real_directory(path) and tree_digest(path) == step["sha256"]:
                return ""
            raise StepError(f"{destination} is gone and {path} does not hold the directory "
                            "this run moved")
        if _lexists(path):
            raise StepError(f"{path} is occupied, so {destination} cannot be moved back")
        name = (skill_document(repo, destination)[0] if _is_real_directory(destination)
                else None)
        if name != step["frontmatter_name"] or tree_digest(destination) != step["sha256"]:
            raise StepError(f"{destination} is no longer the directory this run moved there, "
                            "so it was not moved back")
        os.rename(destination, path)
        return f"moved {step['target']} back to {step['path']}"
    payload = run_directory / step["payload"]
    contained(repo, payload)
    if not _lexists(payload):
        if _is_real_directory(path) and tree_digest(path) == step["sha256"]:
            return ""
        raise StepError(f"the backup of {step['path']} is missing from {run_directory} and "
                        f"{path} does not hold the original directory")
    if not _is_real_directory(payload) or tree_digest(payload) != step["sha256"]:
        raise StepError(f"the backup of {step['path']} no longer matches its recorded digest")
    if _is_canonical_link(path):
        os.unlink(path)
    elif _is_real_directory(path):
        if tree_digest(path) == step["sha256"]:
            shutil.rmtree(payload)
            return f"{step['path']} already holds the original bytes"
        if not _matches_catalog(step, path, catalog):
            raise StepError(
                f"{path} holds a directory that is neither the original nor the catalog copy"
            )
        _remove_installed_copy(repo, path)
    elif _lexists(path):
        raise StepError(f"{path} is occupied, so the original directory cannot be put back")
    os.makedirs(path.parent, exist_ok=True)
    os.rename(payload, path)
    return f"restored {step['path']}"


def _remove_empty(path: Path) -> None:
    try:
        os.rmdir(path)
    except OSError:
        pass


def _clear_run_directory(repo: Path, run_directory: Path, document: dict) -> None:
    """Remove a fully restored run, and anything this run created to hold it."""
    payload = run_directory / PAYLOAD_DIR
    contained(repo, payload)
    if _lexists(payload):
        # os.walk does not follow links, and every directory is checked before it is removed.
        for directory, _, _ in os.walk(payload, topdown=False):
            contained(repo, Path(directory))
            _remove_empty(Path(directory))
    journal = run_directory / BACKUP_MANIFEST
    contained(repo, journal)
    journal.unlink(missing_ok=True)
    _remove_empty(run_directory)
    root = repo / BACKUP_ROOT
    ignore = root / BACKUP_IGNORE
    contained(repo, ignore, allow_leaf_symlink=True)
    # Only the file this run wrote, still holding what it wrote, is removed.
    if (document["created_backup_ignore"] and os.listdir(root) == [BACKUP_IGNORE]
            and ignore.is_file() and not ignore.is_symlink()
            and ignore.read_bytes() == BACKUP_IGNORE_TEXT.encode()):
        ignore.unlink()
    _remove_empty(root)
    created = [step["path"] for step in document["operations"]
               if step["op"] == OP_MKDIR and step["state"] != STEP_PENDING]
    created.extend(item for item in document["created_directories"] if item != BACKUP_ROOT)
    for relative in sorted(set(created), key=lambda item: item.count("/"), reverse=True):
        contained(repo, repo / relative)
        _remove_empty(repo / relative)


def restore_checkout(repo: Path, run_id: str, document: dict, catalog: Catalog) -> list[str]:
    """Undo one checkout's journal in reverse. Raises StepError at the first conflict."""
    run_directory = repo / BACKUP_ROOT / run_id
    # Refuse a payload root that is a link before anything is reversed.
    contained(repo, run_directory / PAYLOAD_DIR)
    notes = []
    for step in reversed(document["operations"]):
        note = undo_step(repo, run_directory, step, catalog)
        if note:
            notes.append(note)
    _clear_run_directory(repo, run_directory, document)
    return notes


# --------------------------------------------------------------------------
# Command line


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Reconcile repo-local shadow skills in a workspace of checkouts with this catalog. "
            "Prints the plan and changes nothing unless --execute is passed."
        ),
        epilog=(
            "Typical order: %(prog)s --workspace /Users/operator/workspace/infiquetra, then the "
            "same with --execute, then install_client.py --workspace with --execute, then "
            "%(prog)s --check. If the installer fails, --restore <run-id> puts the original "
            "directories and links back."
        ),
    )
    parser.add_argument("--workspace", type=Path, required=True,
                        help="directory whose direct children are the checkouts")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST,
                        help="migration manifest (default: schemas/shadow-skill-migrations.json "
                             "beside this script)")
    parser.add_argument("--catalog", type=Path, default=REPOSITORY_ROOT,
                        help="catalog checkout the installer will read (default: this repository)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true",
                      help="print the plan and change nothing (the default)")
    mode.add_argument("--execute", action="store_true",
                      help="apply the plan, moving every removed directory into a backup")
    mode.add_argument("--check", action="store_true",
                      help="exit 1 when a declared purge, adoption, or link repair remains")
    mode.add_argument("--restore", metavar="RUN_ID",
                      help="put back what the --execute run with this id moved or linked")
    parser.add_argument("--allow-dirty-shadow", action="store_true",
                        help="also move a copy that git status reports as changed or untracked")
    parser.add_argument("--json", action="store_true", help="print one JSON document")
    return parser.parse_args(argv)


def _step_text(step: dict, run_id: str) -> str:
    kind = step["op"]
    if kind == OP_STAGE:
        return f"move {step['path']} -> {BACKUP_ROOT}/{run_id}/{step['payload']}"
    if kind == OP_UNLINK:
        return f"remove link {step['path']} -> {step['target']}"
    if kind == OP_RELOCATE:
        return f"move {step['path']} -> {step['target']}"
    if kind == OP_LINK:
        return f"link {step['path']} -> {step['target']}"
    if kind == OP_MKDIR:
        return f"create directory {step['path']}"
    return f"expect nothing at {step['path']}"


def _counts(plans: list[CheckoutPlan]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for plan in plans:
        for result in plan.results:
            key = f"{result.action}:{result.state}"
            counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def _document(mode: str, workspace: Path, run_id: str | None, plans: list[CheckoutPlan],
              absent: list[Repository], code: int) -> dict:
    return {
        "mode": mode,
        "workspace": str(workspace),
        "run_id": run_id,
        "exit_code": code,
        "absent": [repository.key for repository in absent],
        "summary": _counts(plans),
        "checkouts": [
            {
                "path": str(plan.path),
                "repo_key": plan.repository.key,
                "error": plan.error,
                "entries": [
                    {"skill": result.skill, "action": result.action, "state": result.state,
                     "detail": result.detail, "operations": result.operations}
                    for result in plan.results
                ],
                "unlisted": plan.unlisted,
            }
            for plan in plans
        ],
    }


def _print_plans(mode: str, run_id: str | None, plans: list[CheckoutPlan],
                 absent: list[Repository]) -> None:
    shown = run_id or "<run-id>"
    for plan in plans:
        print(f"checkout: {plan.path} ({plan.repository.key})")
        if plan.error:
            sys.stdout.flush()
            print(f"  {plan.error}", file=sys.stderr)
        for result in plan.results:
            stream = sys.stderr if result.state in (SKIPPED, BLOCKED, FAILED) else sys.stdout
            if result.state in (SKIPPED, BLOCKED, FAILED):
                sys.stdout.flush()
            print(f"  {result.action} {result.skill}: {result.state} ({result.detail})",
                  file=stream)
            stream.flush()
            if result.state in (PENDING, APPLIED):
                for step in result.operations:
                    print(f"    {_step_text(step, shown)}")
        for item in plan.unlisted:
            label = ("installed from the catalog" if item["state"] == "catalog-installed"
                     else "not in the manifest; left untouched")
            print(f"  unlisted {item['name']}: {label} ({', '.join(item['placements'])})")
    for repository in absent:
        wanted = (f"no checkout with origin {repository.slug}" if repository.slug is not None
                  else f"no directory named {repository.directory}")
        print(f"absent: {repository.key}: {wanted} in this workspace; skipped")
    counts = _counts(plans)
    summary = ", ".join(f"{key}={value}" for key, value in counts.items()) or "nothing declared"
    print(f"{mode}: {summary}")


def _exit_code(mode: str, plans: list[CheckoutPlan]) -> int:
    states = [result.state for plan in plans for result in plan.results]
    if mode == "check":
        return int(any(state in UNFINISHED for state in states))
    if mode == "execute":
        return int(any(state in (BLOCKED, FAILED) for state in states)
                   or any(plan.error for plan in plans))
    return 0


def _plan_all(matched: list[tuple[Path, Repository, str]], manifest: Manifest,
              catalog: Catalog, options: Options) -> list[CheckoutPlan]:
    return [plan_checkout(repo, repository, slug, manifest, catalog, options)
            for repo, repository, slug in matched]


def run_restore(args: argparse.Namespace, workspace: Path, manifest: Manifest,
                catalog: Catalog) -> int:
    run_id = args.restore
    if RUN_ID.fullmatch(run_id) is None:
        raise Refusal(f"--restore {run_id!r} is not a run id this script issues")
    matched, _ = match_checkouts(workspace, manifest)
    # Every journal is validated against the manifest before any checkout changes.
    found = [(repo, repository) for repo, repository, _ in matched
             if load_backup(repo, run_id, repository,
                            manifest.entries_for(repository.key)) is not None]
    if not found:
        raise Refusal(f"no checkout in {workspace} holds a backup for run {run_id}")
    report = []
    status = 0
    for repo, repository in found:
        entry = {"path": str(repo), "restored": [], "error": ""}
        try:
            with CheckoutLock(repo):
                document = load_backup(repo, run_id, repository,
                                       manifest.entries_for(repository.key))
                if document is not None:
                    entry["restored"] = restore_checkout(repo, run_id, document, catalog)
        except (StepError, Refusal, OSError) as exc:
            entry["error"] = str(exc)
            status = 1
        report.append(entry)
    if args.json:
        print(json.dumps({"mode": "restore", "workspace": str(workspace), "run_id": run_id,
                          "exit_code": status, "checkouts": report}, indent=2))
        return status
    for entry in report:
        print(f"checkout: {entry['path']}")
        for note in entry["restored"]:
            print(f"  {note}")
        if entry["error"]:
            print(f"  not fully restored: {entry['error']}; the backup is kept", file=sys.stderr)
        else:
            print(f"  restored run {run_id}")
    return status


def run(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    workspace = args.workspace.resolve()
    if not workspace.is_dir():
        raise Refusal(f"--workspace {workspace} is not a directory")
    manifest = load_manifest(args.manifest)
    catalog = load_catalog(args.catalog.resolve())
    if args.restore is not None:
        return run_restore(args, workspace, manifest, catalog)
    mode = "execute" if args.execute else "check" if args.check else "dry-run"
    options = Options(allow_dirty=args.allow_dirty_shadow)
    matched, absent = match_checkouts(workspace, manifest)
    # Read every checkout before changing any, so one refusal stops the whole run.
    plans = _plan_all(matched, manifest, catalog, options)
    run_id = None
    if mode == "execute":
        run_id = new_run_id()
        plans = []
        for repo, repository, slug in matched:
            try:
                with CheckoutLock(repo):
                    plan = plan_checkout(repo, repository, slug, manifest, catalog, options)
                    execute_plan(plan, run_id)
            except (Refusal, OSError) as exc:
                # The first pass accepted this checkout, so it changed underneath the run.
                plan = CheckoutPlan(repo, repository, slug, error=f"stopped: {exc}")
                plans.append(plan)
                break
            plans.append(plan)
        if not any((plan.path / BACKUP_ROOT / run_id).is_dir() for plan in plans):
            run_id = None
    code = _exit_code(mode, plans)
    if args.json:
        print(json.dumps(_document(mode, workspace, run_id, plans, absent, code), indent=2))
    else:
        _print_plans(mode, run_id, plans, absent)
        if run_id is not None:
            print(f"run id: {run_id} (undo with --restore {run_id})")
    return code


def main(argv: list[str] | None = None) -> int:
    try:
        return run(argv)
    except (ManifestError, Refusal, OSError) as exc:
        print(f"reconcile_workspace_skills: refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
