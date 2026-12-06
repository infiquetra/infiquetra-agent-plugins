#!/usr/bin/env python3
"""Compile the Gemini Desktop skill bundle from the catalog (standard library only).

Gemini for Mac Desktop keeps each skill as one flat ``SKILL.md`` string. It has
no package directory beside the skill, shares one skill listing across every
conversation, and asks for ASCII hyphens. ``scripts/install_client.py`` does not
serve it, so this compiler does: it reads ``schemas/gemini-desktop-profile.json``
and writes one self-contained ``<name>/SKILL.md`` per catalog-backed skill plus a
``manifest.json`` under the output directory (``build/gemini-desktop`` by
default, which Git ignores).

For each catalog-backed entry the compiler:

- reads ``plugins/<source_package>/skills/<source_skill>/SKILL.md`` and any
  ``inline_references`` the entry names, and appends each reference as a section;
- sets the frontmatter ``name`` to the entry's name, and the ``description`` when
  the entry carries a ``description_override``;
- turns em dashes and en dashes into ASCII hyphens;
- rewrites every form of the Claude plugin root variable, and every relative
  ``plugins/<package>`` path, to a path under ``${GEMINI_CONNECTED_FOLDER}``, the
  Connected Folder that holds a checkout of this repository;
- keeps the result within ``MAX_COMPILED_LINES``. An entry that declares
  ``"projection": "heading-trim"`` is cut at the last heading at or before line
  ``TRIM_BOUNDARY_LINE`` and gains a note naming the sections left out. An entry
  without that declaration fails the build when it is too long.

The descriptions of the enabled entries, formatted as ``- <name>: <description>``
and joined by newlines, must fit ``MAX_GEMINI_DESKTOP_CHARS``.

An ``external-gemini-only`` entry has no source in this catalog. Nothing is
compiled for it: the manifest records its description and expected digest.

``--check`` compiles in memory and compares the output directory byte for byte.
Exit status is 0 on success or an exact match, and 1 on any error or difference.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROFILE = Path("schemas") / "gemini-desktop-profile.json"
DEFAULT_OUT = Path("build") / "gemini-desktop"

PROFILE_SCHEMA_VERSION = "1"
MANIFEST_SCHEMA_VERSION = "1"
MAX_GEMINI_DESKTOP_CHARS = 8000
MAX_COMPILED_LINES = 350
TRIM_BOUNDARY_LINE = 340

CUSTODY_CATALOG = "catalog"
CUSTODY_EXTERNAL = "external-gemini-only"
PROJECTION_HEADING_TRIM = "heading-trim"

MANIFEST_FILENAME = "manifest.json"
SKILL_FILENAME = "SKILL.md"
CONNECTED_FOLDER = "${GEMINI_CONNECTED_FOLDER}"
PLUGIN_ROOT_NAME = "CLAUDE_PLUGIN_ROOT"

NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_NAME_LENGTH = 64
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")

PROFILE_KEYS = frozenset({"schema_version", "description", "skills"})
CATALOG_REQUIRED = ("name", "enabled", "custody", "source_package", "source_skill")
CATALOG_OPTIONAL = ("description_override", "inline_references", "projection")
EXTERNAL_REQUIRED = ("name", "enabled", "custody", "description", "expected_sha256")

FRONTMATTER_DELIMITER = "---"
FRONTMATTER_KEY = re.compile(r"([A-Za-z0-9_-]+):(.*)")
BLOCK_SCALAR = re.compile(r"[>|][+-]?[0-9]?[+-]?(?:\s+#.*)?")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
THEMATIC_BREAK = re.compile(r" {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})")
HEADING = re.compile(r" {0,3}#{1,6}[ \t]+(.*?)[ \t]*#*[ \t]*")

# ${CLAUDE_PLUGIN_ROOT}, the same with a default or alternate value that holds
# no nested expansion, and the unbraced $CLAUDE_PLUGIN_ROOT.
PLUGIN_ROOT_EXPANSION = re.compile(
    r"\$\{" + PLUGIN_ROOT_NAME + r"(?::?[-+=?][^{}]*)?\}|\$" + PLUGIN_ROOT_NAME + r"\b"
)
PLUGIN_ROOT_WORD = re.compile(r"\b" + PLUGIN_ROOT_NAME + r"\b")
# A relative plugins/<package> path: not the tail of a longer path, URL or name.
PACKAGE_PATH = re.compile(r"(?<![A-Za-z0-9_./\-}~$])plugins/([a-z0-9]+(?:-[a-z0-9]+)*)(?![a-z0-9-])")
# U+2014 EM DASH and U+2013 EN DASH.
DASHES = str.maketrans({"\u2014": "-", "\u2013": "-"})


class BuildError(Exception):
    """A profile, source or output problem that stops the build."""


@dataclass(frozen=True)
class Entry:
    """One validated profile entry."""

    name: str
    enabled: bool
    custody: str
    source_package: str | None = None
    source_skill: str | None = None
    description_override: str | None = None
    inline_references: tuple[str, ...] = ()
    projection: str | None = None
    description: str | None = None
    expected_sha256: str | None = None


def _safe_name(value: object) -> bool:
    return isinstance(value, str) and len(value) <= MAX_NAME_LENGTH and bool(NAME.fullmatch(value))


def _one_line(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == " ".join(value.split())


def _reference_error(value: object) -> str | None:
    """Why a path is not a usable inline reference, or None."""
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        return "must be a relative POSIX path"
    path = PurePosixPath(value)
    if path.is_absolute() or value != path.as_posix() or ".." in path.parts or "." in path.parts:
        return "must be a relative POSIX path that stays inside the skill directory"
    if path.name == SKILL_FILENAME and len(path.parts) == 1:
        return "must not be the skill document itself"
    return None


def _entry_from(document: object, where: str) -> Entry:
    if not isinstance(document, dict):
        raise BuildError(f"{where}: must be an object")
    name = document.get("name")
    if not _safe_name(name):
        raise BuildError(
            f"{where}: name must be lowercase letters, digits and single hyphens, "
            f"at most {MAX_NAME_LENGTH} characters"
        )
    where = f"{where} ({name})"
    enabled = document.get("enabled")
    if not isinstance(enabled, bool):
        raise BuildError(f"{where}: enabled must be true or false")
    custody = document.get("custody")
    if custody == CUSTODY_CATALOG:
        required, optional = CATALOG_REQUIRED, CATALOG_OPTIONAL
    elif custody == CUSTODY_EXTERNAL:
        required, optional = EXTERNAL_REQUIRED, ()
    else:
        raise BuildError(f'{where}: custody must be "{CUSTODY_CATALOG}" or "{CUSTODY_EXTERNAL}"')
    kind = "a catalog entry" if custody == CUSTODY_CATALOG else f"an {CUSTODY_EXTERNAL} entry"
    missing = [key for key in required if key not in document]
    if missing:
        raise BuildError(f"{where}: {kind} needs {', '.join(missing)}")
    unknown = sorted(set(document) - set(required) - set(optional))
    if unknown:
        raise BuildError(f"{where}: {kind} does not take {', '.join(unknown)}")

    if custody == CUSTODY_EXTERNAL:
        if not _one_line(document["description"]):
            raise BuildError(f"{where}: description must be one non-empty line")
        digest = document["expected_sha256"]
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise BuildError(f"{where}: expected_sha256 must be 64 lowercase hexadecimal digits")
        return Entry(
            name=name, enabled=enabled, custody=custody,
            description=document["description"], expected_sha256=digest,
        )

    for key in ("source_package", "source_skill"):
        if not _safe_name(document[key]):
            raise BuildError(f"{where}: {key} must be a package or skill directory name")
    override = document.get("description_override")
    if override is not None and not _one_line(override):
        raise BuildError(f"{where}: description_override must be one non-empty line")
    references = document.get("inline_references", [])
    if not isinstance(references, list):
        raise BuildError(f"{where}: inline_references must be a list")
    for reference in references:
        problem = _reference_error(reference)
        if problem:
            raise BuildError(f"{where}: inline reference {reference!r} {problem}")
    if len(set(references)) != len(references):
        raise BuildError(f"{where}: inline_references repeats a path")
    projection = document.get("projection")
    if projection is not None and projection != PROJECTION_HEADING_TRIM:
        raise BuildError(f'{where}: projection must be "{PROJECTION_HEADING_TRIM}" when present')
    return Entry(
        name=name, enabled=enabled, custody=custody,
        source_package=document["source_package"], source_skill=document["source_skill"],
        description_override=override, inline_references=tuple(references),
        projection=projection,
    )


def load_profile(path: Path) -> list[Entry]:
    """Read and validate the profile. Any problem raises ``BuildError``."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise BuildError(f"{path}: could not be read: {error}") from error
    except json.JSONDecodeError as error:
        raise BuildError(f"{path}: not valid JSON: {error}") from error
    if not isinstance(document, dict):
        raise BuildError(f"{path}: must be a JSON object")
    if document.get("schema_version") != PROFILE_SCHEMA_VERSION:
        raise BuildError(f'{path}: schema_version must be "{PROFILE_SCHEMA_VERSION}"')
    unknown = sorted(set(document) - PROFILE_KEYS)
    if unknown:
        raise BuildError(f"{path}: does not take the top-level key {', '.join(unknown)}")
    skills = document.get("skills")
    if not isinstance(skills, list) or not skills:
        raise BuildError(f"{path}: skills must be a non-empty list")
    entries = [_entry_from(item, f"{path}: skills[{index}]") for index, item in enumerate(skills)]
    seen: set[str] = set()
    for entry in entries:
        if entry.name in seen:
            raise BuildError(f"{path}: the skill name {entry.name} is declared twice")
        seen.add(entry.name)
    return entries


