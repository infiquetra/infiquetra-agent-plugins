#!/usr/bin/env python3
"""Vendor license isolation, pin parity and scanner waivers (standard library only).

Three closed checks over the derived ``vendor-*`` packages:

A. License isolation. The CC-BY-SA marker may appear only inside
   ``plugins/vendor-trailofbits/``. Any other file under ``plugins/`` that
   carries it is named and refused, because share-alike material must not mix
   into a package under a different license. A copy that drops the marker is
   caught by its bytes: any other file under ``plugins/`` whose SHA-256 digest
   equals that of an upstream-derived file in ``plugins/vendor-trailofbits/``
   is refused as well.

B. Pin parity. ``schemas/vendor-pins.json``, the derived ``ports/vendor-*.json``
   descriptors (the ones that declare a ``source``) and the
   ``plugins/vendor-*/PROVENANCE.json`` manifests must name exactly the same
   packages, and for each package agree on the upstream repository and the
   40-character commit. A pull request that advances only the pin therefore
   fails until ``scripts/sync_vendor_source.py`` has resynchronized the package
   tree to that commit.

C. Scanner waivers. ``schemas/vendor-scanner-waivers.json`` lists the reviewed
   exceptions the vendor security scan honours. Each entry excuses one finding
   in one upstream-derived file, and is bound to the package's upstream commit
   and to the file's SHA-256 digest. An entry whose commit differs from
   ``PROVENANCE.json``, whose digest differs from the manifest or from the file
   on disk, or which names a file this repository authored, is refused. A
   waiver therefore stops applying the moment the bytes it was reviewed
   against change, by one byte or by one commit.

Exit status is 0 when every check passes and 1 when any reports a violation.
With no ``vendor-*`` packages, an empty ``packages`` object and no waiver
entries all three pass.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath

DEFAULT_PINS = Path("schemas") / "vendor-pins.json"
PINS_SCHEMA_VERSION = "1"
PIN_FIELDS = ("package", "repository", "branch", "commit", "license")

VENDOR_PREFIX = "vendor-"
SHARE_ALIKE_PACKAGE = "vendor-trailofbits"
# Matches both the bare marker and the versioned SPDX identifier CC-BY-SA-4.0.
SHARE_ALIKE_MARKER = re.compile(rb"cc-by-sa", re.IGNORECASE)
PROVENANCE_FILENAME = "PROVENANCE.json"
SKIPPED_DIRECTORY_NAMES = frozenset({"__pycache__"})
# A share-alike file shorter than this is not compared by digest: a few bytes
# (an empty module, a one-line ignore file) match by accident and prove nothing.
MIN_COPY_BYTES = 128
# Files at the root of the share-alike package that are not compared by digest:
# the license text, which the marker check already covers, and the files this
# repository writes for the package. A manifest directory is skipped whole.
SHARE_ALIKE_ROOT_EXEMPT = frozenset(
    {"LICENSE", "README.md", "CHANGELOG.md", "plugin.json", PROVENANCE_FILENAME}
)
MANIFEST_DIRECTORY_NAMES = frozenset({".claude-plugin", ".codex-plugin"})

DEFAULT_WAIVERS = Path("schemas") / "vendor-scanner-waivers.json"
WAIVERS_SCHEMA_VERSION = "1"
WAIVER_FIELDS = (
    "package", "source_commit", "file_path", "file_sha256", "rule_id", "line_number", "rationale",
)
# The classifications scripts/sync_vendor_source.py records for bytes that came
# from upstream. A waiver may cover those and nothing this repository authored.
UPSTREAM_CLASSIFICATIONS = frozenset({"upstream-byte-copy", "deterministic-transform"})
SHA256 = re.compile(r"[0-9a-f]{64}")
RULE_ID = re.compile(r"[A-Z][A-Z0-9_]*")

COMMIT = re.compile(r"[0-9a-f]{40}")
REPOSITORY_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
GITHUB_URL_PREFIXES = ("https://github.com/", "http://github.com/", "git@github.com:")


def repository_slug(value: object) -> str | None:
    """The ``owner/name`` a GitHub repository reference names, or None.

    A descriptor and a provenance manifest record the full URL while a pin
    records the bare slug. GitHub treats owner and name without regard to case,
    so callers compare the casefolded result.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    for prefix in GITHUB_URL_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    text = text.rstrip("/")
    if text.endswith(".git"):
        text = text[: -len(".git")]
    return text if REPOSITORY_SLUG.fullmatch(text) else None


