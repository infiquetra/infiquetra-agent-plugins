#!/usr/bin/env python3
"""Inspect, clean, and restore three ownership-proven skill/plugin leftovers.

Default mode is ``--dry-run`` (read-only). ``--apply`` removes only:

1. Antigravity dangling symlinks under ``~/.gemini/skills/<name>`` (excluding
   the protected ``~/.gemini/skills/plan`` path) whose current ``os.readlink()``
   target resolves under this catalog or ``infiquetra/infiquetra-claude-plugins``.
   Stale manifest entries never override the live symlink target.
2. Disabled Claude Code ``<name>@synced`` entries in ``~/.claude/settings.json``
   when ``"synced"`` is absent from both ``known_marketplaces.json`` and
   ``settings.json`` ``extraKnownMarketplaces``, and ``<name>`` is either one of
   the eight ``RETIRED_PACKAGES`` or carries proven Infiquetra ownership in
   ``~/.claude/plugins/synced/<name>/.claude-plugin/plugin.json``.
3. Duplicate Codex ``plan`` symlinks at ``~/.agents/skills/plan`` or
   ``~/.codex/skills/plan`` whose current target proves owned equivalence to
   the catalog ``plan`` skill while ``plan@infiquetra-agent-plugins`` in
   ``~/.codex/config.toml`` is enabled, points at the intended catalog checkout,
   and has its required hooks installed.

``--apply`` writes a JSON restore receipt so ``--restore <receipt>`` recreates
every unlinked symlink with its exact original ``readlink`` target and restores
every removed Claude ``enabledPlugins`` entry without clobbering unrelated or
newer settings.

Standard library only; disjoint from ``install_client.py`` and
``build_gemini_desktop_skills.py``.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import install_client  # noqa: E402

RECEIPT_SCHEMA = "clean-broken-skill-symlinks-receipt.v1"
PROTECTED_ANTIGRAVITY_NAMES = frozenset({"plan"})
CODEX_PLAN_CANDIDATES = (
    Path(".agents") / "skills" / "plan",
    Path(".codex") / "skills" / "plan",
)


class CleanupError(Exception):
    """Invalid input, unreadable state, or unsafe restore conflict."""


@dataclass(frozen=True)
class SymlinkAction:
    kind: str  # "antigravity-dangling" | "codex-duplicate-plan"
    path: Path
    raw_target: str
    resolved_target: str


@dataclass(frozen=True)
class ClaudeSettingAction:
    settings_path: Path
    key: str
    original_value: bool
    reason: str


@dataclass(frozen=True)
class CleanupPlan:
    symlinks: tuple[SymlinkAction, ...]
    claude_settings: tuple[ClaudeSettingAction, ...]
    preserved: tuple[str, ...]


def default_catalog() -> Path:
    return Path(__file__).resolve().parent.parent


def _resolve_link_target(link: Path, raw_target: str) -> Path | None:
    if not raw_target:
        return None
    raw = Path(raw_target)
    if not raw.is_absolute():
        raw = link.parent / raw
    try:
        return raw.resolve(strict=False)
    except OSError:
        return None


def _load_json_object(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _is_infiquetra_claude_manifest(path: Path, expected_name: str) -> bool:
    """Return True only when a synced Claude plugin manifest proves Infiquetra ownership."""
    if not path.is_file() or path.is_symlink():
        return False
    manifest = _load_json_object(path)
    if manifest is None:
        return False
    if manifest.get("name") != expected_name:
        return False
    author = manifest.get("author")
    if isinstance(author, dict):
        author_name = author.get("name")
        author_email = author.get("email")
        if isinstance(author_name, str) and author_name.strip().lower() == "infiquetra":
            return True
        if isinstance(author_email, str) and author_email.strip().lower().endswith("@infiquetra.com"):
            return True
    elif isinstance(author, str) and author.strip().lower() == "infiquetra":
        return True
    repository = manifest.get("repository")
    if isinstance(repository, str):
        slug = install_client.github_repo(repository)
        if slug in {install_client.CATALOG_SLUG, install_client.LEGACY_SLUG}:
            return True
    return False


def _plan_antigravity_dangling(home: Path, catalog: Path) -> tuple[list[SymlinkAction], list[str]]:
    skills_dir = home / ".gemini" / "skills"
    if not skills_dir.is_dir() or skills_dir.is_symlink():
        return [], []
    actions: list[SymlinkAction] = []
    preserved: list[str] = []
    for child in sorted(skills_dir.iterdir(), key=lambda p: p.name):
        if not child.is_symlink():
            continue
        if child.name in PROTECTED_ANTIGRAVITY_NAMES:
            preserved.append(f"antigravity: preserved protected link {child}")
            continue
        if child.exists():
            continue
        try:
            raw = os.readlink(child)
        except OSError:
            continue
        resolved = _resolve_link_target(child, raw)
        if resolved is None:
            preserved.append(f"antigravity: preserved unreadable dangling link {child}")
            continue
        target_str = str(resolved)
        if install_client.is_catalog_source(target_str, catalog) or install_client.is_legacy_source(
            target_str
        ):
            actions.append(
                SymlinkAction(
                    kind="antigravity-dangling",
                    path=child,
                    raw_target=raw,
                    resolved_target=target_str,
                )
            )
        else:
            preserved.append(f"antigravity: preserved foreign/unowned dangling link {child} -> {raw}")
    return actions, preserved


def _synced_marketplace_registered(home: Path, settings: dict[str, Any]) -> bool:
    known = _load_json_object(home / ".claude" / "plugins" / "known_marketplaces.json") or {}
    if "synced" in known:
        return True
    extra = settings.get("extraKnownMarketplaces")
    if isinstance(extra, dict) and "synced" in extra:
        return True
    return False


def _plan_claude_disabled_synced(
    home: Path,
) -> tuple[list[ClaudeSettingAction], list[str]]:
    settings_path = home / ".claude" / "settings.json"
    if not settings_path.is_file():
        return [], []
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CleanupError(f"{settings_path} is not valid JSON ({exc})") from exc
    if not isinstance(settings, dict):
        raise CleanupError(f"{settings_path} must contain a JSON object")
    enabled = settings.get("enabledPlugins")
    if not isinstance(enabled, dict):
        return [], []
    if _synced_marketplace_registered(home, settings):
        return [], ["claude: preserved @synced entries because 'synced' marketplace is registered"]

    actions: list[ClaudeSettingAction] = []
    preserved: list[str] = []
    synced_root = home / ".claude" / "plugins" / "synced"
    for key in sorted(k for k in enabled if isinstance(k, str)):
        name, sep, marketplace = key.partition("@")
        if sep != "@" or marketplace != "synced" or not name:
            continue
        value = enabled[key]
        if value is not False:
            preserved.append(f"claude: preserved non-disabled entry {key}")
            continue
        if name in install_client.RETIRED_PACKAGES:
            actions.append(
                ClaudeSettingAction(
                    settings_path=settings_path,
                    key=key,
                    original_value=False,
                    reason="retired-package",
                )
            )
            continue
        manifest = synced_root / name / ".claude-plugin" / "plugin.json"
        if _is_infiquetra_claude_manifest(manifest, name):
            actions.append(
                ClaudeSettingAction(
                    settings_path=settings_path,
                    key=key,
                    original_value=False,
                    reason="proven-synced-manifest",
                )
            )
        else:
            preserved.append(f"claude: preserved unowned disabled entry {key}")
    return actions, preserved


def _codex_plan_is_authoritative(home: Path, catalog: Path) -> tuple[bool, str]:
    config_path = home / ".codex" / "config.toml"
    if not config_path.is_file():
        return False, "codex config.toml absent"
    try:
        _path, _doc, market_name, _listed = install_client._codex_marketplace(catalog)
        marketplaces, enabled = install_client.read_codex_config(config_path)
    except (OSError, install_client.InstallError) as exc:
        return False, f"codex metadata unreadable ({exc})"
    recorded = marketplaces.get(market_name)
    if not recorded or not install_client.codex_source_is_catalog(recorded, catalog):
        return False, f"marketplace {market_name} does not resolve to {catalog.resolve()}"
    if enabled.get(f"plan@{market_name}") is not True:
        return False, f"plan@{market_name} is not enabled"
    try:
        packages = install_client.discover_packages(catalog)
    except install_client.InstallError as exc:
        return False, f"catalog discovery failed ({exc})"
    plan_pkg = next((pkg for pkg in packages if pkg.name == "plan"), None)
    if plan_pkg is None:
        return False, "catalog has no plan package"
    try:
        missing_hooks = install_client.codex_hooks_action(
            home, desired=install_client.codex_package_hooks(plan_pkg)
        )
    except install_client.InstallError as exc:
        return False, f"codex hooks check failed ({exc})"
    if missing_hooks:
        return False, "required plan hooks missing or stale in ~/.codex/hooks.json"
    return True, f"plan@{market_name} enabled with matching catalog and hooks"


def _is_owned_plan_skill_target(target: Path, catalog: Path) -> bool:
    target_str = str(target)
    if install_client.is_dedicated_source(target_str):
        return False
    catalog_root = catalog.resolve()
    canonical_plan = (catalog_root / "plugins" / "plan" / "skills" / "plan").resolve(strict=False)
    retired_saga_plan = (catalog_root / "plugins" / "saga" / "skills" / "plan").resolve(strict=False)
    if target in {canonical_plan, retired_saga_plan}:
        return True
    if install_client.is_legacy_source(target_str):
        parts = target.parts
        if len(parts) >= 4 and parts[-4:] in {
            ("plugins", "plan", "skills", "plan"),
            ("plugins", "saga", "skills", "plan"),
        }:
            return True
    return False


def _resolve_owned_codex_plan_target(
    candidate: Path, home: Path, catalog: Path
) -> tuple[str | None, Path | None]:
    """Return ``(raw_target, proven_target)`` when ``candidate`` proves owned plan equivalence."""
    if not candidate.is_symlink():
        return None, None
    try:
        raw = os.readlink(candidate)
    except OSError:
        return None, None
    direct = _resolve_link_target(candidate, raw)
    if direct is None:
        return raw, None
    if _is_owned_plan_skill_target(direct, catalog):
        return raw, direct
    # Allow a one-hop symlink from ~/.codex/skills/plan -> ~/.agents/skills/plan
    # ONLY when the intermediate entry is itself a symlink proving owned equivalence
    # (never when ~/.agents/skills/plan is a real user-skill directory).
    agents_plan = (home / ".agents" / "skills" / "plan").resolve(strict=False)
    direct_no_follow = Path(candidate.parent / raw)
    try:
        points_to_agents = (
            direct_no_follow.parent.resolve(strict=False) / direct_no_follow.name
            == agents_plan
        )
    except OSError:
        points_to_agents = False
    if candidate != home / ".agents" / "skills" / "plan" and points_to_agents:
        intermediate = home / ".agents" / "skills" / "plan"
        if intermediate.is_symlink():
            try:
                hop_raw = os.readlink(intermediate)
            except OSError:
                return raw, None
            hop_target = _resolve_link_target(intermediate, hop_raw)
            if hop_target is not None and _is_owned_plan_skill_target(hop_target, catalog):
                return raw, hop_target
    return raw, None


def _plan_codex_duplicate_plan(
    home: Path, catalog: Path
) -> tuple[list[SymlinkAction], list[str]]:
    candidates = [home / rel for rel in CODEX_PLAN_CANDIDATES if os.path.lexists(home / rel)]
    if not candidates:
        return [], []
    authoritative, note = _codex_plan_is_authoritative(home, catalog)
    if not authoritative:
        return [], [f"codex: preserved plan links ({note})"]

    actions: list[SymlinkAction] = []
    preserved: list[str] = []
    for candidate in candidates:
        if not candidate.is_symlink():
            preserved.append(f"codex: preserved non-symlink {candidate}")
            continue
        raw, proven = _resolve_owned_codex_plan_target(candidate, home, catalog)
        if raw is not None and proven is not None:
            actions.append(
                SymlinkAction(
                    kind="codex-duplicate-plan",
                    path=candidate,
                    raw_target=raw,
                    resolved_target=str(proven),
                )
            )
        else:
            preserved.append(f"codex: preserved unowned/foreign plan link {candidate} -> {raw}")
    return actions, preserved


def build_plan(home: Path, catalog: Path) -> CleanupPlan:
    resolved_home = home.resolve()
    resolved_catalog = catalog.resolve()
    agy_actions, agy_preserved = _plan_antigravity_dangling(resolved_home, resolved_catalog)
    claude_actions, claude_preserved = _plan_claude_disabled_synced(resolved_home)
    codex_actions, codex_preserved = _plan_codex_duplicate_plan(resolved_home, resolved_catalog)
    return CleanupPlan(
        symlinks=tuple([*agy_actions, *codex_actions]),
        claude_settings=tuple(claude_actions),
        preserved=tuple([*agy_preserved, *claude_preserved, *codex_preserved]),
    )


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        if path.exists():
            shutil.copymode(path, staged)
        staged.replace(path)


def apply_plan(plan: CleanupPlan, receipt_path: Path, *, home: Path, catalog: Path) -> dict[str, Any]:
    unlinked_records: list[dict[str, str]] = []
    removed_settings: list[dict[str, Any]] = []

    for item in plan.symlinks:
        if not item.path.is_symlink():
            raise CleanupError(f"{item.path} is no longer a symlink; refusing to unlink")
        current_raw = os.readlink(item.path)
        if current_raw != item.raw_target:
            raise CleanupError(f"{item.path} target changed since planning; refusing to unlink")
        item.path.unlink()
        unlinked_records.append(
            {
                "kind": item.kind,
                "path": str(item.path),
                "target": item.raw_target,
            }
        )

    if plan.claude_settings:
        by_file: dict[Path, list[ClaudeSettingAction]] = {}
        for entry in plan.claude_settings:
            by_file.setdefault(entry.settings_path, []).append(entry)
        for settings_path, entries in by_file.items():
            document = _load_json_object(settings_path)
            if document is None:
                raise CleanupError(f"{settings_path} became unreadable before apply")
            enabled = document.get("enabledPlugins")
            if not isinstance(enabled, dict):
                continue
            changed = False
            for entry in entries:
                if entry.key in enabled and enabled[entry.key] is False:
                    del enabled[entry.key]
                    removed_settings.append(
                        {
                            "settings_path": str(settings_path),
                            "key": entry.key,
                            "value": entry.original_value,
                            "reason": entry.reason,
                        }
                    )
                    changed = True
            if changed:
                _atomic_write_json(settings_path, document)

    receipt = {
        "schema": RECEIPT_SCHEMA,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "home": str(home.resolve()),
        "catalog": str(catalog.resolve()),
        "unlinked_symlinks": unlinked_records,
        "removed_claude_enabled_plugins": removed_settings,
    }
    _atomic_write_json(receipt_path, receipt)
    return receipt


def restore_receipt(receipt_path: Path) -> dict[str, int]:
    document = _load_json_object(receipt_path)
    if document is None or document.get("schema") != RECEIPT_SCHEMA:
        raise CleanupError(f"{receipt_path} is not a valid {RECEIPT_SCHEMA} receipt")

    symlinks = document.get("unlinked_symlinks")
    claude_entries = document.get("removed_claude_enabled_plugins")
    if not isinstance(symlinks, list) or not isinstance(claude_entries, list):
        raise CleanupError(f"{receipt_path} is missing restore arrays")

    restored_links = 0
    for item in symlinks:
        if not isinstance(item, dict):
            raise CleanupError(f"{receipt_path}: malformed symlink restore record")
        link_path = Path(str(item.get("path") or ""))
        target = str(item.get("target") or "")
        if not str(link_path) or not target:
            raise CleanupError(f"{receipt_path}: symlink restore record missing path or target")
        if os.path.lexists(link_path):
            if link_path.is_symlink() and os.readlink(link_path) == target:
                continue
            raise CleanupError(f"refusing to clobber existing path during restore: {link_path}")
        link_path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, link_path)
        restored_links += 1

    restored_settings = 0
    by_file: dict[Path, list[dict[str, Any]]] = {}
    for entry in claude_entries:
        if not isinstance(entry, dict):
            raise CleanupError(f"{receipt_path}: malformed Claude settings restore record")
        settings_path = Path(str(entry.get("settings_path") or ""))
        key = entry.get("key")
        if not str(settings_path) or not isinstance(key, str) or not key:
            raise CleanupError(f"{receipt_path}: settings restore record missing settings_path or key")
        by_file.setdefault(settings_path, []).append(entry)

    for settings_path, entries in by_file.items():
        if settings_path.is_file():
            settings_doc = _load_json_object(settings_path)
            if settings_doc is None:
                raise CleanupError(f"{settings_path} is not a valid JSON object during restore")
        else:
            settings_doc = {}
        enabled = settings_doc.get("enabledPlugins")
        if enabled is None:
            enabled = {}
            settings_doc["enabledPlugins"] = enabled
        if not isinstance(enabled, dict):
            raise CleanupError(f"{settings_path}: enabledPlugins is not an object")
        changed = False
        for entry in entries:
            key = entry["key"]
            if key not in enabled:
                enabled[key] = entry.get("value", False)
                restored_settings += 1
                changed = True
        if changed:
            _atomic_write_json(settings_path, settings_doc)

    return {
        "restored_symlinks": restored_links,
        "restored_claude_enabled_plugins": restored_settings,
    }


def _summary_dict(plan: CleanupPlan, *, mode: str, receipt_path: Path | None = None) -> dict[str, Any]:
    return {
        "mode": mode,
        "counts": {
            "antigravity_dangling": sum(1 for a in plan.symlinks if a.kind == "antigravity-dangling"),
            "claude_disabled_synced": len(plan.claude_settings),
            "codex_duplicate_plan": sum(1 for a in plan.symlinks if a.kind == "codex-duplicate-plan"),
            "preserved_notes": len(plan.preserved),
        },
        "symlinks": [
            {"kind": a.kind, "path": str(a.path), "target": a.raw_target}
            for a in plan.symlinks
        ],
        "claude_settings": [
            {
                "settings_path": str(a.settings_path),
                "key": a.key,
                "value": a.original_value,
                "reason": a.reason,
            }
            for a in plan.claude_settings
        ],
        "preserved": list(plan.preserved),
        "receipt": str(receipt_path) if receipt_path is not None else None,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Preview, apply (with a JSON restore receipt), or restore cleanup of "
            "ownership-proven Antigravity dangling symlinks, disabled Claude @synced "
            "entries, and duplicate Codex plan symlinks. Defaults to --dry-run."
        )
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview planned removals without changing any files (default)",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Remove planned items and write a JSON restore receipt",
    )
    mode.add_argument(
        "--restore",
        type=Path,
        metavar="RECEIPT",
        help="Restore unlinked symlinks and removed Claude enabledPlugins entries from RECEIPT",
    )
    parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Target user home directory (default: Path.home())",
    )
    parser.add_argument(
        "--catalog",
        type=Path,
        default=None,
        help="Catalog root checkout (default: repository containing this script)",
    )
    parser.add_argument(
        "--receipt",
        type=Path,
        default=None,
        help="JSON restore receipt path for --apply",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON summary",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.restore is not None:
            result = restore_receipt(args.restore)
            if args.json:
                print(json.dumps({"mode": "restore", "receipt": str(args.restore), **result}, indent=2))
            else:
                print(
                    f"restore: symlinks={result['restored_symlinks']} "
                    f"claude_enabled_plugins={result['restored_claude_enabled_plugins']}"
                )
            return 0

        home = (args.home or Path.home()).resolve()
        catalog = (args.catalog or default_catalog()).resolve()
        plan = build_plan(home, catalog)

        if args.apply:
            receipt_path = args.receipt
            if receipt_path is None:
                stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                receipt_path = (
                    home / ".config" / "infiquetra" / "reviews" / f"clean-skill-symlinks-{stamp}.json"
                )
            apply_plan(plan, receipt_path, home=home, catalog=catalog)
            if args.json:
                print(json.dumps(_summary_dict(plan, mode="apply", receipt_path=receipt_path), indent=2))
            else:
                for item in plan.symlinks:
                    print(f"unlink [{item.kind}]: {item.path} -> {item.raw_target}")
                for entry in plan.claude_settings:
                    print(f"drop-claude-setting [{entry.reason}]: {entry.key}")
                print(f"receipt: {receipt_path}")
            return 0

        if args.json:
            print(json.dumps(_summary_dict(plan, mode="dry-run"), indent=2))
        else:
            if not plan.symlinks and not plan.claude_settings:
                print("dry-run: nothing to remove")
            for item in plan.symlinks:
                print(f"would unlink [{item.kind}]: {item.path} -> {item.raw_target}")
            for entry in plan.claude_settings:
                print(f"would drop-claude-setting [{entry.reason}]: {entry.key}")
            for note in plan.preserved:
                print(f"preserve: {note}")
        return 0
    except CleanupError as exc:
        print(f"clean_broken_skill_symlinks: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
