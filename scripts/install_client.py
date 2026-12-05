#!/usr/bin/env python3
"""Place this catalog where each harness on the machine actually looks.

The eight placements follow the harness installation map in
``schemas/harness-installation.json``. Full-tier seats (Claude, Agy, Codex,
OpenCode, Hermes) install every globally scoped active package. Lean-tier seats (Cursor, Muse,
Grok) install ``reviews``, ``plan``, and ``investigate`` unless ``--package``
or ``--profile full`` says otherwise. Qwen CLI and Gemini CLI are retired
targets. Cursor registers the whole GitHub repository marketplace; this script
does not invent a per-package Cursor flag.

It does not run anything unless ``--execute`` is passed; the default prints
every command and file operation and stops. ``--prune-retired`` is the same:
it prints the cleanup unless ``--execute`` is passed, and it unlinks only
placements whose provenance resolves to this catalog or to
``infiquetra/infiquetra-claude-plugins``.

``--client`` accepts one harness, ``all``, or several names, either as a
comma-separated list or as repeated flags. Names stay in the order given and
repeated names are dropped. ``all`` cannot be combined with explicit names.
More than one harness continues past a failure the way ``all`` does, and each
harness keeps its own tier. Qwen and Gemini are accepted only with
``--prune-retired``, and an explicit list cleans only the names it carries.
``all`` still cleans every active harness plus both retired targets.

Muse is a full plugin-marketplace client: a deterministic projection under
``build/muse-marketplace`` excludes competing manifests. Its optional legacy
migration removes source-proven standalone skill copies and selected legacy
marketplace plugins before installing the selected bundles. The projection is
registered as ``infiquetra-agent-plugins``; a registration of the retired name
``infiquetra-claude-plugins`` whose source is this catalog's staging directory is
migrated by the ordinary install, and any other source is reported and left alone.

Two calls that are not obvious from the command list:

* Codex installs from ``.agents/plugins/marketplace.json``.
  ``codex plugin marketplace add <checkout>`` records the marketplace, and
  ``codex plugin add <name>@<marketplace>`` enables each listed package.
  An existing registration of that marketplace name is not retargeted.
  ``infiquetra-codex-plugins`` is not modified.
* A Claude marketplace name that is already registered is not registered
  again, and it is not retargeted at this checkout. ``infiquetra-plugins`` on
  Agy is the Antigravity repository; a marketplace name is not proof of the
  old git URL.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

try:
    import fcntl
except ImportError:  # Global installations also run on hosts without directory locking.
    fcntl = None

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import muse_cli  # noqa: E402
import port_config  # noqa: E402
import sync_codex_packaging  # noqa: E402
import sync_marketplace  # noqa: E402

CLIENTS = (
    "claude",
    "codex",
    "cursor",
    "grok",
    "opencode",
    "muse",
    "agy",
    "hermes",
)

#: argv0 for each client. Cursor's marketplace command is ``cursor-agent``;
#: ``cursor`` on PATH is the editor.
CLIENT_BINARIES = {
    "claude": "claude",
    "codex": "codex",
    "cursor": "cursor-agent",
    "grok": "grok",
    "opencode": "opencode",
    "muse": "muse",
    "agy": "agy",
    "hermes": "hermes",
}

CLIENT_CHOICES = (*CLIENTS, "all")
SKILL_CLIENTS = frozenset({"opencode", "hermes"})

#: Packages removed from the installable catalog. ``--prune-retired`` may
#: unlink a placement of one of these only when its provenance resolves to
#: this catalog or to the legacy Claude plugins repository.
RETIRED_PACKAGES = (
    "saga",
    "orchestrate",
    "agy",
    "codex",
    "house-style",
    "hermes-profile-evolution",
    "voice",
    "redis-channel",
)

#: Skill directory names ``plugins/saga/skills/`` used to install. The package
#: is gone, so a symlink at one of these names is retired only when its target
#: still resolves under that deleted tree. The same names now exist on the
#: standalone packages and are left in place.
SAGA_SKILL_NAMES = (
    "brainstorm",
    "code-review",
    "doc-review",
    "founder-review",
    "ideate",
    "investigate",
    "office-hours",
    "plan",
    "qa",
    "retro",
    "security-scan",
    "setup",
    "spec",
    "strategy",
    "work",
)

CURSOR_MARKETPLACE_NOTE = (
    "cursor-agent registers the whole GitHub repository as one marketplace; "
    "there is no per-package Cursor install flag, so the lean tier changes "
    "which packages --check requires and does not split that registration"
)

CATALOG_GIT_URL = "https://github.com/infiquetra/infiquetra-agent-plugins"
LEGACY_GIT_URL = "https://github.com/infiquetra/infiquetra-claude-plugins"
CATALOG_SLUG = CATALOG_GIT_URL.removeprefix("https://github.com/")
LEGACY_SLUG = "infiquetra/infiquetra-claude-plugins"
LEGACY_DIR = "infiquetra-claude-plugins"
LEGACY_MARKETPLACE = "infiquetra-plugins"

DEDICATED_REPOS = (
    "infiquetra-codex-plugins",
    "infiquetra-opencode-plugins",
    "infiquetra-antigravity-plugins",
)

OPENCODE_SCHEMA = "infiquetra-opencode-install.v1"
HERMES_SCHEMA = "infiquetra-hermes-install.v1"
MUSE_SCHEMA = "infiquetra-muse-install.v1"
GEMINI_SCHEMA = "infiquetra-gemini-install.v1"
AGY_SCHEMA = "infiquetra-agy-install.v1"

COMMAND_TIMEOUT = 120


class InstallError(Exception):
    """The run cannot plan, or a command it did run failed."""

    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Package:
    """One ``plugins/<name>/`` that has a portable ``plugin.json``."""

    name: str
    root: Path
    skills: tuple[Path, ...]


@dataclass
class Action:
    """One command or file operation. Dry-run prints it; execute performs it."""

    kind: str
    client: str
    argv: tuple[str, ...] = ()
    stdin: str | None = None
    path: str = ""
    target: str = ""
    payload: dict | None = None
    message: str = ""
    schema: str = ""
    fatal: bool = False
    retry: Callable[[tuple[str, ...], str, str], tuple[str, ...] | None] | None = None
    containment: str = ""
    prerequisite: tuple[str, ...] = ()


@dataclass(frozen=True)
class InstallOptions:
    staging_dir: Path | None = None
    scope: str = "user"
    filtered: bool = False
    uninstall_legacy: bool = False
    allow_inapplicable: bool = False
    agy_gemini_dir: Path | None = None
    profile: str = "tier"


@dataclass
class Readback:
    client: str
    package: str
    status: str
    source: str = ""
    must_match_catalog: bool = False


class Readbacks(list[str]):
    """Printable readback with failure policy attached to structured rows."""

    def __init__(self, rows: list[Readback]) -> None:
        super().__init__(format_readback(row) for row in rows)
        self.failed = any(
            row.status == "absent"
            or (row.must_match_catalog and row.status == "installed-from-elsewhere")
            for row in rows
        )


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)


def default_catalog() -> Path:
    """The repository that contains this script."""
    return Path(__file__).resolve().parent.parent


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Place this catalog for one harness, read the placement back, or remove "
            "placements that record the old infiquetra-claude-plugins marketplace. "
            "The default prints the plan and changes nothing."
        )
    )
    destination = parser.add_mutually_exclusive_group(required=True)
    destination.add_argument(
        "--client",
        action="append",
        help=(
            "Harness name, a comma-separated list, or all eight. Repeatable. "
            "qwen and gemini are retired targets and are accepted only with "
            "--prune-retired"
        ),
    )
    destination.add_argument(
        "--target-repo", type=Path, metavar="PATH",
        help="Sync repository skills and Claude settings. Defaults to packages for its GitHub origin",
    )
    destination.add_argument(
        "--workspace", type=Path, metavar="PATH",
        help="Sync matching repository skills in direct child GitHub checkouts",
    )
    parser.add_argument(
        "--profile",
        choices=("full",),
        help=(
            "Install every global active package. On a lean harness this overrides the "
            "default of reviews, plan, and investigate"
        ),
    )
    parser.add_argument(
        "--package",
        action="append",
        default=[],
        help="Package directory name under plugins/. Repeatable. Default: every plugin.json",
    )
    parser.add_argument(
        "--catalog",
        type=Path,
        help="Catalog root. Default: the repository that contains this script",
    )
    parser.add_argument(
        "--staging-dir",
        type=Path,
        help=f"Muse marketplace projection. Default: <catalog>/{sync_marketplace.MUSE_STAGING_DEFAULT}",
    )
    parser.add_argument(
        "--scope",
        choices=("user", "project"),
        default="user",
        help="Muse plugin install and legacy uninstall scope. Default: user",
    )
    parser.add_argument(
        "--binary",
        action="append",
        default=[],
        metavar="CLIENT=PATH",
        help="Invoke this executable instead of the client name on PATH. Repeatable",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Perform the plan. Without this flag the plan is only printed",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the plan and change nothing. This is also the default",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Read each client's own state and print one line per package: "
            "installed-from-catalog, installed-from-elsewhere (<source>), or absent. "
            "Exit 1 if any package is absent"
        ),
    )
    parser.add_argument(
        "--agy-account",
        choices=("personal", "company"),
        default="personal",
        help="Agy account to plan/check. Company requires --agy-company-home or AGY_COMPANY_HOME. Default: personal",
    )
    parser.add_argument(
        "--agy-company-home",
        type=Path,
        help="Company root (its gemini dir is <root>/gemini). Only with --agy-account company",
    )
    parser.add_argument(
        "--uninstall-legacy",
        action="store_true",
        help=(
            "Remove placements whose recorded source is infiquetra-claude-plugins. "
            "An unsourced copy is left in place. Dedicated repositories are never touched"
        ),
    )
    parser.add_argument(
        "--prune-retired",
        action="store_true",
        help=(
            "Unlink catalog-owned placements of the retired packages and the former "
            "saga skill symlinks. An explicit --client list cleans only those "
            "harnesses; qwen and gemini may be named in that list. all still cleans "
            "every active harness plus qwen and gemini. Foreign and unsourced "
            "entries are left in place. The default prints the plan; --execute performs it"
        ),
    )
    parser.add_argument(
        "--prune-repo-scoped", action="store_true",
        help="Remove catalog-owned global placements of repository-scoped packages",
    )
    args = parser.parse_args(argv)
    if (args.target_repo or args.workspace) and (
        args.prune_retired or args.prune_repo_scoped or args.uninstall_legacy
        or args.profile or args.staging_dir or args.binary or args.scope != "user"
    ):
        option = "--workspace" if args.workspace else "--target-repo"
        parser.error(f"{option} accepts --package, --catalog, --execute, --dry-run and --check")
    installation = port_config.load_harness_installation(default_catalog())
    clients, client_all = resolve_client_selection(
        args.client or [],
        retired=installation["retired_clients"],
        prune_retired=args.prune_retired,
        parser=parser,
    )
    args.clients = clients
    args.client_all = client_all
    if (client_all or "muse" in clients) and args.scope != "user":
        parser.error(
            "Muse marketplace installation supports only user scope; project scope is refused"
        )
    if args.execute and args.dry_run:
        parser.error("--execute and --dry-run together do not describe one run")
    if args.check and args.execute:
        parser.error("--check reads state and does not install")
    if args.check and args.uninstall_legacy:
        parser.error("--check and --uninstall-legacy are separate runs")
    if args.prune_retired and args.check:
        parser.error("--prune-retired and --check are separate runs")
    if args.prune_retired and args.uninstall_legacy:
        parser.error("--prune-retired and --uninstall-legacy are separate runs")
    if args.prune_repo_scoped and (args.check or args.uninstall_legacy):
        parser.error("--prune-repo-scoped is separate from --check and --uninstall-legacy")
    if args.check and args.dry_run:
        # --check is already read-only. Accept the flag so a plan that adds it is not an error.
        pass
    if args.agy_company_home is not None and args.agy_account != "company":
        parser.error("--agy-company-home requires --agy-account company")
    if args.agy_account == "company" and clients != ("agy",):
        parser.error("--agy-account company is only supported with --client agy")
    return args


def resolve_client_selection(
    raw_values: list[str],
    *,
    retired: dict[str, str],
    prune_retired: bool,
    parser: argparse.ArgumentParser,
) -> tuple[tuple[str, ...], bool]:
    """Ordered harness names and whether the selection is the ``all`` wildcard.

    Commas and repeated ``--client`` flags combine. Empty items are rejected.
    ``all`` is the eight active harnesses and cannot sit beside an explicit name.
    Retired names stay rejected unless this run is ``--prune-retired``.
    """
    tokens: list[str] = []
    for raw in raw_values:
        parts = raw.split(",")
        if raw.strip() == "" or any(part.strip() == "" for part in parts):
            parser.error(
                "invalid --client: empty name (a comma-separated list cannot have a blank item)"
            )
        for part in parts:
            name = part.strip()
            if name not in tokens:
                tokens.append(name)
    if "all" in tokens and tokens != ["all"]:
        parser.error("--client all cannot be combined with explicit client names")
    if tokens == ["all"]:
        return CLIENTS, True
    resolved: list[str] = []
    for name in tokens:
        if name in retired:
            if not prune_retired:
                parser.error(retired[name])
            resolved.append(name)
            continue
        if name not in CLIENTS:
            parser.error(
                f"invalid choice: {name!r} (choose from {', '.join(CLIENT_CHOICES)})"
            )
        resolved.append(name)
    return tuple(resolved), False


def selected_clients(name: str) -> tuple[str, ...]:
    if name == "all":
        return CLIENTS
    return (name,)


def parse_binaries(pairs: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for pair in pairs:
        if "=" not in pair:
            raise InstallError(f"--binary {pair!r} is not CLIENT=PATH")
        client, path = pair.split("=", 1)
        if client not in CLIENTS:
            raise InstallError(
                f"--binary names {client!r}, which is not one of {', '.join(CLIENTS)}"
            )
        if not path.strip():
            raise InstallError(f"--binary {client}= is missing a path")
        found[client] = path.strip()
    return found


def load_json(path: Path) -> dict | list | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise InstallError(f"{path} is not valid JSON ({exc})") from exc


def load_object(path: Path) -> dict | None:
    value = load_json(path)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise InstallError(f"{path} is not a JSON object")
    return value


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def discover_packages(catalog: Path) -> list[Package]:
    root = catalog / "plugins"
    if not root.is_dir():
        raise InstallError(f"{catalog} has no plugins directory")
    found: list[Package] = []
    for child in sorted(path for path in root.iterdir() if path.is_dir()):
        if child.name.startswith("."):
            continue
        manifest_path = child / "plugin.json"
        if not manifest_path.is_file():
            continue
        manifest = load_object(manifest_path)
        if manifest is None:
            continue
        name = manifest.get("name") or child.name
        if not isinstance(name, str) or name != child.name:
            raise InstallError(
                f"{manifest_path} name {name!r} does not match its directory {child.name!r}"
            )
        skills: list[Path] = []
        skills_root = child / "skills"
        if skills_root.is_dir():
            for skill in sorted(path for path in skills_root.iterdir() if path.is_dir()):
                if (skill / "SKILL.md").is_file():
                    skills.append(skill)
        found.append(Package(name=name, root=child.resolve(), skills=tuple(skills)))
    if not found:
        raise InstallError(f"{catalog} has no plugins/<name>/plugin.json packages")
    return found


def select_packages(catalog: Path, names: list[str]) -> list[Package]:
    packages = discover_packages(catalog)
    if not names:
        return packages
    by_name = {package.name: package for package in packages}
    missing = [name for name in names if name not in by_name]
    if missing:
        raise InstallError("unknown package: " + ", ".join(missing))
    return [by_name[name] for name in names]


def require_unique_skills(packages: list[Package]) -> None:
    """Skill-scoped harnesses install by skill directory name, one destination each."""
    owner: dict[str, str] = {}
    for package in packages:
        for skill in package.skills:
            previous = owner.get(skill.name)
            if previous is not None and previous != package.name:
                raise InstallError(
                    f"skill {skill.name!r} is in both {previous!r} and {package.name!r}; "
                    "a skill-scoped harness has one destination directory per name"
                )
            owner[skill.name] = package.name


def marketplace_document(catalog: Path) -> dict:
    path = catalog / ".claude-plugin" / "marketplace.json"
    document = load_object(path)
    if document is None:
        raise InstallError(f"{path} is missing; Claude installs from that marketplace file")
    return document


def marketplace_name(catalog: Path) -> str:
    name = marketplace_document(catalog).get("name")
    if not isinstance(name, str) or not name:
        raise InstallError("marketplace.json is missing a name")
    return name


def marketplace_plugin_names(catalog: Path) -> set[str]:
    entries = marketplace_document(catalog).get("plugins") or []
    if not isinstance(entries, list):
        raise InstallError("marketplace.json plugins is not a list")
    names: set[str] = set()
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str):
            names.add(entry["name"])
    return names


def github_repo(value: str, *, exact: bool = False, allow_shorthand: bool = True) -> str | None:
    """``owner/repo`` out of a GitHub URL or ``owner/repo`` shorthand. Nothing else."""
    text = value.strip().rstrip("/")
    if text.endswith(".git"):
        text = text[:-4]
    for prefix in (
        "https://github.com/",
        "http://github.com/",
        "git://github.com/",
        "ssh://git@github.com/",
        "git@github.com:",
        "github.com/",
    ):
        if text.startswith(prefix):
            if not allow_shorthand and prefix == "github.com/":
                return None
            rest = text[len(prefix) :]
            if exact:
                return rest if port_config.GITHUB_SLUG.fullmatch(rest) else None
            parts = [part for part in rest.split("/") if part]
            if len(parts) >= 2:
                return f"{parts[0]}/{parts[1]}"
            return None
    if allow_shorthand and text.count("/") == 1 and not text.startswith(".") and " " not in text:
        owner, repo = text.split("/", 1)
        if owner and repo and "/" not in repo:
            return text
    return None


def is_dedicated_source(value: str) -> bool:
    if not value:
        return False
    slug = github_repo(value)
    if slug is not None and slug.split("/", 1)[1] in DEDICATED_REPOS:
        return True
    return any(part in DEDICATED_REPOS for part in Path(value).parts)


def _git_config_origin(config: Path) -> str | None:
    """The ``origin`` URL in a git config, or None when that remote is absent."""
    if not config.is_file():
        return None
    in_origin = False
    for raw in config.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_origin = line == '[remote "origin"]'
            continue
        key, sep, remote = line.partition("=")
        if in_origin and sep and key.strip().lower() == "url":
            return remote.strip()
    return None


def _enclosing_git(path: Path, *, exact: bool = False) -> tuple[Path, str] | None:
    """``(checkout root, origin slug)`` for the nearest git checkout around ``path``.

    A checkout with no GitHub origin yields an empty slug. No enclosing checkout
    yields None. A worktree ``.git`` file is followed to its gitdir.
    """
    for candidate in (path, *path.parents):
        git = candidate / ".git"
        if not git.exists() and not git.is_symlink():
            continue
        config: Path | None = None
        if git.is_file():
            text = git.read_text(encoding="utf-8", errors="replace")
            marker, _, gitdir = text.partition(":")
            if marker.strip() != "gitdir":
                return candidate, ""
            resolved = Path(gitdir.strip())
            if not resolved.is_absolute():
                resolved = (candidate / resolved).resolve()
            config = resolved / "config"
            common = resolved / "commondir"
            if common.is_file():
                config = resolved / common.read_text(encoding="utf-8").strip() / "config"
        elif git.is_dir():
            config = git / "config"
        remote = _git_config_origin(config) if config is not None else None
        # Git interprets a bare owner/repo remote as a relative filesystem path.
        slug = github_repo(remote or "", exact=exact, allow_shorthand=not exact)
        return candidate, slug or ""
    return None


def _structural_legacy_path(path: Path) -> bool:
    """A path that uses the legacy repository's own layout under its directory name.

    The directory name alone, followed by an arbitrary suffix, is not ownership.
    The accepted suffixes are the checkout root, ``plugins/<name>``, and
    ``skills/<name>``. A git checkout with a different origin is rejected before
    this fallback runs.
    """
    parts = path.parts
    if LEGACY_DIR not in parts:
        return False
    rest = parts[parts.index(LEGACY_DIR) + 1 :]
    if not rest:
        return True
    if rest[0] not in {"plugins", "skills"} or len(rest) < 2:
        return False
    name = rest[1]
    return name not in {"", ".", ".."} and name == Path(name).name


def is_legacy_source(value: str) -> bool:
    """True only for the legacy Claude plugins repository, not a lookalike path.

    A GitHub URL must be that repository. A filesystem path must sit inside a
    checkout whose ``origin`` is that repository, or, when no git checkout
    encloses it, must use the ``infiquetra-claude-plugins/plugins/<name>``
    layout. A foreign checkout whose directory happens to be named
    ``infiquetra-claude-plugins`` is not this repository.
    """
    if not value or is_dedicated_source(value):
        return False
    slug = github_repo(value)
    if slug == LEGACY_SLUG:
        return True
    if slug is not None:
        return False
    raw = Path(value)
    if not raw.is_absolute():
        return False
    try:
        resolved = raw.resolve(strict=False)
    except OSError:
        return False
    enclosed = _enclosing_git(resolved)
    if enclosed is not None:
        root, origin = enclosed
        if origin != LEGACY_SLUG:
            return False
        try:
            relative = resolved.relative_to(root)
        except ValueError:
            return False
        return relative == Path(".") or (
            len(relative.parts) >= 2 and relative.parts[0] in {"plugins", "skills"}
        )
    return _structural_legacy_path(resolved)


def is_catalog_url(value: str) -> bool:
    return github_repo(value) == CATALOG_SLUG


def is_within_catalog(value: str, catalog: Path) -> bool:
    if not value.startswith("/"):
        return False
    try:
        resolved = Path(value).resolve()
        root = catalog.resolve()
    except OSError:
        return False
    return resolved == root or root in resolved.parents


def is_catalog_source(value: str, catalog: Path) -> bool:
    if not value or is_dedicated_source(value):
        return False
    return is_catalog_url(value) or is_within_catalog(value, catalog)


def readback_is_legacy(source: str) -> bool:
    """True when a ``--check``-style source string names the old repository.

    ``is_legacy_source`` reads a raw URL or path. A per-package readback
    sometimes carries a display string instead, such as a Claude or Codex
    plugin id (``<name>@infiquetra-plugins``); that id names the legacy
    marketplace even though it is not a URL or a path.
    """
    if not source:
        return False
    if is_legacy_source(source):
        return True
    return f"@{LEGACY_MARKETPLACE}" in source


def elsewhere_skip_message(name: str, source: str) -> str:
    """The install-time skip line for a package already placed from elsewhere."""
    text = f"{name} already installed from {source or 'elsewhere'}; not replacing"
    if readback_is_legacy(source):
        text += " (run --uninstall-legacy --execute first to replace it)"
    return text


def is_library_package(package: Package) -> bool:
    """True for a package with no per-package Claude packaging manifest.

    ``AGENTS.md`` requires a Claude packaging manifest at
    ``<installed root>/.claude-plugin/plugin.json`` for anything meant to be
    installed by a vendor client. A package with no ``.claude-plugin``
    directory and no skill units, such as ``fleet-core``, is bundled into
    other packages at build time and is not a standalone install target for
    any client.
    """
    return not (package.root / ".claude-plugin").is_dir() and not package.skills


def package_applicability(client: str, package: Package) -> str | None:
    """A not-applicable reason, or None when the package should be checked normally."""
    if is_library_package(package):
        return "library"
    if client in SKILL_CLIENTS and not package.skills:
        return "no skills"
    if client == "muse":
        if not sync_marketplace.is_muse_applicable(package.root):
            return "no Muse capabilities"
    return None


def harness_installation() -> dict:
    """The committed harness map. Tiers belong to this tool, not to ``--catalog``."""
    return port_config.load_harness_installation(default_catalog())


def client_tier(client: str) -> str:
    """``full`` or ``lean`` for an active harness."""
    for tier, body in harness_installation()["tiers"].items():
        if client in body["clients"]:
            return tier
    raise InstallError(f"{client} has no installation tier")


def tier_exclusion_reason(
    client: str, package: Package, catalog: Path, options: InstallOptions
) -> str | None:
    """Only explicit package selection overrides both the global scope and the seat's tier."""
    if options.filtered:
        return None
    if port_config.package_installation_scope(catalog, package.name) == "repo":
        return "repo-scoped"
    if options.profile == "full":
        return None
    if client_tier(client) != "lean":
        return None
    tiers = port_config.package_installation_tiers(catalog, package.name)
    if tiers is None or "lean" in tiers:
        return None
    return "tier"