def split_frontmatter(text: str, where: str) -> tuple[list[str], list[str]]:
    """The frontmatter lines (without delimiters) and the lines after it."""
    lines = text.split("\n")
    if not lines or lines[0].rstrip() != FRONTMATTER_DELIMITER:
        raise BuildError(f"{where}: does not start with YAML frontmatter")
    for index in range(1, len(lines)):
        if lines[index].rstrip() == FRONTMATTER_DELIMITER:
            return lines[1:index], lines[index + 1:]
    raise BuildError(f"{where}: the YAML frontmatter is not closed")


def _key_block(frontmatter: list[str], key: str) -> tuple[int, int] | None:
    """The line range ``[start, end)`` a top-level key and its value occupy."""
    start = None
    for index, line in enumerate(frontmatter):
        match = FRONTMATTER_KEY.fullmatch(line)
        if match and start is None and match.group(1) == key:
            start = index
        elif start is not None and line and line[0] not in " \t":
            return start, index
    return None if start is None else (start, len(frontmatter))


def read_description(frontmatter: list[str], where: str) -> str:
    """The description as one line, whichever YAML scalar style the source uses."""
    block = _key_block(frontmatter, "description")
    if block is None:
        raise BuildError(f"{where}: the frontmatter has no description")
    head = FRONTMATTER_KEY.fullmatch(frontmatter[block[0]]).group(2).strip()
    rest = [line.strip() for line in frontmatter[block[0] + 1:block[1]]]
    if BLOCK_SCALAR.fullmatch(head):
        value = " ".join(rest)
    else:
        joined = " ".join([head, *rest]).strip()
        if joined[:1] == '"':
            try:
                value = json.loads(joined)
            except json.JSONDecodeError as error:
                raise BuildError(
                    f"{where}: the double-quoted description could not be read: {error}"
                ) from error
            if not isinstance(value, str):
                raise BuildError(f"{where}: the description is not a string")
        elif joined[:1] == "'":
            if len(joined) < 2 or joined[-1] != "'":
                raise BuildError(f"{where}: the single-quoted description is not closed")
            value = joined[1:-1].replace("''", "'")
        else:
            # In a plain scalar, a hash after a space starts a comment.
            value = re.split(r"\s+#", joined, maxsplit=1)[0]
    value = " ".join(value.split())
    if not value:
        raise BuildError(f"{where}: the description is empty")
    return value