def _same_repository(left: object, right: object) -> bool:
    first, second = repository_slug(left), repository_slug(right)
    return first is not None and second is not None and first.casefold() == second.casefold()


def _derived_paths(package_root: Path) -> set[str] | None:
    """Package-relative paths ``PROVENANCE.json`` records as upstream-derived, or None.

    None means the manifest is missing or cannot be trusted to say which files
    came from upstream, and the caller then treats every file as derived.
    """
    try:
        manifest = json.loads((package_root / PROVENANCE_FILENAME).read_text(encoding="utf-8"))
        entries = manifest["files"]
        if not isinstance(entries, list):
            return None
        derived: set[str] = set()
        for entry in entries:
            path, classification = entry["path"], entry["classification"]
            if not isinstance(path, str) or not isinstance(classification, str):
                return None
            if classification in UPSTREAM_CLASSIFICATIONS:
                derived.add(path)
        return derived
    except (OSError, ValueError, KeyError, TypeError):
        return None


def share_alike_digests(root: Path, errors: list[str] | None = None) -> dict[str, str]:
    """SHA-256 digest to path for every upstream-derived file in the share-alike package.

    A file counts when ``PROVENANCE.json`` classifies it as an upstream byte
    copy or a deterministic transform, it holds at least ``MIN_COPY_BYTES``
    bytes, and it is not one of the exempt root files or inside a manifest
    directory. Without a readable manifest every such file counts, so a missing
    manifest widens the check and never switches it off.
    """
    package_root = root / "plugins" / SHARE_ALIKE_PACKAGE
    digests: dict[str, str] = {}
    if not package_root.is_dir():
        return digests
    derived = _derived_paths(package_root)
    for directory, directory_names, file_names in os.walk(package_root):
        directory_names[:] = sorted(
            name
            for name in directory_names
            if name not in SKIPPED_DIRECTORY_NAMES and name not in MANIFEST_DIRECTORY_NAMES
        )
        for name in sorted(file_names):
            path = Path(directory) / name
            inside = path.relative_to(package_root).as_posix()
            if inside in SHARE_ALIKE_ROOT_EXEMPT or (derived is not None and inside not in derived):
                continue
            if not path.is_file():
                continue
            try:
                payload = path.read_bytes()
            except OSError as error:
                if errors is not None:
                    errors.append(
                        f"{path.relative_to(root).as_posix()}: could not be read for the "
                        f"license check: {error}"
                    )
                continue
            if len(payload) >= MIN_COPY_BYTES:
                digests.setdefault(
                    hashlib.sha256(payload).hexdigest(), path.relative_to(root).as_posix()
                )
    return digests


def check_license_isolation(root: Path) -> list[str]:
    """Check A: name every file under ``plugins/`` that carries share-alike material.

    A file outside ``plugins/vendor-trailofbits/`` is refused when a line of it
    carries the CC-BY-SA marker, or when its bytes are those of an
    upstream-derived file inside that package.
    """
    errors: list[str] = []
    plugins = root / "plugins"
    if not plugins.is_dir():
        return errors
    digests = share_alike_digests(root, errors)
    for directory, directory_names, file_names in os.walk(plugins):
        directory_names[:] = sorted(
            name for name in directory_names if name not in SKIPPED_DIRECTORY_NAMES
        )
        relative_directory = Path(directory).relative_to(plugins)
        if relative_directory.parts[:1] == (SHARE_ALIKE_PACKAGE,):
            directory_names[:] = []
            continue
        for name in sorted(file_names):
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            if not path.is_file():
                # A dangling link has no bytes to carry a marker.
                continue
            try:
                payload = path.read_bytes()
            except OSError as error:
                errors.append(f"{relative}: could not be read for the license check: {error}")
                continue
            for number, line in enumerate(payload.splitlines(), start=1):
                if SHARE_ALIKE_MARKER.search(line):
                    errors.append(
                        f"{relative}: line {number} carries a CC-BY-SA marker outside "
                        f"plugins/{SHARE_ALIKE_PACKAGE}/"
                    )
                    break
            if len(payload) >= MIN_COPY_BYTES:
                original = digests.get(hashlib.sha256(payload).hexdigest())
                if original is not None:
                    errors.append(
                        f"{relative}: holds the same bytes as the CC-BY-SA file {original}, "
                        f"outside plugins/{SHARE_ALIKE_PACKAGE}/"
                    )
    return errors


