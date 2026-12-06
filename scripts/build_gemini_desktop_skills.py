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
- rewrites every form of the Claude plugin root variable, every relative
  ``plugins/<package>`` or ``./plugins/<package>`` path, and every
  ``.agents/skills/<skill>/`` path (where a client installer would have put the
  skill) to a path under ``${GEMINI_CONNECTED_FOLDER}``, the Connected Folder
  that holds a checkout of this repository;
- inside a shell code fence, wraps each rewritten path in double quotes unless it
  already sits in a quoted string or a comment, so a Connected Folder whose path
  holds a space stays one argument;
- keeps the result within ``MAX_COMPILED_LINES``. An entry without a projection
  fails the build when it is too long. ``"projection": "heading-trim"`` cuts the
  document at the last heading at or before line ``TRIM_BOUNDARY_LINE``.
  ``"projection": "omit-sections"`` keeps every heading and replaces the body of
  each section named in ``omit_sections`` with one line that says where to read
  it. Both add a note naming the sections left out.

The descriptions of the enabled entries, formatted as ``- <name>: <description>``
and joined by newlines, must fit ``MAX_GEMINI_DESKTOP_CHARS``.

An ``external-gemini-only`` entry has no source in this catalog. Nothing is
compiled for it: the manifest records its description and expected digest.

A build never opens an existing output file for writing: each file is written
under a temporary name and renamed into place, so a hard-linked copy elsewhere
keeps its bytes. A first build is staged beside the output directory and renamed
onto it whole. A rebuild writes the manifest last. It removes a skill directory
only when the previous manifest records it, and it refuses to touch anything else
it finds in the output directory.

``--check`` compiles in memory and compares the output directory byte for byte.
Exit status is 0 on success or an exact match, and 1 on any error or difference.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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
PROJECTION_OMIT_SECTIONS = "omit-sections"
PROJECTIONS = (PROJECTION_HEADING_TRIM, PROJECTION_OMIT_SECTIONS)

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
CATALOG_OPTIONAL = ("description_override", "inline_references", "projection", "omit_sections")
EXTERNAL_REQUIRED = ("name", "enabled", "custody", "description", "expected_sha256")

FRONTMATTER_DELIMITER = "---"
FRONTMATTER_KEY = re.compile(r"([A-Za-z0-9_-]+):(.*)")
BLOCK_SCALAR = re.compile(r"[>|][+-]?[0-9]?[+-]?(?:\s+#.*)?")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
THEMATIC_BREAK = re.compile(r" {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})")
HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*")

