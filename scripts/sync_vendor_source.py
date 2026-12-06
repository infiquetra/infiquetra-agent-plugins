#!/usr/bin/env python3
"""Derive a portable package from a pinned revision of its upstream repository.

The portable copy is a derived artifact, never a second writable source. This
script reads the bytes of one named commit in a local upstream checkout, writes
them into the package's own tree, and records a provenance manifest a machine
can check without any network access.

Which package, which upstream path, and which custody each path carries are all
read from that package's port descriptor under `ports/` -- see
`scripts/port_config.py`. Nothing about a particular package is compiled into
this file except the one exception recorded below, so porting a second plugin
is a new descriptor rather than an edit here.

Three classifications, and every path in the derived tree is exactly one of them
(the manifest records which):

* **upstream byte copy** — identical to its source at the pinned commit. It is
  overwritten on every synchronization and its digest must match the source
  exactly. Where the portable tree would need a different byte, the repair is
  authored upstream first; a downstream edit is a defect, not a transform.
* **deterministic transform** — derived from a source file by a versioned,
  repeatable rule, recording the source digest, the output digest, and the
  transform version. Which rule rewrites a path is stated per entry in the
  descriptor's `custody.entrypoint_transforms` table (schema version 3); the
  upstream client manifest always relocates under `relocate-claude-manifest`.
  The rules this tool implements are its `TRANSFORM_RULES` registry, and a
  descriptor naming one it does not implement is refused rather than matched
  by default. `relocate-claude-manifest` lifts the Claude manifest out of
  `.claude-plugin/` into the client extension directory. The
  `resolve-bundled-fleet-module` family rewrites a client's import of the
  dropped `fleet_commons_shim` into an import of the build-time Fleet Core
  bundle this package ships, which is what gives the portable package a working
  entrypoint at all: version 1 matches the single contiguous three-line block;
  `resolve-bundled-fleet-module-split` matches a module-scope import block
  whose load call sits elsewhere in the file; and
  `resolve-bundled-fleet-module-guarded` matches a function-scope, if-guarded
  block that returns the loaded module.   `normalize-skill-frontmatter` folds a
  `when_to_use` frontmatter key under the permitted `metadata` key,
  deterministically and idempotently, so a skill the open Agent Skills
  specification does not permit upstream still passes the repository gate here.
  `resolve-package-root-marker` re-anchors a module-scope package-root finder
  from `.claude-plugin/plugin.json` — a directory `relocate-claude-manifest`
  moves — onto the portable layout's own marker, `com.infiquetra.claude/plugin.json`.
  Four further rules prepare a third-party skill document and read the port
  descriptor to do it: `pin-npx-package-version` rewrites `@latest` npm package
  specs to the versions `source.semver_pins` audits;
  `normalize-agent-skill-frontmatter` folds every frontmatter key the gate does
  not permit under `metadata`, aligns `name` with the portable skill directory,
  and marks an explicit-only skill; `trim-skill-to-line-budget` cuts a document
  over the skill line budget at a heading boundary and says where the full text
  lives; and `normalize-vendor-skill` applies those three in that order.

* **target-owned portable source** — authored here rather than derived from the
  pinned commit. It is never overwritten and never removed by synchronization,
  which is what stops this script from silently destroying the portable
  site-profile contract and the discovery and drift work beside it. Most of it
  has no upstream counterpart at all. A few paths supersede an upstream file of
  the same name, and those are named in the descriptor's
  `superseded_by_target_owned` list so the custody table still accounts for
  every upstream path without copying it.

One exception to the package-agnostic contract is recorded rather than hidden:
`resolve-package-root-marker` carries `PACKAGE_ROOT_MARKER_SITE_COUNTS`, a
per-file site-count table keyed by package name and then package-relative
path. A second package that selects this rule extends the table with its own
slice rather than editing mission-control's, and `plan_sync` refuses to
dispatch the rule when the descriptor's `client_extension_dir` does not name
the marker directory the rule re-anchors on.

An upstream that is a bare Agent Skills repository rather than a Claude plugin
package states `"layout": "agent-skills"` in its descriptor. That layout may
name the upstream repository root as its package path (`"."`), reads the
recorded version from `source.pinned_version` when the upstream carries no
manifest, and may scope the synchronization with `source.included_prefixes`: a
map from an upstream file or directory to the portable path it lands at. Only
upstream paths under a mapped prefix are read, so a sibling skill added
upstream later neither breaks the synchronization nor arrives uninvited, while
every path under a mapped prefix still needs a custody assignment. The
provenance manifest records the true upstream path of every file, mapped or
not.

Two commands::

    sync_vendor_source.py --package NAME --source PATH --commit SHA
    sync_vendor_source.py --package NAME --source PATH --commit SHA --check

`--package` is required rather than defaulted. A tool that overwrites one tree
and deletes stale paths inside it should say which tree out loud, and a default
would make the first package the silent one.

Standard library only, and no network access: the source is a local checkout and
every byte is read from the pinned commit through `git show`.
"""

from __future__ import annotations

import argparse
import json
import posixpath
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_repo  # noqa: E402
import port_config  # noqa: E402
from port_config import PortConfig, PortConfigError  # noqa: E402


MANIFEST_TRANSFORM_NAME = "relocate-claude-manifest"
MANIFEST_TRANSFORM_VERSION = "1"

BUNDLED_TRANSFORM_NAME = "resolve-bundled-fleet-module"
BUNDLED_TRANSFORM_VERSION = "1"

SPLIT_BUNDLED_TRANSFORM_NAME = "resolve-bundled-fleet-module-split"
SPLIT_BUNDLED_TRANSFORM_VERSION = "1"

GUARDED_BUNDLED_TRANSFORM_NAME = "resolve-bundled-fleet-module-guarded"
GUARDED_BUNDLED_TRANSFORM_VERSION = "1"

FRONTMATTER_TRANSFORM_NAME = "normalize-skill-frontmatter"
FRONTMATTER_TRANSFORM_VERSION = "1"

PACKAGE_ROOT_MARKER_TRANSFORM_NAME = "resolve-package-root-marker"
PACKAGE_ROOT_MARKER_TRANSFORM_VERSION = "2"

PIN_NPX_TRANSFORM_NAME = "pin-npx-package-version"
PIN_NPX_TRANSFORM_VERSION = "1"

AGENT_SKILL_FRONTMATTER_TRANSFORM_NAME = "normalize-agent-skill-frontmatter"
AGENT_SKILL_FRONTMATTER_TRANSFORM_VERSION = "2"

TRIM_SKILL_TRANSFORM_NAME = "trim-skill-to-line-budget"
TRIM_SKILL_TRANSFORM_VERSION = "1"

VENDOR_SKILL_TRANSFORM_NAME = "normalize-vendor-skill"
VENDOR_SKILL_TRANSFORM_VERSION = "2"

GENERATED_BY = "scripts/sync_vendor_source.py"

PROVENANCE_FILENAME = check_repo.PROVENANCE_FILENAME
BYTE_COPY = check_repo.BYTE_COPY
TRANSFORM = check_repo.TRANSFORM
TARGET_OWNED = check_repo.TARGET_OWNED

# The custody table itself is data, in `ports/<package>.json`, under `custody`:
#
# * `byte_copies` -- files whose custody is the portable core. Their path inside
#   the portable package is their path inside the upstream package, unchanged.
# * `entrypoint_transforms` -- files that keep their upstream-relative path but
#   are not byte copies, because upstream reaches a shared primitive through a
#   client-specific shim the portable package drops, or carries a frontmatter
#   key the open Agent Skills specification does not permit. Since descriptor
#   schema version 3 every entry names the transform rule that rewrites its
#   path; `plan_sync` looks the name up in `TRANSFORM_RULES` and refuses one it
#   does not implement, so rule selection is the descriptor's data rather than
#   a constant in this file.
# * `client_byte_copies` -- files whose custody is the client adapter. The
#   client extension directory mirrors the upstream package root path for path,
#   so a reader can recover the origin of every adapter file from its portable
#   path and every one of them stays a byte copy. The client manifest is the
#   single exception, relocated by a transform.
# * `superseded_by_target_owned` -- upstream paths the package supersedes with
#   target-owned portable source of its own. Declared so `classify_source_tree`
#   still accounts for every upstream path, and read nowhere else: no byte is
#   copied, no byte is written, and `target_owned_paths` records the file
#   authored here as `target-owned` on every run without being taught its name.
#
#   UniFi's `README.md` is the worked example. The portable README documents
#   *that* package -- the Agent Plugins 1.0 layout, the client extension
#   directory, the Fleet Core bundle, and commands that run in this repository
#   -- and a byte copy of the upstream README told a consumer of the portable
#   package it was reading about a Claude Code plugin. The custody is recorded
#   in docs/engineering-journal/DECISIONS.md, "The portable UniFi README is
#   target-owned, rewritten site-neutral"; listing it as an upstream byte copy
#   is what made this script contradict that decision and made the next
#   `synchronize()` restore the Claude lede over the portable file.
# * `dropped_from_source` -- dropped rather than copied, each with the
#   descriptor's `provenance.dropped_reason` recorded in the manifest.

# Paths inside the package directory that are neither synchronized nor
# target-owned portable source, and so appear in no `files` entry.
MANIFEST_EXCLUDED_NAMES = (PROVENANCE_FILENAME,)
MANIFEST_EXCLUDED_PARTS = ("__pycache__",)
MANIFEST_EXCLUDED_SUFFIXES = (".pyc", ".pyo")


class SyncError(RuntimeError):
    """Raised when a source checkout, a classification, or an output cannot be trusted."""


def repository_root() -> Path:
    return Path(__file__).resolve().parents[1]


def load_config(package: str, root: Path | None = None) -> PortConfig:
    """The port descriptor for `package`, validated.

    Re-exported here so a caller that already imports this module does not have
    to reach for a second one, and so the error a bad `--package` produces is
    raised in this module's own terms.
    """
    try:
        config = port_config.load(package, root or repository_root())
    except PortConfigError as error:
        raise SyncError(str(error)) from error
    require_derived(config)
    return config


def require_derived(config: PortConfig) -> None:
    """Refuse a descriptor that names no upstream to synchronize from.

    Schema version 4 lets a descriptor state neither `source` nor `custody`,
    which says the package is authored in this repository. Every function in
    this module reads one or the other, so an authored descriptor has nothing
    for a synchronization to act on.

    The refusal is explicit rather than an empty run. An authored package's tree
    is the only copy of itself; a synchronization that read a missing custody
    table as "nothing is classified" would plan the deletion of every managed
    path in it, and one that read a missing source as "nothing to copy" would
    report success having done nothing. Both are worse than a stop.
    """
    if config.is_authored:
        raise SyncError(
            f"{config.name} is authored in this repository: its port descriptor states neither "
            "source nor custody, so there is no upstream revision to synchronize from and no "
            "custody table to classify against. Authored packages are edited in place; "
            "scripts/import_vendor_package.py is what brings a package under this repository's "
            "custody in the first place"
        )


def package_directory(config: PortConfig, root: Path | None = None) -> Path:
    """The package tree this synchronization owns.

    `root` overrides the descriptor's own repository root, which is what lets a
    test synchronize into a scratch tree while reading the real descriptor.
    """
    return (root or config.root) / config.package_root


# --- reading the pinned source ------------------------------------------------