def _display(path: Path, root: Path) -> str:
    """The path as a message names it: relative to the root when it sits inside it."""
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)


# Returned by _load_json when a file could not be read or parsed and the reason
# is already recorded. It is a distinct object because ``None`` is a value a
# file can legitimately parse to (JSON ``null``), and that must be refused as
# the wrong shape, not mistaken for an error that was already reported.
_UNREADABLE = object()


def _load_json(path: Path, root: Path, errors: list[str]) -> object:
    relative = _display(path, root)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        errors.append(f"{relative}: could not be read: {error}")
    except json.JSONDecodeError as error:
        errors.append(f"{relative}: not valid JSON: {error}")
    return _UNREADABLE


def _pin_entry_errors(name: str, entry: object, where: str) -> list[str]:
    """Shape errors for one pin entry. Field order is part of the shape.

    Renovate finds a pin by a regular expression that reads repository, branch
    and commit in that order, so an entry written in another order would be
    silently skipped by the weekly update.
    """
    if not isinstance(entry, dict):
        return [f"{where}: packages.{name} must be an object"]
    errors: list[str] = []
    if tuple(entry) != PIN_FIELDS:
        errors.append(
            f"{where}: packages.{name} must carry exactly the fields "
            f"{', '.join(PIN_FIELDS)} in that order"
        )
    if entry.get("package") != name:
        errors.append(f"{where}: packages.{name}.package must equal its key")
    repository = entry.get("repository")
    if not isinstance(repository, str) or not REPOSITORY_SLUG.fullmatch(repository):
        errors.append(f"{where}: packages.{name}.repository must be an owner/name slug")
    commit = entry.get("commit")
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        errors.append(
            f"{where}: packages.{name}.commit must be a 40-character lowercase hexadecimal commit"
        )
    for field in ("branch", "license"):
        value = entry.get(field)
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            errors.append(f"{where}: packages.{name}.{field} must be a non-empty string")
    return errors


def _load_pins(root: Path, pins_path: Path, errors: list[str]) -> dict[str, dict[str, object]]:
    where = _display(pins_path, root)
    if not pins_path.is_file():
        errors.append(f"{where}: missing vendor pin file")
        return {}
    document = _load_json(pins_path, root, errors)
    if document is _UNREADABLE:
        return {}
    if not isinstance(document, dict):
        errors.append(f"{where}: must be a JSON object")
        return {}
    if document.get("schema_version") != PINS_SCHEMA_VERSION:
        errors.append(f'{where}: schema_version must be "{PINS_SCHEMA_VERSION}"')
    packages = document.get("packages")
    if not isinstance(packages, dict):
        errors.append(f"{where}: packages must be an object")
        return {}
    pins: dict[str, dict[str, object]] = {}
    for name in sorted(packages):
        entry = packages[name]
        entry_errors = _pin_entry_errors(name, entry, where)
        if not name.startswith(VENDOR_PREFIX):
            entry_errors.append(f"{where}: packages.{name} is not a {VENDOR_PREFIX}* package")
        errors.extend(entry_errors)
        if isinstance(entry, dict):
            pins[name] = entry
    return pins