# ${CLAUDE_PLUGIN_ROOT}, the same with a default or alternate value that holds
# no nested expansion, and the unbraced $CLAUDE_PLUGIN_ROOT.
PLUGIN_ROOT_EXPANSION = re.compile(
    r"\$\{" + PLUGIN_ROOT_NAME + r"(?::?[-+=?][^{}]*)?\}|\$" + PLUGIN_ROOT_NAME + r"\b"
)
PLUGIN_ROOT_WORD = re.compile(r"\b" + PLUGIN_ROOT_NAME + r"\b")
# A relative plugins/<package> or ./plugins/<package> path: not the tail of a
# longer path, URL or name.
PACKAGE_PATH = re.compile(
    r"(?<![A-Za-z0-9_./\-}~$])(?:\./)?plugins/([a-z0-9]+(?:-[a-z0-9]+)*)(?![a-z0-9-])"
)
# A relative .agents/skills/<skill>/ path, where a client installer puts a skill
# inside the project being worked on.
INSTALLED_SKILL_PATH = re.compile(
    r"(?<![A-Za-z0-9_./\-}~$])(?:\./)?\.agents/skills/([a-z0-9]+(?:-[a-z0-9]+)*)(?=/)"
)
# A Connected Folder path as one shell word.
CONNECTED_PATH = re.compile(re.escape(CONNECTED_FOLDER) + r"[A-Za-z0-9_./~+@%-]*")
SHELL_FENCES = frozenset({"bash", "sh", "shell", "zsh", "ksh", "console"})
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
    omit_sections: tuple[str, ...] = ()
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
    if projection is not None and projection not in PROJECTIONS:
        raise BuildError(
            f"{where}: projection must be "
            + " or ".join(f'"{known}"' for known in PROJECTIONS) + " when present"
        )
    sections = document.get("omit_sections")
    if (projection == PROJECTION_OMIT_SECTIONS) != (sections is not None):
        raise BuildError(
            f'{where}: omit_sections goes with "projection": "{PROJECTION_OMIT_SECTIONS}", '
            "and each needs the other"
        )
    if sections is not None:
        if not isinstance(sections, list) or not sections:
            raise BuildError(f"{where}: omit_sections must be a non-empty list of heading titles")
        if not all(_one_line(title) for title in sections):
            raise BuildError(f"{where}: each omit_sections title must be one non-empty line")
        if len(set(sections)) != len(sections):
            raise BuildError(f"{where}: omit_sections repeats a title")
    return Entry(
        name=name, enabled=enabled, custody=custody,
        source_package=document["source_package"], source_skill=document["source_skill"],
        description_override=override, inline_references=tuple(references),
        projection=projection, omit_sections=tuple(sections or ()),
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


def rewrite_paths(
    text: str, package: str, packages: frozenset[str], where: str,
    *, skill_packages: dict[str, str] | None = None,
) -> str:
    """Point plugin root references and relative catalog paths at the Connected Folder.

    ``skill_packages`` maps a skill directory name to the package that holds it.
    A ``.agents/skills/<skill>/`` path whose skill is in the map is rewritten to
    that skill's directory in the catalog; any other is left as it is.
    """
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
        return f"{CONNECTED_FOLDER}/plugins/{match.group(1)}"

    def connect_installed(match: re.Match[str]) -> str:
        owner = (skill_packages or {}).get(match.group(1))
        if owner is None:
            return match.group(0)
        return f"{CONNECTED_FOLDER}/plugins/{owner}/skills/{match.group(1)}"

    return INSTALLED_SKILL_PATH.sub(connect_installed, PACKAGE_PATH.sub(connect, text))


def _scan(lines: list[str], start: int) -> list[tuple[int, str, str | None]]:
    """Classify each line from ``start``: ``(index, kind, detail)``.

    ``kind`` is ``"fence"`` for a line that opens or closes a code fence,
    ``"code"`` for a line inside one (``detail`` is the fence's language, lower
    case, or an empty string), and ``"text"`` for any other line.
    """
    found: list[tuple[int, str, str | None]] = []
    fence: str | None = None
    language = ""
    for index in range(start, len(lines)):
        marker = FENCE.fullmatch(lines[index])
        if fence is not None:
            closes = (
                marker is not None
                and marker.group(1)[0] == fence[0]
                and len(marker.group(1)) >= len(fence)
                and not marker.group(2).strip()
            )
            if closes:
                fence = None
                found.append((index, "fence", None))
            else:
                found.append((index, "code", language))
        elif marker:
            fence = marker.group(1)
            language = (marker.group(2).split() or [""])[0].lower()
            found.append((index, "fence", None))
        else:
            found.append((index, "text", None))
    return found


def outline(lines: list[str], start: int) -> list[tuple[int, int, str]]:
    """``(line number, level, title)`` for each heading outside a code fence, from ``start``."""
    found: list[tuple[int, int, str]] = []
    for index, kind, _detail in _scan(lines, start):
        match = HEADING.fullmatch(lines[index]) if kind == "text" else None
        if match and match.group(2):
            found.append((index + 1, len(match.group(1)), match.group(2)))
    return found


def headings(lines: list[str], start: int) -> list[tuple[int, str]]:
    """``(line number, title)`` for each heading outside a code fence, from ``start``."""
    return [(number, title) for number, _level, title in outline(lines, start)]


def _quote_shell_line(line: str) -> str:
    """Wrap each unquoted Connected Folder path on one shell line in double quotes."""
    pieces: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(line):
        character = line[index]
        if quote is None and line.startswith(CONNECTED_FOLDER, index):
            path = CONNECTED_PATH.match(line, index).group(0)
            # A path that touches a quotation mark is already part of a quoted
            # word the scan below cannot see into, such as "$(cmd "<path>")". A
            # mark behind a backslash is a literal character and quotes nothing.
            before = "" if line[max(index - 2, 0):index - 1] == "\\" else line[index - 1:index]
            touching = before + line[index + len(path):index + len(path) + 1]
            pieces.append(path if '"' in touching or "'" in touching else f'"{path}"')
            index += len(path)
            continue
        if quote != "'" and character == "\\" and index + 1 < len(line):
            pieces.append(line[index:index + 2])
            index += 2
            continue
        if quote is None:
            if character == "#" and (index == 0 or line[index - 1] in " \t;"):
                pieces.append(line[index:])
                break
            if character in "'\"":
                quote = character
        elif character == quote:
            quote = None
        pieces.append(character)
        index += 1
    return "".join(pieces)


def quote_shell_paths(lines: list[str], start: int) -> list[str]:
    """Quote Connected Folder paths on the lines of shell code fences, from ``start``."""
    quoted = list(lines)
    for index, kind, language in _scan(lines, start):
        if kind == "code" and language in SHELL_FENCES and CONNECTED_FOLDER in lines[index]:
            quoted[index] = _quote_shell_line(lines[index])
    return quoted


def omit_sections(
    lines: list[str], start: int, titles: tuple[str, ...], pointer: str, where: str,
) -> list[str]:
    """Replace the body of each named section with ``pointer``, keeping its heading.

    A section runs from its heading to the next heading of the same or a higher
    level. Each title must match exactly one heading, and no named section may
    sit inside another.
    """
    found = outline(lines, start)
    spans: list[tuple[int, int, str]] = []
    for title in titles:
        matches = [position for position, item in enumerate(found) if item[2] == title]
        if len(matches) != 1:
            raise BuildError(
                f"{where}: omit_sections names the section {title!r}, which "
                f"{len(matches)} headings match. It must match exactly one"
            )
        number, level, _title = found[matches[0]]
        end = next(
            (later for later, later_level, _t in found[matches[0] + 1:] if later_level <= level),
            len(lines) + 1,
        )
        spans.append((number, end, title))
    spans.sort()
    for (_first, first_end, first_title), (second, _end, second_title) in zip(spans, spans[1:]):
        if second < first_end:
            raise BuildError(
                f"{where}: omit_sections names {second_title!r}, which is inside the section "
                f"{first_title!r} that is already left out"
            )
    for number, end, _title in reversed(spans):
        replacement = ["", pointer] + ([""] if end <= len(lines) else [])
        lines = [*lines[:number], *replacement, *lines[end - 1:]]
    return lines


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


def _source_directory(entry: Entry) -> str:
    return f"plugins/{entry.source_package}/skills/{entry.source_skill}"


def _footer(entry: Entry, omitted: list[str], *, trimmed: bool = True) -> list[str]:
    source_directory = _source_directory(entry)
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
        opening = (
            f"Trimmed at a heading to stay within {MAX_COMPILED_LINES} lines. Sections left out: "
            if trimmed else
            f"Shortened to stay within {MAX_COMPILED_LINES} lines. Each of these sections keeps "
            "its heading and leaves out its body: "
        )
        lines += [
            "",
            f"{opening}{'; '.join(omitted)}. Read them in "
            f"`{CONNECTED_FOLDER}/{source_directory}/{SKILL_FILENAME}`.",
        ]
    return lines


def _read_text(path: Path, root: Path, inside: Path, where: str) -> tuple[str, bytes]:
    """Read a catalog file that must lie, link-free, inside the directory ``inside``.

    No component of the path below ``root`` may be a symbolic link, and the
    resolved file must still be under the resolved ``inside``.
    """
    relative = path.relative_to(root)
    component = root
    for part in relative.parts:
        component = component / part
        if component.is_symlink():
            raise BuildError(
                f"{where}: {relative.as_posix()} is reached through the symbolic link "
                f"{component.relative_to(root).as_posix()}, so it may lie outside "
                f"{inside.relative_to(root).as_posix()}"
            )
    relative = relative.as_posix()
    if not path.exists():
        raise BuildError(f"{where}: {relative} does not exist")
    if not path.is_file():
        raise BuildError(f"{where}: {relative} is not a regular file")
    if not path.resolve().is_relative_to(inside.resolve()):
        raise BuildError(
            f"{where}: {relative} resolves outside {inside.relative_to(root).as_posix()}"
        )
    try:
        payload = path.read_bytes()
        text = payload.decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise BuildError(f"{where}: {relative} could not be read as UTF-8 text: {error}") from error
    return text.replace("\r\n", "\n").replace("\r", "\n"), payload


def compile_entry(
    root: Path, entry: Entry, packages: frozenset[str],
    skill_packages: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    """Compile one catalog entry. Returns the document, its description and the source digest.

    ``skill_packages`` maps each skill directory name that exactly one package
    holds to that package. The entry's own skill always maps to its own package.
    """
    where = f"skill {entry.name}"
    skill_directory = root / "plugins" / entry.source_package / "skills" / entry.source_skill
    source = skill_directory / SKILL_FILENAME
    text, payload = _read_text(source, root, skill_directory, where)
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
        reference_text, _payload = _read_text(
            skill_directory / reference, root, skill_directory, where
        )
        lines += [
            "", "---", "", f"## Inlined reference: `{reference}`", "",
            *_strip_trailing_blank(reference_text.split("\n")),
        ]
    body_start = len(frontmatter) + 2
    lines = rewrite_paths(
        "\n".join(lines).translate(DASHES), entry.source_package, packages, where,
        skill_packages={**(skill_packages or {}), entry.source_skill: entry.source_package},
    ).split("\n")
    lines = quote_shell_paths(lines, body_start)

    omitted: list[str] = []
    trimmed = True
    total = len(lines) + len(_footer(entry, []))
    if total > MAX_COMPILED_LINES and entry.projection is None:
        raise BuildError(
            f"{where}: compiles to {total} lines, over the {MAX_COMPILED_LINES}-line limit, "
            "and its profile entry does not declare a projection ("
            + " or ".join(f'"{known}"' for known in PROJECTIONS) + ")"
        )
    if total > MAX_COMPILED_LINES and entry.projection == PROJECTION_OMIT_SECTIONS:
        trimmed = False
        omitted = [title.translate(DASHES) for title in entry.omit_sections]
        pointer = (
            f"Left out of this compiled skill to stay within {MAX_COMPILED_LINES} lines. Read "
            f"this section in `{CONNECTED_FOLDER}/{_source_directory(entry)}/{SKILL_FILENAME}`."
        )
        lines = omit_sections(lines, body_start, tuple(omitted), pointer, where)
    elif total > MAX_COMPILED_LINES:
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
    lines = _strip_trailing_rule(lines, body_start) + _footer(entry, omitted, trimmed=trimmed)
    if len(lines) > MAX_COMPILED_LINES:
        raise BuildError(
            f"{where}: compiles to {len(lines)} lines, over the {MAX_COMPILED_LINES}-line limit"
            + ("" if trimmed else ", after leaving out the sections its profile entry names")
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
    holders: dict[str, list[str]] = {}
    for package in sorted(packages):
        skills = plugins / package / "skills"
        if skills.is_dir() and not skills.is_symlink():
            for skill in skills.iterdir():
                if (skill / SKILL_FILENAME).is_file():
                    holders.setdefault(skill.name, []).append(package)
    skill_packages = {skill: held[0] for skill, held in holders.items() if len(held) == 1}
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
            compiled, description, source_digest = compile_entry(
                root, entry, packages, skill_packages
            )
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


def _owned_documents(out: Path) -> set[str] | None:
    """The ``<name>/SKILL.md`` paths the manifest in ``out`` records.

    None when ``out`` holds no manifest this compiler could have written.
    """
    manifest = out / MANIFEST_FILENAME
    if manifest.is_symlink() or not manifest.is_file():
        return None
    try:
        previous = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(previous, dict) or not isinstance(previous.get("skills"), list):
        return None
    owned: set[str] = set()
    for record in previous["skills"]:
        path = record.get("path") if isinstance(record, dict) else None
        name = record.get("name") if isinstance(record, dict) else None
        if _safe_name(name) and path == f"{name}/{SKILL_FILENAME}":
            owned.add(path)
    return owned


def _mode(bits: int) -> int:
    """``bits`` as the current umask would leave them on a newly created file or directory."""
    mask = os.umask(0)
    os.umask(mask)
    return bits & ~mask


def _replace_file(target: Path, payload: bytes) -> None:
    """Put ``payload`` at ``target`` without writing into a file that is already there.

    The bytes go to a new temporary file in the same directory, which is then
    renamed over ``target``. Another name for the old file, such as a hard link
    outside the output directory, keeps the old bytes.
    """
    handle = tempfile.NamedTemporaryFile(
        dir=target.parent, prefix=f".{target.name}.", suffix=".tmp", delete=False
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(payload)
        os.chmod(temporary, _mode(0o666))
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def write(out: Path, files: dict[str, bytes]) -> list[str]:
    """Write the bundle and remove skill directories the profile no longer names.

    Returns the directories removed. A directory is removed only when the
    manifest already in ``out`` records it. Anything else found in ``out`` that
    is neither recorded there nor byte for byte what this build would write
    stops the build before it changes anything.

    A first build is staged in a temporary directory beside ``out`` and renamed
    onto it, so an interrupted first build leaves ``out`` as it was. A rebuild
    replaces each document, removes the stale directories and writes the
    manifest last, so an interrupted rebuild still holds a manifest and can be
    run again.
    """
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise BuildError(f"{out} is not a directory")
    present, directories = _tree(out) if out.is_dir() else (set(), set())
    stale: list[str] = []
    if present or directories:
        owned = _owned_documents(out)
        recorded = (owned or set()) | ({MANIFEST_FILENAME} if owned is not None else set())

        def identical(path: str) -> bool:
            target = out / path
            return (
                path in files and target.is_file() and not target.is_symlink()
                and target.read_bytes() == files[path]
            )

        foreign = sorted(path for path in present if path not in recorded and not identical(path))
        known_directories = {
            str(PurePosixPath(path).parent) for path in [*files, *recorded]
        } - {"."}
        foreign += sorted(
            f"{directory}/" for directory in directories - known_directories
        )
        if foreign and owned is None:
            raise BuildError(
                f"{out} holds files but no bundle manifest, so it is not a directory this "
                "compiler wrote. Choose an empty directory or an earlier bundle."
            )
        if foreign:
            raise BuildError(
                f"{out / foreign[0]} is not part of the bundle, and the manifest in {out} does "
                "not record it, so this compiler will neither delete nor overwrite it. Move it "
                "or choose another output directory."
            )
        expected_directories = {str(PurePosixPath(path).parent) for path in files} - {"."}
        stale = sorted(
            directory for directory in directories - expected_directories
            if f"{directory}/{SKILL_FILENAME}" in (owned or set())
        )

    if not present and not directories:
        out.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{out.name}.staging-", dir=out.parent))
        try:
            os.chmod(staging, _mode(0o777))
            for path, payload in sorted(files.items()):
                (staging / path).parent.mkdir(parents=True, exist_ok=True)
                _replace_file(staging / path, payload)
            if out.exists():
                out.rmdir()
            os.replace(staging, out)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return stale

    documents = sorted(path for path in files if path != MANIFEST_FILENAME)
    for path in documents:
        (out / path).parent.mkdir(parents=True, exist_ok=True)
        _replace_file(out / path, files[path])
    for directory in stale:
        (out / directory / SKILL_FILENAME).unlink(missing_ok=True)
        (out / directory).rmdir()
    _replace_file(out / MANIFEST_FILENAME, files[MANIFEST_FILENAME])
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