def _set_key(frontmatter: list[str], key: str, line: str, where: str) -> list[str]:
    block = _key_block(frontmatter, key)
    if block is None:
        raise BuildError(f"{where}: the frontmatter has no {key}")
    return [*frontmatter[:block[0]], line, *frontmatter[block[1]:]]


def rewrite_paths(text: str, package: str, packages: frozenset[str], where: str) -> str:
    """Point plugin root references and relative plugin paths at the Connected Folder."""
    package_root = f"{CONNECTED_FOLDER}/plugins/{package}"
    text = PLUGIN_ROOT_EXPANSION.sub(lambda _match: package_root, text)
    if re.search(r"[${]" + PLUGIN_ROOT_NAME, text):
        raise BuildError(
            f"{where}: holds a ${{{PLUGIN_ROOT_NAME}}} expansion this compiler cannot rewrite"
        )
    text = PLUGIN_ROOT_WORD.sub(lambda _match: package_root, text)

    def connect(match: re.Match[str]) -> str:
        if match.group(1) not in packages:
            return match.group(0)
        return f"{CONNECTED_FOLDER}/{match.group(0)}"

    return PACKAGE_PATH.sub(connect, text)


def headings(lines: list[str], start: int) -> list[tuple[int, str]]:
    """``(line number, title)`` for each heading outside a code fence, from ``start``."""
    found: list[tuple[int, str]] = []
    fence: str | None = None
    for index in range(start, len(lines)):
        line = lines[index]
        marker = FENCE.fullmatch(line)
        if fence is not None:
            closes = (
                marker is not None
                and marker.group(1)[0] == fence[0]
                and len(marker.group(1)) >= len(fence)
                and not marker.group(2).strip()
            )
            if closes:
                fence = None
            continue
        if marker:
            fence = marker.group(1)
            continue
        match = HEADING.fullmatch(line)
        if match and match.group(1):
            found.append((index + 1, match.group(1)))
    return found