def _lean_default(client: str, options: InstallOptions) -> bool:
    return client_tier(client) == "lean" and options.profile != "full" and not options.filtered


def partition_packages(
    client: str, packages: list[Package], catalog: Path, options: InstallOptions
) -> tuple[list[Package], list[Action]]:
    """Install set plus the not-applicable lines for what the tier leaves out.

    A lean default also skips packages the harness cannot install (a library,
    a skill-less package on a skill seat) so those are reported rather than
    handed to the client command. Full seats keep the previous planner, which
    says for itself when a package is not in that client's marketplace.
    """
    selected: list[Package] = []
    notices: list[Action] = []
    lean_default = _lean_default(client, options)
    for package in packages:
        reason = tier_exclusion_reason(client, package, catalog, options)
        if reason is None and lean_default:
            reason = package_applicability(client, package)
        if reason is None:
            selected.append(package)
            continue
        notices.append(
            Action(
                "not-applicable",
                client,
                payload={"package": package.name, "reason": reason},
            )
        )
    return selected, notices


def selected_packages(
    client: str, packages: list[Package], catalog: Path, options: InstallOptions
) -> list[Package]:
    """Packages this harness installs. Tier-excluded packages are omitted."""
    selected, _notices = partition_packages(client, packages, catalog, options)
    return selected


def resolve_executable(client: str, overrides: dict[str, str], *, required: bool) -> str:
    """The executable argv0.

    ``--binary`` mirrors ``assess_clients.resolve_real_binary``: a path that is the
    same file as the launcher on PATH is refused. Pointing a wrapper at itself is
    how that launcher re-executes until the machine runs out of processes. Omitting
    ``--binary`` invokes the name on PATH, which is the wrapper the operator
    actually runs against a real home.
    """
    binary_name = CLIENT_BINARIES[client]
    override = overrides.get(client)
    if override:
        candidate = Path(override)
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            raise InstallError(
                f"--binary {client}={override!r} is not an executable file"
            )
        launcher = shutil.which(binary_name, path=os.environ.get("PATH"))
        if launcher is not None and os.path.samefile(candidate, launcher):
            raise InstallError(
                f"--binary {client}={override!r} is the same file as the {binary_name!r} "
                "launcher on PATH. A wrapper pointed at itself launches itself recursively. "
                "Pass the real executable, or omit --binary to invoke the launcher by name."
            )
        return str(candidate.resolve())
    found = shutil.which(binary_name, path=os.environ.get("PATH"))
    if found:
        return found
    if required:
        raise InstallError(f"{client}: {binary_name!r} is not on PATH and no --binary was given")
    return binary_name


def command_action(
    client: str,
    args: tuple[str, ...],
    overrides: dict[str, str],
    *,
    required: bool,
    stdin: str | None = None,
) -> Action:
    executable = resolve_executable(client, overrides, required=required)
    return Action(
        "command",
        client,
        argv=(executable, *args),
        stdin=stdin,
        retry=muse_cli.fallback_argv if client == "muse" else None,
    )


def kill_group(process: subprocess.Popen) -> None:
    if not hasattr(os, "killpg"):
        process.kill()
        return
    try:
        os.killpg(process.pid, 15)
    except (ProcessLookupError, PermissionError):
        return
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, 9)
        except (ProcessLookupError, PermissionError):
            process.kill()