def _load_derived_descriptors(root: Path, errors: list[str]) -> dict[str, dict[str, object]]:
    """Every ``ports/vendor-*.json`` descriptor that declares a ``source``, by package."""
    derived: dict[str, dict[str, object]] = {}
    ports = root / "ports"
    if not ports.is_dir():
        return derived
    for path in sorted(ports.glob(f"{VENDOR_PREFIX}*.json")):
        if not path.is_file():
            continue
        document = _load_json(path, root, errors)
        if not isinstance(document, dict):
            if document is not _UNREADABLE:
                errors.append(f"ports/{path.name}: must be a JSON object")
            continue
        source = document.get("source")
        if source is None:
            # Authored in this repository, so there is no upstream commit to pin.
            continue
        if not isinstance(source, dict):
            errors.append(f"ports/{path.name}: source must be an object")
            continue
        derived[path.stem] = source
    return derived


def _load_provenance(root: Path, errors: list[str]) -> dict[str, dict[str, object]]:
    """Every ``plugins/vendor-*/PROVENANCE.json`` manifest, by package."""
    manifests: dict[str, dict[str, object]] = {}
    plugins = root / "plugins"
    if not plugins.is_dir():
        return manifests
    for directory in sorted(plugins.glob(f"{VENDOR_PREFIX}*")):
        manifest = directory / PROVENANCE_FILENAME
        if not directory.is_dir() or not manifest.is_file():
            continue
        document = _load_json(manifest, root, errors)
        if isinstance(document, dict):
            manifests[directory.name] = document
        elif document is not _UNREADABLE:
            errors.append(f"plugins/{directory.name}/{PROVENANCE_FILENAME}: must be a JSON object")
    return manifests


def check_pin_parity(root: Path, pins_path: Path) -> tuple[list[str], int, int]:
    """Check B. Returns the errors, the derived package count and the pin count."""
    errors: list[str] = []
    pins = _load_pins(root, pins_path, errors)
    derived = _load_derived_descriptors(root, errors)
    provenance = _load_provenance(root, errors)
    where = _display(pins_path, root)

    for name in sorted(derived):
        if name not in pins:
            errors.append(f"{name}: derived by ports/{name}.json but has no entry in {where}")
        if name not in provenance:
            errors.append(
                f"{name}: derived by ports/{name}.json but plugins/{name}/{PROVENANCE_FILENAME} "
                "is missing"
            )
    for name in sorted(provenance):
        if name not in derived:
            errors.append(
                f"{name}: plugins/{name}/{PROVENANCE_FILENAME} exists but ports/{name}.json "
                "does not declare a source"
            )
        if name not in pins:
            errors.append(
                f"{name}: plugins/{name}/{PROVENANCE_FILENAME} exists but {where} has no entry"
            )
    for name in sorted(pins):
        pin = pins[name]
        if name not in derived:
            errors.append(
                f"{name}: pinned in {where} but no ports/{name}.json descriptor declares a source"
            )
        elif not _same_repository(pin.get("repository"), derived[name].get("repository")):
            errors.append(
                f"{name}: pin repository {pin.get('repository')!r} does not match "
                f"ports/{name}.json source.repository {derived[name].get('repository')!r}"
            )
        manifest = provenance.get(name)
        if manifest is None:
            if name not in derived:
                errors.append(
                    f"{name}: pinned in {where} but plugins/{name}/{PROVENANCE_FILENAME} is missing"
                )
            continue
        if not _same_repository(pin.get("repository"), manifest.get("source_repository")):
            errors.append(
                f"{name}: pin repository {pin.get('repository')!r} does not match "
                f"{PROVENANCE_FILENAME} source_repository {manifest.get('source_repository')!r}"
            )
        if pin.get("commit") != manifest.get("source_commit"):
            errors.append(
                f"{name}: pin commit {pin.get('commit')!r} does not match {PROVENANCE_FILENAME} "
                f"source_commit {manifest.get('source_commit')!r}; run "
                f"scripts/sync_vendor_source.py to resynchronize the package to the pinned commit"
            )
    return errors, len(derived), len(pins)