def _strip_trailing_blank(lines: list[str]) -> list[str]:
    end = len(lines)
    while end and not lines[end - 1].strip():
        end -= 1
    return lines[:end]


def _strip_trailing_rule(lines: list[str], body_start: int) -> list[str]:
    """Drop a horizontal rule left at the end, so the footer's own rule is the only one.

    Lines before ``body_start`` are the frontmatter and are never dropped.
    """
    lines = _strip_trailing_blank(lines)
    if len(lines) > body_start and THEMATIC_BREAK.fullmatch(lines[-1]):
        lines = _strip_trailing_blank(lines[:-1])
    return lines


def _footer(entry: Entry, omitted: list[str]) -> list[str]:
    source_directory = f"plugins/{entry.source_package}/skills/{entry.source_skill}"
    lines = [
        "",
        "---",
        "",
        f"Compiled for Gemini Desktop from `{source_directory}/{SKILL_FILENAME}` in the "
        f"infiquetra-agent-plugins catalog. `{CONNECTED_FOLDER}` stands for the Connected Folder "
        "that holds a checkout of that repository. A path this skill gives relative to its own "
        f"directory, such as `references/` or `scripts/`, is under "
        f"`{CONNECTED_FOLDER}/{source_directory}/`.",
    ]
    if omitted:
        lines += [
            "",
            f"Trimmed at a heading to stay within {MAX_COMPILED_LINES} lines. Sections left out: "
            f"{'; '.join(omitted)}. Read them in "
            f"`{CONNECTED_FOLDER}/{source_directory}/{SKILL_FILENAME}`.",
        ]
    return lines