def _git(source: Path, *arguments: str) -> bytes:
    completed = subprocess.run(
        ["git", "-C", str(source), *arguments],
        capture_output=True,
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        raise SyncError(f"git {' '.join(arguments)} failed in {source}: {detail}")
    return completed.stdout


def resolve_commit(source: Path, commit: str) -> str:
    """Return the full identifier of `commit`, or fail naming what could not be resolved."""
    if not (source / ".git").exists():
        raise SyncError(f"source is not a git checkout: {source}")
    resolved = _git(source, "rev-parse", "--verify", f"{commit}^{{commit}}")
    return resolved.decode("utf-8").strip()


def require_clean_checkout(source: Path) -> None:
    """Refuse a checkout whose tracked bytes differ from any commit.

    Provenance pinned to a commit that does not describe the bytes on disk is
    worse than no provenance: it asserts a correspondence a later reader cannot
    reproduce. Untracked files are not a reason to refuse, because they cannot
    change what the pin describes.
    """
    status = _git(source, "status", "--porcelain", "--untracked-files=no")
    if status.strip():
        entries = status.decode("utf-8", "replace").strip().splitlines()
        raise SyncError(
            f"refusing to synchronize from a dirty checkout: {source} has "
            f"{len(entries)} tracked modification(s), first: {entries[0].strip()}"
        )


def _under_prefix(name: str, prefix: str) -> bool:
    """True when `name` is the path `prefix` names, or a path beneath it."""
    return name == prefix or name.startswith(f"{prefix}/")


def source_package_files(config: PortConfig, source: Path, commit: str) -> list[str]:
    """Every file the synchronization reads from the upstream at `commit`, package-relative.

    That is every file under the package path, or -- when the descriptor states
    `source.included_prefixes` -- only the files under one of the upstream
    prefixes it names. Scoping happens here, before classification, so an
    unrelated path added upstream outside every prefix is never seen, and every
    path inside one still has to be classified.
    """
    package_path = config.source.package_path
    if config.source.is_repository_root:
        # No pathspec and nothing to strip: the listing is already relative to
        # the repository root, which is the package path.
        listing = _git(source, "ls-tree", "-r", "-z", "--name-only", commit)
        prefix = ""
    else:
        listing = _git(
            source, "ls-tree", "-r", "-z", "--name-only", commit, "--", f"{package_path}/"
        )
        prefix = f"{package_path}/"
    names: list[str] = []
    for raw in listing.decode("utf-8").split("\0"):
        if not raw:
            continue
        if not raw.startswith(prefix):
            raise SyncError(f"unexpected path outside {package_path}: {raw}")
        names.append(raw[len(prefix) :])

    included = config.source.included_prefixes
    if included:
        empty = [
            upstream
            for upstream in included
            if not any(_under_prefix(name, upstream) for name in names)
        ]
        if empty:
            raise SyncError(
                "source.included_prefixes names upstream path(s) the pinned commit does not "
                "contain: "
                + ", ".join(config.source.upstream_path(upstream) for upstream in empty)
            )
        names = [
            name for name in names if any(_under_prefix(name, upstream) for upstream in included)
        ]
    return sorted(names)


def read_source_file(config: PortConfig, source: Path, commit: str, package_relative: str) -> bytes:
    return _git(source, "show", f"{commit}:{config.source.upstream_path(package_relative)}")


def source_file_exists(config: PortConfig, source: Path, commit: str, package_relative: str) -> bool:
    """Whether the pinned commit holds `package_relative` at all."""
    listing = _git(
        source,
        "ls-tree",
        "-z",
        "--name-only",
        commit,
        "--",
        config.source.upstream_path(package_relative),
    )
    return bool(listing.strip(b"\0"))


def portable_target_path(config: PortConfig, relative: str) -> str:
    """Where the upstream path `relative` lands inside the portable package.

    Unchanged unless the descriptor states `source.included_prefixes`. Then the
    upstream prefix `relative` sits under is replaced by the portable prefix it
    maps to, and whatever lies beneath the prefix keeps its relative path. A
    key that names a single file maps that file onto its value outright.
    """
    included = config.source.included_prefixes
    if not included:
        return relative
    for upstream, portable in included.items():
        if relative == upstream:
            return portable
        if relative.startswith(f"{upstream}/"):
            return f"{portable}/{relative[len(upstream) + 1 :]}"
    raise SyncError(
        f"{config.source.upstream_path(relative)} is outside every source.included_prefixes "
        "entry, so it has no portable path"
    )


# --- the transforms -----------------------------------------------------------


#: The directory name a generated Fleet Core bundle is written into. Read from
#: the validator that owns the name rather than restated here, so the rule that
#: rewrites the client import and the rule that writes the bundle cannot drift
#: apart into a package that imports a path nothing generates. Which directories
#: actually receive a bundle is the consumer's fleet-bundle.json declaration to
#: say; this rule only requires one beside each client, which is where the
#: pilot plan's assembled-package tree puts it.
BUNDLE_DIRECTORY_NAME = check_repo.BUNDLE_DIRECTORY_NAME

#: The upstream module-scope block that reaches the shared retry primitive
#: through the Claude-specific shim. Matched as a whole so a partial or
#: reworded upstream block fails loudly instead of being half-rewritten.
UPSTREAM_SHIM_IMPORT = re.compile(
    r"^sys\.path\.insert\(0, str\(Path\(__file__\)\.resolve\(\)\.parent\)\)\n"
    r"import fleet_commons_shim\b[^\n]*\n"
    r"\n"
    r"(?P<binding>_[A-Za-z0-9_]*) = fleet_commons_shim\.load\("
    r"\"(?P<module>[A-Za-z_][A-Za-z0-9_]*)\"\)\n",
    re.MULTILINE,
)

BUNDLED_TRANSFORM_RULE = (
    "Rewrite the client's module-scope import of the dropped fleet_commons_shim into an "
    "import of the build-time Fleet Core bundle this package already ships. Version 1 "
    "matches the single upstream block that inserts the client's own directory on sys.path "
    "and calls fleet_commons_shim.load(NAME), and re-emits it as an insertion of the "
    f"{BUNDLE_DIRECTORY_NAME}/ directory beside the client -- the location the pilot plan's "
    "assembled-package tree gives the generated bundle, and the smallest possible change "
    "to the upstream line -- followed by a direct import of NAME under the same binding. "
    "The rule reads the module name and the binding out of the source rather than assuming "
    "them, changes no other byte, and fails loudly when the block is absent or appears more "
    "than once, because a synchronization that silently restored the shim import would ship "
    "a package with no working entrypoint. The consumer's fleet-bundle.json must declare a "
    "destination there; scripts/check_repo.py rejects a declared bundle that is missing and "
    "tests/test_client_entrypoints.py runs the shipped scripts, so the two halves cannot "
    "drift apart unnoticed."
)


class TransformRule:
    """One versioned, repeatable rule and the metadata a manifest entry records.

    `apply` rewrites one source payload and names the file in its errors; it is
    part of the rule's identity so `TRANSFORM_RULES` can dispatch a descriptor's
    per-path selection without a second table mapping names onto functions.

    `precondition` is an optional descriptor-level check the planner runs before
    dispatching a path to this rule: it lets a rule whose output depends on a
    descriptor value refuse the synchronization at plan time, without widening
    the `apply` signature every rule shares.

    `contextual` marks a rule whose *output* depends on the descriptor: the
    version pins it writes, the skill it marks explicit-only, the upstream
    repository its footer names. Such a rule's `apply` takes two keyword
    arguments beside the shared pair -- `config`, the port descriptor, and
    `source_path`, the package-relative upstream path -- and `run` is what
    supplies them. A rule registered without the flag is called with the two
    positional arguments it always was, so `apply` stays directly callable for
    every rule that predates the flag.
    """

    __slots__ = ("name", "version", "rule", "apply", "precondition", "contextual")

    def __init__(
        self,
        name: str,
        version: str,
        rule: str,
        apply: Callable[..., bytes],
        precondition: Callable[[PortConfig], None] | None = None,
        *,
        contextual: bool = False,
    ) -> None:
        self.name = name
        self.version = version
        self.rule = rule
        self.apply = apply
        self.precondition = precondition
        self.contextual = contextual

    def run(
        self,
        payload: bytes,
        target_path: str,
        *,
        config: PortConfig | None = None,
        source_path: str | None = None,
    ) -> bytes:
        """Apply the rule to one payload, with descriptor context if it reads any.

        `target_path` is the portable path the output is written at, which is
        what every rule names in its errors. `source_path` is the upstream path
        the payload was read from; the two differ only under
        `source.included_prefixes`.
        """
        if self.contextual:
            return self.apply(payload, target_path, config=config, source_path=source_path)
        return self.apply(payload, target_path)


def _decode_utf8(payload: bytes, path: str) -> str:
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SyncError(f"{path} is not UTF-8: {exc}") from exc


def bundled_module_transform(payload: bytes, target_path: str) -> bytes:
    """Transform `resolve-bundled-fleet-module`, version 1.

    The rule: find the one upstream block that puts the client's own directory
    on `sys.path`, imports `fleet_commons_shim`, and loads a module through it,
    and re-emit it as an insertion of the generated bundle directory beside the
    client, followed by a direct import of that module.

    This is a transform rather than a byte copy because the portable package
    does not carry `fleet_commons_shim` at all: its resolution ladder is
    Claude-specific runtime discovery, and dropping it while copying the import
    verbatim leaves a client that raises `ModuleNotFoundError` before it parses
    a single argument. The bundle is written at build time by
    `scripts/bundle_fleet_module.py`, so the module is on disk when the package
    is installed and Fleet Core is never installed separately.

    The rewritten line stays relative to the client's own file, so it holds
    wherever in the package the client sits and however the package is
    installed. The consumer's `fleet-bundle.json` is what puts a bundle there;
    `scripts/check_repo.py` rejects a declared bundle that was never generated,
    and `tests/test_client_entrypoints.py` runs the shipped scripts, so a
    declaration that stops writing beside a client fails loudly.
    """
    body = _decode_utf8(payload, target_path)

    matches = list(UPSTREAM_SHIM_IMPORT.finditer(body))
    if len(matches) != 1:
        raise SyncError(
            f"{target_path}: expected exactly one fleet_commons_shim import block to rewrite, "
            f"found {len(matches)}; the portable package drops the shim, so a client whose "
            "block this rule cannot find would ship with no working entrypoint"
        )

    match = matches[0]
    replacement = (
        "sys.path.insert(0, str(Path(__file__).resolve().parent / "
        f'"{BUNDLE_DIRECTORY_NAME}"))\n'
        "# The build-time Fleet Core bundle replaces the upstream fleet_commons_shim, whose\n"
        "# resolution ladder is Claude-specific runtime discovery this package must not\n"
        "# retain. scripts/bundle_fleet_module.py writes the bundle, so the module is on\n"
        "# disk at install time and Fleet Core is never installed separately.\n"
        f"import {match.group('module')} as {match.group('binding')}"
        "  # noqa: E402  (after the sys.path shim, by design)\n"
    )
    rewritten = body[: match.start()] + replacement + body[match.end() :]
    return rewritten.encode("utf-8")


def relocate_claude_manifest(payload: bytes, source_path: str) -> bytes:
    """Transform `relocate-claude-manifest`, version 1.

    The rule: read the Claude Code manifest from `.claude-plugin/plugin.json`
    and re-emit it at `com.infiquetra.claude/plugin.json`, the client extension
    directory. Version 1 preserves the bytes and derives only the output path.

    This is a transform rather than a byte copy because the output path is
    produced by a rule rather than mirrored from the source. Every other
    Claude-custody file keeps its upstream-relative path underneath the
    extension directory; this one is lifted out of a directory whose name,
    `.claude-plugin/`, is a Claude Code loading convention that carries no
    meaning inside the extension directory, and whose portable counterpart --
    the Agent Plugins manifest at the package root -- occupies the location the
    Claude manifest would otherwise claim.

    The rule parses the document before re-emitting it, so a manifest shape it
    does not understand fails loudly here rather than being relocated unread.
    """
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SyncError(f"{source_path} is not readable JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise SyncError(f"{source_path} is not a JSON object")
    if not isinstance(document.get("name"), str) or not document["name"].strip():
        raise SyncError(f"{source_path} has no non-empty name")
    return payload


#: The comment the `resolve-bundled-fleet-module` family writes where the shim
#: import stood. Version 1 of the family carries the same prose inline in its
#: frozen replacement text; the newer rules render it from here so one family
#: explains the bundle the same way in every shape it rewrites.
BUNDLE_REPLACEMENT_COMMENT = (
    "The build-time Fleet Core bundle replaces the upstream fleet_commons_shim, whose",
    "resolution ladder is Claude-specific runtime discovery this package must not",
    "retain. scripts/bundle_fleet_module.py writes the bundle, so the module is on",
    "disk at install time and Fleet Core is never installed separately.",
)


def _bundle_comment(prefix: str) -> str:
    return "".join(f"{prefix}# {line}\n" for line in BUNDLE_REPLACEMENT_COMMENT)


#: The module-scope split shape: an insert of the script's own directory plus a
#: shim import at module scope, separated by a blank line, with the
#: `fleet_commons_shim.load(NAME)` call somewhere else in the file. Matched in
#: two parts because the shape is split; each part must match exactly once, and
#: a file the pair does not describe fails loudly instead of being half-
#: rewritten. The contiguous three-line shape of `resolve-bundled-fleet-module`
#: v1 cannot match here: that rule's import follows the insert with no blank
#: line between them, and this part requires one.
SPLIT_IMPORT_BLOCK = re.compile(
    r"^sys\.path\.insert\(0, str\(Path\(__file__\)\.resolve\(\)\.parent\)\)\n"
    r"\n"
    r"import fleet_commons_shim(?P<import_tail>[^\n]*)\n",
    re.MULTILINE,
)

SPLIT_LOAD_CALL = re.compile(
    r"^(?P<indent>[ ]*)(?P<binding>[A-Za-z_][A-Za-z0-9_]*) = "
    r"fleet_commons_shim\.load\(\"(?P<module>[A-Za-z_][A-Za-z0-9_]*)\"\)$",
    re.MULTILINE,
)

SPLIT_BUNDLED_TRANSFORM_RULE = (
    "Rewrite the split module-scope shape of the dropped fleet_commons_shim import. Version 1 "
    "matches two sites that must each appear exactly once: a module-scope block inserting the "
    "script's own directory on sys.path, a blank line, and `import fleet_commons_shim`, and the "
    f"separate `BINDING = fleet_commons_shim.load(NAME)` call. It re-emits the block as an "
    f"insertion of the {BUNDLE_DIRECTORY_NAME}/ directory beside the client plus a direct "
    "`import NAME` keeping the source's own trailing comment, and re-emits the call as "
    "`BINDING = NAME`, rebinding the module the new import bound. The shape is matched whole: "
    "either site absent or appearing twice fails the synchronization, because a half-rewritten "
    "client would still import the dropped shim or bind nothing. The module scope pays the "
    "import at import time where upstream paid it at call time; the consumer's fleet-bundle.json "
    "puts the bundle beside the client exactly as for the family's version 1."
)


def split_module_transform(payload: bytes, target_path: str) -> bytes:
    """Transform `resolve-bundled-fleet-module-split`, version 1.

    The rule: find the one module-scope `sys.path` insert + blank line +
    `import fleet_commons_shim` block and the one far-away
    `fleet_commons_shim.load(NAME)` call, and re-emit the block as an insertion
    of the generated bundle directory plus a direct import of NAME, and the
    call as a rebinding of the imported module.

    Mission-control's `executor_profile_lint.py` carries this shape at the
    porting pin: the import at module scope, the `.load("tier_palette")` inside
    the lint function. Neither half matches `resolve-bundled-fleet-module` v1's
    contiguous three-line block, which is why the family grew a named rule for
    this shape instead of loosening the frozen one.
    """
    body = _decode_utf8(payload, target_path)

    blocks = list(SPLIT_IMPORT_BLOCK.finditer(body))
    if len(blocks) != 1:
        raise SyncError(
            f"{target_path}: rule {SPLIT_BUNDLED_TRANSFORM_NAME} expected exactly one "
            f"module-scope fleet_commons_shim import block (sys.path insert, blank line, "
            f"import), found {len(blocks)}; a shape this rule cannot match exactly once is "
            "a synchronization stop, never a first match"
        )
    calls = list(SPLIT_LOAD_CALL.finditer(body))
    if len(calls) != 1:
        raise SyncError(
            f"{target_path}: rule {SPLIT_BUNDLED_TRANSFORM_NAME} expected exactly one "
            f"fleet_commons_shim.load(NAME) call site, found {len(calls)}; a shape this rule "
            "cannot match exactly once is a synchronization stop, never a first match"
        )
    block, call = blocks[0], calls[0]
    if not block.end() <= call.start():
        raise SyncError(
            f"{target_path}: rule {SPLIT_BUNDLED_TRANSFORM_NAME} matched its call site before "
            "its import block; the split shape puts the module-scope block first, so this file "
            "carries a shape the rule does not describe"
        )
    module = call.group("module")
    replacement_block = (
        "sys.path.insert(0, str(Path(__file__).resolve().parent / "
        f'"{BUNDLE_DIRECTORY_NAME}"))\n'
        + _bundle_comment(prefix="")
        + f"import {module}{block.group('import_tail')}\n"
    )
    replacement_call = f"{call.group('indent')}{call.group('binding')} = {module}"
    rewritten = (
        body[: block.start()]
        + replacement_block
        + body[block.end() : call.start()]
        + replacement_call
        + body[call.end() :]
    )
    return rewritten.encode("utf-8")


#: The function-scope guarded-contiguous shape: a binding of the script's own
#: directory, an `if BINDING not in sys.path:` guard around the insert, the
#: shim import, a blank line, and a `return` of the loaded module -- one
#: contiguous block inside a function. The indent is captured and re-emitted so
#: the rule holds wherever the function sits, and the binding name is
#: back-referenced so the three lines must agree on it.
GUARDED_CONTIGUOUS_BLOCK = re.compile(
    r"^(?P<indent>[ ]*)(?P<dir_binding>[A-Za-z_][A-Za-z0-9_]*) = "
    r"str\(Path\(__file__\)\.resolve\(\)\.parent\)\n"
    r"(?P=indent)if (?P=dir_binding) not in sys\.path:\n"
    r"(?P=indent)    sys\.path\.insert\(0, (?P=dir_binding)\)\n"
    r"(?P=indent)import fleet_commons_shim(?P<import_tail>[^\n]*)\n"
    r"\n"
    r"(?P=indent)return fleet_commons_shim\.load\(\"(?P<module>[A-Za-z_][A-Za-z0-9_]*)\"\)$",
    re.MULTILINE,
)

GUARDED_BUNDLED_TRANSFORM_RULE = (
    "Rewrite the function-scope guarded shape of the dropped fleet_commons_shim import. Version "
    "1 matches exactly one contiguous block: a binding of the script's own directory, an `if "
    "BINDING not in sys.path:` guard around the insert, `import fleet_commons_shim`, a blank "
    "line, and `return fleet_commons_shim.load(NAME)`. It re-emits the binding's value as the "
    f"{BUNDLE_DIRECTORY_NAME}/ directory beside the client -- keeping the binding name, which a "
    "deterministic rule cannot know is unused beyond the block -- and the import and return as "
    "the direct module, preserving the source's own trailing comment and the lazy, call-time "
    "import the upstream function documents. The block absent or repeated fails the "
    "synchronization, because a half-rewritten loader would still import the dropped shim."
)


def guarded_module_transform(payload: bytes, target_path: str) -> bytes:
    """Transform `resolve-bundled-fleet-module-guarded`, version 1.

    The rule: find the one function-scope, if-guarded contiguous block that
    inserts the script's directory, imports `fleet_commons_shim`, and returns
    the module it loads, and re-emit it so the guarded insert points at the
    generated bundle directory and the function imports and returns the module
    directly.

    Mission-control's `sdlc_manager.py` carries this shape at the porting pin
    inside `_load_intent_envelope`: the lazy loader stays lazy -- the import
    still happens at call time -- but resolves the build-time bundle instead of
    the dropped shim. The binding keeps its upstream name; only its value
    moves, which is the smallest change that cannot break a use of the binding
    the block does not see.
    """
    body = _decode_utf8(payload, target_path)

    matches = list(GUARDED_CONTIGUOUS_BLOCK.finditer(body))
    if len(matches) != 1:
        raise SyncError(
            f"{target_path}: rule {GUARDED_BUNDLED_TRANSFORM_NAME} expected exactly one "
            f"if-guarded fleet_commons_shim block (binding, guard, insert, import, return "
            f"load), found {len(matches)}; a shape this rule cannot match exactly once is a "
            "synchronization stop, never a first match"
        )
    match = matches[0]
    indent = match.group("indent")
    dir_binding = match.group("dir_binding")
    module = match.group("module")
    replacement = (
        f"{indent}{dir_binding} = str(Path(__file__).resolve().parent / "
        f'"{BUNDLE_DIRECTORY_NAME}")\n'
        f"{indent}if {dir_binding} not in sys.path:\n"
        f"{indent}    sys.path.insert(0, {dir_binding})\n"
        + _bundle_comment(prefix=indent)
        + f"{indent}import {module}{match.group('import_tail')}\n"
        "\n"
        f"{indent}return {module}"
    )
    rewritten = body[: match.start()] + replacement + body[match.end() :]
    return rewritten.encode("utf-8")


#: The open Agent Skills key `when_to_use` is folded under. Permitted by the
#: specification, read by `check_repo.SKILL_FRONTMATTER_FIELDS`; a skill that
#: carries it at top level fails the repository gate, so the portable copy
#: moves it rather than dropping it and upstream keeps it, because Claude Code
#: skill listings read it.
FRONTMATTER_WHEN_TO_USE_KEY = "when_to_use"
FRONTMATTER_METADATA_KEY = "metadata"
FRONTMATTER_DELIMITER_LINE = "---"

#: A top-level frontmatter key line: column zero, the key shape
#: `check_repo.FRONTMATTER_KEY` defines, never an indented continuation.
FRONTMATTER_TOP_LEVEL_KEY = re.compile(r"^(?P<key>[A-Za-z0-9][A-Za-z0-9_.-]*):")

FRONTMATTER_TRANSFORM_RULE = (
    "Fold a top-level when_to_use frontmatter key under the permitted metadata key. Version 1 "
    "reads the YAML frontmatter block line by line -- the repository tooling is standard "
    "library only and ships no YAML parser -- and moves the key line and every line of its "
    "value, block scalar or inline, two columns in, emitting `metadata:` above it where the "
    "key stood. The fold is deterministic and idempotent: a frontmatter without a top-level "
    "when_to_use comes back byte-identical, which is what a second application returns, and "
    "the body below the frontmatter is never touched. A frontmatter that carries a top-level "
    "metadata key beside when_to_use is refused rather than merged, because folding under an "
    "existing mapping is a shape this version does not describe; an unterminated frontmatter "
    "or a second when_to_use key is refused for the same reason. Portable copies only: the "
    "upstream file keeps the key because it is functional in Claude Code skill listings."
)


def normalize_skill_frontmatter(payload: bytes, target_path: str) -> bytes:
    """Transform `normalize-skill-frontmatter`, version 1.

    The rule: move the one top-level `when_to_use` key of a skill's frontmatter
    under a `metadata` key emitted where the key stood, re-indenting its value
    block beneath it. A file with no top-level `when_to_use` is returned
    unchanged, which makes the transform idempotent: applied to its own output
    it is a no-op.

    All seven mission-control `SKILL.md` files carry the key at the porting
    pin, and `when_to_use` is not one of the six fields the open Agent Skills
    specification permits, so a byte copy of any of them would fail
    `check_skill_frontmatter` on the assembled branch. The fold preserves the
    key's content -- the `metadata` mapping is a permitted field -- instead of
    deleting it.
    """
    body = _decode_utf8(payload, target_path)
    lines = body.split("\n")
    if not lines or lines[0].strip() != FRONTMATTER_DELIMITER_LINE:
        raise SyncError(
            f"{target_path}: rule {FRONTMATTER_TRANSFORM_NAME} expected a YAML frontmatter "
            "block opening with --- on the first line"
        )
    closing = None
    for index in range(1, len(lines)):
        if lines[index].strip() == FRONTMATTER_DELIMITER_LINE:
            closing = index
            break
    if closing is None:
        raise SyncError(
            f"{target_path}: rule {FRONTMATTER_TRANSFORM_NAME} found no closing --- for the "
            "frontmatter block"
        )

    key_indices = [
        index
        for index in range(1, closing)
        if FRONTMATTER_TOP_LEVEL_KEY.match(lines[index])
        and FRONTMATTER_TOP_LEVEL_KEY.match(lines[index]).group("key")
        == FRONTMATTER_WHEN_TO_USE_KEY
    ]
    if not key_indices:
        # Nothing to fold: a second application lands here too, which is the
        # idempotence guarantee stated by the rule.
        return payload
    if len(key_indices) != 1:
        raise SyncError(
            f"{target_path}: rule {FRONTMATTER_TRANSFORM_NAME} expected exactly one top-level "
            f"{FRONTMATTER_WHEN_TO_USE_KEY} key, found {len(key_indices)}"
        )
    metadata_indices = [
        index
        for index in range(1, closing)
        if FRONTMATTER_TOP_LEVEL_KEY.match(lines[index])
        and FRONTMATTER_TOP_LEVEL_KEY.match(lines[index]).group("key")
        == FRONTMATTER_METADATA_KEY
    ]
    if metadata_indices:
        raise SyncError(
            f"{target_path}: rule {FRONTMATTER_TRANSFORM_NAME} refuses a frontmatter that "
            f"carries a top-level {FRONTMATTER_METADATA_KEY} key beside "
            f"{FRONTMATTER_WHEN_TO_USE_KEY}; folding under an existing mapping is a shape "
            "this version does not describe"
        )

    key_index = key_indices[0]
    value_end = key_index + 1
    while value_end < closing and (
        not lines[value_end].strip() or lines[value_end][0] in " \t"
    ):
        value_end += 1

    folded = [f"{FRONTMATTER_METADATA_KEY}:"]
    folded.append(f"  {lines[key_index]}")
    for line in lines[key_index + 1 : value_end]:
        folded.append(f"  {line}" if line.strip() else line)
    rewritten_lines = lines[:key_index] + folded + lines[value_end:]
    return "\n".join(rewritten_lines).encode("utf-8")


#: The upstream package-root marker a portable copy must not keep, and the
#: portable marker it anchors on instead: the client extension manifest the
#: `relocate-claude-manifest` rule produces. The portable package has no
#: `.claude-plugin/` directory at all.
UPSTREAM_PACKAGE_ROOT_MARKER = ".claude-plugin"
PORTABLE_PACKAGE_ROOT_MARKER = "com.infiquetra.claude"

#: The module-scope `_find_package_root` definition. The walk line and the
#: error text each carry the marker, captured by name so the rule can verify
#: both sites exist and agree before it rewrites either; a naive substring
#: replacement would hit only the error text and leave the walk still looking
#: for `.claude-plugin`. The two marker sites are pinned by the surrounding
#: shape -- the is_file parentheses and the "not found from" message -- so a
#: reformatted definition fails the match rather than being half-rewritten.
PACKAGE_ROOT_FINDER_BLOCK = re.compile(
    r"^def _find_package_root\(start: Path \| None = None\) -> Path:\n"
    r"    current = start or Path\(__file__\)\n"
    r"    for parent in current\.resolve\(\)\.parents:\n"
    r'        if \(parent / "(?P<marker_a>[^"]+)" / "plugin\.json"\)\.is_file\(\):\n'
    r"            return parent\n"
    r"    raise RuntimeError\(\n"
    r'        f"package root containing (?P<marker_b>[^"]+)/plugin\.json not found from '
    r"\{current\.resolve\(\)\}\"\n"
    r"    \)",
    re.MULTILINE,
)

#: The module-scope call that pays the resolution cost at import time. The
#: match unit is the definition plus this one call: a definition whose call
#: moved, or a call whose definition changed shape, is a shape the rule does
#: not describe.
PACKAGE_ROOT_CALL = re.compile(r"^PACKAGE_ROOT = _find_package_root\(\)$", re.MULTILINE)

#: The portable emission of the `_find_package_root` definition: the upstream
#: block with both marker references re-anchored. Re-emitted whole so the
#: rewrite is deterministic from the matched shape alone, and built from the
#: same `PORTABLE_PACKAGE_ROOT_MARKER` constant the guard compares, so a
#: rename of the portable marker cannot silently decouple the output from the
#: precondition.
PORTABLE_FINDER_EMISSION = (
    "def _find_package_root(start: Path | None = None) -> Path:\n"
    "    current = start or Path(__file__)\n"
    "    for parent in current.resolve().parents:\n"
    f'        if (parent / "{PORTABLE_PACKAGE_ROOT_MARKER}" / "plugin.json").is_file():\n'
    "            return parent\n"
    "    raise RuntimeError(\n"
    f'        f"package root containing {PORTABLE_PACKAGE_ROOT_MARKER}/plugin.json not found from '
    '{current.resolve()}"\n'
    "    )"
)

#: The portable emission of the `.is_file()` assertion site, built from the
#: same marker constant for the same reason.
PORTABLE_ISFILE_EMISSION = (
    f'    assert (root / "{PORTABLE_PACKAGE_ROOT_MARKER}" / "plugin.json").is_file()'
)

#: The portable emission of the `pytest.raises` match site, built from the
#: same marker constant for the same reason. The marker is dot-escaped because
#: the site pins a raw regex string.
#: The portable marker with each dot backslash-escaped, as the raises site's
#: raw regex string requires. Computed outside the f-string so the module
#: parses on interpreters below 3.12 (which forbid backslashes inside f-string
#: expressions).
ESCAPED_PORTABLE_MARKER = PORTABLE_PACKAGE_ROOT_MARKER.replace(".", "\\.")

#: The portable emission of the `pytest.raises` match site, built from the
#: same marker constant for the same reason. The marker is dot-escaped because
#: the site pins a raw regex string.
PORTABLE_RAISES_EMISSION = (
    '        RuntimeError, match=r"package root containing '
    f'{ESCAPED_PORTABLE_MARKER}/plugin\\.json not found"'
)

#: The assertion site a carried test uses to prove the marker resolves: the
#: `.is_file()` check against the package-root marker. Captured by name so the
#: rewrite is deliberate and an unknown marker is refused rather than passed
#: through.
MARKER_ISFILE_ASSERTION = re.compile(
    r'^    assert \(root / "(?P<marker>[^"]+)" / "plugin\.json"\)\.is_file\(\)$',
    re.MULTILINE,
)

#: The `pytest.raises` site that pins the failure message of the finder. The
#: marker appears dot-escaped inside a raw regex string; the capture is opened
#: to any non-slash text so an unknown marker reaches the anchor-validation
#: loop and is refused by name, matching the `.is_file()` site, instead of
#: falling out of the match and surfacing as a misleading site count.
MARKER_RAISES_MATCH = re.compile(
    r'^        RuntimeError, match=r"package root containing '
    r'(?P<marker>[^/]+)/plugin\\\.json not found"$',
    re.MULTILINE,
)

#: The site classes the per-file rows declare, in a fixed order so the count
#: refusal names them deterministically (a set's iteration order is not).
SITE_CLASSES = ("finder", "call", "is_file", "raises")

#: The per-file site counts version 2 declares, keyed by package name and then
#: package-relative path. The rule stops being single-shape by recorded
#: decision (KTD16); this table replaces that guarantee: every file the rule
#: is selected for declares exactly how many sites of each class it carries,
#: and any count mismatch fails loudly. A second package that selects the rule
#: extends the table with its own slice rather than editing mission-control's.
#: The walk line and the error text inside a finder definition remain
#: internals of that one definition, not extra site classes.
PACKAGE_ROOT_MARKER_SITE_COUNTS: dict[str, dict[str, dict[str, int]]] = {
    "mission-control": {
        "scripts/sync_template_docs.py": {
            "finder": 1,
            "call": 1,
            "is_file": 0,
            "raises": 0,
        },
        "tests/test_issue_contract_parity.py": {
            "finder": 1,
            "call": 1,
            "is_file": 1,
            "raises": 1,
        },
        "tests/test_template_sync.py": {
            "finder": 0,
            "call": 0,
            "is_file": 1,
            "raises": 1,
        },
    }
}

PACKAGE_ROOT_MARKER_TRANSFORM_RULE = (
    "Re-anchor the package-root marker on the portable layout's own marker. Version 2 extends "
    "version 1 to the two carried tests that assert on the marker, and declares per-file site "
    "counts rather than one universal shape: scripts/sync_template_docs.py carries one "
    "`_find_package_root` definition and one module-scope `PACKAGE_ROOT = "
    "_find_package_root()` call; tests/test_issue_contract_parity.py carries one definition, "
    'one call, one `assert (root / ".claude-plugin" / "plugin.json").is_file()` site, and one '
    "pytest.raises error-text match; tests/test_template_sync.py carries only the assertion "
    "and the error-text match, because its subject is the already-transformed module. Every "
    "site is rewritten deliberately from .claude-plugin/plugin.json onto "
    "com.infiquetra.claude/plugin.json, the client extension manifest the "
    "relocate-claude-manifest rule produces, because the portable package has no "
    "`.claude-plugin/` directory at all; the module-scope call is preserved verbatim. Any "
    "site count mismatch -- more or fewer sites than declared -- fails the synchronization "
    "naming the file, the site class, and the counts, never a partial application; a path "
    "outside the declared table fails too. A file whose sites already all carry the portable "
    "marker comes back byte-identical, which is what a second application returns; a file "
    "mixing upstream and portable markers is refused as half-transformed."
)


def package_root_marker_transform(payload: bytes, target_path: str) -> bytes:
    """Transform `resolve-package-root-marker`, version 2.

    The rule: re-anchor every package-root marker site a file carries from
    `.claude-plugin/plugin.json` onto `com.infiquetra.claude/plugin.json`.
    Version 2 covers, per file, the `_find_package_root` definition, its
    module-scope call, and the assertion sites — the `.is_file()` marker
    assertion and the `pytest.raises` error-text match — in exactly the
    counts `PACKAGE_ROOT_MARKER_SITE_COUNTS` declares. A file whose sites all
    already carry the portable marker is returned unchanged, which makes the
    transform idempotent: applied to its own output it is a no-op.

    Mission-control's `scripts/sync_template_docs.py` and the two carried
    tests `test_issue_contract_parity.py` and `test_template_sync.py` carry
    these shapes at the 2.15.2 pin: upstream replaced fixed `parents[3]`
    depth with a marker walk, and the marker it chose — `.claude-plugin/` —
    is precisely the directory `relocate-claude-manifest` moves. The rule is
    the custody decision KTD14 and KTD16 record: the portable copies anchor
    on — and assert on — the marker the portable layout actually carries,
    deterministically and reproducibly from the source bytes alone, never a
    hand-edited byte copy.
    """
    body = _decode_utf8(payload, target_path)

    # The table is keyed by package and path; `apply` receives only the path,
    # so the row is found by searching every package slice and requiring
    # exactly one match. A same-named path in a second package's slice would
    # make the lookup ambiguous — that is a table error, refused here.
    row_matches = [
        counts
        for slice_rows in PACKAGE_ROOT_MARKER_SITE_COUNTS.values()
        for path, counts in slice_rows.items()
        if path == target_path
    ]
    if len(row_matches) != 1:
        raise SyncError(
            f"{target_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} declares no unique "
            f"site-count row for this path (found {len(row_matches)} rows across the "
            "per-package slices); the files this rule describes are named in the rule's "
            "table, and a path outside it is a synchronization stop, never a guessed "
            "rewrite"
        )
    counts = row_matches[0]
    expected_classes = set(SITE_CLASSES)
    if set(counts) != expected_classes:
        raise SyncError(
            f"{target_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} declares an incomplete "
            f"site-count row ({sorted(counts)}); every row states all four site classes"
        )
    if counts["call"] != counts["finder"]:
        raise SyncError(
            f"{target_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} declares "
            f"{counts['call']} module-scope call(s) for {counts['finder']} finder "
            "definition(s); the shape puts exactly one call beside each definition, so a "
            "row whose call count does not equal its finder count leaves the "
            "definition-before-call check unable to pair them"
        )

    finders = list(PACKAGE_ROOT_FINDER_BLOCK.finditer(body))
    calls = list(PACKAGE_ROOT_CALL.finditer(body))
    is_file_sites = list(MARKER_ISFILE_ASSERTION.finditer(body))
    raises_sites = list(MARKER_RAISES_MATCH.finditer(body))
    found = {
        "finder": len(finders),
        "call": len(calls),
        "is_file": len(is_file_sites),
        "raises": len(raises_sites),
    }
    for site_class in SITE_CLASSES:
        if found[site_class] != counts[site_class]:
            raise SyncError(
                f"{target_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} declares exactly "
                f"{counts[site_class]} {site_class} site(s) in this file, found "
                f"{found[site_class]}; a count mismatch is a synchronization stop, never a "
                "partial application"
            )

    anchors: list[str] = []
    for finder in finders:
        marker_a = finder.group("marker_a")
        marker_b = finder.group("marker_b")
        if marker_a != marker_b:
            raise SyncError(
                f"{target_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} found a "
                f"_find_package_root definition whose two marker sites disagree "
                f"({marker_a!r} vs {marker_b!r}); the shape this rule rewrites names the same "
                "marker in both sites"
            )
        anchors.append(marker_a)
    for index, (finder, call) in enumerate(zip(finders, calls)):
        if not finder.end() <= call.start():
            raise SyncError(
                f"{target_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} matched its "
                "module-scope call before a _find_package_root definition; the shape puts "
                "the definition first, so this file carries a shape the rule does not describe"
            )
        if index + 1 < len(finders) and finders[index + 1].start() < call.start():
            raise SyncError(
                f"{target_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} found a second "
                "_find_package_root definition starting before the first definition's "
                "module-scope call; the shape puts exactly one call beside each definition, "
                "so this file carries a shape the rule does not describe"
            )
    for site in is_file_sites:
        anchors.append(site.group("marker"))
    for site in raises_sites:
        # The raises site pins a raw regex string, so its marker capture is
        # dot-escaped; unescape before classification.
        anchors.append(site.group("marker").replace("\\", ""))

    for anchor in anchors:
        if anchor not in (UPSTREAM_PACKAGE_ROOT_MARKER, PORTABLE_PACKAGE_ROOT_MARKER):
            raise SyncError(
                f"{target_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} found a marker "
                f"site anchored on {anchor!r}, which this version does not describe; the "
                f"upstream marker it rewrites is {UPSTREAM_PACKAGE_ROOT_MARKER} and the "
                f"portable marker it accepts is {PORTABLE_PACKAGE_ROOT_MARKER}"
            )
    if all(anchor == PORTABLE_PACKAGE_ROOT_MARKER for anchor in anchors):
        if UPSTREAM_PACKAGE_ROOT_MARKER in body:
            raise SyncError(
                f"{target_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} found a file "
                "whose declared sites read portable but which still carries the upstream "
                f"marker {UPSTREAM_PACKAGE_ROOT_MARKER!r} outside the declared site shapes; "
                "a half-transformed file is a synchronization stop, never a no-op"
            )
        # Already portable: a second application lands here too, which is the
        # idempotence guarantee stated by the rule.
        return payload
    if not all(anchor == UPSTREAM_PACKAGE_ROOT_MARKER for anchor in anchors):
        raise SyncError(
            f"{target_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} found a file whose "
            "marker sites mix the upstream and portable markers; a half-transformed file is a "
            "shape this version does not describe"
        )

    # Every site carries the upstream marker: rewrite each deliberately, from
    # the end of the body backwards so earlier offsets stay valid.
    replacements: list[tuple[int, int, str]] = []
    for finder in finders:
        replacements.append((finder.start(), finder.end(), PORTABLE_FINDER_EMISSION))
    for site in is_file_sites:
        replacements.append(
            (site.start(), site.end(), PORTABLE_ISFILE_EMISSION)
        )
    for site in raises_sites:
        replacements.append(
            (site.start(), site.end(), PORTABLE_RAISES_EMISSION)
        )
    rewritten = body
    for start, end, replacement in sorted(replacements, reverse=True):
        rewritten = rewritten[:start] + replacement + rewritten[end:]
    if UPSTREAM_PACKAGE_ROOT_MARKER in rewritten:
        raise SyncError(
            f"{target_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} rewrote the declared "
            f"sites but the upstream marker {UPSTREAM_PACKAGE_ROOT_MARKER!r} still appears "
            f"{rewritten.count(UPSTREAM_PACKAGE_ROOT_MARKER)} time(s); a marker occurrence "
            "outside the declared site shapes is a synchronization stop, never a "
            "half-transformed output"
        )
    return rewritten.encode("utf-8")


# --- vendor skill transforms --------------------------------------------------
#
# The four rules below prepare a third-party skill document for this
# repository's gate. Unlike the rules above they read the port descriptor --
# the audited version pins, the explicit-only skill list, the upstream
# repository named in a trim footer -- so each is registered `contextual` and
# dispatched through `TransformRule.run`, which hands it the descriptor and the
# upstream path beside the two arguments every rule takes.


def _require_rule_context(
    rule_name: str, target_path: str, config: PortConfig | None
) -> PortConfig:
    """The descriptor a contextual rule was dispatched with, or a refusal.

    A contextual rule called with the two bare arguments has no descriptor to
    read. Guessing one would write an unpinned or unattributed skill and record
    it as transformed, so the call is refused instead.
    """
    if config is None or config.source is None:
        raise SyncError(
            f"{target_path}: rule {rule_name} reads the port descriptor, so it is dispatched "
            "through TransformRule.run with the descriptor of a derived package; called "
            "without one it has no pins, skill list, or upstream repository to read"
        )
    return config


_NPM_NAME = port_config.NPM_PACKAGE_NAME_PATTERN

#: The start of a package-runner invocation this rule pins: `npx`, `npx -y`,
#: `npx --yes`, `pnpx`, and a global `npm install`. The lookbehind keeps `npx`
#: from matching inside `pnpx` and `npm` inside `pnpm`. A flag between the
#: runner and the package (`npx --no-install playwright`) is not part of the
#: shape, which is what leaves a local probe untouched.
_INVOCATION_LEAD = (
    r"(?<![A-Za-z0-9_./@-])"
    r"(?:npx(?:[ \t]+(?:-y|--yes))?|pnpx|npm[ \t]+(?:install|i)[ \t]+(?:-g|--global))"
    r"[ \t]+"
)

#: The `latest` tag as a complete tag. A registry tag may continue with a
#: letter, digit, `_`, `-`, or a `.` that one of those follows, so
#: `example@latest.beta` and `example@latest-rc` name other tags and are not
#: `@latest`; rewriting their first six characters would emit a spec such as
#: `example@1.2.3.beta` that nobody audited. A `.` that ends a sentence
#: (`npx example@latest.`) is punctuation and does not continue the tag.
_LATEST_TAG = r"@latest(?![A-Za-z0-9_-])(?!\.[A-Za-z0-9_-])"

LATEST_INVOCATION = re.compile(
    rf"(?P<lead>{_INVOCATION_LEAD})(?P<package>{_NPM_NAME}){_LATEST_TAG}"
)

#: Any word that launches or installs an npm package, and any `<package>@latest`
#: token. Together on one line after the rewrite they mean an `@latest` spec in
#: a shape `LATEST_INVOCATION` does not describe, which is refused rather than
#: shipped unpinned under a manifest entry that says the file was pinned.
PACKAGE_RUNNER = re.compile(
    r"(?<![A-Za-z0-9_./@-])(?:npx|pnpx|npm|pnpm|yarn|bunx|bun)(?![A-Za-z0-9_-])"
)
LATEST_SPEC = re.compile(rf"(?<![A-Za-z0-9_.~/@-])(?P<package>{_NPM_NAME}){_LATEST_TAG}")

PIN_NPX_TRANSFORM_RULE = (
    "Rewrite @latest npm package specs to the exact versions the port descriptor audits. "
    "Version 1 matches `npx <pkg>@latest`, `npx -y <pkg>@latest`, `npx --yes <pkg>@latest`, "
    "`pnpx <pkg>@latest`, and `npm install -g <pkg>@latest` (also `npm i` and `--global`), "
    "and replaces the `latest` tag with the version source.semver_pins states for that "
    "package, changing no other byte. `latest` is matched as a whole tag: a spec that goes "
    "on to name another registry tag, such as `<pkg>@latest.beta` or `<pkg>@latest-rc`, is "
    "not @latest and is left alone, while a full stop that ends a sentence after @latest is "
    "punctuation. An invocation with no @latest tag, such as the local "
    "probe `npx --no-install playwright --version`, is left alone. The rule fails closed in "
    "three cases: a matched @latest package has no entry in source.semver_pins; the file "
    "carries neither an @latest invocation nor an invocation already at its pinned version, "
    "so the rule was selected for a file it does nothing to; or, after the rewrite, a line "
    "still holds an @latest package spec beside a package runner (npx, pnpx, npm, pnpm, "
    "yarn, bunx, bun) in a shape this version does not describe. A file whose invocations "
    "are already pinned comes back byte-identical, which is what a second application "
    "returns."
)


#: The opening or closing line of a fenced code block.
CODE_FENCE = re.compile(r"^ {0,3}(?P<marker>`{3,}|~{3,})(?P<rest>.*)$")

#: An inline code span on one line: a run of backticks, the code, and a closing
#: run of the same length.
INLINE_CODE_SPAN = re.compile(r"(?<!`)(?P<ticks>`+)(?!`)(?P<code>.+?)(?<!`)(?P=ticks)(?!`)")

#: The prompt a documented shell command is often written after.
SHELL_PROMPT = re.compile(r"^\$[ \t]+")

#: Sentence punctuation attached to the last word of a command written in
#: running text. A `.` standing alone (`init .`) is an argument and stays.
ATTACHED_TRAILING_PUNCTUATION = re.compile(r"(?<=\S)[.,;:!?]+$")

#: What a command in running text may be wrapped in: emphasis markers, quotes,
#: and brackets directly before it. The same characters mirrored after it are
#: the wrapper's close, not part of the command.
OPENING_WRAPPER = re.compile(r"[*_\"'(\[]+$")
_WRAPPER_CLOSERS = str.maketrans("([", ")]")


def _fenced_lines(texts: list[str]) -> list[bool]:
    """For each line, whether it is content inside a fenced code block.

    The fence lines themselves are not content. A fence closes on a line of the
    same marker character at least as long as the one that opened it, with
    nothing after it.
    """
    inside: list[bool] = []
    fence: tuple[str, int] | None = None
    for text in texts:
        match = CODE_FENCE.match(text)
        if fence is None:
            inside.append(False)
            if match is not None:
                fence = (match.group("marker")[0], len(match.group("marker")))
        elif (
            match is not None
            and match.group("marker")[0] == fence[0]
            and len(match.group("marker")) >= fence[1]
            and not match.group("rest").strip()
        ):
            inside.append(False)
            fence = None
        else:
            inside.append(True)
    return inside


def _complete_command(
    texts: list[str], fenced: list[bool], index: int, match: re.Match[str]
) -> str:
    """The whole command the pinned invocation `match` on line `index` belongs to.

    The invocation alone is not the command: `npx -y example@1.2.3 install
    browser` cut back to `npx -y example@1.2.3` runs something else, and two
    different commands of one package would collapse into one. How much of the
    line is command depends on how the document marks it:

    - inside a fenced code block, the whole line, joined with the lines a
      trailing backslash continues it from and onto, without a `$ ` prompt;
    - inside an inline code span, the whole span;
    - in running text, from the invocation to the end of the line or the next
      backtick, without the sentence punctuation attached to its last word or
      the emphasis, quote, or bracket that wraps it.
    """
    if fenced[index]:
        first = index
        while first > 0 and fenced[first - 1] and texts[first - 1].rstrip().endswith("\\"):
            first -= 1
        parts: list[str] = []
        cursor = first
        while True:
            piece = texts[cursor].strip()
            continued = (
                piece.endswith("\\") and cursor + 1 < len(texts) and fenced[cursor + 1]
            )
            parts.append(piece[:-1].rstrip() if continued else piece)
            if not continued:
                break
            cursor += 1
        return SHELL_PROMPT.sub("", " ".join(part for part in parts if part))
    text = texts[index]
    for span in INLINE_CODE_SPAN.finditer(text):
        if span.start("code") <= match.start() and match.end() <= span.end("code"):
            return span.group("code").strip()
    command = " ".join(text[match.start() :].split("`", 1)[0].split())
    command = ATTACHED_TRAILING_PUNCTUATION.sub("", command)
    wrapper = OPENING_WRAPPER.search(text[: match.start()])
    if wrapper is not None:
        closing = wrapper.group(0)[::-1].translate(_WRAPPER_CLOSERS)
        if command.endswith(closing):
            command = command[: -len(closing)].rstrip()
            command = ATTACHED_TRAILING_PUNCTUATION.sub("", command)
    return command


def _pinned_commands(lines: list[str], pins: dict[str, str]) -> list[tuple[int, str]]:
    """Every command already at its audited pin, as (line index, command), in order.

    The invocation is matched literally per pin rather than with a general
    version pattern, so the answer is exactly "the text this rule would have
    written" whatever shape the pinned version has. Each match is widened to
    the complete command by `_complete_command`.
    """
    texts = [line.rstrip("\r\n") for line in lines]
    fenced = _fenced_lines(texts)
    patterns = [
        re.compile(
            rf"{_INVOCATION_LEAD}{re.escape(package)}@{re.escape(version)}"
            r"(?![0-9A-Za-z+_-])(?!\.[0-9A-Za-z])"
        )
        for package, version in pins.items()
    ]
    found: list[tuple[int, str]] = []
    for index, text in enumerate(texts):
        matches = [match for pattern in patterns for match in pattern.finditer(text)]
        for match in sorted(matches, key=lambda item: item.start()):
            entry = (index, _complete_command(texts, fenced, index, match))
            if entry not in found:
                found.append(entry)
    return found


def _inline_code(text: str) -> str:
    """`text` as a Markdown code span, delimited so its own backticks stay literal."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    ticks = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def _pin_package_versions(
    body: str,
    target_path: str,
    pins: dict[str, str],
    *,
    rule_name: str,
    require_match: bool,
) -> str:
    """Rewrite every described @latest invocation in `body` to its pin."""
    latest = list(LATEST_INVOCATION.finditer(body))
    unpinned = sorted({match.group("package") for match in latest} - set(pins))
    if unpinned:
        raise SyncError(
            f"{target_path}: rule {rule_name} found @latest invocation(s) of "
            f"{', '.join(unpinned)}, which source.semver_pins does not pin; an unaudited "
            "package is a synchronization stop, never left at @latest"
        )
    if require_match and not latest and not _pinned_commands(body.splitlines(), pins):
        raise SyncError(
            f"{target_path}: rule {rule_name} found no @latest invocation to pin and none "
            "already at its pinned version; a rule selected for a file it does nothing to is "
            "a synchronization stop, because the upstream command it was chosen for has moved "
            "or changed shape"
        )
    rewritten = LATEST_INVOCATION.sub(
        lambda match: f"{match.group('lead')}{match.group('package')}"
        f"@{pins[match.group('package')]}",
        body,
    )
    for number, line in enumerate(rewritten.splitlines(), start=1):
        leftover = LATEST_SPEC.search(line)
        if leftover is not None and PACKAGE_RUNNER.search(line) is not None:
            raise SyncError(
                f"{target_path}: rule {rule_name} left {leftover.group(0)} on line {number} "
                "beside a package runner, in a shape this version does not describe; an "
                "@latest spec the rule cannot pin is a synchronization stop, never shipped "
                "under an entry that says the file was pinned"
            )
    return rewritten


def pin_npx_package_version(
    payload: bytes,
    target_path: str,
    *,
    config: PortConfig | None = None,
    source_path: str | None = None,
) -> bytes:
    """Transform `pin-npx-package-version`, version 1.

    The rule: replace the `latest` tag of every `npx`, `pnpx`, and global
    `npm install` package spec with the exact version the descriptor's
    `source.semver_pins` states for that package.

    An upstream skill that tells an agent to run `npx -y <pkg>@latest` hands
    whatever the registry serves that day a shell on the operator's machine.
    The pin is audited once, in the descriptor, and this rule is what makes
    the portable copy say the audited version instead.
    """
    config = _require_rule_context(PIN_NPX_TRANSFORM_NAME, target_path, config)
    pins = config.source.semver_pins
    if not pins:
        raise SyncError(
            f"{target_path}: rule {PIN_NPX_TRANSFORM_NAME} was selected, but the port "
            "descriptor states no source.semver_pins to pin against"
        )
    body = _decode_utf8(payload, target_path)
    rewritten = _pin_package_versions(
        body, target_path, pins, rule_name=PIN_NPX_TRANSFORM_NAME, require_match=True
    )
    return payload if rewritten == body else rewritten.encode("utf-8")


#: The frontmatter key Claude reads to keep a skill out of implicit selection.
FRONTMATTER_NAME_KEY = "name"
FRONTMATTER_EXPLICIT_ONLY_KEY = "disable-model-invocation"
FRONTMATTER_EXPLICIT_ONLY_LINE = f"{FRONTMATTER_EXPLICIT_ONLY_KEY}: true"

#: The indentation a `metadata` mapping this rule creates gives its children.
FRONTMATTER_METADATA_INDENT = "  "

#: Top-level keys a third-party skill may state that this rule moves under
#: `metadata` *and renames*, because the plain name means something here.
#: `allowed-tools` at top level grants the skill tools, and a derived skill must
#: not grant itself any. `metadata.compatibility` is this catalog's Python floor
#: (`tests/test_python_floor.py`), while upstream uses `compatibility` for the
#: agent clients a skill supports. The upstream value is kept, under a name
#: nothing reads.
FRONTMATTER_UPSTREAM_PREFIX = "upstream-"
FRONTMATTER_RENAMED_WHEN_FOLDED = ("allowed-tools", "compatibility")

#: The directory names this rule will write into a `name:` line unquoted.
SKILL_DIRECTORY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

AGENT_SKILL_FRONTMATTER_TRANSFORM_RULE = (
    "Normalize a third-party skill's YAML frontmatter to the fields this repository's gate "
    "permits. Version 2 reads the frontmatter line by line -- the tooling is standard library "
    "only and ships no YAML parser -- and does three things. It moves every top-level key "
    "that is not name, description, license, metadata, or disable-model-invocation under "
    "metadata, re-indenting the key and every line of its value; a metadata mapping the "
    "file already carries receives the moved keys after its own entries, and a file with "
    "none gains one where the first moved key stood. Two moved keys are also renamed: "
    "allowed-tools becomes upstream-allowed-tools, so that no derived skill grants itself "
    "tools, and compatibility becomes upstream-compatibility, so that an upstream list of "
    "supported clients is never read as this catalog's metadata.compatibility. When the "
    "portable path is skills/<directory>/SKILL.md it sets name to <directory>. When that "
    "directory is listed in installation.explicit_only_skills it sets "
    "disable-model-invocation to true. The body below the frontmatter is never touched, and "
    "a file that already conforms comes back byte-identical, which is what a second "
    "application returns. Refused rather than guessed: an unterminated frontmatter, a "
    "top-level line that is not a key, a comment, or a blank, a key stated twice, a moved "
    "key that an existing metadata entry or another moved key already names, an existing "
    "metadata key written with an inline value, and mixed line endings inside the "
    "frontmatter. A skill that "
    "upstream marks disable-model-invocation: true but the descriptor does not list is left "
    "as it is, so the repository gate reports the disagreement instead of this rule quietly "
    "making an explicit-only skill implicit."
)


class _FrontmatterBlock:
    """One top-level frontmatter key with every line that belongs to its value."""

    __slots__ = ("key", "lines")

    def __init__(self, key: str, lines: list[str]) -> None:
        self.key = key
        self.lines = lines

    def trailing_blank_lines(self) -> list[str]:
        """Remove and return the blank lines that end this block."""
        trailing: list[str] = []
        while len(self.lines) > 1 and not self.lines[-1].strip():
            trailing.insert(0, self.lines.pop())
        return trailing

    def replace_value(self, header: str) -> None:
        """Restate the key as `header`, dropping every continuation of the old value."""
        kept = [line for line in self.lines[1:] if not line.strip() or line.startswith("#")]
        self.lines = [header, *kept]


def _frontmatter_value(header: str) -> str:
    """The raw value on a key's own line, as `check_repo.read_frontmatter` reads it."""
    match = check_repo.FRONTMATTER_KEY.match(header)
    assert match is not None
    return (match.group(2) or "").strip()


def _unquoted(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _skill_directory(target_path: str) -> str | None:
    """The `<directory>` of a `skills/<directory>/SKILL.md` portable path, else None."""
    parts = target_path.split("/")
    if len(parts) == 3 and parts[0] == "skills" and parts[2] == check_repo.SKILL_DOCUMENT_NAME:
        return parts[1]
    return None


def _fold_into_metadata(
    blocks: list[_FrontmatterBlock], target_path: str, rule_name: str
) -> list[_FrontmatterBlock]:
    """Move every block the gate does not permit at top level under `metadata`.

    A block named in `FRONTMATTER_RENAMED_WHEN_FOLDED` is moved as well, and its
    key gains the `upstream-` prefix on the way.
    """
    permitted = set(check_repo.SKILL_FRONTMATTER_FIELDS) - set(FRONTMATTER_RENAMED_WHEN_FOLDED)
    extra = [block for block in blocks if block.key not in permitted]
    if not extra:
        return blocks
    for block in extra:
        if block.key in FRONTMATTER_RENAMED_WHEN_FOLDED:
            renamed = f"{FRONTMATTER_UPSTREAM_PREFIX}{block.key}"
            # A top-level key starts its line, so the rest of the line is its value.
            block.lines[0] = f"{renamed}{block.lines[0][len(block.key) :]}"
            block.key = renamed
    moved = [block.key for block in extra]
    repeated = sorted({key for key in moved if moved.count(key) > 1})
    if repeated:
        raise SyncError(
            f"{target_path}: rule {rule_name} would move two top-level keys under "
            f"{FRONTMATTER_METADATA_KEY} as {', '.join(repeated)}; one of the two values "
            "would be lost, so the file is refused"
        )
    metadata = next((block for block in blocks if block.key == FRONTMATTER_METADATA_KEY), None)
    indent = FRONTMATTER_METADATA_INDENT
    trailing: list[str] = []
    if metadata is not None:
        inline = _frontmatter_value(metadata.lines[0])
        if inline and not inline.startswith("#"):
            raise SyncError(
                f"{target_path}: rule {rule_name} cannot move a key under a "
                f"{FRONTMATTER_METADATA_KEY} key written with an inline value ({inline!r}); "
                "folding into a flow mapping is a shape this version does not describe"
            )
        # A comment is not an entry at any indentation: an indented one says
        # nothing about where the mapping's keys stand, and reading the
        # indentation off it would write the moved keys at a depth the
        # existing entries do not share, which is not valid YAML.
        children = [
            line
            for line in metadata.lines[1:]
            if line.strip() and not line.lstrip().startswith("#")
        ]
        if children:
            first = children[0]
            indent = first[: len(first) - len(first.lstrip(" "))]
            if not indent or first[len(indent) :].startswith("\t"):
                raise SyncError(
                    f"{target_path}: rule {rule_name} cannot read the indentation of the "
                    f"existing {FRONTMATTER_METADATA_KEY} mapping"
                )
        existing = set()
        for line in children:
            if line.startswith(indent) and not line[len(indent) :].startswith(" "):
                match = check_repo.FRONTMATTER_KEY.match(line[len(indent) :])
                if match is not None:
                    existing.add(match.group(1))
        clashes = sorted(existing & {block.key for block in extra})
        if clashes:
            raise SyncError(
                f"{target_path}: rule {rule_name} would move top-level key(s) "
                f"{', '.join(clashes)} under {FRONTMATTER_METADATA_KEY}, which already has "
                "an entry of the same name; one of the two values would be lost, so the "
                "file is refused"
            )
        trailing = metadata.trailing_blank_lines()
    folded = [
        f"{indent}{line}" if line.strip() else line for block in extra for line in block.lines
    ]
    result: list[_FrontmatterBlock] = []
    for block in blocks:
        if block is metadata:
            metadata.lines = [*metadata.lines, *folded, *trailing]
            result.append(metadata)
        elif block is extra[0] and metadata is None:
            result.append(
                _FrontmatterBlock(
                    FRONTMATTER_METADATA_KEY, [f"{FRONTMATTER_METADATA_KEY}:", *folded]
                )
            )
        elif block not in extra:
            result.append(block)
    return result


def _normalize_agent_skill_frontmatter(
    body: str, target_path: str, explicit_only: tuple[str, ...], *, rule_name: str
) -> str:
    """Return `body` with its frontmatter normalized, or `body` itself if it conforms."""
    lines = body.split("\n")
    if not lines or lines[0].strip() != FRONTMATTER_DELIMITER_LINE:
        raise SyncError(
            f"{target_path}: rule {rule_name} expected a YAML frontmatter block opening with "
            "--- on the first line"
        )
    closing = next(
        (
            index
            for index in range(1, len(lines))
            if lines[index].rstrip() == FRONTMATTER_DELIMITER_LINE
        ),
        None,
    )
    if closing is None:
        raise SyncError(
            f"{target_path}: rule {rule_name} found no closing --- for the frontmatter block"
        )

    # A file with CRLF line endings keeps them. The carriage return is taken off
    # every frontmatter line for parsing and put back on every line emitted, so
    # the rule never writes a block with two kinds of line ending in it.
    carriage_returns = [line.endswith("\r") for line in lines[: closing + 1]]
    crlf = all(carriage_returns)
    if not crlf and any(carriage_returns):
        raise SyncError(
            f"{target_path}: rule {rule_name} found mixed line endings inside the "
            "frontmatter block, a shape this version does not describe"
        )
    original = [line[:-1] if crlf else line for line in lines[1:closing]]

    preamble: list[str] = []
    blocks: list[_FrontmatterBlock] = []
    for number, line in enumerate(original, start=2):
        blank_or_comment = not line.strip() or line.startswith("#")
        if blank_or_comment or (line[0] in " \t" and blocks):
            (blocks[-1].lines if blocks else preamble).append(line)
            continue
        match = check_repo.FRONTMATTER_KEY.match(line)
        if match is None:
            raise SyncError(
                f"{target_path}: rule {rule_name} cannot read frontmatter line {number} "
                f"({line!r}) as a top-level key, a comment, or a continuation of the key "
                "above it"
            )
        blocks.append(_FrontmatterBlock(match.group(1), [line]))
    keys = [block.key for block in blocks]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise SyncError(
            f"{target_path}: rule {rule_name} found top-level frontmatter key(s) stated more "
            f"than once: {', '.join(repeated)}"
        )

    blocks = _fold_into_metadata(blocks, target_path, rule_name)

    directory = _skill_directory(target_path)
    if directory is not None:
        if SKILL_DIRECTORY_NAME.fullmatch(directory) is None:
            raise SyncError(
                f"{target_path}: rule {rule_name} will not write the skill directory name "
                f"{directory!r} into a frontmatter name line unquoted"
            )
        name = next((block for block in blocks if block.key == FRONTMATTER_NAME_KEY), None)
        name_line = f"{FRONTMATTER_NAME_KEY}: {directory}"
        if name is None:
            blocks.insert(0, _FrontmatterBlock(FRONTMATTER_NAME_KEY, [name_line]))
        elif _unquoted(_frontmatter_value(name.lines[0])) != directory:
            name.replace_value(name_line)

        if directory in explicit_only:
            switch = next(
                (block for block in blocks if block.key == FRONTMATTER_EXPLICIT_ONLY_KEY), None
            )
            if switch is None:
                trailing = blocks[-1].trailing_blank_lines()
                blocks.append(
                    _FrontmatterBlock(
                        FRONTMATTER_EXPLICIT_ONLY_KEY, [FRONTMATTER_EXPLICIT_ONLY_LINE, *trailing]
                    )
                )
            elif re.split(r"\s+#", _frontmatter_value(switch.lines[0]), maxsplit=1)[0] != "true":
                switch.replace_value(FRONTMATTER_EXPLICIT_ONLY_LINE)

    normalized = [*preamble, *(line for block in blocks for line in block.lines)]
    if normalized == original:
        # Already conforming: a second application lands here too, which is the
        # idempotence guarantee stated by the rule.
        return body
    ending = "\r" if crlf else ""
    return "\n".join(
        [lines[0], *(f"{line}{ending}" for line in normalized), *lines[closing:]]
    )


def normalize_agent_skill_frontmatter(
    payload: bytes,
    target_path: str,
    *,
    config: PortConfig | None = None,
    source_path: str | None = None,
) -> bytes:
    """Transform `normalize-agent-skill-frontmatter`, version 2.

    The rule: fold every frontmatter key the repository gate does not permit at
    top level under `metadata`, set `name` to the portable skill directory, and
    set `disable-model-invocation: true` for a skill the descriptor lists as
    explicit-only.

    Version 2 also folds `allowed-tools` and `compatibility`, as
    `metadata.upstream-allowed-tools` and `metadata.upstream-compatibility`.
    Version 1 left `allowed-tools` at top level, where it grants tools, and
    folded `compatibility` under its own name, where it collides with this
    catalog's Python floor.

    `normalize-skill-frontmatter` version 1 folds one named key and refuses a
    file that already carries `metadata`. Third-party skills carry whatever
    keys their authors' client reads (`version`, `user-invocable`,
    `argument-hint`), often beside a `metadata` mapping of their own, and are
    frequently named for something other than the directory this catalog gives
    them. This rule covers that general shape instead of loosening the frozen
    one.
    """
    config = _require_rule_context(AGENT_SKILL_FRONTMATTER_TRANSFORM_NAME, target_path, config)
    body = _decode_utf8(payload, target_path)
    normalized = _normalize_agent_skill_frontmatter(
        body,
        target_path,
        config.explicit_only_skills,
        rule_name=AGENT_SKILL_FRONTMATTER_TRANSFORM_NAME,
    )
    return payload if normalized == body else normalized.encode("utf-8")


#: A document longer than `check_repo.MAX_SKILL_LINES` is cut so that no more
#: than this many of its own lines survive. The cut moves back to the last
#: second- or third-level heading at or before this line, provided one exists at
#: or after `TRIM_HEADING_SEARCH_START`, so a section is dropped whole rather
#: than severed; without one the cut is at this line exactly.
TRIM_KEEP_LINES = 380
TRIM_HEADING_SEARCH_START = 100

#: The most lines a trimmed document may have, footer included. Below the
#: budget on purpose: a trimmed document that sat exactly on the limit would
#: fail the gate the moment a later rule version added one line to the footer.
TRIM_MAX_OUTPUT_LINES = 395

TRIM_HEADING_PREFIXES = ("## ", "### ")

#: A `## ` line inside a fenced code block (`CODE_FENCE`) is a shell comment,
#: not a heading, so the cut never lands on one.

TRIM_SKILL_TRANSFORM_RULE = (
    f"Trim a skill document that exceeds the {check_repo.MAX_SKILL_LINES}-line skill budget. "
    f"Version 1 returns a document of {check_repo.MAX_SKILL_LINES} lines or fewer "
    "byte-identical. A longer one is cut at the last `## ` or `### ` heading that sits at or "
    f"before line {TRIM_KEEP_LINES}, at or after line {TRIM_HEADING_SEARCH_START}, and "
    "outside a fenced code block, dropping that heading and everything below it; with no "
    f"such heading the cut is after line {TRIM_KEEP_LINES}, and a code fence left open by it "
    "is closed. Trailing blank lines are removed and a footer is appended: a horizontal rule "
    "and a quoted note naming the upstream repository and the upstream path the full text "
    "lives at. When the removed part held an install command already pinned to its "
    "source.semver_pins version that the kept part does not repeat, the footer lists each "
    "such command once and whole, arguments included, so the audited command survives the "
    "trim: the full line of a fenced code block (joined across backslash continuations, "
    "without a `$ ` prompt), the full inline code span, or, in running text, from the "
    "invocation to the end of the line. Two commands of one package that differ in their "
    f"arguments are two entries. The result is at most "
    f"{TRIM_MAX_OUTPUT_LINES} lines or the synchronization stops, and because it is under "
    "the budget a second application returns it byte-identical."
)


def _trim_cut(lines: list[str], target_path: str, rule_name: str) -> tuple[int, str | None]:
    """Where to cut an over-long document: the line count to keep, and a fence to close.

    The second value is the closing fence line the cut needs when it falls
    inside a fenced code block, and `None` otherwise. A cut at a heading is
    never inside a fence, because a heading is only recognized outside one.
    """
    frontmatter_end = 0
    if lines[0].strip() == FRONTMATTER_DELIMITER_LINE:
        for index in range(1, len(lines)):
            if lines[index].rstrip() == FRONTMATTER_DELIMITER_LINE:
                frontmatter_end = index + 1
                break
    if frontmatter_end >= TRIM_KEEP_LINES:
        raise SyncError(
            f"{target_path}: rule {rule_name} found a frontmatter block that runs to line "
            f"{frontmatter_end}, past the {TRIM_KEEP_LINES} lines a trim keeps; a cut inside "
            "frontmatter is a shape this version does not describe"
        )
    heading: int | None = None
    fence: tuple[str, int] | None = None
    for index in range(frontmatter_end, TRIM_KEEP_LINES):
        text = lines[index].rstrip("\r\n")
        match = CODE_FENCE.match(text)
        if fence is None:
            if match is not None:
                fence = (match.group("marker")[0], len(match.group("marker")))
            elif text.startswith(TRIM_HEADING_PREFIXES) and index + 1 >= TRIM_HEADING_SEARCH_START:
                heading = index
        elif (
            match is not None
            and match.group("marker")[0] == fence[0]
            and len(match.group("marker")) >= fence[1]
            and not match.group("rest").strip()
        ):
            fence = None
    if heading is not None:
        return heading, None
    return TRIM_KEEP_LINES, (fence[0] * fence[1] if fence is not None else None)


def _trim_skill_body(
    body: str,
    target_path: str,
    *,
    repository: str,
    upstream_path: str,
    pins: dict[str, str],
    rule_name: str,
) -> str:
    """Return `body` cut to the line budget, or `body` itself when it already fits."""
    lines = body.splitlines(keepends=True)
    if len(lines) <= check_repo.MAX_SKILL_LINES:
        # Within the budget: a second application lands here too, which is the
        # idempotence guarantee stated by the rule.
        return body
    newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
    keep, closing_fence = _trim_cut(lines, target_path, rule_name)
    kept = lines[:keep]
    while kept and not kept[-1].strip():
        kept.pop()
    if closing_fence is not None:
        kept.append(f"{closing_fence}{newline}")

    footer = [
        "",
        "---",
        "",
        f"> Trimmed deterministically to stay within the {check_repo.MAX_SKILL_LINES}-line "
        f"skill budget. Full upstream source: {repository} ({upstream_path}).",
    ]
    # Read from the whole document, so a line the cut removed is still known
    # to have stood inside a fence the kept part opened.
    pinned = _pinned_commands(lines, pins)
    retained = {command for index, command in pinned if index < keep}
    commands: list[str] = []
    for index, command in pinned:
        if index >= keep and command not in retained and command not in commands:
            commands.append(command)
    if commands:
        footer.extend([">", "> Pinned install commands from the trimmed section:", ">"])
        footer.extend(f"> - {_inline_code(command)}" for command in commands)

    trimmed = "".join(kept) + newline.join(footer) + newline
    count = len(trimmed.splitlines())
    if count > TRIM_MAX_OUTPUT_LINES:
        raise SyncError(
            f"{target_path}: rule {rule_name} produced {count} lines, more than the "
            f"{TRIM_MAX_OUTPUT_LINES} a trimmed skill may have; the footer has more pinned "
            "install commands to carry than this version leaves room for"
        )
    return trimmed


def trim_skill_to_line_budget(
    payload: bytes,
    target_path: str,
    *,
    config: PortConfig | None = None,
    source_path: str | None = None,
) -> bytes:
    """Transform `trim-skill-to-line-budget`, version 1.

    The rule: leave a skill document within `check_repo.MAX_SKILL_LINES` alone,
    and cut a longer one at a heading boundary with a footer saying where the
    full text lives.

    Several upstream skills are longer than this repository lets a skill be,
    because every line of a skill is context the agent pays for on each use.
    Hand-trimming one would make the portable copy a second writable source;
    raising the budget for third-party text would give borrowed prose more room
    than the catalog's own. The cut is a rule instead, so it is reproducible
    from the pinned bytes and recorded with both digests.
    """
    config = _require_rule_context(TRIM_SKILL_TRANSFORM_NAME, target_path, config)
    body = _decode_utf8(payload, target_path)
    trimmed = _trim_skill_body(
        body,
        target_path,
        repository=config.source.repository,
        upstream_path=config.source.upstream_path(source_path or target_path),
        pins=config.source.semver_pins,
        rule_name=TRIM_SKILL_TRANSFORM_NAME,
    )
    return payload if trimmed == body else trimmed.encode("utf-8")


VENDOR_SKILL_TRANSFORM_RULE = (
    "Prepare a third-party skill document for this repository in one pass. Version 2 "
    "applies, in this order: the frontmatter normalization of "
    f"{AGENT_SKILL_FRONTMATTER_TRANSFORM_NAME} version {AGENT_SKILL_FRONTMATTER_TRANSFORM_VERSION}; "
    f"then, only when the port descriptor states source.semver_pins, the @latest rewrite of "
    f"{PIN_NPX_TRANSFORM_NAME} version {PIN_NPX_TRANSFORM_VERSION}; then the line-budget "
    f"trim of {TRIM_SKILL_TRANSFORM_NAME} version {TRIM_SKILL_TRANSFORM_VERSION}. Pinning "
    "runs before trimming so that an install command the trim removes is already at its "
    "audited version when the trim footer records it. One difference from selecting the "
    "pinning rule on its own: here a file with no invocation to pin passes through that "
    "step unchanged instead of stopping the synchronization, because source.semver_pins is "
    "stated once for a whole package and not every skill in it carries an install command. "
    "An @latest package with no pin, and an @latest spec in a shape the pinning step does "
    "not describe, still stop it. A second application returns the output byte-identical."
)


def normalize_vendor_skill(
    payload: bytes,
    target_path: str,
    *,
    config: PortConfig | None = None,
    source_path: str | None = None,
) -> bytes:
    """Transform `normalize-vendor-skill`, version 2.

    The rule: frontmatter normalization, then version pinning when the
    descriptor states pins, then the line-budget trim.

    A descriptor names one rule per path, so a skill that needs two of the
    three steps -- a non-standard frontmatter key and a body over the budget is
    the common pair -- has no way to select both singly. The composite is the
    one rule a third-party `SKILL.md` normally selects; the three single rules
    stay registered for the file that needs exactly one.
    """
    config = _require_rule_context(VENDOR_SKILL_TRANSFORM_NAME, target_path, config)
    pins = config.source.semver_pins
    body = _decode_utf8(payload, target_path)
    output = _normalize_agent_skill_frontmatter(
        body, target_path, config.explicit_only_skills, rule_name=VENDOR_SKILL_TRANSFORM_NAME
    )
    if pins:
        output = _pin_package_versions(
            output,
            target_path,
            pins,
            rule_name=VENDOR_SKILL_TRANSFORM_NAME,
            require_match=False,
        )
    output = _trim_skill_body(
        output,
        target_path,
        repository=config.source.repository,
        upstream_path=config.source.upstream_path(source_path or target_path),
        pins=pins,
        rule_name=VENDOR_SKILL_TRANSFORM_NAME,
    )
    return payload if output == body else output.encode("utf-8")


RELOCATE_MANIFEST_RULE = TransformRule(
    MANIFEST_TRANSFORM_NAME,
    MANIFEST_TRANSFORM_VERSION,
    "Re-emit the Claude Code manifest under the client extension directory "
    "the Agent Plugins 1.0 specification's section 8.2 defines. Version 1 "
    "preserves the bytes and derives only the output path, because the "
    "source directory name .claude-plugin/ is a Claude Code loading "
    "convention with no meaning inside the extension directory, and the "
    "portable Agent Plugins manifest already occupies the package root the "
    "Claude manifest would otherwise claim.",
    relocate_claude_manifest,
)

BUNDLED_MODULE_RULE = TransformRule(
    BUNDLED_TRANSFORM_NAME,
    BUNDLED_TRANSFORM_VERSION,
    BUNDLED_TRANSFORM_RULE,
    bundled_module_transform,
)

SPLIT_BUNDLED_MODULE_RULE = TransformRule(
    SPLIT_BUNDLED_TRANSFORM_NAME,
    SPLIT_BUNDLED_TRANSFORM_VERSION,
    SPLIT_BUNDLED_TRANSFORM_RULE,
    split_module_transform,
)

GUARDED_BUNDLED_MODULE_RULE = TransformRule(
    GUARDED_BUNDLED_TRANSFORM_NAME,
    GUARDED_BUNDLED_TRANSFORM_VERSION,
    GUARDED_BUNDLED_TRANSFORM_RULE,
    guarded_module_transform,
)

FRONTMATTER_RULE = TransformRule(
    FRONTMATTER_TRANSFORM_NAME,
    FRONTMATTER_TRANSFORM_VERSION,
    FRONTMATTER_TRANSFORM_RULE,
    normalize_skill_frontmatter,
)

def _package_root_marker_precondition(config: PortConfig) -> None:
    """The descriptor-level refusal `plan_sync` runs before dispatching a path
    to `resolve-package-root-marker`: the rule re-anchors every marker site on
    `PORTABLE_PACKAGE_ROOT_MARKER`, which must be the client extension
    directory the same descriptor's manifest is relocated into. A mismatch
    would ship a package whose scripts and manifest live in different
    directories, and the rule reads no descriptor of its own to notice."""
    if config.source.client_extension_dir != PORTABLE_PACKAGE_ROOT_MARKER:
        raise SyncError(
            f"{config.source.package_path}: rule {PACKAGE_ROOT_MARKER_TRANSFORM_NAME} "
            f"re-anchors the package root on the {PORTABLE_PACKAGE_ROOT_MARKER!r} client "
            f"extension directory, but this port descriptor names "
            f"{config.source.client_extension_dir!r}; the rule reads no descriptor, so a "
            "mismatch would ship a package whose scripts and manifest live in different "
            "directories. The remedy is the one the rule's documentation records: extend "
            "PACKAGE_ROOT_MARKER_SITE_COUNTS with this package's own slice and parameterize "
            "the rule's marker on the descriptor — renaming the descriptor's "
            "client_extension_dir to match this rule's marker is not one"
        )


PACKAGE_ROOT_MARKER_RULE = TransformRule(
    PACKAGE_ROOT_MARKER_TRANSFORM_NAME,
    PACKAGE_ROOT_MARKER_TRANSFORM_VERSION,
    PACKAGE_ROOT_MARKER_TRANSFORM_RULE,
    package_root_marker_transform,
    _package_root_marker_precondition,
)

PIN_NPX_RULE = TransformRule(
    PIN_NPX_TRANSFORM_NAME,
    PIN_NPX_TRANSFORM_VERSION,
    PIN_NPX_TRANSFORM_RULE,
    pin_npx_package_version,
    contextual=True,
)

AGENT_SKILL_FRONTMATTER_RULE = TransformRule(
    AGENT_SKILL_FRONTMATTER_TRANSFORM_NAME,
    AGENT_SKILL_FRONTMATTER_TRANSFORM_VERSION,
    AGENT_SKILL_FRONTMATTER_TRANSFORM_RULE,
    normalize_agent_skill_frontmatter,
    contextual=True,
)

TRIM_SKILL_RULE = TransformRule(
    TRIM_SKILL_TRANSFORM_NAME,
    TRIM_SKILL_TRANSFORM_VERSION,
    TRIM_SKILL_TRANSFORM_RULE,
    trim_skill_to_line_budget,
    contextual=True,
)

VENDOR_SKILL_RULE = TransformRule(
    VENDOR_SKILL_TRANSFORM_NAME,
    VENDOR_SKILL_TRANSFORM_VERSION,
    VENDOR_SKILL_TRANSFORM_RULE,
    normalize_vendor_skill,
    contextual=True,
)


def _build_rule_registry(*rules: TransformRule) -> dict[str, TransformRule]:
    """Every rule this tool implements, by name.

    The descriptor's per-path selection resolves against this table, so a name
    registered twice is a bug that must fail at import, and a descriptor entry
    naming an absent one is refused by `plan_sync` rather than matched by some
    default rule.
    """
    registry: dict[str, TransformRule] = {}
    for rule in rules:
        if rule.name in registry:
            raise ValueError(f"transform rule name registered twice: {rule.name}")
        registry[rule.name] = rule
    return registry


TRANSFORM_RULES = _build_rule_registry(
    RELOCATE_MANIFEST_RULE,
    BUNDLED_MODULE_RULE,
    SPLIT_BUNDLED_MODULE_RULE,
    GUARDED_BUNDLED_MODULE_RULE,
    FRONTMATTER_RULE,
    PACKAGE_ROOT_MARKER_RULE,
    PIN_NPX_RULE,
    AGENT_SKILL_FRONTMATTER_RULE,
    TRIM_SKILL_RULE,
    VENDOR_SKILL_RULE,
)


def resolve_transform_rule(config: PortConfig, relative: str) -> TransformRule:
    """The rule the descriptor names for `relative`, or a refusal.

    Schema version 3 states the selection per entrypoint-transform path. The
    state is validated as a name only -- which names exist is this module's
    registry to say, so an entry naming a rule this tool does not implement
    fails here at plan time rather than being matched by some default rewrite,
    and a path with no rule named has nothing to apply.
    """
    rule_name = config.custody.entrypoint_rules.get(relative)
    if rule_name is None:
        raise SyncError(
            f"{config.source.upstream_path(relative)}: the custody table names no transform "
            "rule for this path; descriptor schema version 3 states the rule every "
            "entrypoint-transforms entry is rewritten by, so a synchronization never has to "
            "assume one"
        )
    rule = TRANSFORM_RULES.get(rule_name)
    if rule is None:
        raise SyncError(
            f"{config.source.upstream_path(relative)}: the custody table names the transform "
            f"rule {rule_name!r}, which this tool does not implement; the implemented rules "
            f"are {', '.join(sorted(TRANSFORM_RULES))}"
        )
    return rule


# --- planning -----------------------------------------------------------------


class PlannedFile:
    """One path the synchronization owns, with the bytes it must contain."""

    def __init__(
        self,
        target_path: str,
        source_path: str,
        classification: str,
        source_bytes: bytes,
        output_bytes: bytes,
        transform: "TransformRule | None" = None,
    ) -> None:
        self.target_path = target_path
        self.source_path = source_path
        self.classification = classification
        self.source_bytes = source_bytes
        self.output_bytes = output_bytes
        if (classification == TRANSFORM) != (transform is not None):
            raise SyncError(
                f"{target_path}: a deterministic transform records its rule and nothing "
                "else does"
            )
        self.transform = transform

    @property
    def source_digest(self) -> str:
        return check_repo.sha256_bytes(self.source_bytes)

    @property
    def output_digest(self) -> str:
        return check_repo.sha256_bytes(self.output_bytes)

    def manifest_entry(self, config: PortConfig) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "path": self.target_path,
            "classification": self.classification,
            "source_path": config.source.upstream_path(self.source_path),
        }
        if self.classification == TRANSFORM:
            assert self.transform is not None
            entry["source_sha256"] = self.source_digest
            entry["sha256"] = self.output_digest
            entry["transform"] = self.transform.name
            entry["transform_version"] = self.transform.version
            entry["transform_rule"] = self.transform.rule
        else:
            entry["sha256"] = self.output_digest
        return entry


def classify_source_tree(config: PortConfig, present: list[str]) -> None:
    """Fail unless every upstream path is assigned exactly one custody.

    Nothing is left implicit. A file added upstream that the descriptor's table
    does not name would otherwise be dropped in silence, which is how a derived
    tree quietly stops being a copy of anything.

    The upstream client manifest is assigned here rather than in the descriptor:
    it is not a custody choice a package makes, it is the fixed input of the
    `relocate-claude-manifest` transform, and a descriptor that had to list it
    could also forget to.
    """
    require_derived(config)
    assert config.custody is not None and config.source is not None
    declared = list(config.custody.declared())
    if config.source.manifest_path is not None:
        declared.append(config.source.manifest_path)
    assigned = set(declared)
    duplicates = sorted(name for name in assigned if declared.count(name) > 1)
    if duplicates:
        raise SyncError(
            "custody table assigns a path more than one classification: " + ", ".join(duplicates)
        )
    upstream_path = config.source.upstream_path
    unclassified = sorted(set(present) - assigned)
    if unclassified:
        raise SyncError(
            "upstream paths carry no custody assignment, so synchronization would drop them "
            "in silence: " + ", ".join(upstream_path(name) for name in unclassified)
        )
    absent = sorted(assigned - set(present))
    if absent:
        scoped = (
            " (or that fall outside every source.included_prefixes entry)"
            if config.source.included_prefixes
            else ""
        )
        raise SyncError(
            f"custody table names paths the pinned commit does not contain{scoped}: "
            + ", ".join(upstream_path(name) for name in absent)
        )


#: The packaging manifests Claude and Codex each require at a fixed path inside
#: an installed package. This repository authors both; they carry paths into
#: the package, never upstream content.
CLAUDE_PACKAGING_MANIFEST = ".claude-plugin/plugin.json"
CODEX_PACKAGING_MANIFEST = ".codex-plugin/plugin.json"

_PACKAGE_OWNED_REMEDY = (
    "; a file synchronization writes is recorded as upstream custody, so an upstream file "
    "landing here would replace the package's own manifest and reclassify it. Assign the "
    "upstream path to superseded_by_target_owned or dropped_from_source, or map it to "
    "another portable path"
)


def _reserved_key(path: str) -> str:
    """`path` as reserved paths are compared: normalized, and without regard to case.

    Case is ignored because the checkout may sit on a filesystem that ignores
    it, where `Plugin.json` and `plugin.json` are one file.
    """
    return posixpath.normpath(path).casefold()


def reserved_target_paths(config: PortConfig) -> dict[str, str]:
    """The portable paths no upstream file may be written to, each with what owns it.

    `target_owned_paths` finds the package's own files by elimination: whatever
    is on disk and was not written by the synchronization. A planned upstream
    file therefore wins any path it lands on, and `included_prefixes` can map an
    upstream file anywhere. These are the paths where that must never happen.
    """
    return {
        _reserved_key(path): owner
        for path, owner in (
            (
                PROVENANCE_FILENAME,
                "the manifest this synchronization generates",
            ),
            (
                config.package_manifest,
                "the portable Agent Plugins manifest this repository authors"
                + _PACKAGE_OWNED_REMEDY,
            ),
            (
                CLAUDE_PACKAGING_MANIFEST,
                "the Claude packaging manifest this repository authors" + _PACKAGE_OWNED_REMEDY,
            ),
            (
                CODEX_PACKAGING_MANIFEST,
                "the Codex packaging manifest this repository authors" + _PACKAGE_OWNED_REMEDY,
            ),
        )
    }


def plan_sync(config: PortConfig, source: Path, commit: str) -> list[PlannedFile]:
    """Read the pinned commit and produce the file plan, writing nothing."""
    present = source_package_files(config, source, commit)
    classify_source_tree(config, present)

    planned: list[PlannedFile] = []
    for relative in config.custody.byte_copies:
        payload = read_source_file(config, source, commit, relative)
        target = portable_target_path(config, relative)
        planned.append(PlannedFile(target, relative, BYTE_COPY, payload, payload))
    for relative in config.custody.entrypoint_transforms:
        payload = read_source_file(config, source, commit, relative)
        rule = resolve_transform_rule(config, relative)
        if rule.precondition is not None:
            rule.precondition(config)
        target = portable_target_path(config, relative)
        planned.append(
            PlannedFile(
                target,
                relative,
                TRANSFORM,
                payload,
                rule.run(payload, target, config=config, source_path=relative),
                rule,
            )
        )
    extension_dir = config.source.client_extension_dir
    for relative in config.custody.client_byte_copies:
        payload = read_source_file(config, source, commit, relative)
        target = f"{extension_dir}/{relative}"
        planned.append(PlannedFile(target, relative, BYTE_COPY, payload, payload))

    manifest_source = config.source.manifest_path
    if manifest_source is not None:
        manifest_payload = read_source_file(config, source, commit, manifest_source)
        planned.append(
            PlannedFile(
                f"{extension_dir}/{Path(manifest_source).name}",
                manifest_source,
                TRANSFORM,
                manifest_payload,
                relocate_claude_manifest(manifest_payload, source_path=manifest_source),
                RELOCATE_MANIFEST_RULE,
            )
        )
    planned.sort(key=lambda item: item.target_path)
    # Two upstream files may not land on one portable path, and none may land on
    # a path this repository owns outright. The descriptor validator already
    # refuses colliding `included_prefixes` targets; this covers what it cannot
    # see, a mapped path meeting the client extension directory or a manifest.
    reserved = reserved_target_paths(config)
    seen: dict[str, str] = {}
    for item in planned:
        owner = reserved.get(_reserved_key(item.target_path))
        if owner is not None:
            raise SyncError(
                f"{config.source.upstream_path(item.source_path)} would be written over "
                f"{item.target_path}, {owner}"
            )
        if item.target_path in seen:
            raise SyncError(
                f"two upstream paths land on the portable path {item.target_path}: "
                f"{config.source.upstream_path(seen[item.target_path])} and "
                f"{config.source.upstream_path(item.source_path)}"
            )
        seen[item.target_path] = item.source_path
    return planned


def source_version(config: PortConfig, source: Path, commit: str) -> str:
    """The upstream package's declared version at `commit`.

    Read from the client manifest when the descriptor names one, and from the
    package's own manifest otherwise, so a package with no client adapter still
    records a version rather than being told it has no manifest.

    A bare Agent Skills repository has no manifest to read. In the
    `agent-skills` layout a descriptor that names no `source.manifest_path`
    records its `source.pinned_version` directly. In every other case the
    upstream manifest is read first and `source.pinned_version` is the fallback
    when the pinned commit does not hold that file or the file states no
    version. With neither, the synchronization stops: a provenance manifest
    with an invented version would describe a release nobody published.
    """
    pinned = config.source.pinned_version
    if (
        pinned is not None
        and config.source.manifest_path is None
        and config.source.layout == port_config.AGENT_SKILLS_LAYOUT
    ):
        return pinned
    relative = config.source.manifest_path or config.package_manifest
    upstream = config.source.upstream_path(relative)
    if not source_file_exists(config, source, commit, relative):
        if pinned is not None:
            return pinned
        raise SyncError(
            f"{upstream} is not in {commit}, and the port descriptor states no "
            "source.pinned_version, so there is no upstream version to record; name the "
            "manifest the upstream does carry in source.manifest_path, or state the version "
            "this pin corresponds to in source.pinned_version"
        )
    try:
        document = json.loads(read_source_file(config, source, commit, relative).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SyncError(f"{upstream} at {commit} is not readable JSON: {exc}") from exc
    version = document.get("version") if isinstance(document, dict) else None
    if isinstance(version, str) and version.strip():
        return version
    if pinned is not None:
        return pinned
    raise SyncError(f"{relative} at {commit} has no non-empty version")


# --- target-owned discovery ---------------------------------------------------


def _is_manifest_candidate(relative: Path) -> bool:
    if relative.name in MANIFEST_EXCLUDED_NAMES:
        return False
    if any(part in MANIFEST_EXCLUDED_PARTS for part in relative.parts):
        return False
    return relative.suffix not in MANIFEST_EXCLUDED_SUFFIXES


def target_owned_paths(plugin_dir: Path, managed: set[str]) -> list[str]:
    """Every present path the synchronization does not own.

    Discovery is by difference rather than by a second hand-maintained list, so
    a target-owned file added later -- the generated Fleet Core bundle among
    them -- is recorded without this script being edited to know about it.
    """
    if not plugin_dir.is_dir():
        return []
    found: list[str] = []
    for path in sorted(plugin_dir.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(plugin_dir)
        if not _is_manifest_candidate(relative):
            continue
        posix = relative.as_posix()
        if posix in managed:
            continue
        found.append(posix)
    return found


# --- writing ------------------------------------------------------------------


def _managed_path_violation(plugin_dir: Path, path_value: object) -> str | None:
    """Why ``path_value`` may not be written or deleted, or ``None`` if it is safe.

    ``PROVENANCE.json`` is untrusted input the moment a corrupt or hostile
    manifest reaches the tree, and the paths it records are the ones stale
    cleanup unlinks. ``Path`` resolves ``plugin_dir / "/etc/hosts"`` to
    ``/etc/hosts`` and lets ``../../..`` climb out of the package, so an
    unvalidated manifest path turns stale cleanup into arbitrary deletion of any
    user-writable file. Two independent checks, both required:

    * **lexical** — the value has to be a non-blank, package-relative path with
      no ``..`` component. This is the same rule ``check_repo.py`` applies when
      it validates a manifest, restated here rather than imported because that
      helper is private to that module, reports in manifest-entry terms, and
      belongs to a file this repair does not own.
    * **containment** — the resolved path has to stay strictly under the
      resolved package directory. Resolution is what closes the escape a
      lexical check cannot see: a symlink inside the package pointing out of it
      makes ``skills/link/victim`` lexically innocent and still land outside.
    """
    if not isinstance(path_value, str) or not path_value.strip():
        return "a managed path that is not a non-empty string"
    candidate = Path(path_value)
    if candidate.is_absolute() or ".." in candidate.parts:
        return f"an unsafe managed path: {path_value}"
    package = plugin_dir.resolve()
    target = (plugin_dir / candidate).resolve()
    if target == package or not target.is_relative_to(package):
        return f"a managed path that resolves outside the package: {path_value} -> {target}"
    return None


def resolve_managed_path(plugin_dir: Path, path_value: str) -> Path:
    """Return the in-package path ``path_value`` names, or refuse to name one.

    The single chokepoint every write and every deletion goes through. It fails
    closed: an unsafe path raises rather than being skipped, because skipping
    would let a manifest that names one real stale file and one hostile path
    still complete a partial synchronization.
    """
    violation = _managed_path_violation(plugin_dir, path_value)
    if violation is not None:
        raise SyncError(
            f"{PROVENANCE_FILENAME} records {violation}; synchronization writes and deletes "
            "only inside the package, so a manifest that names a path outside it is refused "
            "before anything on disk is touched"
        )
    return plugin_dir / path_value


def previously_managed(plugin_dir: Path) -> set[str]:
    """Sync-managed paths recorded by an earlier run, read from the manifest on disk.

    Every returned path has passed `resolve_managed_path`, so no caller can be
    handed a string that escapes the package. An unreadable or non-conforming
    manifest still yields an empty set — that is a tree with nothing to clean up,
    not an attack — but a manifest that names a path outside the package raises,
    because that is the one shape a caller must never act on.
    """
    manifest = plugin_dir / PROVENANCE_FILENAME
    if not manifest.is_file():
        return set()
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    entries = payload.get("files")
    if not isinstance(entries, list):
        return set()
    managed: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("classification") in (BYTE_COPY, TRANSFORM):
            path_value = entry.get("path")
            if isinstance(path_value, str) and path_value.strip():
                resolve_managed_path(plugin_dir, path_value)
                managed.add(path_value)
    return managed


def stale_managed_paths(config: PortConfig, plugin_dir: Path, managed: set[str]) -> list[str]:
    """Managed paths an earlier run recorded that the current plan no longer produces.

    The single place the stale set is computed, so the write path and the check
    path cannot disagree about what synchronization is allowed to delete.

    The descriptor's `superseded_by_target_owned` list is subtracted because a
    superseded path is target-owned, and target-owned source is never removed
    here. A tree synchronized before the custody change still carries a manifest
    recording UniFi's `README.md` as an upstream byte copy; without this
    subtraction the first run after the change would read that entry, find the
    path absent from the plan, and unlink the portable README outright -- a
    worse outcome than the overwrite the change exists to prevent.

    Every returned path has already been through `resolve_managed_path` inside
    `previously_managed`, so a manifest naming a path outside the package still
    raises here rather than reaching a caller.
    """
    superseded = {
        portable_target_path(config, relative)
        for relative in config.custody.superseded_by_target_owned
    }
    return sorted(previously_managed(plugin_dir) - managed - superseded)


def build_manifest(
    config: PortConfig,
    planned: list[PlannedFile],
    *,
    commit: str,
    version: str,
    plugin_dir: Path,
) -> dict[str, Any]:
    """The provenance manifest for one synchronization run.

    The `notes` are the descriptor's rather than this script's. They explain one
    package's derivation in that package's own terms -- which paths it drops and
    why, which upstream file its README supersedes -- and a second package that
    inherited the first package's prose would ship a manifest that describes
    something it is not.
    """
    managed = {item.target_path for item in planned}
    files = [item.manifest_entry(config) for item in planned]
    files.extend(
        {"path": path, "classification": TARGET_OWNED}
        for path in target_owned_paths(plugin_dir, managed)
    )
    return {
        "source_repository": config.source.repository,
        "source_commit": commit,
        "source_version": version,
        "source_package_path": config.source.package_path,
        "generated_by": GENERATED_BY,
        "notes": list(config.notes),
        "removed_from_source": [
            {
                "source_path": config.source.upstream_path(relative),
                "reason": config.dropped_reason,
            }
            for relative in config.custody.dropped_from_source
        ],
        "files": files,
    }


def manifest_text(manifest: dict[str, Any]) -> str:
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def apply_plan(config: PortConfig, planned: list[PlannedFile], plugin_dir: Path) -> list[str]:
    """Write every managed path, verify each byte copy, and drop stale managed paths.

    The stale set is read and validated first, before a single byte is written:
    a manifest naming a path outside the package aborts the whole run rather
    than leaving a half-synchronized tree behind.
    """
    managed = {item.target_path for item in planned}
    stale_paths = stale_managed_paths(config, plugin_dir, managed)
    written: list[str] = []
    for item in planned:
        destination = resolve_managed_path(plugin_dir, item.target_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.is_file() or destination.read_bytes() != item.output_bytes:
            destination.write_bytes(item.output_bytes)
            written.append(item.target_path)
        if item.classification == BYTE_COPY:
            actual = check_repo.sha256_path(destination)
            if actual != item.source_digest:
                raise SyncError(
                    f"byte copy diverged from its source: {item.target_path} "
                    f"(source {item.source_digest}, output {actual}); a byte copy is never "
                    "recorded as a transform, so the repair belongs upstream"
                )

    for stale in stale_paths:
        path = resolve_managed_path(plugin_dir, stale)
        if path.is_file():
            path.unlink()
            written.append(stale)
    return written


def verify_plan(config: PortConfig, planned: list[PlannedFile], plugin_dir: Path) -> list[str]:
    """Report every difference between the plan and the tree, writing nothing."""
    errors: list[str] = []
    for item in planned:
        destination = plugin_dir / item.target_path
        if not destination.is_file():
            errors.append(f"missing synchronized file: {item.target_path}")
            continue
        actual = check_repo.sha256_path(destination)
        if item.classification == BYTE_COPY and actual != item.source_digest:
            errors.append(
                f"byte copy diverged from its source: {item.target_path} "
                f"(source {item.source_digest}, content {actual}); a byte copy is never "
                "recorded as a transform, so the repair belongs upstream"
            )
        elif actual != item.output_digest:
            errors.append(
                f"synchronized file does not match its planned output: {item.target_path} "
                f"(planned {item.output_digest}, content {actual})"
            )
    for stale in stale_managed_paths(config, plugin_dir, {item.target_path for item in planned}):
        if resolve_managed_path(plugin_dir, stale).is_file():
            errors.append(f"stale synchronized file no longer in the plan: {stale}")
    return errors


def synchronize(
    config: PortConfig,
    source: Path,
    commit: str,
    *,
    root: Path | None = None,
    check_only: bool = False,
) -> tuple[list[str], str]:
    """Synchronize (or verify) the portable package. Returns (messages, resolved commit)."""
    source = Path(source).resolve()
    resolved = resolve_commit(source, commit)
    require_clean_checkout(source)
    planned = plan_sync(config, source, resolved)
    plugin_dir = package_directory(config, root)
    version = source_version(config, source, resolved)

    if check_only:
        errors = verify_plan(config, planned, plugin_dir)
        manifest = plugin_dir / PROVENANCE_FILENAME
        expected = manifest_text(
            build_manifest(
                config, planned, commit=resolved, version=version, plugin_dir=plugin_dir
            )
        )
        if not manifest.is_file():
            errors.append(f"missing provenance manifest: {PROVENANCE_FILENAME}")
        elif manifest.read_text(encoding="utf-8") != expected:
            errors.append(
                f"provenance manifest does not match the pinned commit: {PROVENANCE_FILENAME}"
            )
        return errors, resolved

    written = apply_plan(config, planned, plugin_dir)
    manifest = build_manifest(
        config, planned, commit=resolved, version=version, plugin_dir=plugin_dir
    )
    manifest_path = plugin_dir / PROVENANCE_FILENAME
    text = manifest_text(manifest)
    if not manifest_path.is_file() or manifest_path.read_text(encoding="utf-8") != text:
        manifest_path.write_text(text, encoding="utf-8")
        written.append(PROVENANCE_FILENAME)
    return sorted(written), resolved


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Derive a portable package from a pinned revision of its upstream repository."
    )
    parser.add_argument(
        "--package",
        required=True,
        help=(
            "the package to derive, named by its descriptor under "
            f"{port_config.CONFIG_DIRECTORY_NAME}/"
        ),
    )
    parser.add_argument(
        "--source",
        required=True,
        help="path to a local checkout of the upstream repository the descriptor names",
    )
    parser.add_argument(
        "--commit",
        required=True,
        help="the upstream commit to pin; the corrected revision, never an earlier one",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the tree against the pinned commit and write nothing",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_argument_parser().parse_args(argv)
    try:
        config = load_config(arguments.package)
        messages, resolved = synchronize(
            config, Path(arguments.source), arguments.commit, check_only=arguments.check
        )
    except SyncError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    repository = config.source.repository
    if arguments.check:
        if messages:
            for message in messages:
                print(f"ERROR: {message}", file=sys.stderr)
            return 1
        print(f"Portable {config.name} package matches {repository} at {resolved}.")
        return 0

    if messages:
        for message in messages:
            print(f"wrote {message}")
    else:
        print("No change: the portable package already matches the pinned commit.")
    print(f"Synchronized {config.package_root} from {repository} at {resolved}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