def _waiver_shape_errors(entry: object, where: str) -> list[str]:
    """Shape errors for one waiver entry. Every field is required and nothing else is allowed."""
    if not isinstance(entry, dict):
        return [f"{where}: must be an object"]
    errors: list[str] = []
    if sorted(entry) != sorted(WAIVER_FIELDS):
        errors.append(f"{where}: must carry exactly the fields {', '.join(WAIVER_FIELDS)}")
    package = entry.get("package")
    if not isinstance(package, str) or not re.fullmatch(r"vendor-[A-Za-z0-9._-]+", package):
        errors.append(f"{where}: package must name a {VENDOR_PREFIX}* package")
    commit = entry.get("source_commit")
    if not isinstance(commit, str) or not COMMIT.fullmatch(commit):
        errors.append(
            f"{where}: source_commit must be a 40-character lowercase hexadecimal commit"
        )
    file_path = entry.get("file_path")
    if (
        not isinstance(file_path, str)
        or not file_path
        or "\\" in file_path
        or file_path.startswith("/")
        or PurePosixPath(file_path).as_posix() != file_path
        or any(part in ("", ".", "..") for part in file_path.split("/"))
    ):
        errors.append(
            f"{where}: file_path must be a plain relative path inside the package, "
            "written with forward slashes"
        )
    digest = entry.get("file_sha256")
    if not isinstance(digest, str) or not SHA256.fullmatch(digest):
        errors.append(
            f"{where}: file_sha256 must be a 64-character lowercase hexadecimal SHA-256 digest"
        )
    rule_id = entry.get("rule_id")
    if not isinstance(rule_id, str) or not RULE_ID.fullmatch(rule_id):
        errors.append(
            f"{where}: rule_id must be a scanner rule identifier such as FIND_EXEC_PATTERN"
        )
    line_number = entry.get("line_number")
    if isinstance(line_number, bool) or not isinstance(line_number, int) or line_number < 1:
        errors.append(f"{where}: line_number must be a positive integer")
    rationale = entry.get("rationale")
    if not isinstance(rationale, str) or len(rationale.strip()) < 40:
        errors.append(
            f"{where}: rationale must say, in at least 40 characters, why the finding is benign"
        )
    return errors


def _waiver_binding_errors(
    root: Path, entry: dict[str, object], manifest: dict[str, object] | None, where: str
) -> list[str]:
    """Why a well-formed waiver no longer matches the bytes it was reviewed against."""
    package, file_path = str(entry["package"]), str(entry["file_path"])
    display = f"plugins/{package}/{file_path}"
    if manifest is None:
        return [
            f"{where}: names {package}, which has no plugins/{package}/{PROVENANCE_FILENAME}"
        ]
    errors: list[str] = []
    renew = "audit the finding again, then renew the entry or remove it"
    if entry["source_commit"] != manifest.get("source_commit"):
        errors.append(
            f"{where}: source_commit {entry['source_commit']!r} does not match "
            f"{PROVENANCE_FILENAME} source_commit {manifest.get('source_commit')!r} for "
            f"{package}; {renew}"
        )
    files = manifest.get("files")
    records = [
        record for record in (files if isinstance(files, list) else [])
        if isinstance(record, dict) and record.get("path") == file_path
    ]
    if len(records) != 1:
        errors.append(
            f"{where}: {display} is not a file {PROVENANCE_FILENAME} records for {package}"
        )
    elif records[0].get("classification") not in UPSTREAM_CLASSIFICATIONS:
        errors.append(
            f"{where}: {display} is not upstream-derived; a waiver may cover only a file "
            f"{PROVENANCE_FILENAME} classifies as an upstream copy or a deterministic transform"
        )
    elif records[0].get("sha256") != entry["file_sha256"]:
        errors.append(
            f"{where}: file_sha256 does not match the digest {PROVENANCE_FILENAME} records "
            f"for {display}; {renew}"
        )
    path = root / "plugins" / package / file_path
    if path.is_symlink() or not path.is_file():
        errors.append(f"{where}: {display} is not a regular file in this checkout")
        return errors
    try:
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as error:
        errors.append(f"{where}: {display} could not be read: {error}")
        return errors
    if actual != entry["file_sha256"]:
        errors.append(
            f"{where}: file_sha256 does not match the bytes of {display} on disk; {renew}"
        )
    return errors