def _read_text(path: Path, root: Path, where: str) -> tuple[str, bytes]:
    relative = path.relative_to(root).as_posix()
    if path.is_symlink() or not path.is_file():
        raise BuildError(f"{where}: {relative} is not a regular file")
    try:
        payload = path.read_bytes()
        text = payload.decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise BuildError(f"{where}: {relative} could not be read as UTF-8 text: {error}") from error
    return text.replace("\r\n", "\n").replace("\r", "\n"), payload


def compile_entry(root: Path, entry: Entry, packages: frozenset[str]) -> tuple[str, str, str]:
    """Compile one catalog entry. Returns the document, its description and the source digest."""
    where = f"skill {entry.name}"
    skill_directory = root / "plugins" / entry.source_package / "skills" / entry.source_skill
    source = skill_directory / SKILL_FILENAME
    if not source.is_file():
        raise BuildError(f"{where}: {source.relative_to(root).as_posix()} does not exist")
    text, payload = _read_text(source, root, where)
    frontmatter, body = split_frontmatter(text, where)
    frontmatter = _set_key(frontmatter, "name", f"name: {entry.name}", where)
    if entry.description_override is not None:
        frontmatter = _set_key(
            frontmatter, "description",
            "description: " + json.dumps(entry.description_override, ensure_ascii=False), where,
        )
    else:
        read_description(frontmatter, where)

    lines = [FRONTMATTER_DELIMITER, *frontmatter, FRONTMATTER_DELIMITER, *_strip_trailing_blank(body)]
    for reference in entry.inline_references:
        reference_text, _payload = _read_text(skill_directory / reference, root, where)
        lines += [
            "", "---", "", f"## Inlined reference: `{reference}`", "",
            *_strip_trailing_blank(reference_text.split("\n")),
        ]
    body_start = len(frontmatter) + 2
    lines = rewrite_paths(
        "\n".join(lines).translate(DASHES), entry.source_package, packages, where
    ).split("\n")

    omitted: list[str] = []
    if len(lines) + len(_footer(entry, [])) > MAX_COMPILED_LINES:
        total = len(lines) + len(_footer(entry, []))
        if entry.projection != PROJECTION_HEADING_TRIM:
            raise BuildError(
                f"{where}: compiles to {total} lines, over the {MAX_COMPILED_LINES}-line limit, "
                f'and its profile entry does not declare "projection": "{PROJECTION_HEADING_TRIM}"'
            )
        found = headings(lines, body_start)
        boundaries = [
            number for number, _title in found
            if number <= TRIM_BOUNDARY_LINE and any(
                line.strip() for line in lines[body_start:number - 1]
            )
        ]
        if not boundaries:
            raise BuildError(
                f"{where}: compiles to {total} lines and has no heading at or before line "
                f"{TRIM_BOUNDARY_LINE} to trim at"
            )
        boundary = boundaries[-1]
        omitted = [title for number, title in found if number >= boundary]
        lines = lines[:boundary - 1]
    lines = _strip_trailing_rule(lines, body_start) + _footer(entry, omitted)
    if len(lines) > MAX_COMPILED_LINES:
        raise BuildError(
            f"{where}: compiles to {len(lines)} lines, over the {MAX_COMPILED_LINES}-line limit"
        )
    compiled = "\n".join(lines) + "\n"
    if PLUGIN_ROOT_NAME in compiled:
        raise BuildError(f"{where}: the compiled document still names {PLUGIN_ROOT_NAME}")
    compiled_frontmatter, _body = split_frontmatter(compiled, where)
    description = read_description(compiled_frontmatter, where)
    return compiled, description, hashlib.sha256(payload).hexdigest()


def listing(enabled: list[tuple[str, str]]) -> str:
    """The skill listing Gemini Desktop shows: one ``- name: description`` line per skill."""
    return "\n".join(f"- {name}: {description}" for name, description in sorted(enabled))