def run_command(action: Action) -> str:
    process = subprocess.Popen(
        action.argv,
        stdin=subprocess.PIPE if action.stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        env=os.environ.copy(),
    )
    try:
        stdout, stderr = process.communicate(action.stdin, timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        kill_group(process)
        process.communicate()
        raise InstallError(
            f"timed out after {COMMAND_TIMEOUT:.0f}s: {shlex.join(action.argv)}",
            code=1,
        ) from exc
    if process.returncode != 0:
        fallback = action.retry(action.argv, stdout, stderr) if action.retry else None
        if fallback is not None:
            return run_command(
                Action(
                    "command", action.client, argv=fallback, stdin=action.stdin, retry=action.retry
                )
            )
        detail = (stderr or stdout or "").strip().splitlines()
        tail = "\n".join(detail[-8:])
        raise InstallError(
            f"command failed ({process.returncode}): {shlex.join(action.argv)}"
            + (f"\n{tail}" if tail else ""),
            code=1,
        )
    return stdout


def format_action(action: Action) -> str:
    if action.kind == "not-applicable":
        return (
            f"{action.client} {action.payload['package']} "
            f"not-applicable ({action.payload['reason']})"
        )
    if action.kind == "stage-muse":
        sweep = "; remove stale owned Infiquetra entries" if not action.payload["filtered"] else ""
        return (
            f"muse: stage marketplace: {action.payload['catalog']} -> {action.path} "
            f"packages={', '.join(action.payload['packages'])}{sweep}"
        )
    if action.kind == "muse-remove-plugins":
        if action.payload.get("every_package"):
            which = "every installed plugin"
        else:
            which = f"selected plugins: {', '.join(action.payload['packages'])}"
        return (
            f"muse: inspect: {shlex.join(action.argv)}; uninstall {which} "
            f"from {', '.join(action.payload['marketplaces'])} "
            f"--scope {action.payload['scope']}"
        )
    if action.kind == "drop-muse-lock":
        return f"muse: write: {action.path} drop={action.payload['skill']}"
    if action.kind == "prune-muse-manifest":
        return f"muse: remove if drained: {action.path}"
    if action.kind == "command":
        text = f"{action.client}: command: {shlex.join(action.argv)}"
        if action.stdin is not None:
            text += " stdin=" + action.stdin.replace("\n", "\\n")
        return text
    if action.kind == "symlink":
        return f"{action.client}: symlink: {action.path} -> {action.target}"
    if action.kind == "copy-skill":
        return f"{action.client}: copy: {action.target} -> {action.path}"
    if action.kind in {"write-json", "repo-settings"}:
        return f"{action.client}: write: {action.path}"
    if action.kind == "merge-link":
        return f"{action.client}: write: {action.path} target={action.target} link={action.message}"
    if action.kind == "merge-agy":
        return (
            f"{action.client}: write: {action.path} package={action.message} source={action.target}"
        )
    if action.kind in {"remove", "unlink-skill"}:
        return f"{action.client}: remove: {action.path}"
    if action.kind == "drop-link":
        return f"{action.client}: write: {action.path} drop={action.message}"
    if action.kind == "drop-agy":
        return f"{action.client}: write: {action.path} drop={action.message}"
    if action.kind == "unsupported":
        return f"{action.client} unsupported: {action.message}"
    if action.kind == "skip":
        return f"{action.client}: skip: {action.message}"
    if action.kind == "refuse":
        return f"{action.client}: refuse: {action.message}"
    if action.kind == "note":
        return f"{action.client}: note: {action.message}"
    if action.kind == "fail":
        return f"{action.client}: error: {action.message}"
    if action.kind == "none":
        return f"{action.client}: no legacy placement"
    return f"{action.client}: {action.kind}: {action.message}"


def direct_child(path: Path, root: Path) -> bool:
    """True when ``path`` is a file or directory directly inside ``root``.

    ``resolve`` is not used on ``path`` itself: a symlink's resolved path is the
    catalog or someone else's tree, and that must not become the thing we delete.
    """
    if path.name in ("", ".", ".."):
        return False
    try:
        return path.parent.resolve() == root.resolve()
    except OSError:
        return False


def remove_placement(path: Path, root: Path) -> None:
    if not direct_child(path, root):
        raise InstallError(f"refusing to remove {path}, which is not directly inside {root}", code=1)
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or path.is_file():
        path.unlink()
        return
    if path.is_dir():
        shutil.rmtree(path)
        return
    raise InstallError(f"refusing to remove {path}", code=1)


# --- manifests ----------------------------------------------------------------


def link_manifest(path: Path, schema: str) -> dict:
    document = load_object(path)
    if document is None:
        if path.exists():
            raise InstallError(f"{path} exists and is not a JSON object; not rewriting it")
        return {"schema": schema, "links": []}
    links = document.get("links", [])
    if not isinstance(links, list):
        raise InstallError(f"{path} field links is not a list; not rewriting it")
    document["links"] = [item for item in links if isinstance(item, dict)]
    if "schema" not in document:
        document["schema"] = schema
    return document


def find_link(document: dict, link: str) -> dict | None:
    for item in document["links"]:
        if item.get("link") == link:
            return item
    return None


def record_link(document: dict, target: str, link: str) -> str:
    """``added``, ``present``, or ``blocked`` when an existing entry points elsewhere."""
    current = find_link(document, link)
    if current is None:
        document["links"].append({"target": target, "link": link})
        return "added"
    if current.get("target") == target:
        return "present"
    return "blocked"


def drop_link(document: dict, link: str) -> bool:
    kept = [item for item in document["links"] if item.get("link") != link]
    if len(kept) == len(document["links"]):
        return False
    document["links"] = kept
    return True


def agy_manifest(path: Path) -> dict:
    document = load_object(path)
    if document is None:
        if path.exists():
            raise InstallError(f"{path} exists and is not a JSON object; not rewriting it")
        return {"schema": AGY_SCHEMA, "packages": {}}
    packages = document.get("packages", {})
    if not isinstance(packages, dict):
        raise InstallError(f"{path} field packages is not an object; not rewriting it")
    document["packages"] = packages
    if "schema" not in document:
        document["schema"] = AGY_SCHEMA
    return document


def resolve_agy_company_gemini_dir(
    company_home: str | Path, *, home: Path | None = None
) -> Path:
    """``<company-root>/gemini`` for an explicitly selected company account.

    Mirrors the delegate launcher: ``~`` and relative roots resolve against
    the real home. Fails closed on a degenerate root (the real home, the
    personal Gemini dir, or the filesystem root) and on a symlinked root,
    ``home``, or ``gemini`` component, so a company plan can never resolve
    to the personal ``~/.gemini``.
    """
    real_home = (home or Path.home()).expanduser()
    raw = str(company_home)
    if raw == "~":
        root = real_home
    elif raw.startswith("~/"):
        root = real_home / raw[2:]
    elif Path(raw).is_absolute():
        root = Path(raw)
    else:
        root = real_home / raw
    personal_gemini = real_home / ".gemini"
    resolved_root = root.resolve()
    resolved_personal = personal_gemini.resolve()
    if root == Path(root.anchor) or resolved_root in (
        real_home.resolve(),
        resolved_personal,
    ):
        raise InstallError(
            f"AGY_COMPANY_HOME must not be the real home or personal Gemini dir: {root}"
        )
    for candidate in (root, root / "home", root / "gemini"):
        if candidate.is_symlink():
            raise InstallError(
                f"AGY_COMPANY_HOME must not use a symlinked company root: {root}"
            )
    gemini_dir = root / "gemini"
    resolved_gemini = gemini_dir.resolve()
    if resolved_gemini == resolved_personal or resolved_gemini.is_relative_to(
        resolved_personal
    ):
        raise InstallError(
            f"AGY_COMPANY_HOME must not be the real home or personal Gemini dir: {root}"
        )
    return gemini_dir


def agy_gemini_dir(home: Path, company_gemini_dir: Path | None = None) -> Path:
    return company_gemini_dir if company_gemini_dir is not None else home / ".gemini"


def agy_company_skill_destinations(gemini_dir: Path) -> tuple[Path, Path, str]:
    """Skill destinations inside a company Gemini dir (no vendor state)."""
    return gemini_dir / "skills", gemini_dir / ".infiquetra-skills.json", GEMINI_SCHEMA


# --- install planning ---------------------------------------------------------


def claude_registration(home: Path, name: str) -> dict | None:
    """The marketplace entry, if one exists. ``known_marketplaces.json`` wins over settings."""
    known_path = home / ".claude" / "plugins" / "known_marketplaces.json"
    known = load_object(known_path) or {}
    entry = known.get(name)
    if isinstance(entry, dict):
        return entry
    settings = load_object(home / ".claude" / "settings.json") or {}
    extra = settings.get("extraKnownMarketplaces") or {}
    if isinstance(extra, dict) and isinstance(extra.get(name), dict):
        return extra[name]
    return None


def registration_is_catalog(entry: dict, catalog: Path) -> bool:
    """True when a Claude marketplace entry is this catalog.

    A ``directory`` source must resolve to this checkout. A ``github`` source
    must name this repository, and a ``git`` or ``url`` source must be its URL
    (https or ssh, with or without ``.git``). Repository names compare
    case-insensitively, as GitHub does.
    """
    source = entry.get("source")
    if not isinstance(source, dict):
        return False
    kind = source.get("source")
    if kind == "directory":
        path = source.get("path")
        return isinstance(path, str) and Path(path).resolve() == catalog.resolve()
    if kind == "github":
        value = source.get("repo")
    elif kind in ("git", "url"):
        value = source.get("url")
    else:
        return False
    if not isinstance(value, str):
        return False
    slug = github_repo(value)
    return slug is not None and slug.lower() == CATALOG_SLUG.lower()


def registration_summary(entry: dict) -> str:
    source = entry.get("source")
    if not isinstance(source, dict):
        return "unreadable source"
    kind = source.get("source")
    if kind == "directory" and isinstance(source.get("path"), str):
        return source["path"]
    if isinstance(source.get("url"), str):
        return source["url"]
    if isinstance(source.get("repo"), str):
        return str(source["repo"])
    return str(kind or "unknown source")


def plan_claude(
    packages: list[Package],
    catalog: Path,
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
) -> list[Action]:
    actions: list[Action] = []
    name = marketplace_name(catalog)
    listed = marketplace_plugin_names(catalog)
    entry = claude_registration(home, name)
    if entry is None:
        actions.append(
            command_action(
                "claude",
                ("plugin", "marketplace", "add", CATALOG_SLUG),
                overrides,
                required=required,
            )
        )
    else:
        if registration_is_catalog(entry, catalog):
            actions.append(
                Action(
                    "skip",
                    "claude",
                    message=f"marketplace {name} already registered from {registration_summary(entry)}",
                )
            )
        else:
            actions.append(
                Action(
                    "note",
                    "claude",
                    message=(
                        f"marketplace {name} already registered ({registration_summary(entry)}); "
                        f"not adding a second entry and not retargeting it at {catalog.resolve()}"
                    ),
                )
            )
    listed_packages = [package for package in packages if package.name in listed]
    readbacks = (
        {row.package: row for row in check_claude(listed_packages, catalog, home)}
        if listed_packages
        else {}
    )
    for package in packages:
        if package.name not in listed:
            actions.append(
                Action(
                    "skip",
                    "claude",
                    message=f"{package.name} is not listed in .claude-plugin/marketplace.json",
                )
            )
            continue
        row = readbacks[package.name]
        if row.status == "installed-from-catalog":
            actions.append(
                Action("skip", "claude", message=f"{package.name} already installed from this catalog")
            )
            continue
        if row.status == "installed-from-elsewhere":
            actions.append(
                Action("skip", "claude", message=elsewhere_skip_message(package.name, row.source))
            )
            continue
        actions.append(
            command_action(
                "claude",
                ("plugin", "install", f"{package.name}@{name}"),
                overrides,
                required=required,
            )
        )
    return actions


def _codex_table(header: str) -> tuple[str, str] | None:
    """``(kind, name)`` for a ``[marketplaces.*]`` or ``[plugins.*]`` header."""
    if header.startswith("marketplaces."):
        return ("marketplace", header.split(".", 1)[1].strip().strip('"'))
    if header.startswith("plugins."):
        name = header.split(".", 1)[1].strip()
        if len(name) >= 2 and name[0] == name[-1] == '"':
            name = name[1:-1]
        return ("plugin", name)
    return None


def _quoted_string(line: str) -> str | None:
    _, _, value = line.partition("=")
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return None


def read_codex_config(path: Path) -> tuple[dict[str, str], dict[str, bool]]:
    """Marketplace sources and plugin ``enabled`` flags from Codex's config.

    ``codex plugin marketplace add`` writes ``[marketplaces.<name>]`` with a
    string ``source``. ``codex plugin add`` writes
    ``[plugins."<name>@<marketplace>"]`` with ``enabled = true``. This reads
    those two tables and ignores the rest of the file. A value that is not a
    quoted string, or an ``enabled`` flag that is not ``true`` or ``false``,
    is skipped rather than half-parsed.
    """
    marketplaces: dict[str, str] = {}
    enabled: dict[str, bool] = {}
    if not path.is_file():
        return marketplaces, enabled
    kind: str | None = None
    name: str | None = None
    source: str | None = None
    flag: bool | None = None

    def flush() -> None:
        nonlocal source, flag
        if kind == "marketplace" and name is not None and source is not None:
            marketplaces[name] = source
        if kind == "plugin" and name is not None and flag is not None:
            enabled[name] = flag
        source = None
        flag = None

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            flush()
            parsed = _codex_table(line[1:-1].strip())
            kind, name = parsed if parsed is not None else (None, None)
            continue
        if kind == "marketplace" and (line.startswith("source ") or line.startswith("source=")):
            source = _quoted_string(line)
            continue
        if kind == "plugin" and (line.startswith("enabled ") or line.startswith("enabled=")):
            value = line.partition("=")[2].strip().lower()
            if value in {"true", "false"}:
                flag = value == "true"
    flush()
    return marketplaces, enabled


def codex_source_is_catalog(recorded: str, catalog: Path) -> bool:
    """True when a marketplace ``source`` is this checkout.

    Codex records the absolute path. On macOS that path has ``/tmp`` resolved
    to ``/private/tmp``, so both sides are resolved before they are compared.
    """
    if not recorded.startswith("/"):
        return False
    try:
        return Path(recorded).resolve() == catalog.resolve()
    except OSError:
        return False


def _codex_marketplace(catalog: Path) -> tuple[Path, dict, str, set[str]]:
    path = catalog / ".agents" / "plugins" / "marketplace.json"
    document = load_json(path)
    if not isinstance(document, dict):
        raise InstallError(
            f"{path} is missing; Codex installs from that marketplace file. "
            "Run python3 scripts/sync_codex_packaging.py"
        )
    name = document.get("name")
    if not isinstance(name, str) or not name.strip():
        raise InstallError(f"{path} is missing a name")
    entries = document.get("plugins")
    if not isinstance(entries, list):
        raise InstallError(f"{path} plugins is not a list")
    listed = {
        entry["name"]
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
    return path, document, name, listed


def _other_codex_source(
    package: str,
    marketplace: str,
    marketplaces: dict[str, str],
    enabled: dict[str, bool],
) -> str:
    for plugin_id, flag in enabled.items():
        if flag is not True:
            continue
        plugin_name, separator, other = plugin_id.partition("@")
        if separator and plugin_name == package and other != marketplace:
            return marketplaces.get(other, other)
    return ""


def codex_package_hooks(package: Package) -> dict:
    try:
        return sync_codex_packaging.package_hooks(package.root)
    except sync_codex_packaging.PackagingError as error:
        raise InstallError(str(error)) from error


def codex_hook_script(hook: dict) -> Path | None:
    """Identify the script in a catalog command without interpreting shell text."""
    if hook.get("type") != "command" or not isinstance(hook.get("command"), str):
        return None
    command = hook["command"]
    quoted = re.fullmatch(r'(?:exec )?python3(?: -S)? "((?:\\.|[^"\\])*)"', command)
    if quoted:
        value = re.sub(r'\\([\\"$`])', r'\1', quoted[1])
    else:
        try:
            argv = shlex.split(command)
        except ValueError:
            return None
        if argv[:1] == ["exec"]:
            argv = argv[1:]
        if argv[:-1] not in (["python3"], ["python3", "-S"]):
            return None
        value = argv[-1]
    path = Path(value)
    return path if path.is_absolute() else None


def codex_hooks_document(path: Path) -> dict:
    if not path.exists():
        return {"hooks": {}}
    document = load_object(path)
    if document is None or not isinstance(document.get("hooks", {}), dict):
        raise InstallError(f"{path}: expected an object with hook event arrays")
    for groups in document.setdefault("hooks", {}).values():
        if not isinstance(groups, list) or any(
            not isinstance(group, dict) or not isinstance(group.get("hooks", []), list)
            or not all(isinstance(hook, dict) for hook in group.get("hooks", []))
            for group in groups
        ):
            raise InstallError(f"{path}: malformed hook event array")
    return document


def merge_codex_hooks(events: dict, desired: dict) -> bool:
    changed = False
    for event, templates in desired.items():
        groups = events.setdefault(event, [])
        for template in templates:
            wanted = {codex_hook_script(h): h for h in template["hooks"]}
            matches = [g for g in groups if any(codex_hook_script(h) in wanted
                                                for h in g.get("hooks", []))]
            if not matches:
                groups.append(template)
                changed = True
                continue
            if len(matches) > 1:
                raise InstallError(f"multiple {event} groups contain the same catalog scripts")
            group = matches[0]
            handlers = group["hooks"]
            if group.get("matcher") != template["matcher"]:
                if any(codex_hook_script(h) not in wanted for h in handlers):
                    raise InstallError(f"cannot change a shared {event} matcher for a catalog hook")
                group["matcher"] = template["matcher"]
                changed = True
            for index, hook in enumerate(handlers):
                replacement = wanted.pop(codex_hook_script(hook), None)
                if replacement is not None and hook != replacement:
                    handlers[index] = replacement
                    changed = True
            if wanted:
                handlers.extend(wanted.values())
                changed = True
    return changed


def prune_codex_hooks(events: dict, roots: list[str]) -> bool:
    changed = False
    for event, groups in events.items():
        # Work backwards so a retired suffix can disappear completely. An
        # interior group must keep its slot in Codex's positional trust keys.
        for index in reversed(range(len(groups))):
            handlers = groups[index].get("hooks", [])
            removed = [i for i, h in enumerate(handlers)
                       if (script := codex_hook_script(h)) is not None
                       and any(script.is_relative_to(root) and script.resolve().is_relative_to(root)
                               for root in roots)]
            if not removed:
                continue
            if removed != list(range(removed[0], len(handlers))):
                raise InstallError(f"cannot prune {event} group {index} without moving a user hook")
            del handlers[removed[0]:]
            if not handlers and index == len(groups) - 1:
                groups.pop()
            changed = True
    return changed


def codex_hooks_action(home: Path, *, desired: dict | None = None,
                       prune: list[str] | None = None) -> list[Action]:
    path = home / ".codex" / "hooks.json"
    desired, prune = desired or {}, prune or []
    if not (desired or prune):
        return []
    events = codex_hooks_document(path)["hooks"]
    if not (merge_codex_hooks(events, desired) or prune_codex_hooks(events, prune)):
        return []
    return [Action("codex-hooks", "codex", path=str(path),
                   payload={"desired": desired, "prune": prune},
                   message=(f"update {path}; review hook trust at the next Codex session start "
                            "and approve new or changed hooks"))]


def write_codex_hooks(action: Action) -> None:
    import fcntl

    path = Path(action.path)
    path.parent.mkdir(parents=True, exist_ok=True)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        document = codex_hooks_document(path)
        if not (merge_codex_hooks(document["hooks"], action.payload["desired"])
                or prune_codex_hooks(document["hooks"], action.payload["prune"])):
            return
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as staged:
            temporary = Path(staged.name)
            try:
                json.dump(document, staged, indent=2)
                staged.write("\n")
                staged.flush()
                if path.exists():
                    shutil.copymode(path, temporary)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
    finally:
        os.close(directory)


def plan_codex_install(
    packages: list[Package],
    catalog: Path,
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
) -> list[Action]:
    """Register this checkout, then enable each package the marketplace lists.

    ``plugin add`` takes ``name@marketplace`` and no path. When that
    marketplace name already points somewhere else, adding the plugin would
    install that other checkout, so the plugin command is skipped.
    """
    _path, _document, name, listed = _codex_marketplace(catalog)
    marketplaces, enabled = read_codex_config(home / ".codex" / "config.toml")
    recorded = marketplaces.get(name)
    registered_here = recorded is not None and codex_source_is_catalog(recorded, catalog)
    actions: list[Action] = []
    if recorded is None:
        actions.append(
            command_action(
                "codex",
                ("plugin", "marketplace", "add", str(catalog.resolve())),
                overrides,
                required=required,
            )
        )
    elif registered_here:
        actions.append(
            Action(
                "skip",
                "codex",
                message=f"marketplace {name} already registered at {recorded}",
            )
        )
    else:
        actions.append(
            Action(
                "note",
                "codex",
                message=(
                    f"marketplace {name} already registered at {recorded}; "
                    f"not adding a second entry and not retargeting it at {catalog.resolve()}"
                ),
            )
        )
    for package in packages:
        if package.name not in listed:
            actions.append(
                Action(
                    "skip",
                    "codex",
                    message=f"{package.name} is not listed in .agents/plugins/marketplace.json",
                )
            )
            continue
        if recorded is not None and not registered_here:
            actions.append(
                Action(
                    "skip",
                    "codex",
                    message=(
                        f"{package.name} is not installed from this checkout because "
                        f"marketplace {name} points at {recorded}"
                    ),
                )
            )
            continue
        plugin_id = f"{package.name}@{name}"
        hook_actions = codex_hooks_action(home, desired=codex_package_hooks(package))
        if registered_here and enabled.get(plugin_id) is True:
            actions.append(Action("skip", "codex", message=f"{plugin_id} already enabled"))
        else:
            install = command_action("codex", ("plugin", "add", plugin_id), overrides,
                                     required=required)
            for hook_action in hook_actions:
                hook_action.prerequisite = install.argv
            actions.append(install)
        actions.extend(hook_actions)
    return actions


def cursor_cache(home: Path, repo_dir: str) -> Path:
    return home / ".cursor" / "plugins" / "marketplaces" / "github.com" / "infiquetra" / repo_dir


def cursor_has_manifest(root: Path) -> bool:
    if not root.is_dir():
        return False
    if (root / ".claude-plugin" / "marketplace.json").is_file():
        return True
    for child in root.iterdir():
        if child.is_dir() and (child / ".claude-plugin" / "marketplace.json").is_file():
            return True
    return False


def plan_cursor(
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
) -> list[Action]:
    cache = cursor_cache(home, "infiquetra-agent-plugins")
    note = Action("note", "cursor", message=CURSOR_MARKETPLACE_NOTE)
    if cursor_has_manifest(cache):
        return [
            note,
            Action(
                "skip",
                "cursor",
                message=f"marketplace cache already has a manifest under {cache}",
            ),
        ]
    return [
        note,
        command_action(
            "cursor",
            ("plugin", "marketplace", "add", CATALOG_GIT_URL),
            overrides,
            required=required,
        ),
    ]


def plan_grok(
    packages: list[Package],
    catalog: Path,
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
) -> list[Action]:
    """``plugin install`` refuses a name that is already installed."""
    actions: list[Action] = []
    readbacks = {row.package: row for row in check_grok(packages, home, catalog)} if packages else {}
    for package in packages:
        row = readbacks[package.name]
        if row.status == "installed-from-catalog":
            actions.append(
                Action("skip", "grok", message=f"{package.name} already installed from this catalog")
            )
            continue
        if row.status == "installed-from-elsewhere":
            actions.append(
                Action("skip", "grok", message=elsewhere_skip_message(package.name, row.source))
            )
            continue
        actions.append(
            command_action(
                "grok",
                ("plugin", "install", str(package.root), "--trust"),
                overrides,
                required=required,
            )
        )
    return actions


def plan_agy(
    packages: list[Package],
    catalog: Path,
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
    company_gemini_dir: Path | None = None,
) -> list[Action]:
    """Install the package directory, unless a copy we did not record is already there.

    Agy drops the package at ``~/.gemini/config/plugins/<name>/`` and does not
    record where it came from. Several of those directories on a real machine
    belong to the Antigravity marketplace, which uses the same folder and is
    not this catalog. Replacing an unsourced directory would delete that copy.
    """
    actions: list[Action] = []
    plugins_root = agy_gemini_dir(home, company_gemini_dir) / "config" / "plugins"
    manifest = plugins_root / ".infiquetra-install.json"
    document = agy_manifest(manifest) if manifest.is_file() else {"packages": {}}
    recorded_packages = document.get("packages") if isinstance(document.get("packages"), dict) else {}
    for package in packages:
        recorded = recorded_packages.get(package.name)
        source = recorded.get("source") if isinstance(recorded, dict) else ""
        if not isinstance(source, str):
            source = ""
        directory = plugins_root / package.name
        if directory.exists() and is_catalog_source(source, catalog):
            actions.append(
                Action("skip", "agy", message=f"{package.name} already installed from this catalog")
            )
            continue
        if directory.exists() and not is_catalog_source(source, catalog):
            if is_dedicated_source(source):
                message = f"{directory} records {source}, a dedicated repository"
            elif source:
                message = f"{directory} already records {source}"
            else:
                message = (
                    f"{directory} exists and has no source manifest; not replacing an unsourced copy"
                )
            actions.append(Action("skip", "agy", message=message))
            continue
        actions.append(
            command_action(
                "agy",
                ("plugin", "install", str(package.root)),
                overrides,
                required=required,
            )
        )
        actions.append(
            Action(
                "merge-agy",
                "agy",
                path=str(manifest),
                target=str(package.root),
                message=package.name,
            )
        )
    return actions


def skill_destinations(client: str, home: Path) -> tuple[Path, Path, str]:
    """``(skills directory, manifest path, schema)`` for one skill-scoped client."""
    if client == "opencode":
        root = home / ".config" / "opencode"
        return root / "skills", root / ".infiquetra-plugins.json", OPENCODE_SCHEMA
    if client == "hermes":
        root = home / ".hermes"
        return root / "skills", root / ".infiquetra-skills.json", HERMES_SCHEMA
    if client == "muse":
        root = home / ".config" / "muse"
        return root / "skills", root / ".infiquetra-skills.json", MUSE_SCHEMA
    raise InstallError(f"{client} is not skill-scoped")  # pragma: no cover


def existing_link_blocks(dest: Path, target: Path) -> str | None:
    """A destination we must not replace. None when we may create or keep the link."""
    if dest.is_symlink():
        try:
            if dest.resolve() == target.resolve():
                return None
        except OSError:
            return f"{dest} is a broken symlink"
        return f"{dest} already points at {dest.readlink()}"
    if dest.exists():
        return f"{dest} exists and is not a symlink to {target}"
    return None


def plan_symlink_client(
    client: str,
    packages: list[Package],
    home: Path,
    destinations: tuple[Path, Path, str] | None = None,
) -> list[Action]:
    skills_root, manifest_path, schema = destinations or skill_destinations(client, home)
    document = link_manifest(manifest_path, schema)
    actions: list[Action] = []
    for package in packages:
        if not package.skills:
            actions.append(Action("skip", client, message=f"{package.name} has no skill units"))
            continue
        for skill in package.skills:
            dest = skills_root / skill.name
            target = skill.resolve()
            blocked = existing_link_blocks(dest, target)
            if blocked:
                actions.append(Action("skip", client, message=blocked))
                continue
            already_recorded = find_link(document, str(dest))
            if _resolves_to(dest, target) and (
                already_recorded is not None and already_recorded.get("target") == str(target)
            ):
                actions.append(
                    Action("skip", client, message=f"{skill.name} already installed from this catalog")
                )
                continue
            if not _resolves_to(dest, target):
                actions.append(Action("symlink", client, path=str(dest), target=str(target)))
            state = record_link(document, str(target), str(dest))
            if state == "blocked":
                current = find_link(document, str(dest))
                recorded = current.get("target") if current else "something else"
                actions.append(
                    Action(
                        "skip",
                        client,
                        message=f"manifest already records {dest} -> {recorded}",
                    )
                )
                continue
            if state == "added":
                actions.append(
                    Action(
                        "merge-link",
                        client,
                        path=str(manifest_path),
                        target=str(target),
                        message=str(dest),
                        schema=schema,
                    )
                )
    return actions


def plan_agy_company_skills(
    packages: list[Package], company_gemini_dir: Path, home: Path
) -> list[Action]:
    """Plan catalog skill symlinks into a company Gemini dir (planning only)."""
    return plan_symlink_client(
        "agy", packages, home, destinations=agy_company_skill_destinations(company_gemini_dir)
    )


def _resolves_to(dest: Path, target: Path) -> bool:
    try:
        return dest.resolve() == target.resolve()
    except OSError:
        return False


def muse_packages(catalog: Path, packages: list[Package], *, filtered: bool) -> list[Package]:
    """Selection comes from the staging contract, including command-only packages."""
    try:
        applicable = {path.name for path in sync_marketplace.muse_applicable_packages(catalog)}
    except sync_marketplace.MarketplaceError as error:
        raise InstallError(f"muse: {error}") from error
    refused = [package.name for package in packages if package.name not in applicable]
    if filtered and refused:
        raise InstallError("not installable in Muse: " + ", ".join(refused))
    return [package for package in packages if package.name in applicable]


def muse_json(action: Action) -> dict:
    try:
        document = json.loads(run_command(action))
    except json.JSONDecodeError as error:
        raise InstallError("muse: expected JSON from " + shlex.join(action.argv), code=1) from error
    if not isinstance(document, dict):
        raise InstallError("muse: expected a JSON object", code=1)
    return document


def muse_legacy_skills(
    packages: list[Package],
    catalog: Path,
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
) -> list[Action]:
    """Remove selected skills only when an installer sidecar or Muse lock proves custody."""
    skills_root, manifest_path, schema = skill_destinations("muse", home)
    document = link_manifest(manifest_path, schema) if manifest_path.is_file() else {"links": []}
    lock_path = skills_root / ".muse" / "lock.json"
    lock = load_object(lock_path) or {}
    locked = lock.get("skills", {})
    if not isinstance(locked, dict):
        raise InstallError(f"{lock_path}: skills must be an object")
    selected = {skill.name for package in packages for skill in package.skills}
    actions: list[Action] = []
    for name in sorted(selected):
        dest = skills_root / name
        entry = find_link(document, str(dest))
        target = entry.get("target", "") if entry else ""
        locked_entry = locked.get(name, {})
        source = locked_entry.get("source", {}) if isinstance(locked_entry, dict) else {}
        locked_target = source.get("path", "") if isinstance(source, dict) else ""
        sources = [value for value in (target, locked_target) if isinstance(value, str) and value]
        proven = bool(sources) and all(
            is_legacy_source(value) or is_catalog_source(value, catalog) for value in sources
        )
        if not proven:
            if dest.exists() or dest.is_symlink():
                actions.append(
                    Action(
                        "refuse",
                        "muse",
                        message=f"{dest} has no manifest entry or lock source proving Infiquetra custody",
                    )
                )
            continue
        if dest.exists() or dest.is_symlink():
            actions.append(
                command_action(
                    "muse",
                    ("skills", "uninstall", name),
                    overrides,
                    required=required,
                )
            )
        actions.append(Action("remove", "muse", path=str(dest), target=str(skills_root)))
        if entry:
            actions.append(
                Action(
                    "drop-link",
                    "muse",
                    path=str(manifest_path),
                    message=str(dest),
                    schema=schema,
                )
            )
        if name in locked:
            actions.append(
                Action("drop-muse-lock", "muse", path=str(lock_path), payload={"skill": name})
            )
    if manifest_path.is_file():
        actions.append(
            Action("prune-muse-manifest", "muse", path=str(manifest_path), schema=schema)
        )
    return actions


def muse_registrations(home: Path) -> dict[str, dict]:
    return muse_cli.registry_entries(load_object(home / muse_cli.MUSE_REGISTRY_RELATIVE) or {})


def muse_remove_action(
    packages: list[Package],
    home: Path,
    registrations: dict,
    aliases: list[str],
    overrides: dict[str, str],
    *,
    required: bool,
    remove_empty: bool,
    every_package: bool = False,
) -> Action:
    """Uninstall plugins attributed to ``aliases``: the selected ones, or all with ``every_package``."""
    inspect = command_action("muse", ("plugins", "list", "--json"), overrides, required=required)
    return Action(
        "muse-remove-plugins",
        "muse",
        argv=inspect.argv,
        fatal=True,
        payload={
            "packages": [p.name for p in packages],
            "scope": "user",
            "registrations": registrations,
            "marketplaces": aliases,
            "home": str(home),
            "remove_empty": remove_empty,
            "every_package": every_package,
        },
    )


def _muse_selection_is_narrow(catalog: Path, applicable: list[Package]) -> bool:
    """True when this run is not staging every Muse-applicable package.

    A lean seat passes reviews, plan, and investigate. Staging must record
    that narrower set so a later full stage is not what this run writes, and
    so unselected active packages already installed are left alone.
    """
    try:
        everything = {path.name for path in sync_marketplace.muse_applicable_packages(catalog)}
    except sync_marketplace.MarketplaceError as error:
        raise InstallError(f"muse: {error}") from error
    return {package.name for package in applicable} != everything


def _is_catalog_staging(source: str, catalog: Path, staging_dir: Path) -> bool:
    """True when a registered source is this catalog's own Muse staging directory.

    Either it is the requested or default staging directory, or the custody
    marker the installer writes names this catalog. A path that merely looks
    similar is not proof.
    """
    if not source or not Path(source).is_absolute():
        return False
    resolved = Path(source).resolve()
    ours = {staging_dir.resolve(), (catalog / sync_marketplace.MUSE_STAGING_DEFAULT).resolve()}
    if resolved in ours:
        return True
    try:
        marker = load_object(resolved / sync_marketplace.MUSE_STAGING_MARKER)
    except InstallError:
        return False
    return (
        isinstance(marker, dict)
        and marker.get("version") == 1
        and marker.get("catalog") == str(catalog.resolve())
    )


def plan_muse_retired_alias(
    entries: dict[str, dict],
    catalog: Path,
    home: Path,
    staging_dir: Path,
    overrides: dict[str, str],
    *,
    required: bool,
) -> list[Action]:
    """Migrate this catalog's projection off the retired marketplace name.

    Earlier installers registered the staging directory as
    ``infiquetra-claude-plugins``. When that registration's source is this
    catalog's staging directory, its installed bundles and the registration go
    through Muse's own commands, and the caller registers the new name next. A
    registration with that name from any other source is reported and left alone.
    """
    alias = muse_cli.MUSE_RETIRED_MARKETPLACE_ALIAS
    entry = entries.get(alias)
    if entry is None:
        return []
    source = muse_cli.registration_source(entry)
    if not _is_catalog_staging(source, catalog, staging_dir):
        return [
            Action(
                "note",
                "muse",
                message=(
                    f"marketplace {alias} is registered from {source or 'an unknown source'}, "
                    "which is not this catalog's staging directory; left untouched. "
                    "If it points at the retired repository, --uninstall-legacy removes it"
                ),
            )
        ]
    remove = command_action(
        "muse", ("plugins", "marketplace", "remove", alias), overrides, required=required
    )
    remove.fatal = True
    return [
        muse_remove_action(
            [],
            home,
            {alias: entry},
            [alias],
            overrides,
            required=required,
            remove_empty=False,
            every_package=True,
        ),
        remove,
    ]


def plan_muse(
    packages: list[Package],
    catalog: Path,
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
    options: InstallOptions,
) -> list[Action]:
    if options.scope != "user":
        raise InstallError("Muse marketplace installation supports only user scope")
    applicable = muse_packages(
        catalog, packages, filtered=options.filtered and not options.allow_inapplicable
    )
    excluded = [p for p in packages if p not in applicable]
    actions = [
        Action(
            "not-applicable",
            "muse",
            payload={"package": p.name, "reason": package_applicability("muse", p)},
        )
        for p in excluded
    ]
    if not applicable:
        return actions
    staging_dir = (
        options.staging_dir or catalog / sync_marketplace.MUSE_STAGING_DEFAULT
    ).absolute()
    actions.append(
        Action(
            "stage-muse",
            "muse",
            path=str(staging_dir),
            fatal=True,
            payload={
                "catalog": str(catalog),
                "packages": [p.name for p in applicable],
                "filtered": options.filtered or _muse_selection_is_narrow(catalog, applicable),
            },
        )
    )
    entries = muse_registrations(home)
    actions.extend(
        plan_muse_retired_alias(
            entries, catalog, home, staging_dir, overrides, required=required
        )
    )
    alias = muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS
    entry = entries.get(alias)
    recorded = muse_cli.registration_source(entry or {})
    same = (
        bool(recorded)
        and Path(recorded).is_absolute()
        and Path(recorded).resolve() == staging_dir.resolve()
    )
    if entry and not same:
        actions.append(
            muse_remove_action(
                applicable, home, entries, [alias], overrides, required=required, remove_empty=False
            )
        )
        remove = command_action(
            "muse", ("plugins", "marketplace", "remove", alias), overrides, required=required
        )
        remove.fatal = True
        actions.append(remove)
    if options.uninstall_legacy:
        actions.extend(
            plan_uninstall(
                "muse", applicable, catalog, home, overrides, required=required, options=options
            )
        )
    argv = (
        ("plugins", "marketplace", "update", alias)
        if same
        else ("plugins", "marketplace", "add", str(staging_dir))
    )
    register = command_action("muse", argv, overrides, required=required)
    register.fatal = True
    actions.append(register)
    for package in applicable:
        actions.append(
            command_action(
                "muse",
                ("plugins", "install", f"{package.name}@{alias}"),
                overrides,
                required=required,
            )
        )
    return actions


def check_muse(
    packages: list[Package],
    catalog: Path,
    home: Path,
    staging_dir: Path | None,
    overrides: dict[str, str],
) -> list[Readback]:
    staging = (staging_dir or catalog / sync_marketplace.MUSE_STAGING_DEFAULT).resolve()
    entries = muse_registrations(home)
    alias = muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS
    source = muse_cli.registration_source(entries.get(alias, {}))
    registered = bool(source) and Path(source).is_absolute() and Path(source).resolve() == staging
    installed = muse_json(
        command_action("muse", ("plugins", "list", "--json"), overrides, required=True)
    )
    available = muse_json(
        command_action(
            "muse", ("plugins", "list", "--available", "--json"), overrides, required=True
        )
    )
    problems = muse_cli.available_problems(available, [p.name for p in packages])
    retired = muse_cli.MUSE_RETIRED_MARKETPLACE_ALIAS
    if retired in entries and _is_catalog_staging(
        muse_cli.registration_source(entries[retired]), catalog, staging
    ):
        problems.append(
            f"muse: this catalog's staging directory is still registered as {retired}; "
            "run install_client.py --client muse --execute to migrate it"
        )
    rows = muse_cli.plugin_rows(installed)
    checked: list[Readback] = []
    for package in packages:
        for skill in package.skills:
            dest = home / ".config/muse/skills" / skill.name
            if dest.is_dir() or dest.is_symlink():
                problems.append(f"muse: standalone skill collides with {package.name}: {dest}")
        matches = [row for row in rows if row["record"]["id"].partition("@")[0] == package.name]
        ours = [
            row
            for row in matches
            if registered
            and muse_cli.source_marketplace(
                row["record"], available, registrations=entries, home=home
            )
            == alias
            and muse_cli.record_source(row["record"])
            and Path(muse_cli.record_source(row["record"])).resolve()
            == (staging / "plugins" / package.name).resolve()
        ]
        if not ours:
            observed = muse_cli.record_source(matches[0]["record"]) if matches else ""
            checked.append(
                Readback(
                    "muse",
                    package.name,
                    "installed-from-elsewhere" if matches else "absent",
                    observed or source,
                    must_match_catalog=True,
                )
            )
            continue
        if (
            len(ours) != 1
            or ours[0]["record"].get("enabled") is not True
            or ours[0].get("valid") is not True
            or ours[0].get("diagnostics") != []
        ):
            problems.append(f"muse: {package.name} must be enabled, valid and have 0 diagnostics")
        checked.append(
            Readback("muse", package.name, "installed-from-catalog", must_match_catalog=True)
        )
    if problems:
        raise InstallError("; ".join(problems), code=1)
    return checked


def plan_install(
    client: str,
    packages: list[Package],
    catalog: Path,
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
    options: InstallOptions | None = None,
) -> list[Action]:
    options = options or InstallOptions()
    selected, notices = partition_packages(client, packages, catalog, options)
    if options.uninstall_legacy and client != "muse":
        return plan_uninstall(
            client, selected, catalog, home, overrides, required=required, options=options
        )
    if client == "claude":
        return notices + plan_claude(selected, catalog, home, overrides, required=required)
    if client == "codex":
        return notices + plan_codex_install(selected, catalog, home, overrides, required=required)
    if client == "cursor":
        return notices + plan_cursor(home, overrides, required=required)
    if client == "grok":
        return notices + plan_grok(selected, catalog, home, overrides, required=required)
    if client == "opencode":
        return notices + plan_symlink_client("opencode", selected, home)
    if client == "hermes":
        return notices + plan_symlink_client("hermes", selected, home)
    if client == "muse":
        return notices + plan_muse(
            selected, catalog, home, overrides, required=required, options=options
        )
    if client == "agy":
        actions = plan_agy(
            selected,
            catalog,
            home,
            overrides,
            required=required,
            company_gemini_dir=options.agy_gemini_dir,
        )
        if options.agy_gemini_dir is not None:
            actions.extend(plan_agy_company_skills(selected, options.agy_gemini_dir, home))
        return notices + actions
    raise InstallError(f"unknown client {client}")  # pragma: no cover


# --- uninstall ----------------------------------------------------------------


def toml_marketplaces(path: Path) -> list[tuple[str, str]]:
    """``(table name, source)`` for ``[marketplaces.*]`` tables with a string ``source``.

    The Codex config this reads is a flat table. Values that are not a single
    quoted string are ignored rather than half-parsed.
    """
    if not path.is_file():
        return []
    found: list[tuple[str, str]] = []
    current: str | None = None
    source: str | None = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            if current is not None and source is not None:
                found.append((current, source))
            source = None
            header = line[1:-1].strip()
            if header.startswith("marketplaces."):
                current = header.split(".", 1)[1].strip().strip('"')
            else:
                current = None
            continue
        if current is None or not line.startswith("source ") and not line.startswith("source="):
            continue
        _, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            source = value[1:-1]
    if current is not None and source is not None:
        found.append((current, source))
    return found


def plan_codex_uninstall(home: Path, overrides: dict[str, str], *, required: bool) -> list[Action]:
    actions: list[Action] = []
    legacy = False
    for name, source in toml_marketplaces(home / ".codex" / "config.toml"):
        if is_dedicated_source(source) or is_dedicated_source(name):
            actions.append(
                Action(
                    "skip",
                    "codex",
                    message=f"marketplace {name} records {source}, a dedicated repository",
                )
            )
            continue
        if is_legacy_source(source):
            legacy = True
            actions.append(
                command_action(
                    "codex",
                    ("plugin", "marketplace", "remove", name),
                    overrides,
                    required=required,
                )
            )
    if not legacy:
        actions.append(Action("none", "codex"))
    return actions


def claude_source_url(entry: dict) -> str:
    source = entry.get("source")
    if not isinstance(source, dict):
        return ""
    for key in ("url", "repo", "path"):
        value = source.get(key)
        if isinstance(value, str):
            return value
    return ""


def plan_claude_uninstall(
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
) -> list[Action]:
    actions: list[Action] = []
    known = load_object(home / ".claude" / "plugins" / "known_marketplaces.json") or {}
    entry = known.get(LEGACY_MARKETPLACE)
    if not isinstance(entry, dict):
        actions.append(Action("none", "claude"))
        return actions
    source = claude_source_url(entry)
    if is_dedicated_source(source):
        actions.append(
            Action(
                "skip",
                "claude",
                message=f"marketplace {LEGACY_MARKETPLACE} records {source}, a dedicated repository",
            )
        )
        actions.append(Action("none", "claude"))
        return actions
    if not is_legacy_source(source):
        actions.append(
            Action(
                "refuse",
                "claude",
                message=(
                    f"marketplace {LEGACY_MARKETPLACE} is registered but its source {source!r} "
                    "is not the infiquetra-claude-plugins git URL"
                ),
            )
        )
        return actions
    installed = load_object(home / ".claude" / "plugins" / "installed_plugins.json") or {}
    plugins = installed.get("plugins") if isinstance(installed.get("plugins"), dict) else {}
    names = sorted(key for key in plugins if key.endswith(f"@{LEGACY_MARKETPLACE}"))
    for plugin_id in names:
        actions.append(
            command_action(
                "claude",
                ("plugin", "uninstall", plugin_id),
                overrides,
                required=required,
            )
        )
    actions.append(
        command_action(
            "claude",
            ("plugin", "marketplace", "remove", LEGACY_MARKETPLACE),
            overrides,
            required=required,
        )
    )
    return actions


def plan_cursor_uninstall(home: Path, overrides: dict[str, str], *, required: bool) -> list[Action]:
    legacy = cursor_cache(home, LEGACY_DIR)
    if not cursor_has_manifest(legacy):
        return [Action("none", "cursor")]
    return [
        command_action(
            "cursor",
            ("plugin", "marketplace", "remove", LEGACY_GIT_URL),
            overrides,
            required=required,
        )
    ]


def grok_entries(home: Path) -> list[tuple[str, str, list[str], str]]:
    """``(repo id, source, plugin names, marketplace name)`` from the Grok registry.

    ``marketplace name`` is ``entry["marketplace"]["source_display_name"]`` when
    present, else empty. A marketplace-backed entry is registered under this
    name, and ``grok plugin marketplace remove <name>`` removes only that
    marketplace's own plugins -- unlike ``grok plugin uninstall <name>``, which
    resolves a bare plugin name to whichever registry entry for it Grok lists
    first, and is not always the one this call means to remove.
    """
    document = load_object(home / ".grok" / "installed-plugins" / "registry.json")
    if not document:
        return []
    repos = document.get("repos")
    if not isinstance(repos, dict):
        return []
    found = []
    for repo_id, entry in repos.items():
        if not isinstance(entry, dict):
            continue
        marketplace = entry.get("marketplace") if isinstance(entry.get("marketplace"), dict) else {}
        source = marketplace.get("source_url_or_path")
        marketplace_name = marketplace.get("source_display_name")
        if not isinstance(marketplace_name, str):
            marketplace_name = ""
        if not isinstance(source, str):
            kind = entry.get("kind") if isinstance(entry.get("kind"), dict) else {}
            source = kind.get("source_path") if isinstance(kind.get("source_path"), str) else ""
        plugins = entry.get("plugins") if isinstance(entry.get("plugins"), dict) else {}
        names = [name for name in plugins if isinstance(name, str)]
        found.append((str(repo_id), source, names, marketplace_name))
    return found


def plan_grok_uninstall(
    home: Path,
    catalog: Path,
    overrides: dict[str, str],
    *,
    required: bool,
) -> list[Action]:
    """Remove a legacy Grok placement without touching a same-named catalog one.

    ``grok plugin uninstall <name>`` resolves a bare name to whichever
    registry entry for it Grok lists first, which after cutover is not always
    the legacy one -- a catalog install can share the same plugin name. A
    marketplace-backed legacy entry is removed by removing its marketplace
    instead (Grok's own help text: "Remove a marketplace source and uninstall
    its plugins"), which only touches that marketplace's own plugins. A
    legacy entry with no marketplace name to remove by is uninstalled by name
    only when no catalog entry shares that name; otherwise the bare name is
    ambiguous and the removal is skipped rather than risking the catalog copy.
    """
    actions: list[Action] = []
    entries = grok_entries(home)
    catalog_named = {
        name
        for _repo_id, source, names, _marketplace_name in entries
        if is_catalog_source(source, catalog)
        for name in names
    }
    removed_marketplaces: set[str] = set()
    removed_names: set[str] = set()
    for _repo_id, source, names, marketplace_name in entries:
        if is_dedicated_source(source):
            actions.append(
                Action("skip", "grok", message=f"source {source} is a dedicated repository")
            )
            continue
        if not is_legacy_source(source):
            continue
        if marketplace_name:
            if marketplace_name in removed_marketplaces:
                continue
            removed_marketplaces.add(marketplace_name)
            actions.append(
                command_action(
                    "grok",
                    ("plugin", "marketplace", "remove", marketplace_name),
                    overrides,
                    required=required,
                )
            )
            continue
        for name in names:
            if name in removed_names:
                continue
            if name in catalog_named:
                actions.append(
                    Action(
                        "skip",
                        "grok",
                        message=(
                            f"{name} is ambiguous between a legacy install and a catalog "
                            "install of that name, and grok plugin uninstall takes a bare "
                            "name; remove the legacy copy by hand"
                        ),
                    )
                )
                continue
            removed_names.add(name)
            actions.append(
                command_action(
                    "grok",
                    ("plugin", "uninstall", name, "--confirm"),
                    overrides,
                    required=required,
                )
            )
    if not removed_marketplaces and not removed_names:
        actions.append(Action("none", "grok"))
    return actions


def plan_agy_uninstall(
    packages: list[Package],
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
    company_gemini_dir: Path | None = None,
) -> list[Action]:
    actions: list[Action] = []
    plugins_root = agy_gemini_dir(home, company_gemini_dir) / "config" / "plugins"
    known = load_object(plugins_root / "known_marketplaces.json") or {}
    for name, entry in sorted(known.items()):
        if not isinstance(entry, dict):
            continue
        source = entry.get("repo") or entry.get("url") or ""
        if not isinstance(source, str):
            source = ""
        nested = entry.get("source")
        if isinstance(nested, dict):
            source = str(nested.get("repo") or nested.get("url") or source)
        if is_dedicated_source(source) or is_dedicated_source(name):
            actions.append(
                Action(
                    "skip",
                    "agy",
                    message=f"marketplace {name} records {source or name}, a dedicated repository",
                )
            )
    manifest_path = plugins_root / ".infiquetra-install.json"
    document = agy_manifest(manifest_path) if manifest_path.is_file() else {"packages": {}}
    packages_field = document.get("packages") if isinstance(document.get("packages"), dict) else {}
    removed = False
    for package in packages:
        recorded = packages_field.get(package.name)
        source = ""
        if isinstance(recorded, dict) and isinstance(recorded.get("source"), str):
            source = recorded["source"]
        directory = plugins_root / package.name
        if is_dedicated_source(source):
            actions.append(Action("skip", "agy", message=f"{package.name} records {source}"))
            continue
        if is_legacy_source(source):
            removed = True
            actions.append(
                command_action(
                    "agy",
                    ("plugin", "uninstall", package.name),
                    overrides,
                    required=required,
                )
            )
            actions.append(Action("drop-agy", "agy", path=str(manifest_path), message=package.name))
            continue
        if directory.exists() and not source:
            actions.append(
                Action(
                    "refuse",
                    "agy",
                    message=f"{directory} has no source manifest; not deleting an unsourced copy",
                )
            )
    if not removed and not any(action.kind in {"refuse", "skip"} for action in actions):
        actions.append(Action("none", "agy"))
    elif not removed and not any(action.kind == "none" for action in actions):
        if not any(action.kind == "refuse" for action in actions):
            actions.append(Action("none", "agy"))
    return actions


def plan_skill_uninstall(
    client: str,
    packages: list[Package],
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
    uninstall_argv,
) -> list[Action]:
    skills_root, manifest_path, schema = skill_destinations(client, home)
    document = link_manifest(manifest_path, schema) if manifest_path.is_file() else {"links": []}
    actions: list[Action] = []
    legacy_links = []
    for item in document.get("links", []):
        if not isinstance(item, dict):
            continue
        target = item.get("target") if isinstance(item.get("target"), str) else ""
        link = item.get("link") if isinstance(item.get("link"), str) else ""
        if is_dedicated_source(target) or is_dedicated_source(link):
            actions.append(
                Action("skip", client, message=f"{link or target} records a dedicated repository")
            )
            continue
        if is_legacy_source(target):
            legacy_links.append((target, link))
    our_names = {skill.name for package in packages for skill in package.skills}
    for target, link in legacy_links:
        if uninstall_argv is not None and link:
            skill_name = Path(link).name
            actions.append(
                command_action(client, uninstall_argv(skill_name), overrides, required=required)
            )
        if link:
            actions.append(Action("remove", client, path=link, target=str(skills_root)))
            actions.append(
                Action("drop-link", client, path=str(manifest_path), message=link, schema=schema)
            )
    for name in sorted(our_names):
        dest = skills_root / name
        if not dest.exists() and not dest.is_symlink():
            continue
        covered = any(isinstance(item, dict) and item.get("link") == str(dest) for item in document.get("links", []))
        if covered:
            continue
        actions.append(
            Action(
                "refuse",
                client,
                message=f"{dest} has no manifest entry; not deleting an unsourced copy",
            )
        )
    if not legacy_links and not any(action.kind == "refuse" for action in actions):
        actions.append(Action("none", client))
    return actions


def plan_uninstall(
    client: str,
    packages: list[Package],
    catalog: Path,
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
    options: InstallOptions | None = None,
) -> list[Action]:
    options = options or InstallOptions()
    if client == "claude":
        return plan_claude_uninstall(home, overrides, required=required)
    if client == "codex":
        return plan_codex_uninstall(home, overrides, required=required)
    if client == "cursor":
        return plan_cursor_uninstall(home, overrides, required=required)
    if client == "grok":
        return plan_grok_uninstall(home, catalog, overrides, required=required)
    if client == "agy":
        return plan_agy_uninstall(
            packages, home, overrides, required=required, company_gemini_dir=options.agy_gemini_dir
        )
    if client == "opencode":
        return plan_skill_uninstall(
            "opencode", packages, home, overrides, required=required, uninstall_argv=None
        )
    if client == "hermes":
        return plan_skill_uninstall(
            "hermes", packages, home, overrides, required=required, uninstall_argv=None
        )
    if client == "muse":
        entries = muse_registrations(home)
        legacy = [
            name
            for name, entry in entries.items()
            if is_legacy_source(muse_cli.registration_source(entry))
        ]
        actions = []
        if legacy:
            actions.append(
                muse_remove_action(
                    packages, home, entries, legacy, overrides, required=required, remove_empty=True
                )
            )
        actions.extend(muse_legacy_skills(packages, catalog, home, overrides, required=required))
        for action in actions:
            action.fatal = True
        return actions
    raise InstallError(f"unknown client {client}")  # pragma: no cover


# --- check --------------------------------------------------------------------


def format_readback(row: Readback) -> str:
    if row.status == "installed-from-elsewhere":
        return f"{row.client} {row.package} installed-from-elsewhere ({row.source})"
    if row.status == "not-applicable":
        return f"{row.client} {row.package} not-applicable ({row.source})"
    return f"{row.client} {row.package} {row.status}"


def rollup_skills(client: str, package: Package, results: list[tuple[str, str]]) -> Readback:
    if not package.skills or not results:
        return Readback(client, package.name, "absent")
    if any(status == "absent" for status, _source in results):
        return Readback(client, package.name, "absent")
    if all(status == "installed-from-catalog" for status, _source in results):
        return Readback(client, package.name, "installed-from-catalog")
    source = next(source for status, source in results if status != "installed-from-catalog")
    return Readback(client, package.name, "installed-from-elsewhere", source or "unsourced")


def classify_dest(dest: Path, target: Path, recorded: str | None, catalog: Path) -> tuple[str, str]:
    if dest.is_symlink():
        try:
            if dest.resolve() == target.resolve():
                return "installed-from-catalog", ""
        except OSError:
            return "installed-from-elsewhere", "broken-symlink"
        return "installed-from-elsewhere", str(dest.readlink())
    if dest.exists():
        if recorded and (is_catalog_source(recorded, catalog) or Path(recorded).resolve() == target.resolve()):
            return "installed-from-catalog", ""
        if recorded:
            return "installed-from-elsewhere", recorded
        return "installed-from-elsewhere", "unsourced"
    return "absent", ""


def recorded_target(manifest_path: Path, link: Path) -> str | None:
    if not manifest_path.is_file():
        return None
    document = load_object(manifest_path) or {}
    links = document.get("links")
    if not isinstance(links, list):
        return None
    for item in links:
        if isinstance(item, dict) and item.get("link") == str(link) and isinstance(item.get("target"), str):
            return item["target"]
    return None


def check_skill_client(
    client: str,
    packages: list[Package],
    home: Path,
    catalog: Path,
    destinations: tuple[Path, Path, str] | None = None,
) -> list[Readback]:
    skills_root, manifest_path, _schema = destinations or skill_destinations(client, home)
    rows = []
    for package in packages:
        results = []
        for skill in package.skills:
            dest = skills_root / skill.name
            recorded = recorded_target(manifest_path, dest)
            results.append(classify_dest(dest, skill.resolve(), recorded, catalog))
        rows.append(rollup_skills(client, package, results))
    return rows


def check_claude(packages: list[Package], catalog: Path, home: Path) -> list[Readback]:
    name = marketplace_name(catalog)
    installed = load_object(home / ".claude" / "plugins" / "installed_plugins.json") or {}
    plugins = installed.get("plugins") if isinstance(installed.get("plugins"), dict) else {}
    settings = load_object(home / ".claude" / "settings.json") or {}
    enabled = settings.get("enabledPlugins") if isinstance(settings.get("enabledPlugins"), dict) else {}
    entry = claude_registration(home, name)
    registered_here = entry is not None and registration_is_catalog(entry, catalog)
    elsewhere = registration_summary(entry) if entry and not registered_here else ""
    rows = []
    for package in packages:
        catalog_id = f"{package.name}@{name}"
        other_ids = sorted(
            key for key in plugins if key.startswith(f"{package.name}@") and key != catalog_id
        )
        has_catalog = catalog_id in plugins and bool(plugins.get(catalog_id))
        if has_catalog and registered_here and enabled.get(catalog_id) is True:
            rows.append(Readback("claude", package.name, "installed-from-catalog"))
            continue
        if has_catalog and elsewhere:
            rows.append(Readback("claude", package.name, "installed-from-elsewhere", elsewhere))
            continue
        if has_catalog and enabled.get(catalog_id) is not True:
            rows.append(
                Readback("claude", package.name, "installed-from-elsewhere", f"{catalog_id} disabled")
            )
            continue
        if other_ids:
            rows.append(Readback("claude", package.name, "installed-from-elsewhere", other_ids[0]))
            continue
        rows.append(Readback("claude", package.name, "absent"))
    return rows


def cached_plugin_names(root: Path) -> set[str]:
    names: set[str] = set()
    manifests = []
    direct = root / ".claude-plugin" / "marketplace.json"
    if direct.is_file():
        manifests.append(direct)
    if root.is_dir():
        for child in root.iterdir():
            candidate = child / ".claude-plugin" / "marketplace.json"
            if child.is_dir() and candidate.is_file():
                manifests.append(candidate)
    for manifest in manifests:
        document = load_object(manifest) or {}
        entries = document.get("plugins")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                names.add(entry["name"])
    return names


def check_cursor(packages: list[Package], home: Path) -> list[Readback]:
    catalog_names = cached_plugin_names(cursor_cache(home, "infiquetra-agent-plugins"))
    legacy_names = cached_plugin_names(cursor_cache(home, LEGACY_DIR))
    rows = []
    for package in packages:
        if package.name in catalog_names:
            rows.append(Readback("cursor", package.name, "installed-from-catalog"))
        elif package.name in legacy_names:
            rows.append(Readback("cursor", package.name, "installed-from-elsewhere", LEGACY_GIT_URL))
        else:
            rows.append(Readback("cursor", package.name, "absent"))
    return rows


def check_grok(packages: list[Package], home: Path, catalog: Path) -> list[Readback]:
    rows = []
    entries = grok_entries(home)
    for package in packages:
        matches = [entry for entry in entries if package.name in entry[2]]
        catalog_match = [entry for entry in matches if is_catalog_source(entry[1], catalog)]
        if catalog_match:
            rows.append(Readback("grok", package.name, "installed-from-catalog"))
            continue
        elsewhere = [entry for entry in matches if entry[1]]
        if elsewhere:
            rows.append(Readback("grok", package.name, "installed-from-elsewhere", elsewhere[0][1]))
            continue
        if matches:
            rows.append(Readback("grok", package.name, "installed-from-elsewhere", "unsourced"))
            continue
        rows.append(Readback("grok", package.name, "absent"))
    return rows


def check_agy_company_skills(
    packages: list[Package], company_gemini_dir: Path, home: Path, catalog: Path
) -> list[Readback]:
    return check_skill_client(
        "agy", packages, home, catalog,
        destinations=agy_company_skill_destinations(company_gemini_dir),
    )


def check_agy(
    packages: list[Package],
    home: Path,
    catalog: Path,
    company_gemini_dir: Path | None = None,
) -> list[Readback]:
    plugins_root = agy_gemini_dir(home, company_gemini_dir) / "config" / "plugins"
    document = load_object(plugins_root / ".infiquetra-install.json") or {}
    recorded = document.get("packages") if isinstance(document.get("packages"), dict) else {}
    rows = []
    for package in packages:
        directory = plugins_root / package.name
        entry = recorded.get(package.name)
        source = entry.get("source") if isinstance(entry, dict) else ""
        if not isinstance(source, str):
            source = ""
        if directory.is_dir() and source and is_catalog_source(source, catalog):
            rows.append(Readback("agy", package.name, "installed-from-catalog"))
        elif source:
            rows.append(Readback("agy", package.name, "installed-from-elsewhere", source))
        elif directory.is_dir():
            rows.append(Readback("agy", package.name, "installed-from-elsewhere", "unsourced"))
        else:
            rows.append(Readback("agy", package.name, "absent"))
    return rows


def check_codex(packages: list[Package], catalog: Path, home: Path) -> list[Readback]:
    """Read ``~/.codex/config.toml``, which is the record both Codex commands write."""
    _path, _document, name, _listed = _codex_marketplace(catalog)
    marketplaces, enabled = read_codex_config(home / ".codex" / "config.toml")
    recorded = marketplaces.get(name)
    registered_here = recorded is not None and codex_source_is_catalog(recorded, catalog)
    rows: list[Readback] = []
    for package in packages:
        plugin_id = f"{package.name}@{name}"
        own = enabled.get(plugin_id)
        if registered_here and own is True:
            if codex_hooks_action(home, desired=codex_package_hooks(package)):
                rows.append(Readback("codex", package.name, "absent", "catalog hooks missing or stale"))
            else:
                rows.append(Readback("codex", package.name, "installed-from-catalog"))
            continue
        if own is False:
            rows.append(
                Readback(
                    "codex",
                    package.name,
                    "installed-from-elsewhere",
                    f"{plugin_id} disabled",
                )
            )
            continue
        if own is True:
            rows.append(
                Readback(
                    "codex",
                    package.name,
                    "installed-from-elsewhere",
                    recorded or plugin_id,
                )
            )
            continue
        other = _other_codex_source(package.name, name, marketplaces, enabled)
        if other:
            rows.append(Readback("codex", package.name, "installed-from-elsewhere", other))
            continue
        rows.append(Readback("codex", package.name, "absent"))
    return rows


def check_client(
    client: str,
    packages: list[Package],
    catalog: Path,
    home: Path,
    overrides: dict[str, str] | None = None,
    options: InstallOptions | None = None,
) -> Readbacks:
    """Readback lines, one per package, in the order ``packages`` was given.

    A package a client cannot hold at all -- a library with no skills and no
    Claude packaging manifest, or, for a skill-scoped client, any package with
    no skill units -- is reported ``not-applicable`` instead of being handed to
    the client-specific reader, which has nothing to read for it and would
    otherwise report a false ``absent``.
    """
    options = options or InstallOptions()
    rows_by_name: dict[str, Readback] = {}
    applicable: list[Package] = []
    for package in packages:
        reason = package_applicability(client, package)
        if reason is None:
            reason = tier_exclusion_reason(client, package, catalog, options)
        if reason is not None:
            rows_by_name[package.name] = Readback(client, package.name, "not-applicable", reason)
        else:
            applicable.append(package)
    if applicable:
        if client == "codex":
            checked = check_codex(applicable, catalog, home)
        elif client == "claude":
            checked = check_claude(applicable, catalog, home)
        elif client == "cursor":
            checked = check_cursor(applicable, home)
        elif client == "grok":
            checked = check_grok(applicable, home, catalog)
        elif client == "agy":
            checked = check_agy(
                applicable, home, catalog,
                company_gemini_dir=(options or InstallOptions()).agy_gemini_dir,
            )
        elif client == "muse":
            checked = check_muse(
                applicable,
                catalog,
                home,
                (options or InstallOptions()).staging_dir,
                overrides or {},
            )
        elif client in SKILL_CLIENTS:
            checked = check_skill_client(client, applicable, home, catalog)
        else:
            raise InstallError(f"unknown client {client}")  # pragma: no cover
        for row in checked:
            rows_by_name[row.package] = row
    return Readbacks([rows_by_name[package.name] for package in packages])


# --- perform ------------------------------------------------------------------


def merge_agy(action: Action) -> None:
    path = Path(action.path)
    document = agy_manifest(path)
    packages = document["packages"]
    current = packages.get(action.message)
    if isinstance(current, dict) and current.get("source") == action.target:
        return
    if isinstance(current, dict) and current.get("source") and current.get("source") != action.target:
        if is_dedicated_source(str(current.get("source"))):
            raise InstallError(
                f"agy manifest already records {action.message} from {current.get('source')}",
                code=1,
            )
    packages[action.message] = {"source": action.target}
    write_json(path, document)


def merge_link_action(action: Action) -> None:
    path = Path(action.path)
    document = link_manifest(path, action.schema)
    state = record_link(document, action.target, action.message)
    if state == "blocked":
        raise InstallError(
            f"{path} already records {action.message} with a different target",
            code=1,
        )
    if state == "added":
        write_json(path, document)


def drop_link_action(action: Action) -> None:
    path = Path(action.path)
    if not path.is_file():
        return
    document = link_manifest(path, action.schema or OPENCODE_SCHEMA)
    if drop_link(document, action.message):
        write_json(path, document)


def drop_agy_action(action: Action) -> None:
    path = Path(action.path)
    if not path.is_file():
        return
    document = agy_manifest(path)
    if action.message in document["packages"]:
        del document["packages"][action.message]
        write_json(path, document)


def perform_muse_removals(action: Action) -> None:
    """Remove selected records proven to belong to the captured registrations."""
    payload = action.payload
    installed = muse_json(Action("command", "muse", argv=action.argv))
    available = muse_json(
        Action("command", "muse", argv=(action.argv[0], "plugins", "list", "--available", "--json"))
    )
    rows = muse_cli.plugin_rows(installed)
    attributed = [
        (
            row["record"],
            muse_cli.source_marketplace(
                row["record"],
                available,
                registrations=payload["registrations"],
                home=Path(payload["home"]),
            ),
        )
        for row in rows
    ]
    removed: set[str] = set()
    for record, alias in attributed:
        name = record["id"].partition("@")[0]
        selected = payload.get("every_package") or name in payload["packages"]
        if selected and name not in removed and alias in payload["marketplaces"]:
            run_command(
                Action(
                    "command",
                    "muse",
                    argv=(
                        action.argv[0],
                        "plugins",
                        "uninstall",
                        f"{name}@{alias}",
                        "--scope",
                        payload["scope"],
                    ),
                    # Older Muse removes by bare name. Only use that fallback
                    # when every record with the name belongs to this marketplace.
                    retry=muse_cli.fallback_argv if all(
                        other["id"].partition("@")[0] != name or owner == alias
                        for other, owner in attributed
                    ) else None,
                )
            )
            removed.add(name)
    if payload["remove_empty"]:
        current = muse_registrations(Path(payload["home"]))
        for alias in payload["marketplaces"]:
            if alias not in current or muse_cli.registration_source(
                current[alias]
            ) != muse_cli.registration_source(payload["registrations"][alias]):
                continue
            remains = any(
                record["id"].partition("@")[0] not in removed and owner == alias
                for record, owner in attributed
            )
            if not remains:
                run_command(
                    Action(
                        "command",
                        "muse",
                        argv=(action.argv[0], "plugins", "marketplace", "remove", alias),
                        retry=muse_cli.fallback_argv,
                    )
                )


def ensure_contained(
    root: Path, path: Path, *, allow_leaf_symlink: bool = False
) -> None:
    """Keep reads and writes under the selected root without following symlinks."""
    if root.is_symlink():
        raise InstallError(f"{root} is a symlink")
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise InstallError(f"{path} is outside {root}") from exc
    root_real = root.resolve()
    current = root
    parts = relative.parts
    for index, part in enumerate(parts):
        current = current / part
        leaf = index == len(parts) - 1
        if current.is_symlink():
            if allow_leaf_symlink and leaf:
                return
            raise InstallError(f"{current} is a symlink; refusing to follow it under {root}")
        if not current.exists():
            continue
        if not leaf and not current.is_dir():
            raise InstallError(f"{current} is not a directory")
        resolved = current.resolve()
        if resolved != root_real and root_real not in resolved.parents:
            raise InstallError(f"{current} resolves to {resolved}, outside {root}")


def _company_path_error(
    root: Path, path: Path, *, allow_leaf_symlink: bool = False
) -> str | None:
    try:
        ensure_contained(root, path, allow_leaf_symlink=allow_leaf_symlink)
    except InstallError as exc:
        return str(exc)
    return None


def _stamp_containment(actions: list[Action], root: Path) -> list[Action]:
    text = str(root)
    for action in actions:
        action.containment = text
    return actions


def _enforce_action_containment(action: Action) -> None:
    if not action.containment:
        return
    root = Path(action.containment)
    if action.target and action.kind != "unlink-skill":
        ensure_contained(root, Path(action.target))
    if action.path:
        ensure_contained(
            root,
            Path(action.path),
            allow_leaf_symlink=action.kind in {"remove", "unlink-skill"},
        )


def perform(action: Action) -> None:
    _enforce_action_containment(action)
    if action.kind == "codex-hooks":
        write_codex_hooks(action)
        return
    if action.kind == "unlink-skill":
        dest = Path(action.path)
        if _symlink_target(dest) != Path(action.target):
            raise InstallError(f"{dest} changed since planning; refusing to unlink")
        dest.unlink()
        return
    if action.kind == "copy-skill":
        dest = Path(action.path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            staged, previous = Path(tmp) / "skill", Path(tmp) / "previous"
            shutil.copytree(action.target, staged, symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
            if dest.exists():
                dest.rename(previous)
            try:
                staged.rename(dest)
            except OSError:
                if previous.exists():
                    previous.rename(dest)
                raise
        return
    if action.kind == "repo-settings":
        dest = Path(action.path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            staged = Path(tmp) / "settings.json"
            write_json(staged, action.payload)
            if dest.exists():
                shutil.copymode(dest, staged)
            staged.replace(dest)
        return
    if action.kind == "not-applicable":
        return
    if action.kind == "fail":
        raise InstallError(action.message, code=1)
    if action.kind == "stage-muse":
        try:
            sync_marketplace.stage_muse_marketplace(
                Path(action.payload["catalog"]),
                Path(action.path),
                packages=action.payload["packages"] if action.payload["filtered"] else None,
                name=muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS,
            )
        except (sync_marketplace.MarketplaceError, OSError) as error:
            raise InstallError(f"muse: {error}", code=1) from error
        return
    if action.kind == "muse-remove-plugins":
        perform_muse_removals(action)
        return
    if action.kind == "drop-muse-lock":
        path = Path(action.path)
        document = load_object(path)
        skill = action.payload["skill"]
        if document and skill in document.get("skills", {}):
            del document["skills"][skill]
            write_json(path, document)
        return
    if action.kind == "prune-muse-manifest":
        path = Path(action.path)
        if path.is_file() and not link_manifest(path, action.schema)["links"]:
            path.unlink()
        return
    if action.kind == "command":
        run_command(action)
        return
    if action.kind == "symlink":
        dest = Path(action.path)
        target = Path(action.target)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_symlink() and _resolves_to(dest, target):
            return
        if dest.exists() or dest.is_symlink():
            raise InstallError(f"refusing to replace {dest}", code=1)
        os.symlink(str(target), str(dest))
        return
    if action.kind == "merge-agy":
        merge_agy(action)
        return
    if action.kind == "merge-link":
        merge_link_action(action)
        return
    if action.kind == "remove":
        remove_placement(Path(action.path), Path(action.target))
        return
    if action.kind == "drop-link":
        drop_link_action(action)
        return
    if action.kind == "drop-agy":
        drop_agy_action(action)
        return
    if action.kind in {"skip", "note", "refuse", "unsupported", "none", "write-json"}:
        return
    raise InstallError(f"unknown action {action.kind}", code=1)  # pragma: no cover


def cursor_check_line() -> str:
    """Truthful Cursor readback: the client registers one repository marketplace."""
    return f"cursor marketplace whole-repository ({CURSOR_MARKETPLACE_NOTE})"


def _owned_source(value: str, catalog: Path) -> bool:
    """True when a recorded source is this catalog or the legacy Claude plugins repo."""
    return bool(value) and (is_catalog_source(value, catalog) or is_legacy_source(value))


def _resolved_path(value: str, base: Path | None = None) -> Path | None:
    if not value:
        return None
    raw = Path(value)
    if not raw.is_absolute():
        if base is None:
            return None
        raw = base / raw
    try:
        return raw.resolve(strict=False)
    except OSError:
        return None


def _retired_relative(parts: tuple[str, ...]) -> bool:
    """True when ``parts`` is a retired package tree or a former saga skill."""
    if len(parts) >= 2 and parts[0] == "plugins" and parts[1] in RETIRED_PACKAGES:
        return True
    if (
        len(parts) >= 4
        and parts[:3] == ("plugins", "saga", "skills")
        and parts[3] in SAGA_SKILL_NAMES
    ):
        return True
    return len(parts) >= 2 and parts[0] == "skills" and parts[1] in SAGA_SKILL_NAMES


def _retired_catalog_path(path: Path, catalog: Path) -> bool:
    """True when `path` lands in a retired package tree inside this checkout.

    A dangling symlink still counts: ``resolve(strict=False)`` keeps the
    missing ``plugins/saga/skills/<name>`` suffix, which is how a deleted
    saga skill is recognized after the package directory is gone.
    """
    try:
        relative = path.resolve(strict=False).relative_to(catalog.resolve())
    except (OSError, ValueError):
        return False
    return _retired_relative(relative.parts)


def _retired_legacy_path(path: Path) -> bool:
    """True when `path` is a retired plugin inside the legacy Claude plugins repo."""
    if not is_legacy_source(str(path)):
        return False
    try:
        resolved = path.resolve(strict=False)
    except OSError:
        return False
    enclosed = _enclosing_git(resolved)
    if enclosed is not None and enclosed[1] == LEGACY_SLUG:
        try:
            return _retired_relative(resolved.relative_to(enclosed[0]).parts)
        except ValueError:
            return False
    parts = resolved.parts
    if LEGACY_DIR not in parts:
        return False
    return _retired_relative(parts[parts.index(LEGACY_DIR) + 1 :])


def _retired_owned_target(path: Path, catalog: Path) -> bool:
    """True when a live symlink target is a retired catalog or legacy-repo path."""
    return _retired_catalog_path(path, catalog) or _retired_legacy_path(path)


def _symlink_target(link: Path) -> Path | None:
    if not link.is_symlink():
        return None
    try:
        raw = os.readlink(link)
    except OSError:
        return None
    return _resolved_path(raw, link.parent)


@dataclass(frozen=True)
class PruneSelection:
    retired: bool = True
    repo_packages: tuple[Package, ...] = ()

    def owns_package(self, name: str, source: str, catalog: Path) -> bool:
        if self.retired and name in RETIRED_PACKAGES:
            return _owned_source(source, catalog)
        for package in self.repo_packages:
            if name == package.name:
                return (github_repo(source, exact=True) == CATALOG_SLUG
                        or _resolved_path(source) in (catalog, package.root))
        return False

    def owns_skill(self, path: Path, catalog: Path) -> bool:
        if self.retired and _retired_owned_target(path, catalog):
            return True
        return any(path in p.skills for p in self.repo_packages)


def plan_prune_skill_tree(
    client: str,
    skills_root: Path,
    manifest_path: Path,
    schema: str,
    catalog: Path,
    selection: PruneSelection = PruneSelection(),
) -> list[Action]:
    """Unlink catalog-owned retired skill symlinks. Foreign and unsourced entries stay."""
    actions: list[Action] = []
    try:
        document = link_manifest(manifest_path, schema) if manifest_path.is_file() else {"links": []}
    except InstallError as exc:
        return [Action("note", client, message=str(exc))]
    removed: set[str] = set()
    for item in document.get("links", []):
        if not isinstance(item, dict):
            continue
        target = item.get("target") if isinstance(item.get("target"), str) else ""
        link = item.get("link") if isinstance(item.get("link"), str) else ""
        base = Path(link).parent if link else None
        recorded = _resolved_path(target, base)
        recorded_owned = recorded is not None and selection.owns_skill(recorded, catalog)
        if link:
            dest = Path(link)
            if dest.is_symlink():
                # The sidecar can still name a retired target after the operator
                # retargets the symlink. The live target decides.
                live = _symlink_target(dest)
                if live is None or not selection.owns_skill(live, catalog):
                    if recorded_owned:
                        actions.append(
                            Action(
                                "skip",
                                client,
                                message=(
                                    f"{dest} points outside catalog ownership; not unlinking"
                                ),
                            )
                        )
                    continue
                if direct_child(dest, skills_root):
                    actions.append(
                        Action("unlink-skill", client, path=str(dest), target=str(live))
                    )
                removed.add(str(dest))
                actions.append(
                    Action(
                        "drop-link", client, path=str(manifest_path), message=link, schema=schema
                    )
                )
                continue
        if recorded_owned and link:
            actions.append(
                Action("drop-link", client, path=str(manifest_path), message=link, schema=schema)
            )
    if skills_root.is_dir():
        for child in sorted(skills_root.iterdir(), key=lambda path: path.name):
            if str(child) in removed or not child.is_symlink():
                continue
            if not direct_child(child, skills_root):
                continue
            resolved = _symlink_target(child)
            if resolved is not None and selection.owns_skill(resolved, catalog):
                actions.append(Action("unlink-skill", client, path=str(child), target=str(resolved)))
    return actions


def plan_prune_claude(
    catalog: Path, home: Path, overrides: dict[str, str], *, required: bool,
    selection: PruneSelection = PruneSelection(),
) -> list[Action]:
    actions: list[Action] = []
    try:
        known = load_object(home / ".claude" / "plugins" / "known_marketplaces.json") or {}
        installed = load_object(home / ".claude" / "plugins" / "installed_plugins.json") or {}
    except InstallError as exc:
        return [Action("note", "claude", message=str(exc))]
    plugins = installed.get("plugins") if isinstance(installed.get("plugins"), dict) else {}
    for plugin_id in sorted(key for key in plugins if isinstance(key, str)):
        name, separator, marketplace = plugin_id.partition("@")
        if not separator:
            continue
        entry = known.get(marketplace)
        source = claude_source_url(entry) if isinstance(entry, dict) else ""
        if not selection.owns_package(name, source, catalog):
            continue
        scope = ()
        if name not in RETIRED_PACKAGES:
            rows = plugins[plugin_id]
            if not isinstance(rows, list) or not any(
                isinstance(row, dict) and row.get("scope") == "user" for row in rows
            ):
                continue
            scope = ("--scope", "user")
        actions.append(
            command_action(
                "claude",
                ("plugin", "uninstall", plugin_id, *scope),
                overrides,
                required=required,
            )
        )
    return actions


def plan_prune_codex(
    catalog: Path, home: Path, overrides: dict[str, str], *, required: bool,
    selection: PruneSelection = PruneSelection(),
) -> list[Action]:
    try:
        marketplaces, enabled = read_codex_config(home / ".codex" / "config.toml")
    except OSError as exc:
        return [Action("note", "codex", message=str(exc))]
    actions: list[Action] = []
    for plugin_id in sorted(enabled):
        name, separator, marketplace = plugin_id.partition("@")
        if not separator:
            continue
        source = marketplaces.get(marketplace, "")
        if not selection.owns_package(name, source, catalog):
            continue
        actions.append(
            command_action(
                "codex", ("plugin", "remove", plugin_id), overrides, required=required
            )
        )
    roots = []
    for package in selection.repo_packages:
        for groups in codex_package_hooks(package).values():
            for group in groups:
                roots.extend(str(codex_hook_script(hook)) for hook in group["hooks"])
    if selection.retired:
        # A retired package has no adapter left to consult. Only its catalog
        # hook directories establish ownership of an old generated command.
        for name in RETIRED_PACKAGES:
            package = catalog.resolve() / "plugins" / name
            roots.extend(str(package / folder) for folder in (
                "scripts/hooks", "com.infiquetra.claude/hooks", "com.infiquetra.codex/hooks",
            ))
    return actions + codex_hooks_action(home, prune=roots)


def plan_prune_grok(
    catalog: Path, home: Path, overrides: dict[str, str], *, required: bool,
    selection: PruneSelection = PruneSelection(),
) -> list[Action]:
    try:
        entries = grok_entries(home)
    except InstallError as exc:
        return [Action("note", "grok", message=str(exc))]
    by_name: dict[str, list[tuple[str, str, list[str], str]]] = {}
    for entry in entries:
        for name in entry[2]:
            by_name.setdefault(name, []).append(entry)
    actions: list[Action] = []
    for name, owners in sorted(by_name.items()):
        # ``grok plugin uninstall <name>`` resolves a bare name to whichever
        # registry entry lists it first, so a foreign plugin of the same name
        # would be the one removed. Skip the name entirely when any copy is
        # unowned.
        owned = [selection.owns_package(name, source, catalog) for _, source, _, _ in owners]
        if not any(owned):
            continue
        if not all(owned):
            actions.append(
                Action(
                    "skip",
                    "grok",
                    message=(
                        f"{name} is installed from an unowned source; "
                        "not uninstalling by bare name"
                    ),
                )
            )
            continue
        actions.append(
            command_action(
                "grok",
                ("plugin", "uninstall", name, "--confirm"),
                overrides,
                required=required,
            )
        )
    return actions


def _agy_plugin_removal_actions(
    catalog: Path, plugins_root: Path, manifest_path: Path, document: dict, selection: PruneSelection
) -> list[Action]:
    recorded = document.get("packages") if isinstance(document.get("packages"), dict) else {}
    actions: list[Action] = []
    for name, entry in recorded.items():
        source = entry.get("source") if isinstance(entry, dict) else ""
        if not isinstance(source, str) or not selection.owns_package(name, source, catalog):
            continue
        directory = plugins_root / name
        if (name not in RETIRED_PACKAGES and directory.is_symlink()
                and _symlink_target(directory) != catalog / "plugins" / name):
            continue
        if (directory.exists() or directory.is_symlink()) and direct_child(directory, plugins_root):
            actions.append(Action("remove", "agy", path=str(directory), target=str(plugins_root)))
        if name in recorded:
            actions.append(Action("drop-agy", "agy", path=str(manifest_path), message=name))
    return actions


def _company_plugins_blocked(
    company_root: Path, plugins_root: Path, manifest_path: Path
) -> str | None:
    """The first symlink or escape on the company plugin tree, if there is one."""
    for probed in (company_root / "config", plugins_root, manifest_path):
        message = _company_path_error(company_root, probed)
        if message:
            return message
    return None


def _company_skills_blocked(
    company_root: Path, skills_root: Path, manifest_path: Path
) -> str | None:
    """The first symlink or escape on the company skill tree, if there is one."""
    for probed in (skills_root, manifest_path):
        message = _company_path_error(company_root, probed)
        if message:
            return message
    return None


def plan_prune_agy(
    catalog: Path, home: Path, company_gemini_dir: Path | None = None,
    selection: PruneSelection = PruneSelection(),
) -> list[Action]:
    """Prune Agy plugins, and company skill links when a company dir is selected.

    Personal ``~/.gemini`` is used only when no company directory is passed.
    A company run checks every descendant directory and manifest under the
    company Gemini root before reading or unlinking it. A symlinked ``config``,
    ``plugins``, ``skills``, or manifest is refused instead of being followed
    into the personal tree. Invalid plugin JSON is reported and does not skip
    the company skill prune.
    """
    plugins_root = agy_gemini_dir(home, company_gemini_dir) / "config" / "plugins"
    manifest_path = plugins_root / ".infiquetra-install.json"
    if company_gemini_dir is None:
        try:
            document = agy_manifest(manifest_path) if manifest_path.is_file() else {"packages": {}}
        except InstallError as exc:
            return [Action("note", "agy", message=str(exc))]
        return _agy_plugin_removal_actions(catalog, plugins_root, manifest_path, document, selection)

    actions: list[Action] = []
    failures: list[str] = []
    plugin_error = _company_plugins_blocked(company_gemini_dir, plugins_root, manifest_path)
    if plugin_error:
        failures.append(plugin_error)
    else:
        try:
            document = agy_manifest(manifest_path) if manifest_path.is_file() else {"packages": {}}
        except InstallError as exc:
            failures.append(str(exc))
            document = None
        if document is not None:
            actions.extend(
                _stamp_containment(
                    _agy_plugin_removal_actions(catalog, plugins_root, manifest_path, document, selection),
                    company_gemini_dir,
                )
            )
    skills, skill_manifest, schema = agy_company_skill_destinations(company_gemini_dir)
    skill_error = _company_skills_blocked(company_gemini_dir, skills, skill_manifest)
    if skill_error:
        failures.append(skill_error)
    else:
        actions.extend(
            _stamp_containment(
                plan_prune_skill_tree("agy", skills, skill_manifest, schema, catalog, selection),
                company_gemini_dir,
            )
        )
    actions.extend(Action("fail", "agy", message=message) for message in failures)
    return actions


def plan_prune_muse_staging(catalog: Path) -> list[Action]:
    """Remove retired bundles only when the staging marker names this catalog."""
    staging = catalog / sync_marketplace.MUSE_STAGING_DEFAULT
    plugins = staging / "plugins"
    if not plugins.is_dir():
        return []
    try:
        owned = sync_marketplace.muse_staging_ownership(catalog, staging)
    except sync_marketplace.MarketplaceError as exc:
        return [
            Action(
                "note",
                "muse",
                message=f"staging is not catalog-owned; not removing bundles ({exc})",
            )
        ]
    actions: list[Action] = []
    for name in RETIRED_PACKAGES:
        if name not in owned:
            continue
        directory = plugins / name
        if (directory.exists() or directory.is_symlink()) and direct_child(directory, plugins):
            actions.append(Action("remove", "muse", path=str(directory), target=str(plugins)))
    return actions


def plan_prune_muse_installations(
    catalog: Path,
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
) -> list[Action]:
    """Uninstall retired Muse plugins whose marketplace source is owned.

    A marketplace registered from this catalog keeps its registration, because
    that same marketplace still hosts the active packages. A marketplace whose
    source is the legacy repository is removed after its retired plugins are
    uninstalled. A foreign marketplace is left alone, including a retired name
    installed from it.
    """
    try:
        entries = muse_registrations(home)
    except (InstallError, muse_cli.MuseCLIError) as exc:
        return [Action("note", "muse", message=str(exc))]
    actions: list[Action] = []
    for alias, entry in sorted(entries.items()):
        source = muse_cli.registration_source(entry)
        if not _owned_source(source, catalog):
            continue
        for name in RETIRED_PACKAGES:
            actions.append(
                command_action(
                    "muse",
                    ("plugins", "uninstall", f"{name}@{alias}", "--scope", "user"),
                    overrides,
                    required=required,
                )
            )
        if is_legacy_source(source) and not is_catalog_source(source, catalog):
            actions.append(
                command_action(
                    "muse",
                    ("plugins", "marketplace", "remove", alias),
                    overrides,
                    required=required,
                )
            )
    return actions


def plan_prune_qwen_extensions(catalog: Path, home: Path) -> list[Action]:
    extensions = home / ".qwen" / "extensions"
    if not extensions.is_dir():
        return []
    actions: list[Action] = []
    for name in RETIRED_PACKAGES:
        directory = extensions / name
        record = directory / ".qwen-extension-install.json"
        try:
            document = load_object(record) if record.is_file() else None
        except InstallError as exc:
            actions.append(Action("note", "qwen", message=str(exc)))
            continue
        source = document.get("source") if isinstance(document, dict) else ""
        if not isinstance(source, str) or not _owned_source(source, catalog):
            continue
        if direct_child(directory, extensions):
            actions.append(Action("remove", "qwen", path=str(directory), target=str(extensions)))
    return actions


def plan_prune_gemini(catalog: Path, home: Path) -> list[Action]:
    """Retired Gemini CLI skill links under the personal ``~/.gemini`` tree."""
    return plan_prune_skill_tree(
        "gemini",
        home / ".gemini" / "skills",
        home / ".gemini" / ".infiquetra-skills.json",
        GEMINI_SCHEMA,
        catalog,
    )


def plan_prune_client(
    client: str,
    catalog: Path,
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
    company_gemini_dir: Path | None = None,
    selection: PruneSelection = PruneSelection(),
) -> list[Action]:
    if client == "claude":
        return plan_prune_claude(catalog, home, overrides, required=required, selection=selection)
    if client == "codex":
        return plan_prune_codex(catalog, home, overrides, required=required, selection=selection)
    if client == "cursor":
        return [
            Action(
                "note",
                "cursor",
                message="pruning leaves the marketplace cache in place; " + CURSOR_MARKETPLACE_NOTE,
            )
        ]
    if client == "grok":
        return plan_prune_grok(catalog, home, overrides, required=required, selection=selection)
    if client in SKILL_CLIENTS:
        skills, manifest, schema = skill_destinations(client, home)
        return plan_prune_skill_tree(client, skills, manifest, schema, catalog, selection)
    if client == "agy":
        return plan_prune_agy(catalog, home, company_gemini_dir, selection)
    if client == "muse":
        skills, manifest, schema = skill_destinations("muse", home)
        actions = plan_prune_skill_tree("muse", skills, manifest, schema, catalog, selection)
        if selection.repo_packages:
            entries = muse_registrations(home)
            for alias, entry in entries.items():
                source = muse_cli.registration_source(entry)
                packages = list(selection.repo_packages)
                if github_repo(source, exact=True) != CATALOG_SLUG and _resolved_path(source) != catalog:
                    if not source or not Path(source).is_absolute():
                        continue
                    try:
                        owned = sync_marketplace.muse_staging_ownership(catalog, Path(source))
                    except sync_marketplace.MarketplaceError:
                        continue
                    packages = [p for p in packages if p.name in owned]
                if packages:
                    actions.append(muse_remove_action(packages, home, entries, [alias], overrides,
                                                      required=required, remove_empty=False))
        if selection.retired:
            actions.extend(plan_prune_muse_staging(catalog))
            actions.extend(plan_prune_muse_installations(catalog, home, overrides, required=required))
        return actions
    if client == "qwen":
        return plan_prune_qwen_extensions(catalog, home)
    if client == "gemini":
        return plan_prune_gemini(catalog, home)
    raise InstallError(f"unknown client {client}")  # pragma: no cover


def _run_prune(
    clients: tuple[str, ...],
    catalog: Path,
    home: Path,
    overrides: dict[str, str],
    *,
    required: bool,
    continue_on_error: bool,
    company_gemini_dir: Path | None = None,
    selection: PruneSelection = PruneSelection(),
) -> int:
    """Prune each selected client on its own.

    Planning one client resolves that client's CLI. A missing binary raises
    before any of that client's actions exist. Catching the error per client
    lets the remaining clients still prune. ``all`` has already been expanded
    to the eight active harnesses plus ``qwen`` and ``gemini``. One named
    harness still stops at the first failure. A recorded ``fail`` action is
    reported and does not discard actions already planned for that client.
    """
    failures: list[str] = []
    printed = False
    for client in clients:
        try:
            actions = [
                action
                for action in plan_prune_client(
                    client,
                    catalog,
                    home,
                    overrides,
                    required=required,
                    company_gemini_dir=company_gemini_dir,
                    selection=selection,
                )
                if action.kind != "note" or action.message
            ]
        except (InstallError, muse_cli.MuseCLIError) as exc:
            failures.append(f"{client}: plan: {exc}")
            if not continue_on_error:
                _print_failures(failures)
                return exc.code if isinstance(exc, InstallError) else 1
            continue
        for action in actions:
            printed = True
            print(format_action(action))
            if action.kind == "fail":
                failures.append(f"{action.client}: {action.message}")
                continue
            if not required:
                continue
            try:
                perform(action)
            except (InstallError, muse_cli.MuseCLIError) as exc:
                failures.append(f"{action.client}: {exc}")
                if not continue_on_error:
                    _print_failures(failures)
                    return exc.code if isinstance(exc, InstallError) else 1
    if not printed and not failures:
        print("prune: nothing to remove")
        return 0
    if failures:
        _print_failures(failures)
        return 1
    return 0


def _print_failures(failures: list[str]) -> None:
    print("install_client: failures:", file=sys.stderr)
    for failure in failures:
        print(f"  {failure}", file=sys.stderr)


def repo_skill_matches(source: Path, dest: Path) -> bool:
    """Compare the installed tree, including executable bits and symlink targets."""
    if source.is_symlink() or dest.is_symlink():
        return source.is_symlink() and dest.is_symlink() and source.readlink() == dest.readlink()
    if source.is_file():
        return (
            dest.is_file()
            and (source.stat().st_mode & 0o111) == (dest.stat().st_mode & 0o111)
            and source.read_bytes() == dest.read_bytes()
        )
    if not source.is_dir() or not dest.is_dir():
        return False
    names = {p.name for p in source.iterdir() if p.name != "__pycache__"}
    return names == {p.name for p in dest.iterdir() if p.name != "__pycache__"} and all(
        repo_skill_matches(source / name, dest / name) for name in names
    )


def read_repo_settings(path: Path) -> dict:
    if not path.exists():
        return {}

    def object_pairs(pairs: list[tuple]) -> dict:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate JSON key")
        return result

    def invalid_constant(token: str) -> None:
        raise ValueError(f"invalid JSON constant {token}")

    try:
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=object_pairs,
                           parse_constant=invalid_constant)
    except ValueError as exc:
        raise InstallError(f"{path} is not valid JSON ({exc})") from exc
    if not isinstance(value, dict):
        raise InstallError(f"{path} must contain a JSON object")
    return value


def repo_install_actions(repo: Path, catalog: Path, packages: list[Package]) -> list[Action]:
    """Validate every destination and settings value before changing the checkout."""
    settings = repo / ".claude/settings.json"
    ensure_contained(repo, settings)
    document = read_repo_settings(settings)
    markets = document.setdefault("extraKnownMarketplaces", {})
    enabled = document.setdefault("enabledPlugins", {})
    if not isinstance(markets, dict) or not isinstance(enabled, dict):
        raise InstallError(f"{settings}: extraKnownMarketplaces and enabledPlugins must be objects")
    market = marketplace_name(catalog)
    if market in markets and not (
        isinstance(markets[market], dict) and registration_is_catalog(markets[market], catalog)
    ):
        raise InstallError(f"{settings}: {market} already names a different marketplace")
    settings_changed = market not in markets
    markets.setdefault(market, {"source": {"source": "github", "repo": CATALOG_SLUG}})
    actions = []
    for package in packages:
        plugin = f"{package.name}@{market}"
        was_enabled = enabled.get(plugin) is True
        settings_changed = settings_changed or not was_enabled
        enabled[plugin] = True
        for skill in package.skills:
            dest = repo / ".agents/skills" / skill.name
            ensure_contained(repo, dest)
            missing_links = []
            has_managed_link = False
            for client_dir in (".claude", ".cursor"):
                link = repo / client_dir / "skills" / skill.name
                relative = os.path.relpath(dest, link.parent)
                ensure_contained(repo, link, allow_leaf_symlink=True)
                if link.is_symlink() and os.readlink(link) == relative:
                    has_managed_link = True
                elif link.is_symlink() or link.exists():
                    raise InstallError(f"refusing to replace {link}")
                else:
                    missing_links.append(Action("symlink", "repo", path=str(link), target=relative))
            if repo.is_relative_to(skill.resolve()):
                raise InstallError(f"{repo} is inside source skill {skill}")
            if not repo_skill_matches(skill, dest):
                if dest.exists() and not (dest.is_dir() and has_managed_link and was_enabled):
                    raise InstallError(f"refusing to replace unmanaged skill {dest}")
                actions.append(Action("copy-skill", "repo", path=str(dest), target=str(skill)))
            actions.extend(missing_links)
    if settings_changed:
        actions.append(Action("repo-settings", "repo", path=str(settings), payload=document))
    return actions


def repo_destination(path: Path, option: str) -> Path:
    if fcntl is None:
        raise InstallError(f"{option} requires Unix filesystem locking")
    root = path.resolve()
    if not root.is_dir():
        raise InstallError(f"{option} {root} is not a directory")
    return root


def repo_package_targets(
    catalog: Path, packages: list[Package], *, explicit: bool
) -> dict[Package, set[str]]:
    candidates = {}
    for package in dict.fromkeys(packages):
        targets = port_config.package_target_repos(catalog, package.name)
        if explicit and not targets:
            raise InstallError(f"{package.name} is not repo-scoped")
        if targets:
            candidates[package] = {target.lower() for target in targets}
    return candidates


def sync_repo(repo: Path, args: argparse.Namespace, catalog: Path, selected: list[Package]) -> int:
    require_unique_skills(selected)
    # Lock the directory itself so concurrent settings merges keep both selections.
    fd = os.open(repo, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if args.execute else fcntl.LOCK_SH)
        actions = repo_install_actions(repo, catalog, selected)
        for action in actions:
            print(format_action(action))
            if args.execute:
                perform(action)
        if not actions:
            print(f"repo: {repo} is up to date")
        return int(args.check and bool(actions))
    finally:
        os.close(fd)


def install_target_repo(args: argparse.Namespace, catalog: Path, packages: list[Package]) -> int:
    repo = repo_destination(args.target_repo, "--target-repo")
    origin = _enclosing_git(repo, exact=True)
    slug = origin[1].lower() if origin and origin[0] == repo else ""
    candidates = repo_package_targets(catalog, packages, explicit=bool(args.package))
    selected = [pkg for pkg, targets in candidates.items() if args.package or slug in targets]
    if not selected:
        raise InstallError(f"no packages target the GitHub origin of {repo}; select with --package")
    return sync_repo(repo, args, catalog, selected)


def install_workspace(args: argparse.Namespace, catalog: Path, packages: list[Package]) -> int:
    workspace = repo_destination(args.workspace, "--workspace")
    candidates = repo_package_targets(catalog, packages, explicit=bool(args.package))
    matched = 0
    status = 0
    for child in sorted(workspace.iterdir()):
        if not child.is_dir():
            continue
        try:
            origin = _enclosing_git(child, exact=True) if not child.is_symlink() else None
            if not origin or origin[0] != child or not origin[1]:
                print(f"workspace: skipping {child} (not a git checkout with GitHub origin)")
                continue
            slug = origin[1].lower()
            selected = [pkg for pkg, targets in candidates.items() if slug in targets]
            if not selected:
                print(f"workspace: skipping {child} ({slug}: no matching repo-scoped packages)")
                continue
            matched += 1
            if sync_repo(child, args, catalog, selected):
                status = 1
        except (InstallError, OSError) as exc:
            print(f"repo: {child}: {exc}", file=sys.stderr)
            status = 1
    if args.check and matched == 0:
        print(f"workspace: no matching checkouts in {workspace}", file=sys.stderr)
        return 1
    return status


def run(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    catalog = (args.catalog or default_catalog()).resolve()
    if not catalog.is_dir():
        raise InstallError(f"--catalog {catalog} is not a directory")
    packages = select_packages(catalog, args.package)
    if args.workspace:
        return install_workspace(args, catalog, packages)
    if args.target_repo:
        return install_target_repo(args, catalog, packages)
    clients = args.clients
    is_all = args.client_all
    # One named harness fails fast. all, and any explicit list of more than
    # one harness, records each failure and continues.
    multi = is_all or len(clients) > 1
    company_gemini_dir: Path | None = None
    if getattr(args, "agy_account", "personal") == "company":
        raw_company = getattr(args, "agy_company_home", None) or os.environ.get(
            "AGY_COMPANY_HOME", ""
        )
        if not raw_company:
            raise InstallError(
                "--agy-account company requires --agy-company-home or AGY_COMPANY_HOME"
            )
        # Prune edits the company Gemini directory directly. Install would
        # invoke the vendor binary, which follows the personal account.
        if args.execute and not (args.prune_retired or args.prune_repo_scoped):
            raise InstallError(
                "company Agy --execute is not supported: the vendor binary would run "
                "against the personal account; use --dry-run or --check for company"
            )
        company_gemini_dir = resolve_agy_company_gemini_dir(raw_company, home=Path.home())
    options = InstallOptions(
        args.staging_dir,
        args.scope,
        bool(args.package),
        args.uninstall_legacy,
        allow_inapplicable=multi,
        agy_gemini_dir=company_gemini_dir,
        profile=args.profile or "tier",
    )
    overrides = parse_binaries(args.binary)
    home = Path.home()
    required = bool(args.execute) and not args.check
    if args.prune_retired or args.prune_repo_scoped:
        prune_clients = (*clients, "qwen", "gemini") if is_all and args.prune_retired else clients
        scoped = tuple(p for p in packages if args.prune_repo_scoped
                       and port_config.package_installation_scope(catalog, p.name) == "repo")
        return _run_prune(
            prune_clients,
            catalog,
            home,
            overrides,
            required=bool(args.execute),
            continue_on_error=multi,
            company_gemini_dir=company_gemini_dir,
            selection=PruneSelection(args.prune_retired, scoped),
        )
    # An explicit package Muse cannot install is refused only when Muse is the
    # sole client. A multi-client run reports that package as not-applicable
    # for Muse and still places it for the harnesses that can take it.
    if clients == ("muse",):
        muse_packages(catalog, packages, filtered=options.filtered)
    if any(client in SKILL_CLIENTS for client in clients) or company_gemini_dir is not None:
        require_unique_skills(packages)

    if args.check:
        lines: list[str] = []
        failed = False
        if not multi:
            for client in clients:
                if client == "cursor":
                    lines.append(cursor_check_line())
                result = check_client(client, packages, catalog, home, overrides, options)
                lines.extend(result)
                failed = failed or result.failed
            print("\n".join(lines))
            return 1 if failed else 0
        # Several harnesses: one client's unreadable state does not hide every
        # other client's readback, and is reported alongside it.
        failures: list[str] = []
        for client in clients:
            try:
                if client == "cursor":
                    lines.append(cursor_check_line())
                result = check_client(client, packages, catalog, home, overrides, options)
                lines.extend(result)
                failed = failed or result.failed
            except (InstallError, muse_cli.MuseCLIError) as exc:
                failures.append(f"{client}: {exc}")
        print("\n".join(lines))
        if failures:
            _print_failures(failures)
            return 1
        return 1 if failed else 0

    if not multi:
        actions: list[Action] = []
        for client in clients:
            actions.extend(
                plan_install(
                    client, packages, catalog, home, overrides, required=required, options=options
                )
            )
        for action in actions:
            print(format_action(action))
            if args.execute:
                perform(action)
        return 0

    # Several harnesses: a failure planning or performing one client's placement,
    # or one package within it, is recorded and does not stop the rest of
    # that client's packages or the clients that follow.
    failures = []
    for client in clients:
        try:
            client_actions = plan_install(
                client, packages, catalog, home, overrides, required=required, options=options
            )
        except (InstallError, muse_cli.MuseCLIError) as exc:
            failures.append(f"{client}: plan: {exc}")
            continue
        failed_commands = set()
        for action in client_actions:
            if action.prerequisite in failed_commands:
                continue
            print(format_action(action))
            if args.execute:
                try:
                    perform(action)
                except (InstallError, muse_cli.MuseCLIError) as exc:
                    if action.kind == "command":
                        failed_commands.add(action.argv)
                    failures.append(f"{client}: {format_action(action)}: {exc}")
                    if action.fatal:
                        # A failed projection, registration or migration invalidates
                        # every later install, while other clients may still proceed.
                        break
    if failures:
        _print_failures(failures)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return run(argv)
    except (InstallError, muse_cli.MuseCLIError) as exc:
        print(f"install_client: {exc}", file=sys.stderr)
        return exc.code if isinstance(exc, InstallError) else 1
    except (port_config.PortConfigError, OSError, UnicodeError) as exc:
        print(f"install_client: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