def check_scanner_waivers(root: Path, waivers_path: Path) -> tuple[list[str], int]:
    """Check C. Returns the errors and the number of waiver entries.

    A missing waiver file is the strictest state there is, no exceptions at
    all, so it passes.
    """
    errors: list[str] = []
    where = _display(waivers_path, root)
    if waivers_path.is_symlink() or not waivers_path.is_file():
        if waivers_path.is_symlink() or waivers_path.exists():
            errors.append(f"{where}: must be a regular file")
        return errors, 0
    document = _load_json(waivers_path, root, errors)
    if document is _UNREADABLE:
        return errors, 0
    if not isinstance(document, dict):
        errors.append(f"{where}: must be a JSON object")
        return errors, 0
    if document.get("schema_version") != WAIVERS_SCHEMA_VERSION:
        errors.append(f'{where}: schema_version must be "{WAIVERS_SCHEMA_VERSION}"')
    waivers = document.get("waivers")
    if not isinstance(waivers, list):
        errors.append(f"{where}: waivers must be a list")
        return errors, 0
    # Unreadable manifests are already reported by the pin parity check.
    provenance = _load_provenance(root, [])
    seen: set[tuple[object, ...]] = set()
    for index, entry in enumerate(waivers):
        entry_where = f"{where}: waivers[{index}]"
        shape_errors = _waiver_shape_errors(entry, entry_where)
        if shape_errors:
            errors.extend(shape_errors)
            continue
        key = (entry["package"], entry["file_path"], entry["rule_id"], entry["line_number"])
        if key in seen:
            errors.append(
                f"{entry_where}: repeats an earlier entry for the same package, file, rule and line"
            )
            continue
        seen.add(key)
        errors.extend(
            _waiver_binding_errors(root, entry, provenance.get(entry["package"]), entry_where)
        )
    return errors, len(waivers)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Check that CC-BY-SA material stays inside plugins/vendor-trailofbits/, that "
            "schemas/vendor-pins.json, the derived vendor port descriptors and the vendor "
            "PROVENANCE.json manifests agree on every package, repository and commit, and "
            "that every entry in schemas/vendor-scanner-waivers.json still matches the "
            "upstream commit and the file bytes it was reviewed against."
        )
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="repository root to check (default: this checkout)",
    )
    parser.add_argument(
        "--pins",
        type=Path,
        default=None,
        help=f"vendor pin file (default: <root>/{DEFAULT_PINS.as_posix()})",
    )
    parser.add_argument(
        "--waivers",
        type=Path,
        default=None,
        help=f"scanner waiver file (default: <root>/{DEFAULT_WAIVERS.as_posix()})",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    pins_path = (args.pins if args.pins is not None else root / DEFAULT_PINS).resolve()
    # Not resolved: a waiver file that is a symbolic link is refused, not followed.
    waivers_path = args.waivers if args.waivers is not None else root / DEFAULT_WAIVERS
    waivers_path = waivers_path.absolute()

    license_errors = check_license_isolation(root)
    parity_errors, derived_count, pin_count = check_pin_parity(root, pins_path)
    waiver_errors, waiver_count = check_scanner_waivers(root, waivers_path)
    errors = license_errors + parity_errors + waiver_errors
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        print(
            "vendor license isolation, pin parity and scanner waivers: "
            f"{len(errors)} violation(s)",
            file=sys.stderr,
        )
        return 1
    print(
        "vendor license isolation, pin parity and scanner waivers: OK "
        f"({derived_count} derived vendor package(s), {pin_count} pin(s), "
        f"{waiver_count} scanner waiver(s))"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