def catalog_commit(root: Path) -> str:
    """The commit ``root`` is checked out at, or ``unknown`` when it is not a Git checkout."""
    try:
        top = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=30, check=False,
        )
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != root.resolve():
            return "unknown"
        head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    commit = head.stdout.strip()
    return commit if head.returncode == 0 and COMMIT.fullmatch(commit) else "unknown"


def build(root: Path, profile_path: Path) -> dict[str, bytes]:
    """Compile the whole bundle in memory: output path to file bytes."""
    entries = load_profile(profile_path)
    plugins = root / "plugins"
    packages = frozenset(
        path.name for path in plugins.iterdir() if path.is_dir()
    ) if plugins.is_dir() else frozenset()
    files: dict[str, bytes] = {}
    records: list[dict[str, object]] = []
    enabled: list[tuple[str, str]] = []
    for entry in entries:
        if entry.custody == CUSTODY_EXTERNAL:
            description = entry.description.translate(DASHES)
            records.append({
                "name": entry.name, "enabled": entry.enabled, "custody": entry.custody,
                "description": description, "source_package": None, "source_skill": None,
                "source_sha256": None, "expected_sha256": entry.expected_sha256,
                "compiled_sha256": None, "path": None,
            })
        else:
            compiled, description, source_digest = compile_entry(root, entry, packages)
            payload = compiled.encode("utf-8")
            path = f"{entry.name}/{SKILL_FILENAME}"
            files[path] = payload
            records.append({
                "name": entry.name, "enabled": entry.enabled, "custody": entry.custody,
                "description": description, "source_package": entry.source_package,
                "source_skill": entry.source_skill, "source_sha256": source_digest,
                "compiled_sha256": hashlib.sha256(payload).hexdigest(), "path": path,
            })
        if entry.enabled:
            enabled.append((entry.name, description))

    total = len(listing(enabled))
    if total > MAX_GEMINI_DESKTOP_CHARS:
        lengths = ", ".join(
            f"{name} ({len(description)})"
            for name, description in sorted(enabled, key=lambda item: (-len(item[1]), item[0]))
        )
        raise BuildError(
            f"the enabled skill listing is {total} characters, over the "
            f"{MAX_GEMINI_DESKTOP_CHARS}-character limit. Description lengths: {lengths}"
        )
    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "catalog_commit": catalog_commit(root),
        "total_enabled_chars": total,
        "max_enabled_chars": MAX_GEMINI_DESKTOP_CHARS,
        "skills": sorted(records, key=lambda record: record["name"]),
    }
    files[MANIFEST_FILENAME] = (
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    return files


def _tree(out: Path) -> tuple[set[str], set[str]]:
    """Every file and every directory under ``out``, as POSIX paths relative to it."""
    files: set[str] = set()
    directories: set[str] = set()
    for path in sorted(out.rglob("*")):
        relative = path.relative_to(out).as_posix()
        if path.is_dir() and not path.is_symlink():
            directories.add(relative)
        else:
            files.add(relative)
    return files, directories


def differences(out: Path, files: dict[str, bytes]) -> list[str]:
    """How ``out`` differs from a fresh compilation. Empty when it matches byte for byte."""
    if out.is_symlink() or not out.is_dir():
        return [f"{out} is not a directory"]
    found: list[str] = []
    present, directories = _tree(out)
    expected_directories = {str(PurePosixPath(path).parent) for path in files} - {"."}
    for path in sorted(files):
        target = out / path
        if path not in present:
            found.append(f"{path} is missing")
        elif target.is_symlink() or not target.is_file():
            found.append(f"{path} is not a regular file")
        elif target.read_bytes() != files[path]:
            found.append(f"{path} differs from a fresh compilation")
    found += [f"{path} is not part of the bundle" for path in sorted(present - set(files))]
    found += [
        f"{path}/ is not part of the bundle" for path in sorted(directories - expected_directories)
    ]
    return found


def write(out: Path, files: dict[str, bytes]) -> list[str]:
    """Write the bundle and remove skill directories the profile no longer names.

    Returns the directories removed. Refuses a directory this compiler did not
    create, and refuses to delete anything except a stale ``<name>/SKILL.md``.
    """
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise BuildError(f"{out} is not a directory")
    stale: list[str] = []
    if out.is_dir() and any(out.iterdir()):
        manifest = out / MANIFEST_FILENAME
        try:
            previous = json.loads(manifest.read_text(encoding="utf-8"))
            recognised = isinstance(previous, dict) and isinstance(previous.get("skills"), list)
        except (OSError, ValueError):
            recognised = False
        if manifest.is_symlink() or not recognised:
            raise BuildError(
                f"{out} holds files but no bundle manifest, so it is not a directory this "
                "compiler wrote. Choose an empty directory or an earlier bundle."
            )
        present, directories = _tree(out)
        expected_directories = {str(PurePosixPath(path).parent) for path in files} - {"."}
        for directory in sorted(directories - expected_directories):
            inside = {path for path in present if path.startswith(directory + "/")}
            if "/" in directory or inside != {f"{directory}/{SKILL_FILENAME}"}:
                raise BuildError(
                    f"{out / directory} is not part of the bundle and is not a stale skill "
                    "directory. Remove it or choose another output directory."
                )
            stale.append(directory)
        unexpected = sorted(
            path for path in present - set(files)
            if PurePosixPath(path).parts[0] not in stale
        )
        if unexpected:
            raise BuildError(
                f"{out / unexpected[0]} is not part of the bundle. Remove it or choose another "
                "output directory."
            )
    for directory in stale:
        (out / directory / SKILL_FILENAME).unlink()
        (out / directory).rmdir()
    for path, payload in sorted(files.items()):
        target = out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_symlink():
            target.unlink()
        target.write_bytes(payload)
    return stale


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Compile the Gemini Desktop skill bundle: one self-contained SKILL.md per "
            "catalog-backed skill in the profile, and a manifest with SHA-256 digests."
        )
    )
    parser.add_argument(
        "--root", type=Path, default=ROOT,
        help="catalog checkout to compile from (default: this repository)",
    )
    parser.add_argument(
        "--profile", type=Path, default=None,
        help=f"profile to compile (default: {DEFAULT_PROFILE.as_posix()} under --root)",
    )
    parser.add_argument(
        "--out", type=Path, default=None,
        help=f"output directory (default: {DEFAULT_OUT.as_posix()} under --root)",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="write nothing: exit 1 unless the output directory matches a fresh compilation",
    )
    arguments = parser.parse_args(argv)
    root = arguments.root.resolve()
    profile = arguments.profile if arguments.profile is not None else root / DEFAULT_PROFILE
    out = arguments.out if arguments.out is not None else root / DEFAULT_OUT

    try:
        files = build(root, profile)
        if arguments.check:
            found = differences(out, files)
            for difference in found:
                print(f"error: {difference}", file=sys.stderr)
            if found:
                print(
                    f"Gemini Desktop bundle in {out} is stale: {len(found)} difference(s). "
                    "Run scripts/build_gemini_desktop_skills.py to rebuild it.",
                    file=sys.stderr,
                )
                return 1
            print(f"Gemini Desktop bundle in {out} is current.")
            return 0
        removed = write(out, files)
    except BuildError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    manifest = json.loads(files[MANIFEST_FILENAME])
    enabled = sum(1 for record in manifest["skills"] if record["enabled"])
    print(
        f"Compiled {len(files) - 1} skill document(s) for {len(manifest['skills'])} profile "
        f"entries ({enabled} enabled) into {out}. Enabled listing: "
        f"{manifest['total_enabled_chars']} of {MAX_GEMINI_DESKTOP_CHARS} characters."
    )
    for directory in removed:
        print(f"Removed stale skill directory {directory}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
