#!/usr/bin/env python3
"""Check a saved plan for sections, origin coverage, file references, and placeholders.

Validation is read-only. Use --archive after merge to move a plan. It exits 0 when the plan is complete enough to hand
to a later session, and exits 1 with one finding per line otherwise.

``## Origin Coverage`` maps each upstream requirement and issue criterion to one
numbered unit and one proof type. A plan with no upstream source writes
``Origin: _standalone_`` instead. ``--issue`` also checks the table against the
issue's own acceptance checkboxes. A "Known limit" or file custody deferral
needs the requirement it cuts in ``Operator-approved deferrals:``. So does the
same cut in plain words, such as saving only in memory because another unit owns
the file. A plan under ``docs/plans/completed/`` keeps the format it was merged
with.

A repo-relative path must exist on disk unless the same line marks it ``(new)``
or ``(create)``, or the word ``create`` introduces it. A marked path must stay
inside the repository. Its parent may be missing only when that parent, or a
closer ancestor, already exists or is itself marked as a new directory. The
repository root alone does not anchor a brand-new top-level directory; mark
that directory ``(new)`` as well.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Iterator
from itertools import accumulate, chain, combinations, islice
from pathlib import Path
from typing import Any, NamedTuple

SECTION_SLOTS: tuple[tuple[str, tuple[tuple[str, ...], ...]], ...] = (
    ("Summary", (("summary",),)),
    ("Non-Goals or Scope", (("non", "goals"), ("non", "goal"), ("scope",))),
    ("Key Decisions", (("key", "decisions"), ("key", "decision"), ("decisions",), ("decision",))),
    ("Units or Steps", (("units",), ("unit",), ("steps",), ("step",))),
    ("Verification or Tests", (("verification",), ("tests",), ("test",))),
)

PLACEHOLDERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bTBD\b", re.IGNORECASE), "TBD"),
    (re.compile(r"\bTODO\b", re.IGNORECASE), "TODO"),
    (re.compile(r"\bseveral files\b", re.IGNORECASE), '"several files"'),
)

BACKTICK = re.compile(r"`([^`\n]+)`")
# Directory paths keep every extension. A non-greedy stem stops at the first
# dot, so ``pkg/reader.py:12`` used to be checked as ``pkg/reader``.
BARE_PATH = re.compile(
    r"(?<![\w`./])((?:[A-Za-z0-9_.-]+/)+[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)+)"
)
# A bare filename is only a path when a citation marks it (``name.ext:line``)
# or it sits in a fenced command. ``e.g.`` has no line number and no slash.
CITED_FILENAME = re.compile(
    r"(?<![\w`./])([A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)+):\d+(?:-\d+)?"
)
FENCED_FILENAME = re.compile(
    r"(?<![\w`./])([A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z][A-Za-z0-9_-]+)+)"
)
HEADING = re.compile(r"^(#{2,3})\s+(.+?)\s*#*\s*$")
MARKER_AFTER = re.compile(r"\(\s*(?:new|create)\s*\)", re.IGNORECASE)
CREATE_BEFORE = re.compile(r"\bcreate\b", re.IGNORECASE)
LINE_SUFFIX = re.compile(r":\d+(?:-\d+)?$")
FENCE = re.compile(r"^\s*```")
# Words that may precede a section phrase ("Key Technical Decisions").
_HEADING_MODIFIERS = frozenset(
    {"key", "technical", "implementation", "out", "of", "non", "next", "and"}
)


def main(argv: list[str] | None = None) -> int:
    """Validate one plan file. ``--help`` exits 0 before any file is read."""
    parser = argparse.ArgumentParser(
        description=(
            "Check a saved plan markdown file for required sections, "
            "repo-relative file references, and placeholder text."
        )
    )
    parser.add_argument("plan", nargs="?", help="Path to the plan markdown file")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="Repository root used to resolve repo-relative paths (default: current directory)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-lanes", action="store_true", help="Check numbered units for conflicting writes")
    mode.add_argument("--archive", action="store_true", help="Move a merged plan into docs/plans/completed/")
    parser.add_argument(
        "--issue",
        help=(
            "Issue the plan delivers, as Markdown or as GitHub JSON with a body: every checkbox "
            "under its Acceptance criteria heading needs its own Origin Coverage row"
        ),
    )
    args = parser.parse_args(argv)
    if not args.plan:
        parser.error("a plan file is required")
    plan_path = Path(args.plan)
    if not plan_path.is_file():
        print(f"plan file not found: {plan_path}")
        return 1
    if args.archive:
        if args.issue is not None:
            print("--archive moves the plan and does not check --issue", file=sys.stderr)
        try:
            destination = _archive(plan_path, args.root.resolve())
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            print(f"could not archive plan: {exc}", file=sys.stderr)
            return 1
        print(destination)
        return 0
    try:
        text = plan_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        print(f"plan file is not UTF-8: {plan_path}")
        return 1
    findings = _check_lanes(text) if args.check_lanes else check_text(text, args.root.resolve())
    issue = None
    if args.issue is not None:
        try:
            issue = _read_issue(Path(args.issue))
        except ValueError as exc:
            findings.append(str(exc))
    if _is_completed(plan_path):
        if issue:
            print("completed plan: Origin Coverage is not checked against --issue", file=sys.stderr)
    elif issue or not args.check_lanes:
        findings.extend(check_origin(text, issue))
    for finding in findings:
        print(finding)
    return 1 if findings else 0


def _archive(plan: Path, root: Path) -> Path:
    plans = root / "docs" / "plans"
    source = plan.resolve()
    completed = plans / "completed"
    if source.parent != plans or source.suffix != ".md" or plan.is_symlink():
        raise ValueError("expected a markdown file directly in docs/plans/")
    if completed.is_symlink():
        raise ValueError("docs/plans/completed/ must be a repository directory")
    destination = completed / source.name
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    relative = source.relative_to(root)
    # Inspect the index only inside a checkout. A broken index must stop the move.
    in_checkout = any((parent / ".git").exists() for parent in (root, *root.parents))
    git = ["git", "-C", str(root), "--literal-pathspecs"]
    tracked = in_checkout and subprocess.run(
        [*git, "ls-files", "-z", "--", str(relative)], capture_output=True, check=True
    ).stdout
    completed.mkdir(exist_ok=True)
    if tracked:
        subprocess.run([*git, "mv", "--", str(relative), str(destination.relative_to(root))],
                       check=True)
    else:
        source.rename(destination)
    return destination


UNIT_HEADING = re.compile(r"^###\s+(\d{1,9})\.\s+")
UNIT_FIELD = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?((?! )[\w -]+?)(?:\*\*)?:(?:\*\*)?\s*(.*)$")
WRITE_FIELDS = {"files", "files to change", "files to edit", "write targets", "write-targets",
                "writes", "write set"}
DEPENDENCY = re.compile(
    r"^\s*(?:[-*]\s+)?(?:\*\*)?(?:depends on|dependenc(?:y|ies))\b", re.IGNORECASE
)


def _dependency_ids(value: str, unit_numbers: set[int]) -> set[int]:
    # Parse the leading unit list; issue numbers and subsequent prose are annotations.
    ids = set()
    for item in re.split(r"\s*(?:,|\band\b|&)\s*", value.lower()):
        if not item:
            continue
        match = re.match(
            r"(?:units?\s+)?(\d{1,9})(?:\s*(?:through|to|[-–])\s*(\d{1,9}))?\b", item
        )
        if not match:
            break
        first = int(match[1])
        last = int(match[2] or first)
        ids.update((first, last))
        ids.update(number for number in unit_numbers if first < number < last)
    return ids


def _unit_graph(text: str) -> tuple[dict[int, set[Path]], dict[int, set[int]], list[str]]:
    """Each numbered unit's write targets and direct dependencies, and repeated numbers."""
    writes: dict[int, set[Path]] = {}
    dependencies: dict[int, set[int]] = {}
    findings = []
    unit = None
    write_indent = None
    lines = _shown(text)
    bodies: dict[int, list[str]] = {}
    for line in lines:
        if HEADING.match(line):
            heading = UNIT_HEADING.match(line)
            unit = int(heading[1]) if heading else None
            write_indent = None
            if unit is not None:
                if unit in writes:
                    findings.append(f"duplicate unit number: {unit}")
                writes.setdefault(unit, set())
                dependencies.setdefault(unit, set())
            continue
        if unit is None:
            continue
        indent = len(line) - len(line.lstrip())
        bodies.setdefault(unit, []).append(line)
        if DEPENDENCY.match(line):
            write_indent = None
            continue
        field = UNIT_FIELD.match(line)
        if field and (write_indent is None or indent <= write_indent):
            label, value = field.groups()
            write_indent = indent if label.lower() in WRITE_FIELDS else None
            line = value
        elif line.strip() and indent == 0 and not line.startswith(("-", "*")):
            write_indent = None
        if write_indent is not None:
            for _, _, token in _spans(line, in_fence=True):
                target = _normalize(token)
                if target and not target[1]:
                    writes[unit].add(Path(target[0]))
    for number, body in bodies.items():
        dependencies[number] = _waits_for(body, number)
    return writes, dependencies, findings


def _ancestors(dependencies: dict[int, set[int]]) -> dict[int, set[int]]:
    """Every unit that has to finish before each unit. A unit in a cycle precedes itself."""
    ancestors = {}
    for unit, direct in dependencies.items():
        seen: set[int] = set()
        pending = list(direct)
        while pending:
            parent = pending.pop()
            if parent not in seen:
                seen.add(parent)
                pending.extend(dependencies.get(parent, ()))
        ancestors[unit] = seen
    return ancestors


def _check_lanes(text: str) -> list[str]:
    """Compare declared write targets across units without a dependency path."""
    writes, dependencies, findings = _unit_graph(text)
    ancestors = _ancestors(dependencies)
    for unit, direct in dependencies.items():
        if unit in ancestors[unit]:
            findings.append(f"unit {unit} has a dependency cycle")
        for missing in sorted(direct - writes.keys()):
            findings.append(f"unit {unit} depends on unknown unit {missing}")
    for first, second in combinations(writes, 2):
        if first in ancestors[second] or second in ancestors[first]:
            continue
        for path in sorted(writes[first] & writes[second]):
            findings.append(
                f"units {first} and {second} both write {path} without a dependency; order them "
                "with `Depends on:` or give the file to a final `### N. Combine Integration` unit"
            )
    return findings


def check_text(text: str, root: Path) -> list[str]:
    """Return findings for ``text``. ``root`` is the repository the paths are relative to."""
    findings = _missing_sections(text)
    findings.extend(_placeholders(text))
    findings.extend(_paths(text, root))
    return findings


def _missing_sections(text: str) -> list[str]:
    """Require a ``##`` or ``###`` heading and non-empty body for each slot.

    The document title (``#``) does not count, and a word that merely appears
    inside another section's heading does not satisfy a second slot.
    """
    blocks = _section_blocks(text)
    missing: list[str] = []
    for label, phrases in SECTION_SLOTS:
        if not any(
            _heading_matches(_words(title), phrases) and _has_content(body)
            for title, body in blocks
        ):
            missing.append(f"missing section: {label}")
    return missing


def _placeholders(text: str) -> list[str]:
    findings: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for pattern, label in PLACEHOLDERS:
            if pattern.search(line):
                findings.append(f"line {number}: placeholder {label}")
    return findings


def _paths(text: str, root: Path) -> list[str]:
    references = _references(text)
    planned = {
        Path(path)
        for _number, path, marked, directory in references
        if marked and directory
    }
    findings: list[str] = []
    for number, path, marked, _directory in references:
        relative = Path(path)
        if not _inside_repository(relative):
            findings.append(f"line {number}: path escapes the repository: {path}")
            continue
        if (root / relative).exists():
            continue
        if not marked:
            findings.append(f"line {number}: unmarked path does not exist: {path}")
            continue
        if not _new_path_is_anchored(relative, root, planned):
            findings.append(
                f"line {number}: new path has no existing or planned parent: {path}"
            )
    return findings


def _references(text: str) -> list[tuple[int, str, bool, bool]]:
    """Each repo-relative reference as ``(line, path, marked_new, is_directory)``."""
    found: list[tuple[int, str, bool, bool]] = []
    fenced = False
    for number, line in enumerate(text.splitlines(), start=1):
        if FENCE.match(line):
            fenced = not fenced
            continue
        spans = _spans(line, in_fence=fenced)
        for index, (start, end, raw) in enumerate(spans):
            normalized = _normalize(raw)
            if normalized is None:
                continue
            path, directory = normalized
            previous = spans[index - 1][1] if index else 0
            following = spans[index + 1][0] if index + 1 < len(spans) else len(line)
            before = line[previous:start]
            after = line[end:following]
            marked = bool(MARKER_AFTER.search(after) or CREATE_BEFORE.search(before))
            found.append((number, path, marked, directory))
    return found


def _spans(line: str, *, in_fence: bool) -> list[tuple[int, int, str]]:
    """Path tokens on one line, including filenames inside fenced commands.

    A backtick that is itself a path hides the bare match underneath it. A
    backtick that is a command does not, so ``python3 pkg/reader.py`` still
    yields ``pkg/reader.py`` rather than stopping at ``pkg/reader``.
    """
    backticks = [(match.start(1), match.end(1), match.group(1)) for match in BACKTICK.finditer(line)]
    owned = [(start, end, raw) for start, end, raw in backticks if _normalize(raw) is not None]
    spans = list(owned)
    patterns = [BARE_PATH, CITED_FILENAME]
    if in_fence:
        patterns.append(FENCED_FILENAME)
    for pattern in patterns:
        for match in pattern.finditer(line):
            start, end = match.start(1), match.end(1)
            if any(start < span_end and end > span_start for span_start, span_end, _raw in spans):
                continue
            spans.append((start, end, match.group(1)))
    spans.sort()
    return spans


def _normalize(raw: str) -> tuple[str, bool] | None:
    """Return ``(repo-relative path, is_directory)``, or None when ``raw`` is not a path."""
    token = raw.strip()
    if not token or "://" in token or token.startswith(("<", "#")):
        return None
    directory = token.endswith("/")
    token = token.rstrip("/")
    while True:
        updated = LINE_SUFFIX.sub("", token)
        if updated == token:
            break
        token = updated
    token = token.rstrip(".,;:")
    if token.startswith("./"):
        token = token[2:]
    if not token or any(character in token for character in "*?<>| "):
        return None
    path = Path(token)
    if len(path.parts) == 1 and "." not in path.name and not directory:
        return None
    if len(path.parts) == 1 and "." not in path.name and directory:
        return token, True
    if "/" not in token and not directory and "." not in Path(token).name:
        return None
    return token, directory


def _inside_repository(relative: Path) -> bool:
    if relative.is_absolute() or not relative.parts:
        return False
    return ".." not in relative.parts


def _new_path_is_anchored(relative: Path, root: Path, planned: set[Path]) -> bool:
    """True when a parent exists on disk, or a missing parent was marked new.

    The repository root counts only for a file created directly at the root.
    A new top-level directory must be marked itself, so a typo such as
    ``plugnis/file.py (new)`` is still reported.
    """
    current = relative.parent
    if str(current) in ("", "."):
        return True
    while str(current) not in ("", "."):
        if current in planned or (root / current).is_dir():
            return True
        parent = current.parent
        if parent == current:
            return False
        current = parent
    return False


def _section_blocks(text: str) -> list[tuple[str, str]]:
    """``(title, body)`` for each ``##`` or ``###`` heading outside a fence.

    A level-2 section keeps the level-3 headings under it as its body, so
    ``## Units`` followed by ``### 1. Name`` is not an empty section. A
    level-3 heading is also its own block when it is the section title.
    """
    lines = text.splitlines()
    blocks: list[tuple[int, str, list[str]]] = []
    fenced = False
    for line in lines:
        if FENCE.match(line):
            fenced = not fenced
            if blocks:
                blocks[-1][2].append(line)
            continue
        match = None if fenced else HEADING.match(line)
        if match:
            blocks.append((len(match.group(1)), match.group(2), []))
            continue
        if blocks:
            blocks[-1][2].append(line)
    rendered: list[tuple[str, str]] = []
    for index, (level, title, body_lines) in enumerate(blocks):
        if level == 2:
            body_lines = list(body_lines)
            following = index + 1
            while following < len(blocks) and blocks[following][0] > 2:
                child_title = blocks[following][1]
                body_lines.append(child_title)
                body_lines.extend(blocks[following][2])
                following += 1
        rendered.append((title, "\n".join(body_lines)))
    return rendered


def _has_content(body: str) -> bool:
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or HEADING.match(line):
            continue
        return True
    return False


def _words(heading: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", heading.lower())


def _heading_matches(words: list[str], phrases: tuple[tuple[str, ...], ...]) -> bool:
    """True when the heading is that section, not a mention of its words."""
    for phrase in phrases:
        phrase_words = list(phrase)
        width = len(phrase_words)
        if words == phrase_words or words[:width] == phrase_words:
            return True
        if len(words) > width and words[-width:] == phrase_words:
            if all(word in _HEADING_MODIFIERS for word in words[:-width]):
                return True
    return False


# --- Origin Coverage, issue criteria and scope cuts --------------------------
#
# What grants something (a row, a unit, an approval) is read only from the text a
# reader of the plan sees, and only in the forms listed below. What breaks a rule
# is read from the whole file, including examples and comments.

PROOF_TYPES = ("real-app", "ablation", "live-service", "unit")
COVERAGE_COLUMNS = {
    "id": "Origin ID / Issue AC",
    "unit": "Unit #",
    "proof": "Proof Type",
    "why": "Anti-Shortcut Invariant",
}
NOTHING = frozenset({"", "-", "--", "?", "none", "n/a", "na", "tbd", "todo", "unknown", "pending"})
PLAIN_TEXT = str.maketrans(
    {"`": None, "*": None, "\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'",
     "\u2010": "-", "\u2011": "-", "\u200b": None, "\u2060": None, "\ufeff": None}
)
COMMENT_MARK = re.compile(r"`+|<!--|-->")
FENCE_OPEN = re.compile(r"\s*(?:(?:[-*+]|\d{1,9}[.)])\s+)?(`{3,}(?=[^`]*$)|~{3,})")
BULLET = re.compile(r"\s*(?:[-*+]|\d{1,9}[.)])\s+")
# A heading that opens a section of the text. One inside a list item opens none.
SECTION = re.compile(r" {0,3}#{1,6}\s")
INNER_HEADING = re.compile(
    r"\s*(?:(?:[-*+]|\d+[.)])\s+){0,4}#{1,6}\s|\s*<h[1-6]\b", re.IGNORECASE
)
UNDERLINE = re.compile(r" {0,3}(?:=+|-+)\s*")
# A bullet with its text on the next line. Right below a paragraph it is an underline or text.
EMPTY_ITEM = re.compile(r"\s*(?:[-*+]|\d{1,9}[.)])\s*$")
QUOTE = re.compile(r"\s*(?:> ?)+")
_QUOTED = 1000  # columns, more than any list is deep
RULE = re.compile(r"\s*(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")
# What ends the paragraph above it, and stands in a list item only when it is indented to it.
TEXT_END = re.compile(
    r"\s*(?:#{1,6}(?:\s|$)|>|`{3}|~{3}|<!--|</?(?:h[1-6]|div|table|details|p|hr)\b)", re.IGNORECASE
)
BLOCK_START = re.compile(r"\s*(?:#{1,6}\s|[-*+]\s|\d{1,9}[.)]\s|\||>|`{3}|~{3})")
LABEL_LINE = re.compile(r"[\s*_`]*[A-Za-z][\w /-]{1,60}[*_`]*:")
UNIT_TITLE_WORDS = frozenset(
    "unit units step steps or and the key technical implementation work execution ordered".split()
)


class Id(NamedTuple):
    """One requirement (``R2``) or acceptance criterion (``AC2``) and whose it is."""

    ref: str
    area: str
    kind: str
    number: int
    slug: str

    def __str__(self) -> str:
        slug = f"-{self.slug}" if self.slug else ""
        return ":".join(filter(None, (self.ref, self.area, f"{self.kind}{self.number}{slug}")))


class Issue(NamedTuple):
    """The parts of the issue that the plan has to agree with."""

    ref: str
    criteria: dict[int, str]
    lines: list[str]


class Row(NamedTuple):
    line: int
    label: str
    unit: str
    proof: str
    why: str


def check_origin(text: str, issue: Issue | None = None) -> list[str]:
    """Return coverage gaps and unapproved scope cuts for an active plan."""
    lines = _shown(text)
    rows, findings = _coverage_rows(lines)
    if issue:
        issue, conflict = _with_repository(issue, lines)
        findings.extend(conflict)
    table_is_broken = bool(findings)
    declared: list[Id] = []
    standalone = False
    # The issue comes first. A plan that shortens `Layer-2:R2` to `R2` still means that one.
    for source, where in ((issue.lines if issue else [], "issue"), (lines, "plan")):
        for label, _line, entries in _declarations(source, r"Origin(?:\s+requirements?)?"):
            value = " ".join(entries)
            sentinel = _plain(value).strip(" ._").casefold()
            if sentinel in {"standalone", "none"}:
                standalone = standalone or (where == "plan" and sentinel == "standalone")
                continue
            named = [_home(item, issue) for item in _named(value) if item.kind != "AC"]
            if not named and label.casefold() != "origin":
                findings.append(
                    f"{where}: `Origin requirements:` names no requirement ID such as R1; "
                    "list them, or write `_standalone_`"
                )
            declared.extend(item for item in named if not _meant(item, declared))
        if where == "issue":
            in_issue = list(declared)
    criteria = [Id("", "", "AC", number, "") for number in (issue.criteria if issue else ())]
    in_issue += criteria
    known = declared + criteria
    for row in rows:
        known.extend(
            item
            for item in [_home(named, issue) for named in _named(row.label)[:1]]
            if not _meant(item, known)
        )
    approvals, refusals = _approvals(lines, issue, known, in_issue)
    if rows:
        findings.extend(_coverage_gaps(lines, rows, declared, approvals, issue))
    elif not table_is_broken and (declared or issue or not standalone):
        findings.append(
            "missing section: Origin Coverage (a `## Origin Coverage` table with the columns "
            + " | ".join(COVERAGE_COLUMNS.values())
            + "); only a plan with no upstream requirements and no --issue may write "
            "`Origin: _standalone_` on its own line instead"
        )
    findings.extend(_scope_cuts(text, lines, rows, approvals, refusals, known, issue))
    return findings


def _is_completed(plan: Path) -> bool:
    """True for a merged plan under ``docs/plans/completed/``."""
    parts = plan.resolve().parts[:-1]
    return any(
        parts[index : index + 3] == ("docs", "plans", "completed") for index in range(len(parts))
    )


def _read_issue(path: Path) -> Issue:
    """The issue in a Markdown file or in GitHub JSON. Raises ValueError with the finding."""
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"issue file could not be read: {path}: {exc}") from exc
    if not text.strip():
        raise ValueError(f"issue file is empty: {path}")
    # `plugins-444.md` names issue 444. A date at the end of a name does not.
    numbered = re.search(r"(?<!\d)(?<!\d\d-)(\d{1,9})$", path.stem)
    ref = f"#{numbered[1]}" if numbered else ""
    document: Any = None
    if path.suffix == ".json" or text.lstrip()[0] in "{[":
        try:
            document = json.loads(text)
        except (ValueError, RecursionError) as exc:
            if path.suffix == ".json":
                raise ValueError(f"issue file is not valid JSON: {path}: {exc}") from exc
    if document is not None:
        body = document.get("body") if isinstance(document, dict) else None
        if not isinstance(body, str) or not body.strip():
            raise ValueError(f"issue JSON has no body text: {path}; pass one issue object")
        text = body
        links = " ".join(str(document.get(key) or "") for key in ("html_url", "url"))
        link = re.search(r"/([\w.-]+/[\w.-]+)/(?:issues|pull)/(\d{1,9})\b", links)
        number = document.get("number")
        if link:
            ref = f"{link[1]}#{link[2]}".lower()
        elif isinstance(number, int) and not isinstance(number, bool):
            ref = f"#{number}"
    lines = _shown(text)
    texts: list[str] = []
    for section in _sections(
        lines, lambda title: title.casefold().strip(" :") == "acceptance criteria", range(1, 7)
    ):
        item = False
        for _number, line in section:
            box = re.match(r"\s*(?:[-*+]|\d{1,9}[.)])\s+\[[ xX]\](?:\s+(.*)|$)", line)
            if box:
                texts.append(box[1] or "")
            elif item and line.strip() and not BLOCK_START.match(line):
                texts[-1] += " " + line.strip()
            item = bool(box) or (item and bool(line.strip()) and not BLOCK_START.match(line))
    if not texts:
        raise ValueError(f"issue has no `- [ ]` checkbox under Acceptance criteria: {path}")
    criteria: dict[int, str] = {}
    for position, criterion in enumerate(texts, start=1):
        # A criterion that writes its own `AC3:` keeps that number.
        own = re.match(r"AC[ -]?(\d{1,6})\b[\s:.)\u2014\u2013-]*", _plain(criterion))
        number = int(own[1]) if own else position
        said = _plain(criterion)[own.end() :] if own else _plain(criterion)
        if not said or number in criteria:
            raise ValueError(f"issue criterion AC{number} is empty or numbered twice: {path}")
        criteria[number] = said
    return Issue(ref, criteria, lines)


# Reading Markdown.


def _shown(text: str) -> list[str]:
    """The lines as a reader sees them. Code examples and comments become blank."""
    return [line if visible else "" for line, visible, _around in _marked(text)]


def _marked(text: str) -> list[tuple[str, bool, int]]:
    """Each line without its comments, whether a reader sees it as text and not as code, and
    where the text of the list item around it starts, or 0 outside a list. In an item, text is
    code when it stands four columns deeper than the item's own."""
    marked: list[tuple[str, bool, int]] = []
    fence = before = ""
    comment = indented = False
    items: list[int] = []  # where the text of each open list item starts
    empty_item = False  # whether the line before is a bullet alone
    for line in text.splitlines():
        if fence:
            mark = line.strip()
            if len(mark) >= len(fence) and set(mark) == {fence[0]}:
                fence = ""
            marked.append((line, False, items[-1] if items else 0))
            continue
        # A comment is no text, but one that stands left of a list ends it.
        wide = "" if comment else line.expandtabs(4)
        kept, comment = _uncommented(line, comment)
        opened = FENCE_OPEN.match(kept)
        if opened:
            fence = opened[1]
        if kept.strip():
            wide = kept.expandtabs(4)
        depth = len(wide) - len(wide.lstrip())
        rule = RULE.match(wide)
        within = depth - items[-1] if items else depth
        # Plain text right below an item goes on with it. A heading and the like do not.
        ends_text = rule or TEXT_END.match(wide) or (
            before.strip() and 0 <= within < 4 and UNDERLINE.fullmatch(wide.strip())
        )
        outside = not before.strip() or within < 0
        empty = outside and EMPTY_ITEM.match(wide)
        bullet = None if rule else empty or BULLET.match(wide)
        if wide.strip() and (bullet or ends_text or not before.strip()):
            while items and depth < items[-1]:
                items.pop()
        if empty_item and not wide.strip():
            items.pop()  # an item with no text ends at a blank line
        empty_item = False
        around = items[-1] if items else 0
        if kept.strip():
            indented = depth >= around + 4 and (indented or not before.strip())
            if bullet and not indented:
                items.append(len(wide.rstrip()) + 1 if empty else bullet.end())
                empty_item = bool(empty)
        # Nor does it go on with "- ### R1" or with an empty item.
        inner = wide[bullet.end() :] if bullet else ""
        ends_text = ends_text or empty or TEXT_END.match(inner) or RULE.match(inner)
        before = "" if ends_text else kept
        marked.append((kept, not (opened or indented), around))
    return marked


def _headings_above(text: str) -> list[str]:
    """The heading that each line stands under. Only a heading that a reader sees counts, not
    one in an example or a comment. "R1:" or a parent bullet that names another ID comes with
    the heading: approval of R2 does not cover a cut there. A heading in a list item or a quote
    names nothing, and the one above the list or the quote counts again after it."""
    above: list[str] = []
    heading = ""
    names_id = in_text = False
    labels: list[tuple[int, str]] = []
    # The paragraph that a line of "---" makes a heading, and where the item around it starts.
    paragraph, inside = "", 0
    # Where the text of an item with its own heading starts, and what counts after the item.
    outer: tuple[int, str, bool, list[tuple[int, str]]] | None = None
    for line, visible, around in _marked(text):
        # A quote holds its headings as a list item does.
        quote = QUOTE.match(line)
        if quote:
            line, around = line[quote.end() :], around + _QUOTED
        if outer and around < outer[0]:
            _start, heading, names_id, labels = outer
            outer = None
        depth = len(line) - len(line.lstrip())
        wide = line.expandtabs(4)
        underlined = bool(
            paragraph
            and around == inside
            and not wide[: around % _QUOTED].strip()
            and UNDERLINE.fullmatch(wide[around % _QUOTED :])
        )
        opens = SECTION.match(line) or underlined
        if not visible or not line.strip():
            paragraph, in_text = "", False
        elif opens or INNER_HEADING.match(line):
            own = None if underlined else BULLET.match(wide)
            if not outer and (own or around):
                outer = (own.end() if own else around, heading, names_id, labels)
            heading = "" if around or not opens else paragraph if underlined else line
            names_id, labels, paragraph, in_text = bool(_named(heading)), [], "", False
        elif (bullet := BULLET.match(line)) and not quote:
            labels = [label for label in labels if label[0] < depth]
            above.append("\n".join([heading, *(label for _depth, label in labels)]))
            if names_id and _named(line):
                labels.append((depth, line[bullet.end() :]))
            paragraph = line[bullet.end() :].strip()
            paragraph = "" if BLOCK_START.match(paragraph) else paragraph
            inside, in_text = len(wide) - len(BULLET.sub("", wide, count=1)), False
            continue
        elif any(mark.match(line) for mark in (BLOCK_START, RULE, EMPTY_ITEM)):
            paragraph, in_text = "", False
        else:
            if not paragraph:
                inside = around
            paragraph = f"{paragraph} {line.strip()}".strip()
            in_text = in_text or not (depth or quote)
            is_label = names_id and re.search(r":[*_`]*\s*$|^\W*\*\*[^*]+\*\*\W*$", line)
            if in_text:
                labels = [(-1, line)] if is_label and _named(line) else []
            elif is_label and _named(line) and not quote:
                # "R1:" in a list item names the bullets below it in that item.
                labels = [*(label for label in labels if label[0] < depth - 1), (depth - 1, line)]
        above.append("\n".join([heading, *(label for _depth, label in labels)]))
    return above


def _uncommented(line: str, comment: bool) -> tuple[str, bool]:
    """The line without comments, and whether a comment is still open at its end.

    ``<!--`` inside a code span opens nothing.
    """
    marks = list(COMMENT_MARK.finditer(line))
    last = {mark[0]: index for index, mark in enumerate(marks)}
    kept = ""
    start = index = 0
    while index < len(marks):
        mark = marks[index]
        if comment:
            if mark[0] == "-->":
                comment, start = False, mark.end()
        elif mark[0] == "<!--":
            kept += line[start : mark.start()]
            comment = True
        elif mark[0] != "-->" and last[mark[0]] > index:
            index = next(i for i in range(index + 1, len(marks)) if marks[i][0] == mark[0])
        index += 1
    return (kept if comment else kept + line[start:]), comment


def _plain(text: str) -> str:
    """The text on one line, without emphasis, code marks and curly quotes."""
    return " ".join(html.unescape(text).replace("\\|", "|").translate(PLAIN_TEXT).split())


def _title(line: str) -> tuple[int, str] | None:
    match = re.match(r" {0,3}(#{1,6})(?:\s+(.*))?$", line)
    if not match:
        return None
    return len(match[1]), _plain(re.sub(r"(?:^|\s)#+$", "", (match[2] or "").rstrip()))


def _sections(lines: list[str], wanted: Any, levels: Any = (2,)) -> list[list[tuple[int, str]]]:
    """The numbered lines under each heading that ``wanted`` accepts."""
    found: list[list[tuple[int, str]]] = []
    level = 0
    for number, line in enumerate(lines, start=1):
        heading = _title(line)
        if heading and level and heading[0] <= level:
            level = 0
        if heading and not level and heading[0] in levels and wanted(heading[1]):
            level = heading[0]
            found.append([])
        elif level:
            found[-1].append((number, line))
    return found


def _units(lines: list[str]) -> tuple[dict[int, str], list[int], dict[int, int]]:
    """Each ``### N.`` heading under the plan's own Units section, the repeated numbers,
    and the unit that each line belongs to."""

    def wanted(title: str) -> bool:
        words = set(_words(title))
        return bool(words & {"unit", "units", "step", "steps"}) and words <= UNIT_TITLE_WORDS

    units: dict[int, str] = {}
    repeated: list[int] = []
    unit_at: dict[int, int] = {}
    for section in _sections(lines, wanted):
        current = None
        for position, line in section:
            heading = UNIT_HEADING.match(line)
            title = _title(line)
            if heading:
                current = int(heading[1])
                if current in units:
                    repeated.append(current)
                units[current] = _plain(line[heading.end() :])
            elif title and title[0] <= 3:
                current = None
            if current is not None:
                unit_at[position] = current
    return units, repeated, unit_at


def _cells(line: str) -> list[str]:
    line = line.strip().removeprefix("|")
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line)]


def _coverage_rows(lines: list[str]) -> tuple[list[Row], list[str]]:
    """The rows of every coverage table, read by column header, and malformed tables."""
    rows: list[Row] = []
    problems: list[str] = []
    for section in _sections(lines, lambda title: title.casefold() == "origin coverage"):
        columns: dict[str, int] | None = None
        width = 0
        previous = ""
        for number, line in section:
            indented = line.startswith(("    ", "\t"))
            if columns is not None:
                table_row = line.strip() and (
                    line.lstrip().startswith("|") or not BLOCK_START.match(line)
                )
                if table_row and not indented:
                    cells = _cells(line)
                    if not columns:
                        continue
                    if len(cells) != width:
                        problems.append(
                            f"line {number}: Origin Coverage row has {len(cells)} cells under "
                            f"{width} columns; write a pipe inside a cell as \\|"
                        )
                        continue
                    rows.append(
                        Row(number, *(_plain(cells[columns[key]]) for key in COVERAGE_COLUMNS))
                    )
                    continue
                columns = None
            header, rule = _cells(previous), _cells(line)
            if (
                "|" in previous
                and len(header) == len(rule)
                and all(re.fullmatch(r":?-+:?", cell) for cell in rule)
            ):
                columns, width, previous = _columns(header), len(header), ""
                missing = [name for key, name in COVERAGE_COLUMNS.items() if key not in columns]
                if 0 < len(missing) < 3:
                    problems.append(
                        f"line {number}: Origin Coverage table lacks the column: "
                        + ", ".join(missing)
                    )
                if missing:
                    columns = {}
                continue
            previous = "" if indented else line
    return rows, problems


def _columns(header: list[str]) -> dict[str, int]:
    found: dict[str, int] = {}
    for index, cell in enumerate(header):
        name = _plain(cell).casefold()
        if name.startswith("linked"):
            continue
        if "invariant" in name or "coverage" in name:
            key = "why"
        elif name in {"proof type", "proof"}:
            key = "proof"
        elif re.fullmatch(r"(?:plan )?units?(?: ?#| number| no\.?)?", name):
            key = "unit"
        elif re.search(r"\b(?:id|issue ac|requirement|criterion)\b", name):
            key = "id"
        else:
            continue
        found.setdefault(key, index)
    return found


def _declarations(lines: list[str], label: str) -> list[tuple[str, int, list[str]]]:
    """Each ``label: value`` line as ``(label, line number, entries)``.

    A wrapped line continues its entry. A label with no value takes the bullets under it.
    """
    pattern = re.compile(
        rf" {{0,3}}(?:[-*+]\s+)?[*_`]*({label})[*_`]*\s*:[*_`]*(?:\s+(.*)|$)", re.IGNORECASE
    )
    found: list[tuple[str, int, list[str]]] = []
    for index, line in enumerate(lines):
        match = pattern.match(line)
        if not match:
            continue
        value = (match[2] or "").strip()
        entries = [value] if value else []
        for position in range(index + 1, len(lines)):
            following = lines[position]
            if not following.strip():
                if entries:
                    break
                continue
            bullet = BULLET.match(following)
            if LABEL_LINE.match(following) or (bullet and value):
                break
            if bullet:
                entries.append(following[bullet.end() :].strip())
            elif entries and not BLOCK_START.match(following):
                entries[-1] += " " + following.strip()
            else:
                break
        found.append((match[1], index + 1, entries))
    return found


# Reading requirement and criterion IDs.

_KIND = r"(?:AC|NFR|FR|REQ|R)"
_REF = r"(?:[\w.-]{1,80}/)?[\w.-]{0,80}#\d{1,9}(?!\w)"
_LAYER = r"[Ll]ayer[\s-]?\d\w{0,3}(?!\w)"
SCOPE = re.compile(rf"(?<![\w./#-])(?:(?P<ref>{_REF})|(?P<area>{_LAYER}))")
ID = re.compile(
    rf"(?<![\w./#-])(?:(?P<ref>{_REF})[\s:]+)?"
    rf"(?:(?P<area>{_LAYER})[\s:]+|(?P<word>[A-Za-z][\w.-]{{0,80}}):(?={_KIND}))?"
    rf"(?P<kind>{_KIND})[ -]?(?P<number>\d{{1,6}})(?P<slug>-(?!{_KIND}\d{{1,6}}\b)[A-Za-z][\w-]*)?"
    rf"(?!\w|\.\d)"
)
ID_SLASH = re.compile(rf"\b({_KIND}[ -]?\d{{1,6}}(?:-[A-Za-z][\w-]*)?)/(?={_KIND}[ -]?\d)")
ID_RANGE = re.compile(
    rf"\b({_KIND})[ -]?(\d{{1,6}})(?:-[A-Za-z][\w-]*)?"
    rf"(?:\s*(?:-|\u2013|\u2014|\.\.\.?|\u2026|\bthrough\b|\bthru\b|\bto\b)\s*\1[ -]?|[-\u2013])"
    rf"(\d{{1,6}})\b"
)
MAX_ID_RANGE = 500
ID_LIST_GAP = re.compile(r"(?:[\s,/&+\[\]\"']|\band\b)*")
# "operator ruling #4" numbers a ruling. It does not name an issue.
RULING = re.compile(r"\b(rulings?)\s+#?\d{1,6}\w?\b", re.IGNORECASE)
NOTE_BEHIND = re.compile(
    rf"(?:[\s\]]*\([^()]{{0,400}}\))*(?:\s+(?:of|in|from|for|on)\s+(?:the\s+)?(?:{_REF}|{_LAYER}))?"
)


def _id_groups(text: str) -> tuple[str, list[tuple[int, int, list[Id]]]]:
    """The text with its ID ranges written out, and each list of IDs with its place.

    A scope in front carries over the rest of its list: ``Layer-2: R1, R2``.
    """

    def expand(match: re.Match[str]) -> str:
        first, last = int(match[2]), int(match[3])
        if not first < last <= first + MAX_ID_RANGE:
            return match[0]
        return ", ".join(f"{match[1]}{number}" for number in range(first, last + 1))

    text = RULING.sub(r"\1", ID_SLASH.sub(r"\1, ", ID_RANGE.sub(expand, _plain(text))))
    groups: list[tuple[int, int, list[Id]]] = []
    for match in ID.finditer(text):
        item = Id(
            (match["ref"] or "").lower(),
            re.sub(r"[\s-]", "-", (match["area"] or match["word"] or "").lower()),
            match["kind"],
            int(match["number"]),
            (match["slug"] or "")[1:].lower(),
        )
        if groups and ID_LIST_GAP.fullmatch(text, groups[-1][1], match.start()):
            start, _stop, ids = groups[-1]
            if not (item.ref or item.area) and (item.kind == "AC") == (ids[-1].kind == "AC"):
                item = item._replace(ref=ids[-1].ref, area=ids[-1].area)
            ids.append(item)
            groups[-1] = (start, match.end(), ids)
        else:
            groups.append((match.start(), match.end(), [item]))
    return text, groups


def _scoped(item: Id, text: str) -> Id:
    """The ID with the issue and layer that ``text`` says it belongs to. Two different
    ones make a scope that no other ID has."""
    for scope in SCOPE.finditer(text):
        for field in ("ref", "area"):
            said = re.sub(r"\s", "-", (scope[field] or "").lower())
            if said and said not in getattr(item, field).split("&"):
                before = getattr(item, field)
                item = item._replace(**{field: f"{before}&{said}" if before else said})
    return item


def _named(text: str) -> list[Id]:
    """Every ID a text names, with the scope in front of it or right behind it."""
    text, groups = _id_groups(text)
    found: list[Id] = []
    for _start, stop, ids in groups:
        behind = NOTE_BEHIND.match(text, stop)
        note = behind[0] if behind else ""
        found.extend(_scoped(item, note) for item in dict.fromkeys(ids))
    return list(dict.fromkeys(found))


def _names_issue(said: str, known: str) -> bool:
    """Whether ``said`` is a way to write the issue ``known``.

    A name without an owner can be the end of the known repository's name: ``plugins#444``
    for ``owner/agent-plugins#444``. A longer name is a different repository.
    """
    name, _, number = said.partition("#")
    repository, _, known_number = known.partition("#")
    if number != known_number or "&" in said + known:
        return False
    if not name or not repository or name == repository:
        return True
    if "/" in name:
        return "/" not in repository and name.rpartition("/")[2] == repository
    repository = repository.rpartition("/")[2]
    return name == repository or repository.endswith(f"-{name}")


def _with_repository(issue: Issue, lines: list[str]) -> tuple[Issue, list[str]]:
    """The issue with the repository that the plan names for it.

    A Markdown file gives only the number. The plan then has to write one repository name,
    because nothing says whether ``store`` and ``mobile-store`` are the same one.
    """
    if not issue.ref.startswith("#"):
        return issue, []
    said = {
        item["ref"].lower() for line in lines for item in ID.finditer(_plain(line)) if item["ref"]
    }
    names = sorted({ref for ref in said if ref.endswith(issue.ref)} - {issue.ref})
    if not names:
        return issue, []
    fullest = max(names, key=lambda ref: "/" in ref)
    # Two spellings may differ only by a missing owner.
    if len({ref.rpartition("/")[2] for ref in names}) == 1 and all(
        _names_issue(ref, fullest) for ref in names
    ):
        return issue._replace(ref=fullest), []
    return issue._replace(ref=fullest), [
        f"the plan names issue {issue.ref} in more than one way: {', '.join(names)}; write one "
        "name, or pass --issue as GitHub JSON with a `url`"
    ]


def _home(item: Id, issue: Issue | None) -> Id:
    """The ID with its full issue. One of the ``--issue`` issue itself has none in front."""
    if not issue or not issue.ref or not item.ref:
        return item
    if _names_issue(item.ref, issue.ref):
        return item._replace(ref="")
    if item.ref.startswith("#"):
        return item._replace(ref=issue.ref.partition("#")[0] + item.ref)
    return item


def _meant(item: Id, known: list[Id]) -> list[Id]:
    """The known IDs that ``item`` can mean.

    An ID without a layer or a name can mean one that has it, unless a known ID is written
    the same way. An ID with a layer or an issue never means one without it.
    """
    found = [
        other
        for other in known
        if (item.kind, item.number) == (other.kind, other.number)
        and (item.ref == other.ref or bool(item.ref and other.ref)
             and _names_issue(item.ref, other.ref))
        and item.area in ("", other.area)
        and (not item.slug or not other.slug or item.slug == other.slug)
    ]
    return [other for other in found if other.area == item.area] or found


# Origin Coverage.

EXPERIENTIAL = re.compile(
    r"\b(?:g?ui|dashboards?|screens?|screenshots?|treemaps?|heatmaps?|charts?|tooltips?|modals?"
    r"|dialogs?|sidebars?|toolbars?|buttons?|icons?|animat\w+|viewports?|webviews?|canvas"
    r"|render(?:s|ed|ing)?|click\w*|tap(?:s|ped)?|hover\w*|drag(?:s|ged|ging)?|scroll\w*"
    r"|visual\w*|spatial\w*|gameplay|audible|haptics?|experien(?:ces?|tial)"
    r"|(?:users?|players?|operators?|viewers?|readers?|customers?|people)\s+"
    r"(?:(?:can|could|will)\s+)?"
    r"(?:sees?|hears?|feels?|notices?|watch(?:es)?|views?|reads?|opens?|play(?:s|ed)?)"
    r"|(?:pages?|windows?|views?|apps?|games?|menus?|panels?)\s+(?:shows?|displays?|opens?|loads?)"
    r"|(?:live|real|running|production|hosted|deployed|remote)[\s-]+(?:[\w.]+[\s-]+){0,3}"
    r"(?:services?|servers?|databases?|dbs?|apis?|endpoints?|clusters?|brokers?|queues?|streams?"
    r"|boards?|backends?|gateways?)"
    r"|clickhouse|postgres(?:ql)?|mysql|mongodb|redis|kafka|dynamodb|rabbitmq|elasticsearch"
    r"|opensearch|snowflake|bigquery)\b",
    re.IGNORECASE,
)
# "`rubric.md` instructs reviewers to block a spec that flattens a chart" is a claim
# about what a document says. Reading the document proves it.
DOCUMENT_CLAIM = re.compile(
    r"(?:\.md\b|\b(?:rubric|skill|template|guide|runbook|chapter|prompt)(?:\s+files?|s)?\b)"
    r"(?:[^.;]|\.(?=\S)){0,400}?"
    r"\b(?:instruct|codif|document|describ|state|say|defin|explain|enforc)"
    r"(?:s|es|ies|y|e|ed|ing)?\b",
    re.IGNORECASE,
)
# "Proof Type is real-app | ablation | live-service | unit" lists the allowed values.
_PROOF_TYPE = rf"(?:{'|'.join(PROOF_TYPES)})"
PROOF_TYPE_LIST = re.compile(
    rf"\b{_PROOF_TYPE}"
    rf"(?:\s*(?:[|/,]|\bor\b|\band\b)\s*(?:(?:or|and)\s+)?{_PROOF_TYPE}\b){{2,}}"
)
JUSTIFICATION = re.compile(r"\bjustification\s*:\s*(.*)", re.IGNORECASE)


def _coverage_gaps(
    lines: list[str],
    rows: list[Row],
    declared: list[Id],
    approvals: list[Id],
    issue: Issue | None,
) -> list[str]:
    """Why the table does not map every requirement and criterion to one unit and proof."""
    units, repeated, _ = _units(lines)
    findings = [f"duplicate unit number: {number}" for number in dict.fromkeys(repeated)]
    criteria = issue.criteria if issue else {}
    by_text: dict[str, list[int]] = {}
    for number, criterion in criteria.items():
        by_text.setdefault(_comparable(criterion), []).append(number)
    mapped: list[Id] = []
    foreign = False
    for row in rows:
        where = f"line {row.line}: Origin Coverage row {_excerpt(row.label) or '(no ID)'!r}"
        item, label, problem = _row_id(row.label, by_text)
        if problem:
            findings.append(f"{where} {problem}")
        findings.extend(f"{where} {gap}" for gap in _row_gaps(row, units))
        claim = label
        if item:
            item = _home(item, issue)
            if item.kind == "AC" and issue and not item.ref and not item.area:
                claim = f"{label} {criteria.get(item.number, '')}"
                if item.number not in criteria:
                    findings.append(
                        f"{where} matches no criterion; the issue has {len(criteria)}, "
                        f"AC{min(criteria)} to AC{max(criteria)}"
                    )
                elif label and _comparable(label) != _comparable(criteria[item.number]):
                    findings.append(
                        f"{where} words AC{item.number} differently from the issue; write the ID "
                        "alone or quote the criterion in full"
                    )
            elif item.kind == "AC":
                foreign = foreign or bool(item.ref)
            elif declared:
                owners = _meant(item, declared)
                if len(owners) > 1:
                    findings.append(
                        f"{where} could be {' or '.join(map(str, owners))}; write the one it is"
                    )
                item = owners[0] if len(owners) == 1 else item
                if not owners:
                    findings.append(
                        f"{where} is not among the declared `Origin requirements:` "
                        f"({_excerpt(', '.join(map(str, declared)))})"
                    )
            # The number identifies it. A name after the number does not make it another one.
            bare = item._replace(slug="")
            same = [i for i in mapped if (i.kind, i.number) == (item.kind, item.number)]
            others = [i._replace(slug="") for i in same]
            again = bare in others
            if not again and item not in declared:
                again = any(_meant(bare, [other]) or _meant(other, [bare]) for other in others)
            if again:
                findings.append(f"{where} maps {bare} again; keep one row for each ID")
            mapped.append(item)
        claim = claim.strip() or row.why
        if row.proof.casefold() == "unit" and _is_experiential(claim):
            reason = JUSTIFICATION.search(row.why)
            if not reason or len(_words(reason[1])) < 3:
                findings.append(
                    f"{where} proves what a user or a live service sees by unit tests only; use "
                    "real-app, live-service or ablation, or add `Justification: <reason>` to its "
                    "invariant"
                )
    for item in declared:
        if item not in mapped and item not in approvals:
            findings.append(f"Origin Coverage does not map {item} to a unit")
    if issue and foreign and not any(i.kind == "AC" and not i.ref for i in mapped):
        rows_for = ", ".join(sorted({i.ref for i in mapped if i.kind == "AC"}))
        findings.append(
            f"no Origin Coverage row is for issue {issue.ref or '(number unknown)'}; the rows are "
            f"for {rows_for}. Use GitHub JSON with a number, or a file name that ends in it"
        )
    for number, criterion in criteria.items():
        if not any((i.kind, i.number, i.ref, i.area) == ("AC", number, "", "") for i in mapped):
            findings.append(f"issue criterion AC{number} is not in Origin Coverage: {criterion}")
    return findings


def _comparable(text: str) -> str:
    return " ".join(text.replace("_", "").casefold().split()).rstrip(" .;")


def _excerpt(text: str, limit: int = 100) -> str:
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _row_id(cell: str, by_text: dict[str, list[int]]) -> tuple[Id | None, str, str]:
    """The one ID a row maps, the claim written beside it, and what is wrong with it."""
    cell = cell.strip(" _")
    match = ID.match(cell)
    if not match:
        numbers = by_text.get(_comparable(cell), [])
        if len(numbers) == 1:
            return Id("", "", "AC", numbers[0], ""), cell, ""
        return None, cell, "names no requirement or criterion ID such as R1 or AC1"
    item = _id_groups(match[0])[1][0][2][0]
    rest = cell[match.end() :]
    behind = NOTE_BEHIND.match(rest)
    if behind and behind[0].strip() and SCOPE.search(behind[0]) and not _named(behind[0]):
        item, rest = _scoped(item, behind[0]), rest[behind.end() :]
    label = re.sub(r"^[\s:.)\u2014\u2013-]+", "", rest)
    grouped = re.match(
        rf"\s*(?:[,/&+;-]|\u2013|\u2014|\.\.|\band\b|\bor\b|\bto\b|\bthrough\b)\s*{_KIND}?\d", rest
    )
    if grouped or (_named(label) and _comparable(label) not in by_text):
        return item, label, "names more than one ID; give each its own row, unit and proof"
    return item, label, ""


def _row_gaps(row: Row, units: dict[int, str]) -> list[str]:
    gaps: list[str] = []
    unit = re.fullmatch(r"(?:unit\s*|u)?(\d{1,6})", row.unit.strip(" _"), re.IGNORECASE)
    if not unit:
        several = len(re.findall(r"\d+", row.unit)) > 1
        gaps.append(
            f"{'groups units' if several else 'names no unit'} ({row.unit or 'empty'}); write "
            "one unit number, such as `1` or `Unit 1`"
        )
    elif int(unit[1]) not in units:
        gaps.append(
            f"names unit {int(unit[1])}, which has no `### {int(unit[1])}.` heading under "
            "`## Units`"
        )
    if row.proof.casefold() not in PROOF_TYPES:
        gaps.append(f"has the proof type {row.proof!r}; use one of {', '.join(PROOF_TYPES)}")
    if row.why.strip(" _.").casefold() in NOTHING:
        gaps.append("has no anti-shortcut invariant; say what a cheaper substitute would get wrong")
    return gaps


def _is_experiential(claim: str) -> bool:
    for sentence in re.split(r"(?<=[.!?;])\s+", PROOF_TYPE_LIST.sub(" ", claim)):
        document = DOCUMENT_CLAIM.search(sentence)
        said = document.end() if document else len(sentence)
        if EXPERIENTIAL.search(sentence, 0, said):
            return True
    return False


# Operator approvals. The words beside an approved ID may only say that the operator
# approved it and when. Any other word leaves the ID unapproved, because no list of
# denials ("requested", "until", "by the builder") is ever complete.

APPROVAL_WORDS = frozenset(
    "approved approval approvals deferral deferrals operator operator's ruling rulings decision"
    " per by the on in at of for from via is are was were be been has have and".split()
)
APPROVAL_DATE = re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?(?:[T ]\d{2}:\d{2}(?::\d{2})?Z?)?\b")


def _approvals(
    lines: list[str], issue: Issue | None, known: list[Id], in_issue: list[Id]
) -> tuple[list[Id], list[tuple[Id, str]]]:
    """The approved requirements, and each refused one with the reason.

    Both the plan's list and the issue's list are resolved to full IDs before they are
    compared, so a ruling on ``Layer-3:R2`` never approves ``Layer-2:R2``.
    """
    approved, refused = _approved_in(lines, issue, known)
    if issue and _declarations(issue.lines, r"Operator-approved\s+deferrals?"):
        by_operator, _ = _approved_in(issue.lines, issue, in_issue)
        why = "the issue does not list it as approved"
        refused += [(item, why) for item in approved if item not in by_operator]
        approved = [item for item in approved if item in by_operator]
    return approved, refused


def _approved_in(
    lines: list[str], issue: Issue | None, known: list[Id]
) -> tuple[list[Id], list[tuple[Id, str]]]:
    approved: list[Id] = []
    refused: list[tuple[Id, str]] = []
    for _label, _line, entries in _declarations(lines, r"Operator-approved\s+deferrals?"):
        said: list[tuple[list[Id], str]] = []
        for entry in entries:
            text, groups = _id_groups(entry)
            for index, (_start, stop, ids) in enumerate(groups):
                end = groups[index + 1][0] if index + 1 < len(groups) else len(text)
                words = f"{text[: groups[0][0]]} {text[stop:end]}"
                named = [_home(_scoped(item, words), issue) for item in dict.fromkeys(ids)]
                said.append((named, words))
        remarked = any(re.search(r"\w", words) for _ids, words in said)
        for ids, words in said:
            left = SCOPE.sub(" ", APPROVAL_DATE.sub(" ", words)).casefold()
            odd = [
                word
                for word in re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?|[?!=<>~%]", left)
                if word not in APPROVAL_WORDS
            ]
            problem = ""
            if odd:
                problem = f"its approval says {' '.join(odd[:6])!r}"
            elif remarked and not re.search(r"\w", words):
                problem = "it has no ruling of its own"
            for item in ids:
                meant = _meant(item, known) or [item]
                if problem or len(meant) > 1:
                    why = problem or f"its approval names {item}, which could be more than one"
                    refused += [(other, why) for other in meant]
                else:
                    approved += meant
    denied = {item for item, _ in refused}
    return [item for item in dict.fromkeys(approved) if item not in denied], refused


# Scope cuts. Every mention of a Known limit or a custody deferral declares a cut,
# unless the words around it are one of the bans below.

_LIMIT = r"(?:known[\s-]+limit(?:ation)?s?|volatile[\s-]+stubs?)"
_CUSTODY = r"(?:(?:shared|split|file|deferred)[\s-]+){0,2}custody"
_CUT_NOUN = r"(?:cuts?|deferrals?|stubs?|carve-outs?)"
_MARK = (
    rf"(?:{_LIMIT}(?:[\s-]+(?:(?:{_CUSTODY}|scope)[\s-]+){{0,3}}{_CUT_NOUN})?"
    rf"|{_CUSTODY}[\s-]+(?:scope[\s-]+)?{_CUT_NOUN})"
)
CUT_MARK = re.compile(
    rf"(?<![\w-]){_MARK}(?:\s*(?:/|,|\+|\bor\b|\band\b)\s*(?:(?:or|and)\s+)?{_MARK})*(?!\w)",
    re.IGNORECASE,
)
# The two declarations stand apart from the prose around them.
DECLARED = re.compile(
    r"[\s>*+_`-]*(?:Origin(?:\s+requirements?)?|Operator-approved\s+deferrals?)[*_`]*\s*:",
    re.IGNORECASE,
)
WRAPS = re.compile(r"(?:[,;&(\[]|\b(?:and|or|but|then))\s*$|\[[^\]]*$|\([^)]*$")
# "Known limit (R2): saves are volatile" declares the cut, whatever its sentence says.
CUT_LABEL = re.compile(r"\s*(?:\([^()]*\)|\[[^\[\]]*\])?\s*(?::|\u2014|\u2013|-\s)\s*(\S.*)?$")
_DROPPED = (
    r"(?:(?:defer|drop|omit|skip|stub|postpon|descop|exclud|delay)"
    r"(?:s|es|ed|d|ing|red|ring|ped|ping|ted|ting|bed|bing)?"
    r"|left\s+(?:out|undone|unwired|unfinished|for\s+later)|unwired|not\s+wired)"
    # "a deferred-proof row" names a kind of row. "deferred-to-follow-up" defers it.
    r"\b(?!-(?!(?:to|until|for|into|in|as|due|because|pending)\b))"
)
CUSTODY_REASON = re.compile(
    r"\b(?:file|split|shared)[\s-]+custody\b"
    r"|\b(?:because|due[\s-]+to|owing\s+to|since|pending|on\s+account\s+of"
    r"|to\s+(?:avoid|keep|respect|preserve|protect))\s+(?:[\w/'.-]+\s+){0,6}?custody\b"
    r"|\b(?:because|since|as)\s+(?:(?:the|an?)\s+)?(?:another|other|sibling|parallel|different"
    r"|unit\s+\d{1,6})\b(?:\s*\([^()]{0,80}\))?(?:\s+[\w-]+){0,3}?\s+(?:owns|holds|has)\b",
    re.IGNORECASE,
)
_LATER = (
    r"\b(?:to|until|for|into|in|as)[\s-]+(?:(?:an?|the)[\s-]+)?(?:\w+[\s-]+)?"
    r"(?:follow[\s-]?ups?|(?:later|future|next|separate|subsequent)[\s-]+"
    r"(?:wave|release|plan|card|issue|pr|version|phase|cohort|milestone|sprint)s?)\b"
)
LATER_WORK = re.compile(_LATER, re.IGNORECASE)
CUT_VERB = re.compile(
    rf"\b(?:{_DROPPED}|(?:left|moved?|moves|pushed|punted|shifted|saved|planned)[\s-]+{_LATER})",
    re.IGNORECASE,
)
# A label with nothing behind it speaks for what follows: "Known limit (R2):" or the
# heading "Deferred to follow-up work".
CUT_OPEN = re.compile(
    rf"(?:{_MARK}|{_DROPPED}[\s-]+{_LATER}(?:\s+(?:work|items?|issues?))?)"
    r"\s*(?P<about>\([^()]*\)|\[[^\[\]]*\])?\s*(?P<end>[:\u2014\u2013]|\s-|\.)?\s*$",
    re.IGNORECASE,
)
# What may stand under such a label without cutting anything.
CUT_NOTHING = re.compile(
    r"(?:there\s+are\s+|there\s+is\s+)?(?:none|nothing)(?:\s+(?:is|are|was|were)(?:\s+to\s+be)?"
    r"\s+(?:accepted|allowed|permitted|approved|planned|recorded|known|cut|deferred|dropped"
    r"|omitted))?(?:\s+(?:in|for|by)\s+this\s+(?:plan|change|issue|card))?"
    r"|(?:(?:these|those|they|such\s+cuts)\s+are\s+)?(?:not|never)\s+(?:accepted|acceptable"
    r"|allowed|permitted)(?:\s+(?:in|for|by)\s+this\s+(?:plan|change|issue|card))?"
    r"|(?:do\s+not|don't|never)\s+(?:record|add|use|allow|permit|accept|write)\s+(?:any|them|one"
    r"|these)",
    re.IGNORECASE,
)
_FILL = (
    r"(?:(?:any|all|every|an?|the|new|such|more|further|other|single|unapproved|unauthorized"
    r"|silent|hidden|remaining|explicit|open|of)\s+){0,5}"
)
_ALLOW = (
    r"(?:(?:accept|add|allow|approv|call|carr|claim|contain|creat|cut|declar|defer|descop|document"
    r"|drop|excus|hid|includ|introduc|label|leav|list|mark|omit|permit|postpon|record|skip"
    r"|tolerat|treat|turn|us|waiv|writ)\w*|(?:ship|merge|finish)\s+with)"
)
_REJECT = (
    r"(?:reject|refus|forbid|ban|prohibit|outlaw|disallow|prevent|block|catch|detect|flag"
    r"|retir|eliminat|fail)(?:s|es|e|ing|ning|ting)?"
)
_ITEM_WORD = (
    r"(?!(?:it|its|them|this|that|in|as|to|is|are|with|for|until|while|at|from|by|and)\b)[\w=-]+"
)
_ITEM = rf"{_ITEM_WORD}(?:\s+{_ITEM_WORD}){{0,3}}\s*"
BAN_BEFORE = re.compile(
    rf"\b(?:zero|no|0|without|never|not|neither|nor|over)\s+{_FILL}$"
    # "Do not permit stubs or", "must never record saves as a", "avoid leaving a".
    rf"|(?:^\W*|[(]|\bto\s+|\b(?:must|may|should|shall|can|could|will|would)\s*)"
    rf"(?:do\s+not|don't|not|n't|cannot|avoid)\s+(?:\w+ly\s+)?(?:be\s+)?{_ALLOW}\b[^;]*$"
    rf"|\b(?:never|cannot|can't|mustn't)\s+(?:\w+ly\s+)?(?:be\s+)?{_ALLOW}\b[^;]*$"
    rf"|\b(?:rather\s+than|instead\s+of)\s+(?:{_ALLOW}\b[^,]*)?{_FILL}$"
    # "Nothing is dropped as a".
    rf"|\b(?:no|nothing|none)\b[^,]*\b(?:is|are|be|was|were|gets?)\s+(?:defer|drop|omit|skip|hid"
    rf"|cut|descop|postpon|record|list|accept|treat|mark|label|waiv)\w*\s+(?:as|with|under)\s+"
    rf"{_FILL}$"
    # "Reject", "BLOCK on mocks, stubs and", "fail any card carrying".
    rf"|\b{_REJECT}\s+(?:(?:[\w=-]+\s+)?on\s+)?(?:{_ITEM}[,/(]\s*){{0,8}}"
    rf"(?:(?:{_ITEM})?(?:and|or)\s+)?{_FILL}$"
    rf"|\b{_REJECT}\s+(?:(?:if|when|whenever|on|any|an?|every|each|all|the)\s+){{1,3}}(?:\w+\s+)?"
    rf"(?:plan|spec|issue|card|row|receipt|unit|draft|document|proposal|claim)s?\b[^,]*$"
    rf"|\b(?:if|whether|whenever|unless)\s+{_FILL}$",
    re.IGNORECASE,
)
# A mark that only describes the thing after it: "Known limit rejection".
BAN_AFTER = re.compile(
    r"(?:\s*/\s*[\w-]+){0,8}\s+"
    r"(?:(?:file-custody|custody|scope|cut|deferral|failure|validation)\s+){0,3}"
    r"(?:rejections?|bans?|prohibitions?|rules?|checks?|rows?|receipts?|markers?|prose"
    r"|polic(?:y|ies)|gates?|phrases?|wording|detection|controls?|tests?)\b"
    r"(?!\s*(?:\([^()]*\)\s*)?:)"
    r"|(?:\s+(?:entr(?:y|ies)|labels?|claims?|wording|phrases?))?\s+(?:"
    r"(?:is|are|was|were|be|remains?|stays?)\s+(?:(?:never|not|no\s+longer)\s+(?:be\s+)?"
    r"(?:acceptable|accepted|allowed|permitted|tolerated|valid)|banned|forbidden|prohibited"
    r"|rejected|refused|outlawed|disallowed|retired|unacceptable|invalid)"
    r"|(?:may|must|can|should|will)\s*(?:not|never)\s+(?:be\s+)?(?:accepted|allowed|permitted"
    r"|used|recorded|excuse|hide|replace|justify)"
    r"|fails?\s+(?:the\s+)?(?:check|checker|validation|verification|review|plan|gate|build))\b",
    re.IGNORECASE,
)
CLAUSE_BREAK = re.compile(
    r"[;:|?!]|\.\s|\s[\u2014\u2013-]\s|\b(?:but|so(?!\s+that)|then|however|yet|although|though"
    r"|except|because|while)\b|,\s+(?:and\s+)?(?:as|with|which|this|it|that|we|an?)\b"
    r"|\band\s+(?:we\s+)?(?:record|ship|leave|accept|keep|defer|drop|mark|list|treat|document|note"
    r"|add|declare|call|hide|hold|put|store|omit|skip|stub|carry|has|have|is|are)\b",
    re.IGNORECASE,
)
UNIT_MENTION = re.compile(r"\bunits?\s+(?=\d)", re.IGNORECASE)

# The same cut in any other plain words: "Save selections only in memory because Unit 1
# owns the shared file". It has two halves, and either one alone is ordinary prose. One
# says that less is delivered, and the other that somebody else has the file. These read
# `_spelled` text: lower case, no marks, no hyphens inside words. Repeats are bounded, so a
# long line costs time in proportion to its length. infiquetra-sdlc's
# tools/docs/planning_readiness.py applies the same rule to a card and its plan.
_REACH = 240  # how far apart the two halves may stand
_FIELD_REACH = 160
_GROUP = (
    r"(?:worktree|unit|lane|builder|session|agent|team|issue|card|branch|pr|pull request"
    r"|workstream|track|task|seat|wave)"
)
_NUMBERED = r"(?:#?\d{1,6}[a-z]?|[a-z])\b"
_OTHER = (
    r"(?<!no )(?<!not )(?<![\w#./-])(?:(?:(?:an?|the|some|its|each) )?"
    r"(?:(?:parallel|another|other|sibling|different|separate|neighbou?ring"
    r"|concurrent|adjacent|earlier|later) ){1,3}"
    rf"(?:\w+ ){{0,2}}?{_GROUP}(?:e?s)?\b"
    rf"|(?:the )?{_GROUP}s? {_NUMBERED}(?:(?:, | and | & ){_NUMBERED})*|u\d{{1,4}}[a-z]?"
    rf"|the (?!same |current |whole |only |new |first |primary |main )\w+ {_GROUP}\b"
    rf"|(?:the|whichever) {_GROUP} (?:that|which|who)"
    r"|(?:[\w.-]{1,60}/)?[\w.-]{0,60}#\d{1,6}|(?:someone|somebody) else)"
)
_ADVERBS = r"(?:(?:\w+ly|still|already|also|now|will|alone|both) ){0,3}"
_HELD = (
    r"(?:[\w/-]{1,80}\.\w{1,8}|files?|custody|persist\w*|storage|stores?|databases?|db|schemas?"
    r"|migrations?|routers?|routes?|routing|manifests?|registr(?:y|ies)|modules?|config\w*"
    r"|index|lockfile|layers?|adapters?|wiring|entry ?points?"
    r"|(?:it|them|those|that|this)(?= ?(?:$|[.,;:)|]|(?:and|until|for|so|right|at) )))"
)
_WORDS = r"(?:(?!(?:because|due)\b)[\w./'&+-]{1,60} ){0,8}?"
# The same, but never on into the reason: "leaving it unsaved because Unit 1 owns storage".
_NEAR = r"(?:(?!(?:because|since|as|due|so|but|while|until|if)\b)[\w./'&+-]{1,60} ){0,8}?"
HELD_ELSEWHERE = re.compile(
    # "Unit 1 owns the shared file", "a sibling unit is still editing the router"
    rf"{_OTHER}(?: \([^()]{{0,60}}\))? {_ADVERBS}(?:(?:owns?|owning|holds?|holding|controls?|locks?"
    r"|reserves|claims|(?P<past>owned|held|controlled|locked|claimed)"
    rf"|(?:is|are|(?P<was>was|were)) {_ADVERBS}(?:editing|changing|holding|modifying|rewriting"
    rf"|touching|using|working (?:on|in)|responsible for|in charge of)) {_WORDS}{_HELD}"
    rf"|(?:has|have|(?P<had>had)) (?:(?:the|that|this|its|exclusive|sole) {_WORDS})?{_HELD})\b"
    # "owned by another unit", "belongs to Unit 1", "Unit 1's file"
    r"|\b(?:owned|held|controlled|locked|claimed|reserved|edited|changed|modified|rewritten"
    rf"|used|taken|managed) (?:\w+ly )?(?:by|for) {_OTHER}"
    rf"|\bbelong(?:s|ed|ing)? to {_OTHER}"
    # These count only when they are given as the reason: "Unit 1's file", "this unit
    # does not own the file", "because of file custody", "to avoid a conflict with Unit 1".
    rf"|(?P<loose>{_OTHER}(?:'s|')(?: {_WORDS}{_HELD}\b|(?= ?(?:$|[.,;)])))"
    r"|\b(?:we|it|this \w+) (?:do not|does not|don't|doesn't|cannot|can't|may not|must not)"
    rf" (?:own|hold|edit|touch|change|modify) {_WORDS}{_HELD}\b)"
    r"|(?P<itself>\b(?:because of|due to|owing to|given|on account of|for reasons of) "
    r"(?:\w+ ){0,4}?(?:custody|ownership)\b"
    r"|\b(?:to avoid|to prevent|so as not to|to (?:stay|keep) (?:out|clear) of"
    rf"|(?:rather than|instead of) wait(?:ing)? for) {_WORDS}{_OTHER})"
)
_MEMORY = (
    r"(?:memory|ram|(?:component|local|react|session|view|page|process|instance) state"
    r"|(?:local|global|module) variables?)\b"
)
_NOT = r"(?:not|never|no longer|cannot|\w+n't|without|no|nor)"
_DISK = r"(?:(?:to|on) )?(?:the )?(?:disk|storage|database|file ?system)\b"
_NOT_LEFT_OUT = r"(?:(?!skip|omit|drop|leav|stub|defer)\w+ ){0,2}?"
_WIRED = (
    r"(?:wir(?:ed?|ing)|connect(?:ed|ing|ion)?|regist(?:er|ered|ering|ration)|mount(?:ed|ing)?"
    r"|integrat(?:ed?|ing|ion)|hook(?:ed|ing)? ?up)\b"
)
# "Never saved only in memory" is a ban, so the words "in memory" must not follow.
_STORED = (
    r"(?:persist(?:s|ed|ent|ing|ence)?|sav(?:ed|ing)|stor(?:ed|ing)|surviv(?:e|es|ing)"
    r"|written to disk|kept(?= (?:because|since|across|between|after)\b)"
    # "Do not save to Unit 1's file directly" bans a way of saving, not the saving.
    r"|(?:saves?|stores?)(?! (?:over|through|via|directly|(?:in)?to (?!disk\b))"
    r"|(?: \w+){0,2} (?:files?|config\w*|manifest)\b)"
    rf"|(?:writ(?:es?|ing)|flush(?:es|ing)?|reach(?:es)?) {_NEAR}{_DISK})\b"
    rf"(?! (?:\w+ ){{0,6}}?(?:in|to) (?:\w+ )?{_MEMORY})"
)
# Less is delivered. The group says what is missing. `plain` also describes ordinary
# in-memory work, so it counts only with an explicit reason.
LESS_DELIVERED = re.compile(
    rf"(?P<memory>\b(?:only|just|solely|purely|merely|simply|exclusively|entirely) {_NEAR}"
    rf"(?:in|to) (?:\w+ )?{_MEMORY}|\b{_MEMORY} (?:only|alone|resident)\b"
    r"|\b(?:volatile|ephemeral|unpersisted|unsaved|non ?persist(?:ent|ed)|session only)\b"
    rf"|\b{_NOT} {_NOT_LEFT_OUT}{_STORED}"
    r"|\bpersist(?:s|ed)? nothing\b"
    r"|\bnothing (?:is |gets )?(?:persisted|saved|stored|written to disk)\b)"
    rf"|(?P<plain>\b(?:in|into|to) (?:\w+ ){{0,2}}?{_MEMORY}(?! only| alone)"
    r"|\bfor (?:the|this|one|a single|the current) session\b"
    r"|\b(?:lost|gone|forgotten|discarded|cleared|resets?|vanish(?:es)?|disappears?) "
    r"(?:on|at|after|when|between|across)\b)"
    r"|(?P<wiring>\b(?:unwired|unconnected|unregistered|unmounted|unintegrated|unimplemented"
    r"|stub(?:s|bed|bing)?|placeholders?|no ?op|hard ?cod(?:ed?|ing)|mock(?:s|ed)?|dummy|fakes?)\b"
    rf"|\b{_NOT} {_NOT_LEFT_OUT}{_WIRED}"
    rf"|\b(?:skip|omit|drop|leav|left|exclud|forgo)\w* (?:out )?{_NEAR}"
    rf"(?:out\b(?! of)|{_WIRED}|persist\w*|sav(?:e|es|ing)\b|storage|routing|route\b"
    rf"|writ(?:es?|ing) {_NEAR}to disk\b)"
    r"|\b(?:is|are|stays?|remains?|gets?) (?:\w+ ){0,2}?(?:skipped|omitted|dropped|left out"
    r"|excluded|missing|absent|disabled|incomplete|unfinished)\b)"
    r"|(?P<later>\b(?<!approved )(?:defer|postpon|punt|delay)\w*\b"
    r"|\b(?:in|to|for|until|with) (?:an? |the )?(?:next|later|future|following|follow up) "
    r"(?:release|wave|version|iteration|milestone|cohort|issue|card|pr)\b)"
)
# "Defer Unit 2 until Unit 1 merges" orders the units, which is what the rule asks for.
ORDERED_LATER = re.compile(
    rf"\b(?:until|till|after|behind) (?:{_OTHER}|it\b|that\b)"
)
# The words that join the halves. After one of these the second half is the reason.
REASON = re.compile(
    r"\b(?:because|since|as|due to|owing to|given|while|whilst|now that|on account of|when)\b"
)
NO_REASON = re.compile(
    r"\b(?:not|never) (?:\w+ )?(?:because|since|due to)\b|\bregardless\b|\beven (?:if|though)\b"
)
RESULT = re.compile(
    r"\b(?:so|therefore|thus|hence|consequently|(?:which |that )?mean(?:s|ing)|as a result)\b"
)
JOINT = re.compile(r"\b(?:and|but|or|which)\b|;")
REASON_FIRST = re.compile(
    r"\b(?:because|since|as|due to|owing to|given|with|while|if|when|where|until)\b[^,;:]{0,120}$"
)
# Without a joining word, the file has to be the one that the missing part needs.
FITS = {
    "memory": re.compile(
        r"persist|storage|\bstores?\b|\bsav(?:e|es|ing)\b|databas|\bdb\b|shared file"
    ),
    "wiring": re.compile(
        r"\brout|manifest|registr|entry|wiring|shared file|persist|storage|\bstores?\b"
    ),
}
FITS["later"] = FITS["wiring"]
# A second sentence that opens with one of these goes on with the first.
GIVES_REASON = re.compile(
    r"\W*(?:(?:this|that|it) is )?(?:because|since|due to|reason|why|rationale|the reason)\b"
)
GIVES_RESULT = re.compile(
    r"\W*(?:so|therefore|thus|hence|consequently|as a result|for that reason|that is why)\b"
)
# The name of a field, which is not what the sentence in it is about: "Storage note:".
_LABEL_WORD = (
    r"(?:notes?|descriptions?|summary|details?|approach|decisions?|scope|risks?|tests?|testing|goal"
    r"|objective|outcome|behaviou?r|implementation|design|technical|storage|persistence|custody"
    r"|ownership|files?|rationale|why|reasons?|background|context|status|plan|work|tasks?|changes?"
    r"|what|how|overview|caveats?|limits?|limitations?|known|constraints?|assumptions?"
    r"|trade ?offs?|deliverables?|acceptance|criteria|verification|checks?|proof|evidence"
    r"|dependenc(?:y|ies)|handoff|interim|current|state|release|this|first|key|open|other|extra"
    r"|important|warning|caution|remarks?|todo|tbd|follow|up|non|goals?|steps?|part|phase|wave"
    r"|item|option|section|units?|ktd|and|&|/|the|for|of|in|[a-z]{0,3}\d{1,4}[a-z]?)"
)
FIELD_LABEL = re.compile(
    rf"(?:^|[;.] )[^\w;.]{{0,8}}{_LABEL_WORD}(?: {_LABEL_WORD}){{0,5}}"
    r"(?: ?\([^()]{0,80}\))?\W{0,4}$"
)
# What turns the words into a ban or a mention. It governs up to the next clause.
AGAINST = re.compile(
    r"(?:\b(?:not|never|cannot|\w+n't|no longer|avoid(?:s|ing)?|instead of|rather than|against"
    r"|stops?|such as|for example|no \w+ (?:may|can|should|must)"
    r"|(?:forbid|ban|prohibit|disallow|reject|refus|block|fail|prevent|outlaw|catch|detect|flag)"
    r"\w*|no (?:\w+ ){1,3}(?:is|are|be|gets?|stays?|lives?|kept|held|left)(?= ))"
    r"|(?:\b(?:if|whether|unless|whenever)\b(?=[^,]*$)))"
    r"(?! wait)(?:(?!\b(?:and|but|so|then|instead)\b)[^:;(\u2014\u2013,]|, (?=[^,]* or ))*$"
)
CONDEMNS = re.compile(
    r"^[^.;]{0,60}?\b(?:is|are|counts? as|(?:would|must|should) be) "
    r"(?:(?:never|not) (?:an? )?(?:\w+ )?(?:acceptable|allowed|permitted|enough|ready|valid|reason"
    r"|excuse|delivery)"
    r"|(?:an? )?(?:\w+ ){0,2}(?:cut|violation|defect|blocker|dilution|forbidden|banned"
    r"|prohibited|rejected|refused|unacceptable|fail(?:ure)?)\b)"
    r"|^[^.;]{0,20}?\b(?:fails|must fail)\b"
)
IN_TESTS = re.compile(
    r"\b(?:in|for|during|inside|within|by) (?:\w+ ){0,3}?(?:tests?|fixtures?|test suite)\b"
)
TESTS_DO = re.compile(
    r"\b(?:tests?|fixtures?) (?:\w+ly )?(?:(?:use|run|keep|hold|store|save|rely|start|seed)s?"
    r" (?:(?!and |but |so )\w+ ){0,4})?$"
    r"|(?:^\W*|[.;:] )(?:in|for|during|inside|within) (?:\w+ ){0,3}?"
    r"(?:tests?|fixtures?|test (?:suite|code|data|helpers?))(?: only)?, "
    r"(?:(?!and |but |so |production )\w+ ){0,6}$"
)
# A cache of what can be read again, such as a parsed schema, loses nothing.
CACHES = re.compile(r"\bcach(?:e|es|ed|ing)\b")
REBUILT = re.compile(
    r"\bcach(?:e|es|ed|ing) (?:\w+ ){0,2}?(?:parsed|compiled|tokeni[sz]ed|decoded)\b"
    r"|\b(?:parse[dr]?|compiled|tokeni[sz]ed|decoded) (?:\w+ )?cache\b"
)
# "Unit 1 owns the file and saves the selections" says what the owner's file is for.
OWNER_DOES = re.compile(
    r"[^.;:]{0,80}?\band (?:\w+ly )?"
    r"(?:persists|saves|stores|writes|wires|registers|keeps) (?P<work>[^.;:]{1,120})"
)
LOADS = re.compile(r"\b(?:read|load|pars|pull)\w* (?:\w+ ){0,6}$")
MENTION = re.compile(
    r"\b(?:say|state|read|write|wrote|written|word|phras|text|sentence|line|example|such as"
    r"|accept|refuse|reject|flag|detect|catch|contain|marker|quot)\w*[\s:,]*$",
    re.IGNORECASE,
)
# The verb nearest to the missing part tells a report from a decision.
NEAREST_VERB = re.compile(
    r"\b(?:(?P<past>(?!un|shared|need|speed|based|nested|related|embed)(?:\w+ed|kept|held|left"
    r"|was|were|had|lived|went))"
    r"|is|are|be|being|will|shall|won't|must|should|can|may|stays?|remains?|keeps?|saves?"
    r"|stores?|holds?|lives?|leaves?|skips?|uses?|ships?)\b(?! file\b)"
)
NOT_YET_PAST = re.compile(
    r"\b(?:is|are|be|being|gets?|stays?|remains?|to)(?: (?:\w+ly|only|just|still|now|not))* $"
)
# A field of a plan unit: "- **Verify:** ...", "**Files.** ..." or "Tests: ...".
STEP_FIELD = re.compile(
    r"(?P<indent>\s*)(?P<bullet>(?:[-*+]|\d+[.)])\s+)?(?:\[[ xX]\]\s*)?(?P<bold>\*\*?|__?)?"
    r"(?P<name>[A-Za-z][A-Za-z0-9 /&'-]{0,60}?)(?:\s*\((?P<note>[^()]{0,80})\))?\s*"
    r"(?(bold)(?:[:.]?(?:\*\*?|__?)\s{0,3}:?|:)|:)(?=\s|$)(?P<rest>.*)$"
)
_NUMBERS = r"\d{1,9}\b(?:\s*(?:,|and|&|\+|-|\u2013|to|through)\s*(?:units?\s*|u)?\d{1,9}\b)*"
UNIT_LIST = re.compile(rf"\b(?:units?\s*|u){_NUMBERS}|^\s*{_NUMBERS}", re.IGNORECASE)
# A field that lists prerequisites. "Dependents" and "Depended on by" list the reverse.
PREREQUISITES = re.compile(
    r"(?:unit )?depend(?:s|enc(?:y|ies)|(?:ent|ing)?(?= (?:up)?on\b))"
    r"(?:[ -](?:up)?on)?(?: units?)?",
    re.IGNORECASE,
)
# In such a field, words after which a unit is only spoken of.
NOT_AWAITED = re.compile(
    rf"\b(?:{_NOT}|not|no|none|except|rather than|instead of|but|parallel|alongside|coordinat\w*"
    r"|unlike|before|un?blocks?|independent\w*|unrelated|dependent units?|depend[ae]nts?(?! on\b)"
    r"|depended|downstream|consumers?|see|cf|discuss\w*|related|notes?|races?|as in|like)\b",
    re.IGNORECASE,
)
# "Unit 1 or Unit 2" waits for neither for certain. "Unit 2 or later" is no choice.
ALTERNATIVE = re.compile(
    r"(?<!whether )\b(?:or|otherwise|alternatively|else)\b"
    r"(?: (?:units?\s*|u|#)?\d|[^;.\d]{0,40}\b(?:units?\s*|u)\d)"
    r"|\b(?:units?\s*|u|#)?\d{1,9}[a-z]?\b[^\w;.]*\b(?:or|otherwise|alternatively)\b"
    r"(?!\s+(?:later|newer|higher|above|greater|more|after|beyond|so|up)\b)",
    re.IGNORECASE,
)
# "Or no dependency", "or none" and "or skip it" leave the whole statement open.
NO_ORDER = re.compile(
    r"(?:(?<!whether )\b(?:or|otherwise|alternatively|else)\b|(?<=[\d\s])/)[\s,:]*"
    r"(?:(?:else|just|simply|even|otherwise|with|have|has|there (?:is|are)|possibly) )*"
    r"(?:no(?:ne|thing)?\b(?! (?:later|earlier|sooner|more|less|fewer|longer)\b)|not at all\b"
    r"|n/?a\b|nil\b|neither\b|without\b|(?:skip|omit|ignor|independent)\w*|standalone\b"
    r"|in parallel\b)",
    re.IGNORECASE,
)
CHOICE = re.compile(
    r"\b(?:either|(?:one|any|some|most|several|half|two|three)(?: or (?:more|both|two))? of"
    r"|(?:any|at least) (?:one|two|three|\d+)(?: or more)? of)\b[^;]*",
    re.IGNORECASE,
)
# "Or use Unit 1 instead" and "Alternatively, Unit 1" offer something in place of the units in
# front of them, in a remark, in the next sentence or in the next bullet. "Otherwise the import
# fails" offers nothing.
OFFERS = re.compile(
    r"\W*(?:(?:and|but|then|even|possibly) )*(?:(?:or|alternative(?:ly)?)\b"
    r"(?! (?:later|newer|higher|above|greater|more|after|beyond|so|up)\b)"
    r"|whichever\b(?! (?:unit )?(?:\w+ ){0,2}(?:last|later|second)\b)|either (?:one|works"
    r"|will do)\b|(?:otherwise|else|failing (?:that|this|it)|if not|instead(?! of\b))\b"
    r"(?=.*\b(?:units?\s*|u)\d|\W*(?:just |simply )?(?:start|begin|go|run|proceed|continue|use"
    r"|take|reuse|build|work)\b))",
    re.IGNORECASE,
)
# "Unit 1 works instead", "whichever lands first". "Storage or Unit 1" is a choice as well, but
# "see Unit 1 or Unit 4" and "read by Unit 1 or Unit 4" are none.
SWAPPED = re.compile(
    r"\binstead\b(?! of\b)|\balternatives?\b|\binterchangeabl|\bsubstitut"
    r"|\bwhichever\b(?! (?:unit )?(?:\w+ ){0,2}(?:last|later|second)\b)"
    r"|\beither (?:one|works|will do)\b|^(?:(?!\b(?:see|cf|by|for|with|from|like|than|in"
    r"|of)\b)[^\d])*\b(?:(?<!whether )or|alternatively|otherwise|else),? (?:\w+ ){0,4}(?:units? ?"
    r"|u)\d",
    re.IGNORECASE,
)
OR_LAST = re.compile(r"\bor\W*$", re.IGNORECASE)
# "If Unit 2 slips": what follows says what happens then. "Even if it slips" changes nothing.
IF_LATE = re.compile(
    r"(?<!\beven )\b(?:if|when(?:ever)?|should|while|once|in (?:the )?(?:case|event)(?: that)?)\b"
    r"(?:(?!\b(?:if|when|once|should|while)\b)[^,:]){0,80}?\b(?:slip\w*|late|delay\w*|block\w*"
    r"|stall\w*|stuck|overruns?|behind|miss(?:es|ed)?|fail\w*|cut|cancel\w*|abandon\w*|dropp?(?:s"
    r"|ed)|skipped|broken|unavailable|unfinished|incomplete|not (?:\w+ ){0,2}(?:ready|done"
    r"|available|complete\w*|finish\w*|land\w*|merg\w*|ship\w*|there|in|green)|(?:takes?"
    r"|runs?) (?:too long|longer|over|out))\b",
    re.IGNORECASE,
)
# Then the unit goes on without it, or keeps waiting.
RELEASES = re.compile(
    r"(?<!not )\b(?:start|begin|go(?:es)? (?:ahead|on)|proceed|continue|carry on)\b"
    r"(?! (?:only )?(?:after|once|when|as soon as)\b)"
    r"|\b(?:skip|drop|ignore|omit)s? (?:it|that|this|them|the (?:dependency|prerequisite|wait)"
    r"|units?|u\d)\b|\bwithout (?:it|them|that|this|waiting|units?|u\d)\b|\banyway\b|\bregardless\b"
    r"|\b(?:stub|mock|fake)(?:s|ed|bed)?\b|\binstead\b|\bin parallel\b|\bno need\b"
    r"|\bnot (?:have to |need to )?(?:wait|hold|block|pause|stop)\b"
    r"|\bnot (?:be )?(?:needed|required)\b",
    re.IGNORECASE,
)
# "Do not start without it" and "never use Unit 1 instead" keep the order. "Do not wait" does not.
FORBIDS = re.compile(
    r"\b(?:not|never|cannot|can't|don't"
    r"|no(?= (?:other|alternative|fall ?back|substitut|replacement|back ?up)))\b"
    r"(?! (?:(?:be|have to|need to|\w+ly) )*(?:wait|hold|block|paus|stop|need|requir|necess|mind))"
    r"(?:(?!\b(?:and|or|but|then)\b)[^.,;]){0,200}",
    re.IGNORECASE,
)
KEEPS_WAITING = re.compile(
    r"\b(?:meanwhile|meantime|interim|check|coordinat|sync|talk|help|review|merg|finish|land"
    r"|pick up|do (?=unit))|(?<!not )(?<!without )(?<!need to )(?<!have to )\b(?:wait|hold|paus"
    r"|stop|ask|tell|escalat|notif|warn|delay|postpon|slip|late|fail|break|block|stuck|fix)\w*\b"
    r"|\b(?:do|does|can|must|should|may) ?not (?:start|begin|run|proceed|continue|go|build"
    r"|merge)\b",
    re.IGNORECASE,
)
# What offers one unit in place of another, without a word on why: "Unit 1 can replace it".
_A_UNIT = r"(?:units?\s*|u)\d{1,9}[a-z]?\b"
_SOME = rf"{_A_UNIT}(?:\s*(?:,|&|and|or)\s*(?:units?\s*|u)?\d{{1,9}}[a-z]?\b){{0,20}}"
REPLACES = re.compile(
    r"\binstead\b(?! of\b)|\b(?:use|take|start|begin|build|go|depend|rely|work"
    r"|switch)\b[^.;]{0,60}?\b(?:instead|in place) of\b|\balternatives?\b|\binterchangeabl"
    r"|\bsubstitut"
    # "The backup is Unit 1", but not "the backup file is written by Unit 1".
    r"|\b(?:fall ?back|back ?up|stand ?in|plan b)\b(?=\W*(?:$|[:=(]|(?:is|to|for|with|if|when)\b"
    r"(?! \w+(?:ed|en) by\b)))"
    rf"|\b{_A_UNIT} (?:will|would|can|could|may|might) (?:also )?do\b(?! (?:an?|the|its|this|that"
    rf"|all|it|so)\b)|\bfall(?:s|ing)? back (?:to|on) {_A_UNIT}|\b(?:swap|switch)(?:es|s)? (?:in"
    rf"|to) {_A_UNIT}|\b{_A_UNIT} (?:(?:can|could|may|might|will|would|should"
    r"|also) ){0,2}(?:replaces?|stands? in|covers? for|takes? over for|fills? in)\b"
    rf"|\b(?:replaced|replaceable|swapped|exchanged|covered) (?:by|for|with) {_A_UNIT}"
    rf"|\b{_A_UNIT} (?:(?:can|could|may|might|will|would|should"
    r"|also) ){0,2}(?:does (?:just )?as well|serves?|suffices?|works?|is (?:good )?enough|is fine"
    r"|is (?:just )?as good)(?: (?:as well|too|also|fine|here|for (?:it|that|this)))*\W*(?:$"
    r"|\b(?:if|when|until|while)\b)",
    re.IGNORECASE,
)
REPLACED_UNIT = re.compile(
    r"\b(?:instead of|in place of|replaces?|stands? in for|substitutes? for|covers? for"
    r"|takes? over for|fills? in for|without|skips?|drops?|ignores?|omits?)\s+"
    rf"(?P<it>{_SOME})"
    rf"|\b(?P<was>{_SOME})[^.;\d]{{0,30}}\b(?:replaced|replaceable|swapped|exchanged|covered)"
    r" (?:by|for|with)\b",
    re.IGNORECASE,
)
# What makes a prerequisite optional, wherever it stands in the words about it.
_OPTIONAL_WORD = (
    r"(?:optional(?:ly)?|conditional(?:ly)?|skippable|discretionary|elective|voluntary"
    r"|opportunistic(?:ally)?|nice[ -]to[ -]have|best[ -]effort|tentative(?:ly)?|stretch|tbd)"
)
_ADVISED = (
    r"(?:soft(?:ly)?|ideally|preferabl[ey]|preferred|recommended|suggested|advisory|desirable)"
)
_LINK = (
    r"(?:pre-?requisites?|depend\w*|deps?|edges?|order(?:ing)?s?|blockers?|requirements?|inputs?"
    r"|links?|gates?|steps?)"
)
_NEGATED = (
    r"(?:(?:not|no longer|(?:is|are)n['\u2019]t)"
    r" (?:(?:yet|strictly|really|currently|an?|hard|strict) ){0,3}"
    r"(?:required|needed|necessary|mandatory|essential|blocking|blockers?|pre-?requisites?"
    r"|requirements?|dependency|dependencies)"
    r"|no (?:hard |strict |real )?(?:pre-?requisite|dependency|blocker)"
    r"|non[ -]?(?:blocking|mandatory|essential|required|gating)|unnecessary"
    r"|need(?:n['\u2019]t| not)"
    r"|(?:do|does)(?:n['\u2019]t| not) (?:block|gate)"
    r"|(?:required|mandatory|needed|necessary|blocking) (?:only )?(?:while|until|where))"
    r"\b(?! (?:by|on)\b)"
)
NEGATED = re.compile(
    rf"(?<=[\d,;:.\u2014\u2013-])\s*(?:(?:is|are|both|all|each) ){{0,2}}{_NEGATED}", re.IGNORECASE
)
OPTIONAL = re.compile(
    # "An optional prerequisite" and "storage, optional", but not "the optional badge".
    r"(?:(?:^|,)[^\w,]*(?:(?:which|that|this|it|they|these|an?|also|both|all|and|but|or|yet|though"
    r"|although|however|is|are|be|only|just|still|now|currently|marked|considered|required"
    r"|needed|mandatory) )*|\b(?:is|are|be|as|remains?|stays?|only|just|still|now|currently|purely"
    rf"|marked|considered) (?:an? )?|\b(?:and|but|or|yet|though) ){_OPTIONAL_WORD}\b"
    rf"|\b(?:{_OPTIONAL_WORD}|{_ADVISED})"
    rf"(?=\W*(?:$|,)| (?:{_LINK}|units?|#|if|when|for|in|on|at|until|this)(?!\w))"
    rf"|\b{_NEGATED}"
    r"|\b(?:can|may|might|could) (?:\w+ )?(?:be )?(?:skip|omit|drop|ignor|defer|wait)\w*"
    r"|\b(?:neither|none)\b[^,;]*\b(?:required|needed|necessary|mandatory|essential|blocking"
    r"|blocks?|pre-?requisite|requirement|dependency|blocker)\b"
    r"|\bif any\b|\bpermitting\b|\b(?:in|except in) (?:the )?(?:case|event)\b"
    r"|\bprovided (?!(?:by|in|from|to|with|via|through|as|at|on|for|under|and|or)\b)[\w#]"
    # "When merged" is an order, and "when Unit 1 slips" a condition.
    r"|\bwhen(?:ever)?\b(?! (?:(?:it|that|this) )?(?:(?:is|are|has|have|been) ){0,2}"
    r"(?:done|complete[sd]?|merge[sd]|finishe[sd]|land(?:s|ed))\b)"
)
# "Not optional", "even if it is late" and "not required by Unit 1" leave a unit required.
STILL_REQUIRED = re.compile(
    r"\b(?:not|never|non|no|no longer|without|(?:is|are)n't|neither|none) (?:(?:an?|merely|just"
    r"|purely|is|are"
    rf"|strictly|truly|really|considered|any|be) ){{0,3}}(?:{_OPTIONAL_WORD}|soft)\b"
    r"|\b(?:even (?:if|when|though|where|while)|regardless|irrespective|no matter|whether or not)"
    r"\b[^,;]*"
    r"|\b(?:not|never|no longer|(?:is|are)n't) (?:\w+ )?(?:required|needed|necessary|mandatory)"
    r" (?:by|on)\b"
    # A reason or a pointer is about something else: "so a restart is not required".
    r"|\b(?:so(?! long\b)|because|since|see|cf|as (?=(?:it|they|the|this|that|these|those|its|their"
    r"|we|units?|u\d)\b))\b[^,;]*"
)
UNIT_NAME = re.compile(r"\b(?:units?\s*|u|#)?\d+[a-z]?\b", re.IGNORECASE)
# Words that are about every unit in front of them: "are optional", "(both optional)".
PLURAL = re.compile(
    r"\b(?:are|were|both|all|each|every|they|these|those|neither|nor|none|either|can|may|might"
    r"|could|do|need)\b"
)
# "Neither Unit 1 nor Unit 2 is required", up to the end of the statement.
NEITHER = re.compile(
    r"\bneither\b[^;.]*\bnor\b[^;.]*|\b(?:neither|none) (?:of )?(?:units?\s*|u)\d[^;.]*",
    re.IGNORECASE,
)
# The units that a remark such as "not required by Units 1 and 3" is about.
_SOME_UNITS = (
    r"(?:(?:either|both|neither|(?:any|all|each) of) )?(?:units?\s*|u)\d{1,9}[a-z]?\b"
    r"(?:\s*(?:,|/|&|-|\u2013|or\b|nor\b|and\b|to\b|through\b)\s*(?:(?:and|or|nor) )?"
    r"(?:units?\s*|u)?\d{1,9}[a-z]?\b)*"
)
CONSUMERS = re.compile(
    r"(?P<to>\b(?:by|for|not|nor|than|blocks?|blocking|except"
    r"|(?:pre-?requisite|requirement|dependency|blocker)\s+(?:of|to))\s+)"
    rf"(?P<units>{_SOME_UNITS})"
    r"|(?P<one>\b(?:units?\s*|u)\d{1,9}[a-z]?\b)(?=\s[^.;,()\[\]]{0,60}"
    r"\b(?:not|never|no longer|only|without|before|regardless|independent\w*|in parallel)\b)",
    re.IGNORECASE,
)
SHORT_NOT = re.compile(
    r"\b(is|are|was|were|does|do|did|has|have|need|should|would|could|ca|wo)n['\u2019]t\b"
    r"|\bcannot\b",
    re.IGNORECASE,
)
_NEEDED = (
    r"(?:required|needed|necessary|mandatory|essential|used|read|consumed|imported|wanted|blocking"
    r"|(?:(?:hard|strict) )?(?:pre-?requisite|requirement|dependency|blocker))"
)
_US = (
    r"(?:this (?:unit|one)|us|any(?:thing|one|body)|any (?:other )?units?|any of (?:them|the units)"
    r"|(?:all|every) (?:other )?units?)\b"
)
# What says that the unit with the field does not need the one it names.
NOT_OURS = re.compile(
    rf"\b(?:not|never|no longer)\s+(?:(?:yet|strictly|really|currently|actually|an?) ){{0,3}}"
    rf"{_NEEDED}\s+(?:(?:by|for|of|on|in|to)\s+)?{_US}"
    rf"|\b(?:does|do|did|will|can|need|should) not (?:block|gate|delay|hold up)\s+{_US}"
    r"|\b(?:this unit|we)\s+(?:(?:does|do|did|is|has|have|will|would|need|can|could|may|might)\s+)?"
    r"(?:not|never|no longer)\s+(?:(?:yet|strictly|really|currently|actually|have|to) ){0,3}"
    r"(?:need|requir|depend|wait|us|rel|import|read|consum|block|gat)(?:e[ds]?|s|ing|y|ies|ed)?\b"
    r"(?:\s+(?:on|upon|for|to|by)\b)?(?:\s+(?:it|them|this|that|either|both)\b)?"
    r"|\b(?:this unit|we)\s+(?:can|could|may|might|will|would|should)\s+(?!not\b)"
    r"[^.;,()\[\]]{0,40}?\b(?:without|before|regardless|independent\w*|in parallel|alongside)\b"
    r"(?:\s+(?:of\s+)?(?:it|them|this|that|either|both)\b)?"
    r"|\bthis unit (?:(?:is|runs|works|stays) )?(?:\w+ly )?independent\w*(?: (?:of|from))?",
    re.IGNORECASE,
)
# The same after the units that do need it: "required by Unit 1, not Unit 3", "by Unit 1 only".
OTHERS_ONLY = re.compile(
    rf"[,\s]{{0,4}}\b(?:(?:(?:but|and|though) )?(?:not|nor|never|rather than|instead of|except)\s+"
    rf"(?:(?:by|for)\s+)?{_US}|(?:only {_NEEDED}|{_NEEDED} only|only)\s+(?:by|for)\s+{_SOME_UNITS}"
    rf"|{_NEEDED}\s+(?:by|for)\s+{_SOME_UNITS}\s+(?:only|alone)\b)",
    re.IGNORECASE,
)
# The other units that a note such as "optional for Unit 1" or "optional elsewhere" is about.
_THERE = (
    r"\s+(?:(?:by|for|in|to|of)\s+(?:units\s+\d{1,9}[a-z]?\b(?:\s*(?:,|/|&|-|\u2013|or\b|and\b)\s*"
    r"(?:and\s+|or\s+)?(?:units?\s*|u)?\d{1,9}[a-z]?\b)*|(?:units?\s*|u)\d{1,9}[a-z]?\b"
    r"(?:(?:\s*[/&]|,?\s*\bn?or\b|\s*\band\b)\s*(?:units?\s*|u)?\d{1,9}[a-z]?\b)*"
    r"|(?:(?:all|any|the) )?others?\b(?: units?\b)?|(?:everyone|everything|anyone) else\b"
    r"|the rest\b)|elsewhere\b)"
)
_TURN = r"(?:but|yet|though|although|however|while|whilst|whereas|and)"
_LEAVES_OPEN = rf"(?:{_OPTIONAL_WORD}|{_ADVISED}|{_NEGATED}|(?:not|never|no longer) {_NEEDED})"
OPTIONAL_THERE = re.compile(
    rf"(?:,?\s{{0,3}}\b{_TURN},?\s{{1,3}})?"
    r"(?:\b(?:it|is|are|only|just|merely|strictly|currently|considered)\s{1,3}){0,4}"
    rf"\b{_LEAVES_OPEN}{_THERE}",
    re.IGNORECASE,
)
# "Required for Unit 1 but optional for this unit": only the second half is about this unit.
REQUIRED_THERE = re.compile(
    rf"(?:\b(?:it|is|are)\s{{1,3}}){{0,2}}\b{_NEEDED}{_THERE}[\s,]*(?:(?:{_TURN}|it|is|are|only"
    rf"|just|merely),?\s+){{0,4}}(?={_LEAVES_OPEN}\b)",
    re.IGNORECASE,
)
# Where a note turns to another unit: "required for Unit 1 but optional for this unit".
CONTRAST = re.compile(
    r"\b(?:but|yet|though|although|however|while|whilst|whereas|and(?= (?:(?:it|is|are|also|only"
    rf"|just|merely) ){{0,3}}(?:{_OPTIONAL_WORD}|{_NEGATED})\W*(?:$|(?:for|by|here|to|in)\b)))\b"
)
REMARK = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
# Where a part of a remark starts. One match takes a whole run of marks, so that each is read once.
REMARK_PART = re.compile(r"(?:^|[,;:.\u2014\u2013]| - )\W*")
# What stands for a remark behind the unit it is about: "(optional)", "(both optional)" and
# "(required)".
_OPTIONAL, _ALL_OPTIONAL, _REQUIRED = "\0", "\1", "\2"
# "Optional:" or "Storage:" in front of the units it is about. A label belongs to one item, so
# it holds no "and" and no unit, except in a condition such as "If Unit 1 is late:". "Unit 1 and
# Optional: Unit 2" requires Unit 1.
LEAD_IN = re.compile(
    r"(?:^|[,;&+/]|[.](?=\s)|\b(?:and|plus|then|also)\b)"
    r"(\s*(?:only )?(?:if|when(?:ever)?|unless|while|in case|should|provided|assuming)\b"
    r"[^,;:.]{1,60}|(?:(?!\b(?:and|plus|then|also)\b|\b(?:units?\s*|u|#)?\d)[^,;:.&+]){1,60})"
    r":(?=\s)",
    re.IGNORECASE,
)
ASIDE_CLAUSE = re.compile(
    r"\b(?:which|who|whose|while|whereas|(?:used|needed|shared|read|required|consumed) (?:by|with))"
    r"\b[^.;\0\1]*",
    re.IGNORECASE,
)
AWAITED = re.compile(
    r"[^\w#]{0,12}(?:(?:all|both|each|completion|completed|outputs?|results?|merge|landing|work|the"
    r"|an?|of|from|in|on|after|once|also|then|and|behind|rolling|green|accepted|merged|finished"
    r"|(?:[#\w'-]+ ){1,5}(?:from|depends? on)|(?:the|an?|its) (?:[\w'-]+ ){1,5}(?:of|in"
    r"|(?:defined|built|added|created|produced|made|provided|delivered) (?:by|in)))\s+){0,4}"
    rf"(?:units?\s*|u)?(?P<units>{_NUMBERS})(?P<more>.*)",
    re.IGNORECASE | re.DOTALL,
)
# "Unit 2 reads it too" says what Unit 2 does. "Unit 2 is done" says what to wait for.
SPOKEN_OF = re.compile(
    r"\s+(?!(?:is|are|has|have)(?: been| still| always| unconditionally)?"
    r"(?: (?:both|all|each))? (?:done|complete\w*|merged|finished|landed|live|green"
    r"|required|mandatory))(?:is|are|was|were|has|have|had|also|may|might|can|could|would|will"
    r"|does|do|did|reads?"
    r"|writes?|uses?|needs?|runs?|shares?|touch(?:es)?|owns?|starts?|stays?|remains?|follows?"
    r"|consumes?"
    r"|depends?|waits?|edits?|changes|imports?|calls?|takes?|gets?|adds?|keeps?|too)\b",
    re.IGNORECASE,
)
# What a Combine unit is said to do with the work that a sentence hands to it.
_DELIVERS = (
    r"(?:wir|add|finish|integrat|tak|writ|persist|sav|stor|connect|register|mount|join|deliver"
    r"|complet|build|do|implement|replac|mov)(?:e|es|s)?\b"
)
# The same verbs, and a few more, in a sentence that waits "until Unit 3 has wired them".
HANDED = re.compile(
    r"\b(?:(?:wir|add|finish|integrat|tak|writ|persist|sav|stor|connect|register|mount|join|deliver"
    r"|complet|build|do|implement|replac|mov|handl|cover|provid|enabl|pick|hook|switch)"
    r"(?:e[ds]?|s)?|written|taken|built|done)\b(?: (?:over|up)\b)?"
)
# What stands between "unit 3" and that verb.
BEFORE_VERB = re.compile(
    r"(?: (?:\w+ly|still|already|also|now|will|alone|both|to|can|has|then|later|first)){0,4} "
)
# The words for the missing work that do not name it, as in "that work goes to Unit 3".
SPOKEN_WORK = re.compile(
    r"\b(?:it|they|them|this|that|these|those|both|all|everything|persistence|storage|saving|wiring"
    r"|integration|registration|the (?:rest|work|gap|store|cut|omission))\b"
    r"(?! (?:lists?|entry|entries|records?|values?|results?)\b)"
)
# Such words as `_names` gives them. Any other name beside them is what the sentence is about.
SPOKEN_NAMES = {("they",), ("rest",), ("gap",), ("cut",), ("omiss",), ("integrat",)}
# The verb of "the rest falls to Unit 3", which is no name.
GOES = re.compile(
    r"\b(?:go|lands?|moves?|falls?|shifts?|pass(?:es)?|belongs?|handed|moved|given|assigned|passed)"
    r"(?: (?:over|on|down))?\W*$"
)
# "To unit 3, which draws them" leaves unit 3 no saving or wiring.
ONLY_SHOWS = re.compile(
    r"\W*(?:\w+ly |also |then |will |can )*(?:show|display|render|preview|draw|log|print|highlight"
    r"|visuali[sz]e|present|read|export|test|review|check|list|describe|document)(?:e?s)?\b"
)
# "And restores" in "saves and restores them".
AND_ANOTHER = re.compile(r"^\W*(?:and|&|or) \w+(?= )")
# What a sentence promises for a unit. "Wires them, in memory only" goes on behind the comma,
# and "wires them, keep the filter in memory" does not. The reason for the cut, as in "as Unit 3
# owns the file", is no part of the promise.
_PROMISE_PART = (
    r"(?:(?!\b(?:because|since|so|while|whilst|given|due to|owing to|now that|on account of"
    r"|as(?=\W*(?:$|[.;])| (?:units? \d|the |it |they |we |another |an? (?:sibling|different"
    r"|later) |that |this |its ))|and (?:keep|hold|leave|skip|cache))\b)"
    r"[^.;:,()\u2014\u2013])*"
)
PROMISE = re.compile(
    rf"{_PROMISE_PART}(?:[,()\u2014\u2013][,()\u2014\u2013\s]*"
    r"(?:(?:and|but|only|just|still|purely|solely|merely) )*(?:in|into|to|for|with|without|not"
    r"|never|no|if|unless|except|provided|assuming|depending|pending|subject|contingent"
    r"|(?:as|so) long as|optionally|ideally|hopefully|possibly|perhaps|maybe|preferably"
    r"|potentially|after|once|when(?:ever)?|until|next|later|eventually|someday|at|on|during|post"
    rf"|upon|should|as (?:an? |part\b))\b{_PROMISE_PART})*"
)
# The reason for the cut inside a promise: "because Unit 3 owns the shared file".
WHY_CUT = re.compile(
    r"\W{0,3}\b(?:because|since|as|given(?: that)?|now that|due to|owing to|on account of|while"
    r"|whilst)\b"
    r"(?:(?!\b(?:because|since|as|given|now that|due to|owing to|on account of|while|whilst)\b)"
    rf"[^,;.]){{0,80}}?(?:{HELD_ELSEWHERE.pattern})[^,;.]*?"
    r"(?=\W{0,3}(?:$|[,;.]|\b(?:and|but|while|though|although|yet|until|till|to|by|for|in|into"
    r"|when|once|if)\b))"
)
# What the sentence says of the time until the other unit has done it, or of this unit.
MEANWHILE = re.compile(
    r"[,;][^,;]*\b(?:until then|till then|for now|meanwhile|in the (?:meantime|interim)|here"
    r"|(?:this|that) (?:unit|change|step|wave)|we)\b[^,;]*"
)
TURNS_HERE = re.compile(
    r"(?:[,;]|\band\b)\W*(?:(?:and|but|then|also|please)\W+)*(?:keep|hold|leave|skip|cache)\b"
)
BREAKS_PROMISE = re.compile(
    r"\b(?:not(?! (?:before|until)\b)|never|nothing|none|(?<!with )no|except|excluding|besides"
    r"|(?:apart|aside) from|other than|but the)\b"
)
TRANSFER_PART = re.compile(
    r"[,;:(|\u2014\u2013]|\b(?:because|since|as|while|whilst|until|so|therefore|thus|hence|but|if"
    r"|when|which|then)\b"
)
_HEDGED = (
    r"(?:maybe|perhaps|possibly|probably|hopefully|may|might|could|considers?|tr(?:y|ies)|hopes"
    r"|not|never|won't|doesn't|cannot|can't)\b"
)
# Where a unit says what it does not do, and where it says neither that nor what it does.
EXCLUDES = re.compile(
    r"(?:not?|never|don't|do not|won't|without|skip\w*|defer\w*|exclu\w*|omit\w*|out of|outside"
    r"|beyond|non ?goals?|later|future|follow ?ups?|optional\w*|stretch|maybe|rejected|open|if"
    r"|unless|(?:when|as|where) (?:time|possible|needed)|time permitting|nice to have|best effort"
    r"|ideally|possibly|perhaps|assuming|pending|conditional\w*|tentative|known|limits?"
    r"|limitations?|todo|tbd)\b"
)
NO_PROMISE = re.compile(
    r"(?:tests?|testing|fixtures?|verif\w*|checks?|proofs?|accept\w*|done when|evidence|examples?"
    r"|depend\w*|block(?:s|ed)|why|rationale|reasons?|context|background|history|problem"
    r"|alternatives?|before|previous\w*|current\w*|today|failure|roll ?back)\b"
)
RULED_OUT = re.compile(
    rf"\b(?:{_NOT}|avoid\w*|stop\w*|skip\w*|defer\w*|omit\w*|exclud\w*|postpon\w*|instead of"
    r"|rather than|consider\w*|maybe|perhaps|might|may|could|optional\w*|either|whether"
    r"|tr(?:y|ies|ying) to|attempt\w*)\b"
)
# "No persistence", "Do not persist anything".
ONLY_STORAGE = re.compile(
    rf"\W*(?:(?:do|does|will|we|this unit|the unit|{_NOT}|skip|defer|omit|any|all|the|shared) )*"
    r"(?:persist\w*|storage|sav(?:e|es|ing)|stor(?:e|es|ing)|wir(?:e|es|ing)|integration)"
    r"(?: (?:yet|here|anything|them|it|this release|in this unit|work|to disk))*\W*"
)
# What a later unit does to finish the work, and when a waiting unit does it. Only the
# `stores` verbs finish saving on their own. "Move" and "wire" need storage to go to.
FINISHES = re.compile(
    r"\b(?:(?:persist(?:s|ing)?|sav(?:e|es|ing))|(?:stor(?:e|es|ing)"
    r"|writ(?:e|es|ing))|(?:wir(?:e|es|ing)|connect(?:s|ing)?|integrat(?:e|es|ing)"
    r"|regist(?:er|ers|ering)|mount(?:s|ing)?|hook(?:s|ing)?|mov(?:e|es|ing)"
    r"|replac(?:e|es|ing)|switch(?:es|ing)?|swap(?:s|ping)?))\b"
)
TO_STORAGE = re.compile(
    r"persist|storage|\bstores?\b|\bdisk\b|databas|\bdb\b|\bfiles?\b|\w\.\w{1,8}\b"
)
ONCE_FREE = re.compile(r"\b(?:after|once|then|when|as soon as|following|on top of)\b")
# A field or heading of a unit whose text is not a step of the unit's own work.
ASIDE = re.compile(
    r"(?:not?|never|don't|do not|won't|without|skip\w*|defer\w*|exclu\w*|omit\w*|out of|outside"
    r"|beyond|non ?goals?|later|future|follow ?ups?|optional\w*|stretch|maybe|examples?|tests?"
    r"|testing|fixtures?|verif\w*|checks?|proofs?|accept\w*|done when|evidence|depend\w*"
    r"|block(?:s|ed)|boundar\w*|known|limits?|limitations?|constraints?|notes?|risks?|failure"
    r"|roll ?back|why|rationale|reasons?|context|background|history|problem|(?:key )?decisions?"
    r"|alternatives?|rejected|docs?|documentation|assum\w*|open|questions?|todo|tbd|requirements?"
    r"|origin|covers?|satisfies|reads?|inputs?|owner|host|staffing|model|severity|location"
    r"|journal|patterns?|references?|see|before|previous\w*|current\w*|today|live check|if|unless"
    r"|(?:when|as|where) (?:time|possible|needed)|time permitting|nice to have|best effort|ideally"
    r"|possibly|perhaps|assuming|pending|conditional\w*|tentative)\b.*",
    re.IGNORECASE,
)
# Words before the verb that make it a ban, a question, a test or somebody's wish.
NO_STEP = re.compile(
    rf"\b(?:{_NOT}|avoid\w*|stop\w*|skip\w*|defer\w*|instead of|rather than|whether|if|unless"
    r"|could|might|may|can|would|consider\w*|decid\w*|discuss\w*|investigat\w*|explor\w*"
    r"|propos\w*|optional\w*|maybe|perhaps|how|tests?|fixtures?|verif\w*|check\w*|assert\w*"
    r"|confirm\w*|document\w*|describ\w*|explain\w*|demo\w*|spike|prototype|examples?|fail\w*"
    r"|used|ask\w*|request\w*|tr(?:y|ies|ying) to|attempt\w*|(?:aim|hop|plan|intend|want"
    r"|wish)\w* to"
    r"|either|eventually|someday)\b"
)
FOR_TESTS = re.compile(
    r"\b(?:in|into|to|for|inside|within|by|from) (?:\w+ ){0,3}?"
    r"(?:tests?|fixtures?|demo|examples?|sandbox|spike|prototype)\b"
)
# "Only while the app is open" keeps nothing.
FOR_A_WHILE = re.compile(
    r"\bonly (?:while|as long as|until|till) (?:(?:the|its|this|an?|that"
    r"|your) )?(?:\w+ ){0,2}?(?:app\w*|window|view|page|tab|panel|session|process|browser|program"
    r"|tool|user|dialog)\b"
)
NOT_DONE = re.compile(
    r"\b(?:(?<!whether or )not|never|nothing|(?<!with )no(?! longer\b)|excluded|skipped"
    r"|(?<!\ban )optional(?:ly)?|later(?! (?:sessions?|runs?|visits?|uses?|reuse|launch(?:es)?"
    rf"|starts?))|some ?day|eventually)\b|{FOR_TESTS.pattern}"
)
# "When Unit 1 slips" is a condition on the schedule, and "when Unit 1 finishes" is an order.
_SLIPS = (
    r"(?:slip(?:s|ped|page)?|(?:is|are|be|was|runs?|running|too) late|(?:is|are|be|was|gets?|been)"
    r" (?:delayed|stuck|stalled|blocked)|overruns?|(?:falls?|fell|is|runs?) behind|stalls"
    r"|miss(?:es|ed)? (?:the|its|their|our|this|a) \w+|drops? out|takes? (?:too long|longer))\b"
)
_UNITS_NAMED = r"(?:units?|u) ?\d+[a-z]?(?:(?:,? and|,| or| to) (?:units? ?|u)?\d+[a-z]?){0,8}"
_UNITS_NAMED += r"(?!\w|(?:,? and|,| or| to) (?:units? ?|u)?\d)"
_ON_SCHEDULE = (
    r"(?<!\beven )\b(?:when(?:ever)?|where(?:ver)?|while|once|after|until|as soon as|should"
    rf"|in (?:the )?(?:case|event)) [^,;:]{{0,60}}\b{_SLIPS}"
    rf"|(?<!\beven )\b(?:when(?:ever)?|in (?:the )?(?:case|event)(?: that)?|should)"
    rf" (?:(?:the|work|on|all|both) ){{0,4}}{_UNITS_NAMED} (?!(?:(?:is|are|has|have|been|finally"
    r"|itself|already|successfully|work) ){0,4}(?:done|complet|merg|finish|land(?:s|ed)\b|free"
    r"|releas|ready|ship(?:s|ped)\b|hand(?:s|ed)|green|live|closed|closes|in\b|through|over\b|gone"
    r"|no longer|stop|out of the way|lets?\b|deliver|publish|provid|expos|pass|exit|exist"
    r"|available|emit|chang|fires|notif|sends|returns|writes|saves|updates|creates|adds))"
    rf"|\b(?:once|after|as soon as) {_UNITS_NAMED} (?:fail|is (?:cut|cancel|skip|abandon|dropp))"
    r"|\b(?:on|upon|after|for|with|given|in (?:the )?(?:case|event) of|case of) (?:(?:an?|any"
    r"|the) )?"
    rf"(?:(?:{_UNITS_NAMED}|schedule|release)(?:'s)? )?(?:slip(?:page)?s?|overruns?|delays?)\b"
    r"(?<!after a delay)(?<!with a delay)(?<!for a delay)(?<!on a delay)(?<!after the delay)"
    r"|\bin (?:the )?(?:case|event) of [^,;:]{0,40}\b(?:units? |u)\d"
    r"|\bonly in (?:the )?(?:case|event)\b|\bas (?:an? )?(?:contingency|plan b)\b"
)
# Words that leave the plan itself open: "if time permits", "where possible", "(optional)".
# They hold for every step of their part of the sentence.
_LEFT_OPEN = (
    r"\b(?:time|schedules?|capacity|budget|bandwidth|resources|circumstances|priorities|scope)"
    r" (?:permit|allow)\w*"
    r"|\b(?:if|when|whenever|where|as|while|unless|until|should|provided|assuming)"
    r" (?:(?:that|there|there's|we|we've|you|i|is|are|be|have|has|still|get|find|any|some|enough"
    r"|more|spare|extra|sufficient) ){0,6}(?:time|capacity|budget|bandwidth|headroom)\b"
    r"(?! (?:range|zone|series|window|span|stamp|slot|picker|filter|axis|scale|format))"
    r"|\b(?:if|when|whenever|where|wherever|as|unless)"
    r" (?:(?:it|it's|this|that|is|are|we|you|still|really|absolutely|deemed|found|at all) ){0,4}"
    r"(?:possible|feasible|practical|practicable|needed|necessary|desired|wanted|warranted"
    r"|justified|convenient|appropriate|able)\b"
    r"|\b(?:if|unless|when|where) (?:(?:it|it's|this|that|is) ){0,2}(?:required|requested|asked)\b"
    r"|\b(?:if|unless|when|once|after|until|upon|on|pending|with)"
    r" (?:(?:the|an?|our|their|explicit|operator|owner|lead|team|reviewer|maintainer)(?:'s)? ){0,3}"
    r"(?:approv\w+|agree\w*|permission|consents?|signs? ?off|go ahead|decid\w+)\b"
    r"|\b(?:if|unless|assuming|provided)(?: that)? (?:(?:the|an?|any|another|no|we|you|i)\b ?){1,2}"
    r"(?:units?|can|could|have|get|want|decide|manage|choose|still|finish|reach)\b"
    r"|(?<!\beven )\b(?:if|unless|assuming|provided)(?: that)? (?:units?\b|u\d)"
    r"|\bnice to haves?\b|\bbest effort\b|\btentative(?:ly)?\b|\bspare time\b|\btime (?:is )?left\b"
    r"|\bstretch (?:goals?|items?|work|tasks?|steps?|units?|scope)\b|\bas (?:an? )?stretch\b"
    r"|(?:^\W*|[(,:\u2014\u2013] ?|\b(?:is|are|as|be|remains?|stays?) )(?:optional\b"
    r"|stretch\W*(?:$|[:)]))"
    r"|\bdiscretion\b|\bnot (?:required|committed|mandatory|guaranteed|a commitment)\b"
    r"|\b(?:may|might|can|could) (?:be (?:skipp|dropp|cut|defer|omit|postpon|delay|left)\w*"
    r"|slip|wait|not (?:happen|land|ship|fit|make))\b"
    r"|\bor (?:else |otherwise |just |simply )?(?:keep|leave|skip|drop|defer|omit|postpone|accept"
    rf"|do(?:es)? nothing)s?\b|{_ON_SCHEDULE}"
)
# Where "next release" or "after the release" ends the words about the step.
_THEN = (
    r"(?=\W*$|[,:;)]|\W+(?:as|because|since|so|while|given|due|and|but|then|when|if|unless|with)\b)"
)
# The same with more of the step behind it: "persist them next release in the shared file".
_THEN_ON = (
    r"(?=\W*$|[,:;)]|\W+(?:as|because|since|so|while|given|due|and|but|then|when|if|unless|with|in"
    r"|into|to|on|onto|at|for|from|through|via|using|by|under|inside|within|across|per|alongside"
    r"|together|only|too|also|after|before|once|until|or|rather|instead|not|where|which"
    r"|(?:persist|sav|stor|writ|wir|connect|integrat|regist|mount|hook|mov|replac|switch"
    r"|swap)\w*)\b)"
)
LEFT_OPEN = re.compile(_LEFT_OPEN)
TENTATIVE = re.compile(
    _LEFT_OPEN + r"|^\W*(?:later|eventually|someday|afterwards?|in future)\b[^,]{0,40},"
    r"|\b(?:in|for|as|during) (?:(?:an?|the|some) )?(?:later|future|next|subsequent|follow ?up"
    r"|separate|upcoming) ?(?:releases?|versions?|milestones?|waves?|quarters?|sprints?|phases?"
    r"|iterations?|changes?|plans?|issues?|cards?|prs?|pull requests?|pass|work|date|$|,)"
    # "Persist it next release", but not "before the next release" or "so the next release".
    r"|(?<!before )(?<!by )(?<!so )(?<!before the )(?<!by the )(?<!so the )"
    r"\b(?:next|later|future|following|subsequent) (?:release|version|milestone|wave|quarter"
    rf"|sprint|phase|iteration|cycle|year|month|week|plan|card|issue|pr)s?{_THEN}"
    r"|(?<!before )(?<!by )(?<!so )(?<!the )(?<!this )(?<!an )(?<!a )(?<!its )(?<!their )(?<!each )"
    r"(?<!every )(?<!and )(?<!of )\b(?:next|later|future|following|subsequent) (?:release|version"
    rf"|milestone|wave|quarter|sprint|phase|iteration|cycle|year|month|week)s?{_THEN_ON}"
    rf"|\b(?:in|for|as|during|to) (?:(?:an?|the|some) )?follow ?ups?{_THEN_ON}"
    rf"|(?:^\W*|[(,:] ?)(?:later|eventually|some ?day|afterwards){_THEN_ON}"
    r"|\bin the future\b|\bnext\W*$|\bat (?:some|a later) (?:point|time|date|stage)\b"
    r"|\b(?:in|for|until|after) (?:v\d[\w.]*|(?:wave|phase|release|milestone|sprint|version"
    rf"|cohort) \d\w*)(?: (?:is|has|ships|lands|goes)\b[^,;:]{{0,30}})?{_THEN_ON}"
    r"|\b(?:after|post|following|once|when) (?:(?:the|this|our|next|first|initial|current|public)"
    r" )*(?:release|go live|ga|mvp|launch|beta)(?: (?:is|has|ships|lands|goes)\b[^,;:]{0,30})?"
    rf"{_THEN_ON}"
    r"|^\W*(?:post launch|after the release)\b|\bas (?:an? )?follow ?up\b"
    r"|\b(?:starting|beginning|effective|only) (?:with|in|from|as of) (?:v\d|(?:the )?(?:next|later"
    r"|wave|phase|release|milestone|sprint|version|cohort)\b)"
    r"|\bwhen (?:we|you|i|someone) (?:get|can|have|reach|find)\b|(?:^\W*|[(,:] ?)(?:tbd|todo)\b"
    r"|\bnot (?:in|for|part of) (?:this|the current) (?:plan|release|unit|version|wave|phase"
    r"|change|card|issue|pr)\b"
)
# Words that make one step depend on something: "persist it if the panel is open".
CONDITION = re.compile(
    r"(?<!\beven )(?<!\bas )\bif\b(?! any\b| anything\b)|\b(?:unless|assuming|(?:as|so) long as"
    r"|provided (?:that|the|it|they|there|no)|depending on|subject to|contingent|conditional(?:ly)?"
    r"|in the event|pending (?:the|an?|its|review|confirmation))\b|(?:^\W*|[,:(] ?)should\b"
    r"|(?P<hope>\b(?:optionally|ideally|hopefully|possibly|perhaps|maybe|preferably|potentially)\b)"
)
# A step of its own after a joining word: ", and show an error" in "persist it, and show an
# error if the write fails".
OWN_STEP = re.compile(
    r"(?:,|\b(?:and|then|but|or)\b)\W{0,4}(?:(?:and|then|but|or|also)\W{1,4}){0,3}(?:persist|save"
    r"|store|write|wire|connect|integrate|register|mount|hook|move|replace|switch|swap|show|add"
    r"|display|log|retry|highlight|warn|render|update|create|remove|hide|draw|reset|clear|restore"
    r"|reload|refresh|report|notify|open|close|disable|enable|fall back|return|raise|print|prompt"
    r"|focus|scroll|load|read|delete|emit|call|send|run|mark|keep|use|skip|drop|ask|tell|let|make"
    r"|fix|check|test|document)\b"
)
# A sentence about the step in front of it, and one about the whole unit.
QUALIFIES = re.compile(
    r"\W*(?:(?:but|and|though|although|however|note),? )?(?:(?P<sure>(?:do|attempt|try|include"
    r"|finish|build|ship|land|handle) (?:this|that|it|so|these|them)\b[^.]{0,80}\b(?:if|when)\b"
    r"|skip (?:this|that|it|these|them|the step)\b|only (?:if|when)\b[^,:]*$)"
    r"|(?:(?:do|attempt|try|include|finish|drop|defer|cut|omit|postpone|delay|leave) )?(?:this|that"
    r"|it|they|these|those|them|the (?:step|work|task|handoff))\b"
    r"|(?:only|time|if|when(?:ever)?|as|where|not|pending|subject|in (?:the )?(?:case|event)|should"
    r"|unless)\b[^,:]*$|(?:once|after|while|until|next|later|post|on|in)\b(?: [\w']+){0,6}\W*$"
    r"|(?:optional|stretch(?: \w+)?|nice to have|best effort|tentative)\W*$)"
)
WHOLE_UNIT = re.compile(
    r"(?:^|[:.] ?|\()\W{0,8}(?:(?:this|the|whole|entire|combine|all of) ){1,3}(?:units?|this|these"
    r"|steps"
    r"|handoff|integration|combine)\b|^\W*(?:all|these|every|each) steps?\b"
    r"|^\W*(?:priority|status|commitment|importance|tier|scope|type)\b[^:]{0,20}:"
)
NO_SCOPE = re.compile(r"\b(?:out of scope|not in scope|non goals?)\b|\?$")
IN_TESTS_FIRST = re.compile(
    r"\W*(?:in|for|during|inside|within) (?:\w+ ){0,3}?(?:tests?|fixtures?|test \w+)(?: only)?,"
)
REPLACED = re.compile(
    r"\b(?:instead of|rather than|no longer|(?:replac|remov|swap)\w*)\b[^,;:]{0,200}"
)

# The names in a clause: "Keep chart selections in memory" is about "chart selections".
CLAUSE_PART = re.compile(
    r"[,;:(|\u2014\u2013]|\b(?:because|since|as|due to|owing to|given|while|whilst|until|so"
    r"|therefore|thus|hence|but|if|when|which|then)\b"
)
NAME_TOKEN = re.compile(r"[\w./'#&-]*[\w']|[,;:(|&]")
ARTICLE = re.compile(
    r"an?|the|its|their|our|your|this|that|these|those|each|every|all|any|both|own|new|same"
    r"|shared|whole|entire|real|actual|final|full|complete|user's|no"
)
# How the work is done, or when, and not what it is about.
MECHANISM = re.compile(
    r"persist(?:ence|ent)|saves?|saving|stor(?:e|es|age|ing)|files?|disks?|memory|ram|databases?"
    r"|db|wiring|routers?|routing|registration|registry|manifests?|modules?|layers?|adapters?"
    r"|steps?|calls?|code|logic|support|work|parts?|stubs?|placeholders?|mocks?|dummy|fakes?"
    r"|units?|builders?|lanes?|worktrees?|releases?|waves?|versions?|milestones?|cohorts?"
    r"|nothing|everything|something|it|them|one"
)
WEAK_NOUN = re.compile(
    r"states?|values?|data|contents?|items?|entry|entries|lists?|sets?|maps?|collections?"
    r"|records?|info|information|results?|caches?"
)
# "Selected" in "the selected screenshot": the thing is the screenshot. A few general words
# after it add nothing: "the selected values" are the selection.
PARTICIPLE = re.compile(r"(?!need|feed|speed|seed|embed|shed|breed|shred)\w{2,}ed")
GENERAL_NOUN = re.compile(r"states?|values?|sets?|ones?|it|them|nothing|everything|something")
CHOSEN = re.compile(
    r" (?:(?:the|all|each|every|any|both|its|their|your|\w+ly) ){0,3}(?P<how>\w{2,}ed)"
    r" (?P<what>(?:\w+ ){0,3}?\w+)(?=,| (?:and|in|into|to|on|for|from|with|at|as|across|through|so"
    r"|when|after|before|once)\b|\W*$)"
)
CHOSEN_AFTER = re.compile(
    r" (?:(?:the|all|each|every|any|both|its|their|your) ){0,2}(?P<what>(?:\w+ ){0,3}?\w+)"
    r" (?:(?:that|which|is|are|\w+ly) ){0,3}(?P<how>\w{2,}ed)\b"
)
ADVERB = re.compile(
    r"(?!family|assembly|reply|supply|anomaly)\w{2,}ly|just|still|already|also|now|today|yet"
    r"|here|there|again|instead"
)
_HANDLES = (
    r"(?:keep|hold|leav|cach|put|defer|postpon|delay|skip|omit|drop|exclud|stub|ship|us|load"
    r"|read|tak|retain|maintain|track|park|flush|implement)(?:[ptb]?ing|e?s|e)?"
)
HANDLES = re.compile(rf"{FINISHES.pattern}|{_HANDLES}")
ENDS_NAME = re.compile(
    r"in|into|on|onto|of|for|to|from|through|via|with|within|without|at|by|after|before|across"
    r"|between|during|under|over|against|until|till|than|per|off|out|up|because|since|as|so|but"
    r"|even|once|whenever|wherever|whether|unless|regardless|despite"
    r"|while|then|when|if|that|which|who|where|is|are|was|were|be|been|being|will|would|can|could"
    r"|may|might|must|shall|should|has|have|had|do|does|did|not|never|longer|cannot|\w+n't"
    r"|stays?|remains?|lives?|exists?|gets?|becomes?|goes|comes?|resets?|vanish(?:es)?"
    r"|disappears?|surviv\w+|kept|held|saved|stored|persisted|written|left|lost|gone|cleared"
    r"|wired|connected|registered|mounted|integrated|skipped|omitted|dropped|excluded|deferred"
    r"|postponed|delayed|stubbed|missing|absent|disabled|incomplete|unfinished|volatile|ephemeral"
    r"|un(?:wired|saved|persisted|registered|connected|mounted|integrated|implemented)|owns?"
    r"|owned|holds|later|next|[;:(|]"
)
# Verbs that save nothing. Behind "and" or a comma they start a step with an object of its own:
# "save selections and discard drafts" saves the selections only.
_OTHER_VERB = (
    r"(?:re|pre|un)?(?:abandon|activat|add|announc|append|apply|ask|assert|avoid|bind|build"
    r"|calculat|cancel|choos|clean|clear|clon|collect|compar|compress|comput|convert|creat"
    r"|deactivat|decod|decrypt|delet|deprecat|describ|deselect|destroy|detach|detect|disabl"
    r"|discard|dismiss|dispos|drain|draw|duplicat|eject|emit|empt|enabl|encod|encrypt|eras|evict"
    r"|expir|explain|expos|extract|fetch|fix|forget|freez|gather|generat|get|handl|hid|highlight"
    r"|ignor|inject|inspect|invalidat|kill|let|lint|list|los|mak|map|migrat|minif|minimi[sz]|mut"
    r"|normali[sz]|notif|overwrit|pars|paus|pick|prepar|present|prevent|prun|publish|purg"
    r"|recalculat|recomput|recreat|redraw|refactor|refus|regenerat|reject|record|reload|remov"
    r"|render|reopen|resiz|restor|retir|revert|rotat|saniti[sz]|send|serializ|set|show|silenc"
    r"|simplif|strip|suppress|tell|test|throw(?: away)?|toggl|toss|transform|trash|trim"
    r"|truncat|unload|validat|verif|visuali[sz]|warn(?: about)?|wip|treat|giv|delegat"
    r"|assign|consider|entrust)"
    r"(?:[bdgmnpt]?ing|e?s|e|y|ies)?"
)
# The same, but each can also be a noun: "save selections and filter settings".
_VERB_OR_NOUN = (
    r"(?:re|pre|un)?(?:surfac|rais|relay|broadcast|mention|summari[sz]|reflect|indicat|archiv|audit"
    r"|back up|backup|block|call|chang|check|clos|copy|count|dat"
    r"|display|download|drag|dump|edit|export|filter|flag|focus|format|group|hash|import|index"
    r"|label|link|lock|log|mark|merg|mov|nam|open|order|pin|post|preview|print|process|query|queu"
    r"|rank|refresh|renam|report|request|reset|return|review|run|scan|scroll|search|select|shar"
    r"|sort|start|stop|split|stream|sync|tag|trac|track|undo|updat|upload|view"
    r"|zoom|hand|pass|us)(?:[bdgmnpt]?ing|e?s|e)?"
)
# Where a thing is only shown, or gone with the session: "save them to the preview".
_A_PLACE = r"(?:(?:an?|the|its|their|your|our|this) )?(?:(?!(?:and|or|then)\b)\w+ ){0,2}?"
SHOWN = re.compile(
    rf"\b(?:to|into|onto|in|on|inside|within) {_A_PLACE}(?:previews?|clipboard|consoles?|stdout"
    r"|terminal|screens?|display|toasts?|banners?|tooltips?|change ?log|release notes|docs"
    r"|documentation|readme|logs?|memory|ram|session state|url bar|ui)\b"
    r"(?! (?:files?|stor(?:e|age)|database|table|db|settings|panel's|adapter))"
    rf"|\b(?:to|into|onto) {_A_PLACE}(?:panels?|views?|charts?|pages?|dialogs?|widgets?|canvas"
    r"|headers?|sidebar|toolbar|status bar|window)\b(?! \w)"
)
# What a program reports, and what it draws. Behind "log" or "refresh" these make a step.
_REPORTED = (
    r"(?:errors?|warnings?|failures?|exceptions?|messages?|events?|metrics|counts?|progress|status"
    r"|timings?|diagnostics|problems?|issues?|conflicts?|mismatch(?:es)?|alerts?|notices?"
    r"|notifications?|success(?:es)?|outcomes?|results?|usage|telemetry|traces?|crash(?:es)?"
    r"|details|summary|summaries|totals?|completion|activity|calls|requests|writes|reads|saves"
    r"|retries|misses|hits|clicks|confirmations?|changes|updates|links|rows|columns|cells|charts"
    r"|badges|buttons|icons|tabs|pages|items|users|duplicates|timestamps?)"
)
# "Log settings" names settings.
_ATTRIBUTES = (
    r"(?:settings?|options?|preferences|prefs|states?|levels?|modes?|formats?|config\w*|presets?"
    r"|filters?|fields?|types?|names?|keys?|ids?|entry|entries|files?|lines?|records?|history"
    r"|values?|data|param\w*|quer(?:y|ies)|ranges?|positions?|widths?|heights?|orders?|colou?rs?"
    r"|themes?|layouts?|templates?|defaults?|panels?|notes?|and|or|to|in|on|for)"
)
_FEW = 8  # and more promises for one unit than this
_MANY = 40  # more things in one sentence than this are not looked through
_JOINING = (
    r"(?:[,&]|\b(?:and|or|but|plus|then)\b)\W{0,3}"
    r"(?:(?:and|or|but|then|also|just|simply|only|instead|\w+ly) ){0,3}"
)
NEXT_STEP = re.compile(
    rf"{_JOINING}(?!tests?\W+(?:only|fixtures?|harness|suite|builds?|mode|code|data)\b)"
    rf"(?:(?:(?:do|does|will) not )?(?:{_OTHER_VERB}|{HANDLES.pattern})\b"
    rf"|(?:(?:do|does|will) not )?{_VERB_OR_NOUN}(?= (?:the|an?|all|any|its|their|them|it|both|each"
    r"|every|this|that|these|those|old|new|stale|existing)\b)"
    # "Persist selections and log errors to the console" is no save to the console.
    rf"|(?P<tells>{_VERB_OR_NOUN}(?= (?:\w+ ){{0,2}}?{_REPORTED}\b)"
    r"|(?:log|print|report|display|preview|dump|echo|trace|post|stream|copy|copie|export|flag)"
    rf"(?:ing|e?s)?(?= (?!{_ATTRIBUTES}\b)\w))(?=[^,;]{{0,80}}?(?:{SHOWN.pattern}))"
    r"|(?P<bans>not?|never|nor|none|nothing|without|except"
    r"|excluding|instead of|rather than|maybe|perhaps|possibly|optionally|ideally|hopefully"
    r"|eventually|later|someday)\b)(?= \w)"
)
VERB_OR_NOUN = re.compile(rf"{_JOINING}(?P<verb>{_VERB_OR_NOUN})(?= \w)")
# "Adds them to the chart" goes elsewhere, and "saves them to survive a restart" goes nowhere.
ELSEWHERE = re.compile(
    r"\b(?:(?:in|on)to|to(?! (?:survive|make|keep|ensure|avoid|prevent|finish|complete|close|let"
    r"|allow|support|restore|be|stay|last)\b)) \w"
)
# The words behind a place that no longer say where a thing goes.
NOT_THE_PLACE = re.compile(
    r"\b(?:after|once|when|before|until|if|given|due to|owing to|now that|on account of"
    r"|as (?=(?:units? |u)\d|the |it\b|they\b|we\b|another |an? |that |this |its ))\b"
)
NOT_THERE = re.compile(r"\b(?:instead of|rather than|(?<!whether or )not|no longer|without)\b")
# "From the file to the preview" goes to the preview.
FROM_THERE = re.compile(r"\bfrom (?:(?!(?:to|into|onto|in|on|and|or|then)\b)[\w./']+ ?){1,5}")
# Storage that `TO_STORAGE` does not know, behind a word such as "to".
_KEEPS_DATA = (
    r"(?:sqlite|postgres\w*|mysql|mariadb|duckdb|redis|s3|indexed ?db|local ?storage|key ?chain"
    r"|keyring|(?:remote |shared |the )?server|cloud|back ?end|bucket|repository|table|ledger"
    r"|user defaults)"
)
DURABLE = re.compile(
    r"\b(?:to|into|onto|in|on|inside|within|through|via|using) (?:(?!(?:to|into|onto|in|on|and|or"
    rf"|then)\b)\w+ ){{0,3}}?{_KEEPS_DATA}\b"
)
_ONLY = r"(?:only|just|solely|merely|purely|exclusively|simply|strictly)"
ONLY = re.compile(rf"\b{_ONLY}\b")
# A limit in brackets, or behind a dash, ";" or ":", reads like one behind a comma.
_NOTE = "\3"  # in front of the comma that stands for an opening bracket
MARKS_LIMIT = re.compile(
    r"(?:[;:\u2014\u2013]|(?<= )-(?= ))(?=\s*(?:(?:but|and|though|although|albeit|yet|(?:it|this"
    rf"|that) is|they are) )*(?:{_ONLY}|not|never|to|into|in|on|for)\b|\s*(?:\w+ ){{1,2}}only\b)"
)
ENDS_STEP = re.compile(
    r"[;:|]|\b(?:so|because|since|while|whilst|whereas|which)\b|(?<=\w)(?<!\bif) that\b"
)
# What joins the things that one verb is done to.
JOINS = re.compile(
    r"(\x03?,|&|\+|(?<= )/(?= )|\b(?:and|n?or|plus|but|though|although|albeit|however"
    r"|(?<!not )yet)\b)"
)
LEADING = re.compile(
    rf"\W*(?:(?:{_ONLY}|also|both|either|even|then|again|at least|first|finally|else|(?:it|this"
    r"|that) is|they are) )*"
)
# "One or more" and "whether or not" offer no choice.
COUNTED = re.compile(
    r"\b(?:zero|one|two|\d+) or more\b|\bwhether or not\b[^,]*|\bor (?=not only)"
    r"|\bwith or without\b(?:(?! (?:to|into|in|on)\b)[^,])*"
)
# "Save the selections to disk, the drafts are untouched": the second half is no object.
OWN_CLAUSE = re.compile(
    r"(?!(?:they|it|these|those|this|that|all|both|each)\b)(?:(?!(?:when(?:ever)?|if|once|after"
    r"|before|that|which|who|as|where|until|to|for)\b)[\w'/.-]+ )"
    r"{1,8}?(?:is|are|was|were|has|have|had|do|does|did|will|would|can|could|may|might|must|should"
    r"|remains?|stays?|follows?|comes?|goes|belongs?|waits?|needs?|requires?|lives?|gets?|keeps?"
    r"|holds?|leaves?)\b"
)
# "Save the selections, the destination is the clipboard."
ITS_PLACE = re.compile(
    r"(?:(?:the|its|their|this|that) )?(?:destination|target|location|store|storage|medium|home"
    r"|sink) (?:is|are|will be|being|stays|remains) "
)
# "Save the selections to disk, drafts excluded."
LEFT_BEHIND = re.compile(
    r"\b(?:excluded|omitted|skipped|ignored|exempt(?:ed)?|aside|untouched|unsaved|unchanged"
    r"|deferred|postponed|pending|dropped|unsupported|alone|left out|not included)\W*$"
)
BANNED = re.compile(
    r"(?:not?|never|nor|without|except(?: for)?|excluding|instead of|rather than|minus|maybe"
    r"|perhaps|possibly|optionally|ideally|hopefully|eventually|later|someday)\b"
)
# "Not to disk" and "not yet" take the whole step back.
NOT_FOR_GOOD = re.compile(
    rf"\W*(?!{_ONLY}\b)(?:(?:yet|now|here|at all|saved|persisted|stored|kept|durabl\w*|permanent\w*"
    r"|across|between)\b|(?:to|into|in|on)\b(?![^,]*\b(?:memory|ram|cache|legacy|old|preview)\b)"
    r"[^,]*?(?:persist|storage|\bstores?\b|\bdisk\b|databas|\bfiles?\b))"
)
# "(for tests)", "test only", "but only in the harness".
_TESTS = r"(?:tests?|testing|fixtures?|harness|mocks?|demos?|examples?|sandbox|spike|prototype)"
TEST_LIMIT = re.compile(
    rf"(?=.*\b{_ONLY}\b|[^,]*\b{_TESTS}(?: (?:builds?|mode|suites?|code|data|runs?|app|harness"
    r"|cases?|environment|fixtures?))*\W*$)\W*(?:(?:but|also|even|it is|this is|that is"
    rf"|they are) )*(?:{_ONLY} )*(?:(?:for|in|into|to|inside|within|by|from|during|under"
    rf"|as) (?:\w+ ){{0,3}}?|(?=.*\b{_ONLY}\b)(?:\w+ ){{0,2}}?){_TESTS}\b(?!:)"
)
# "Only to the console." and "Not to disk.", a sentence that limits the one in front of it.
LIMITS = re.compile(
    r"\W*(?:(?:but|and|though|although|however|it is|this is|that is"
    rf"|they are),? )*(?:{_ONLY} (?:for|in|into|to|onto|on|inside|within|by|during|under|as)\b"
    r"|(?:not|never) (?:to|into|in|on|yet|for|durabl\w*|permanent\w*)\b)"
)
# "Not only in memory" and "never in memory" leave nothing out.
NOT_ONLY = re.compile(rf"\b(?:not|never|no longer) (?:{_ONLY} )?(?:{SHOWN.pattern})")
_SHOWN_NOUN = (
    r"(?:previews?|clipboard|consoles?|stdout|terminal|screens?|display|toasts?|banners?|tooltips?"
    r"|debug logs?|memory|ram|ui|sidebar|toolbar|canvas|nowhere)"
)
# A place without "to": "to disk or the clipboard", "(clipboard only)".
PLACE_NOUN = re.compile(
    rf"(?:for (?=.*\b{_ONLY}\b))?"
    r"(?:(?:an?|the|its|their|our|your|this|some) )?(?:(?!(?:of|for|to|in|on|with"
    rf"|from)\b)[\w.]+ ){{0,2}}?(?:(?P<shown>{_SHOWN_NOUN})|{_KEEPS_DATA}|stores?|storage|disk"
    r"|databases?|db|files?|[\w/.-]*\w\.\w{1,8})(?=\W*(?:$|,)| (?:and|or|for|when|as|on|at|if"
    rf"|after|{_ONLY}|instead|too|once|with|per|behind|alone)\b)"
)
STARTS_PLACE = re.compile(
    r"(?:to|into|onto|in|on|inside|within|through|via|under|at|nowhere)\b"
)
# "To disk when the user clears or changes them": the "or" is inside the last phrase.
SIDE_PHRASE = re.compile(
    r"\b(?:when(?:ever)?|once|after|before|while|until|till|whether|without|every|each|per|during"
    r"|within|under|(?P<behind>for|in|as|with|by|at|on|using)) [^,;]*$"
)
CONDITION_FIRST = re.compile(r"\W*(?:if|when|should|where|failing|unless|once)\b")
PRONOUN = re.compile(r" (?:it|them|those|these|both|all|everything)\b")
# A step that is one branch of a choice: "or show them in the preview".
IS_OR = re.compile(r"\W*(?:and\W+)?or\b")
# "Save selections, and log or count the writes": the choice is between the last two verbs.
SHARED_VERB = re.compile(
    rf"(?:[,&]|\b(?:and|but|then)\b)\W{{0,3}}(?:\w+ly )?(?:{_VERB_OR_NOUN}|{_OTHER_VERB})\W*$"
)
OR_THEN = re.compile(r"\bor\b\W*(?:(?:if|when|should|where|failing|as)\b[^,]*)?,?\W*$")
HANDLES_ERROR = re.compile(
    r"\b(?:if|when|on|should|unless)\b[^,;]{0,80}?\b(?:fail\w*|error\w*|full|denied|corrupt\w*"
    r"|unavailable|locked|missing|unreadable)\b"
)
# "Or, if that fails, show them in the preview" comes after the attempt.
_FAILS = (
    r"(?:(?:if|when|should)\W+(?:it|that|this|(?:the )?(?:\w+ )?(?:writ|sav|stor|persist)\w*)"
    r"\W+(?:\w+ )?(?:fail|error)\w*|(?:up)?on (?:an? )?(?:(?!units?\b)\w+ )?(?:failure|error)s?)\b"
)
IF_IT_FAILS = re.compile(rf"\b{_FAILS}")
OR_IF_IT_FAILS = re.compile(rf"\W*or\W+{_FAILS}")
# "When the user adds or removes one" has verbs that are no steps.
THE_USER = re.compile(
    r"\b(?:when(?:ever)?|once|after|before|until|if|every time|as soon as) (?:the |an? )?(?:user"
    r"|owner|operator|reader|viewer|someone)\b[^,;]*$"
)
SUBORDINATE = re.compile(
    r"\b(?:when(?:ever)?|once|after|before|until|if|that|which|who|as soon as|every time|while)\b"
)
# A half with a subject of its own: "; the drafts stay in memory".
OWN_SUBJECT = re.compile(
    r"(?=(?:[,;]|\b(?:and|but|while|whereas|though|although|yet)\b)(?: (?:and|but|while|whereas"
    r"|though|although|yet))? (?:(?:the|its|their|all|every|any|this|that|only|unit"
    r"|it) ){0,2}(?:\w+ ){0,3}?(?:stays?|remains?|is|are|lives?|goes|go|will|keeps?|holds?|leaves?"
    r"|skips?|has|have)\b)"
)
CONJUNCTIONS = re.compile(r"^\W*(?:(?:and|or|but|then|while|whereas|though|although|yet|so)\b\W*)+")
# "Save them and discard the drafts" does not save the drafts.
LOSES = re.compile(
    r"(?:^|[,;&]|\b(?=(?:and|or|but|then|plus|while|though|although|yet)\b))\W{0,3}(?:(?:and|or|but"
    r"|then|also|just|simply|only|instead|plus|while|though|although|yet|later|afterwards?|again"
    r"|once done|it|they|which|(?:the |this )?unit(?: \d+)?|\w+ly) ){0,4}(?:discard|drop|skip"
    r"|omit|delet|clear|ignor|remov|eras|purg|forget|abandon|leav|left|throw|toss|trash|reset|defer"
    r"|postpon|exclud|los|invalidat|destroy|dispos|wip|hid"
    r"|truncat|prun|evict|unlink|scrap|overwrites?\b(?![^,]*\b(?:files?|stores?|copy|copies|entry"
    r"|entries|records?|rows?|version|contents?)\b))\w*\b(?: (?:away|out|off)\b)?"
)
# "The drafts are discarded", "which are deleted on exit".
ERASED = re.compile(
    r"(?:^|[,;]|\b(?:and|but|then|while|whereas|though|although|yet)\b)\W{0,3}"
    r"(?P<what>(?:(?!(?:and|but|then|while|whereas|though|although|yet)\b)\w+ ){1,4}?)(?:(?:go"
    r"|goes) (?:nowhere|away)\b|(?:will )?(?:vanish|disappear)(?:e?s)?\b|(?:is|are) gone\b|(?:is"
    r"|are|gets?|will be) (?:(?:\w+ly|then|later|just|again) )?(?:discard|delet|clear|remov|dropp"
    r"|lost|ignor|purg|eras|wip|skipp|omitt|exclud|abandon|defer|postpon|forgott|destroy|trash"
    r"|(?:not|never|no longer) (?:be )?(?:sav|persist|stor|writ|kept"
    r"|wir|cover|includ|deliver))\w*\b)"
)
# What is thrown away besides the thing that was saved: stale ones, a copy in memory, or what the
# user deletes. Deleting it on exit or after the save is a loss.
SPENT = re.compile(
    r"\b(?:stale|old|older|expired|sent|submitted|published|archived|orphan\w*|obsolete"
    r"|duplicated?s?|invalid|corrupt\w*|empty|outdated|previous|prior|legacy|temporary|temp"
    r"|superseded|removed|closed|committed|merged|uploaded|synced|delivered|unused|redundant"
    r"|leftover|dangling|malformed|unchanged|unknown|missing|deleted|hidden|resolved|locks?"
    r"|lock ?files?)\b"
)
NOT_ERASED = re.compile(
    r"\bfrom (?:(?:the|its|their|this|any) )?(?:\w+ ){0,2}?(?:memory|ram|caches?|session|previews?"
    r"|clipboard|views?|panels?|screens?|charts?|sidebar|toolbar|ui|page|console|logs?|queue|(?:old"
    r"|legacy|previous) \w+)\b|\b(?:when(?:ever)?|if|once|unless|after|that|which|older|on"
    r"|without (?:an?|any|their|its))\b(?!.*\b(?:exit|clos|quit|restart|relaunch|reload|shut|launch"
    r"|start|session|sav|writ|persist|stor|releas|finish|done|end|load|unit))"
)
# "But only the selections are saved" and "but saves only the selections".
ONLY_THESE = re.compile(
    r"\bonly (?P<these>(?:(?!(?:to|in|into|on|for|when|if|once|after)\b)\w+ ){1,4}?)(?:is|are"
    r"|gets?) (?:saved|persisted|stored|written|kept)\b|\bonly (?P<going>(?:(?!(?:to|in|into|on|for"
    r"|when|if|once|after)\b)\w+ ){1,4}?)(?:goes|going|go|gets?|getting|makes?|making"
    r"|reach\w*) (?:it )?(?:to|into|the)\b|\b(?:persist|sav|stor"
    r"|writ)\w* only (?P<those>(?:(?!(?:to|in|into|on|for|when|if|once|after|as)"
    r"\b)\w+ ?){1,4})"
    r"|\bonly (?:persists?|saves?|stores?|writes?) (?P<them>(?:(?!(?:to|in|into|on"
    r"|for)\b)\w+ ?){1,4})"
)
THE_SAVED = re.compile(r"\b(?:(?:just|newly|freshly) )?(?:saved|persisted|stored|written)\b")
# "Keep it in memory and leave the chart to Unit 3" goes on to something else.
NEXT_CUT = re.compile(rf"\band (?={HANDLES.pattern})")
QUOTED = re.compile(r"\"[^\"]{1,400}\"|(?<!\w)'[^']{1,400}'(?!\w)")


def _scope_cuts(
    text: str,
    lines: list[str],
    rows: list[Row],
    approvals: list[Id],
    refusals: list[tuple[Id, str]],
    known: list[Id],
    issue: Issue | None,
) -> list[str]:
    """Every Known limit or deferral that no approval or Combine unit covers."""
    units, _, unit_at = _units(lines)
    # A coverage row speaks for the unit it names.
    for row in rows:
        if unit_number := re.search(r"\d{1,6}", row.unit):
            unit_at[row.line] = int(unit_number[0])
    bodies: dict[int, list[str]] = {}
    for position, line in enumerate(lines, start=1):
        if position in unit_at:
            bodies.setdefault(unit_at[position], []).append(line)
    ancestors = _ancestors({n: _waits_for(bodies.get(n, []), n) & units.keys() for n in units})
    findings = [
        f"unit {number} ({title}) combines earlier units, so name them under `Depends on:`"
        for number, title in units.items()
        if len(units) > 1
        and re.match(r"combine(?:\s+(?:integration|unit|wave)\b|\W*$)", title, re.IGNORECASE)
        and not ancestors.get(number, set()) & (units.keys() - {number})
    ]
    work = {number: list(_work(body, units[number], number)) for number, body in bodies.items()
            if number in units}
    # Units that wait for each other can never start, nor can one that waits for them.
    stuck = {number for number, earlier in ancestors.items() if number in earlier}
    order = {n: earlier for n, earlier in ancestors.items() if not stuck & (earlier | {n})}
    above = _headings_above(text)
    said = _without_copies(text, rows, issue)
    cuts = _cuts(said)
    plain: dict[tuple[int, str, str], list[PlainCut]] = {}
    for cut in _plain_cuts(said, {sentence for _line, sentence, _kind in cuts}):
        if not _is_finished(cut, unit_at.get(cut.line), units, work, order):
            plain.setdefault((cut.line, cut.sentence, "file custody deferral"), []).append(cut)
    for number, sentence, mark in dict.fromkeys([*cuts, *plain]):
        if not CUT_MARK.search(sentence) and mark == "file custody deferral":
            inside = unit_at.get(number)
            handed, problem = _combine_unit(sentence, inside, units, ancestors)
            if handed and not problem:
                lost = plain.get((number, sentence, mark))
                left = lost or _left_out(number, sentence)
                theirs = {handed: work.get(handed, [])}
                if not all(_is_finished(cut, inside, units, theirs, order) for cut in left):
                    problem = _broken_promise(
                        sentence,
                        _goes_on(said, number, sentence),
                        handed,
                        units,
                        bodies.get(handed, []),
                        left,
                        inside,
                        works=bool(lost and theirs[handed]),
                    )
            if handed and not problem:
                continue
        else:
            problem = ""
        ids: list[Id] = []
        # A cut that names no requirement belongs to the one in the heading above it.
        for named in _named(sentence) or _named(above[number - 1]):
            item = _home(named, issue)
            meant = _meant(item, known)
            # An ID that could be two requirements stays as written, which nothing approves.
            ids.append(meant[0] if len(meant) == 1 else item)
        open_ids = [item for item in ids if item not in approvals]
        if ids and not open_ids:
            continue
        reasons = [why for item, why in refusals if item in open_ids]
        reason = problem or "; ".join(dict.fromkeys(reasons)) or (
            f"no approval covers {', '.join(map(str, dict.fromkeys(open_ids)))}"
            if ids
            else "it names no requirement ID, so no approval can cover it"
        )
        findings.append(
            f"line {number}: unapproved scope cut ({mark}): {_excerpt(sentence, 160)!r}: {reason}. "
            "Build it, order the shared file with `Depends on:` or a final Combine unit, or cite "
            "`Operator-approved deferrals: R2 (operator ruling YYYY-MM-DD)`"
        )
    return findings


def _without_copies(text: str, rows: list[Row], issue: Issue | None) -> str:
    """The text without the coverage cells that only repeat a criterion of the issue. The same
    words anywhere else, such as in a step of a unit, are the plan's own."""
    criteria = {_comparable(said) for said in (issue.criteria.values() if issue else ())}
    lines = text.splitlines()
    for row in rows if criteria else ():
        cells = re.split(r"(?<!\\)\|", lines[row.line - 1])
        for index, cell in enumerate(cells):
            said = re.sub(r"^AC[ -]?\d{1,6}\b[\s:.)\u2014\u2013-]*", "", _plain(cell))
            if _comparable(said) in criteria:
                cells[index] = " "
        lines[row.line - 1] = "|".join(cells)
    return "\n".join(lines)


def _statements(text: str, *, quotes: bool = False) -> list[tuple[int, str]]:
    """Each heading, list item, table row and paragraph on one line, with its line number.
    With ``quotes``, code marks and quotation marks stay, as plain double quotes."""
    found: list[tuple[int, str]] = []
    parts: list[str] = []
    start = 0
    for number, line in enumerate([*text.splitlines(), ""], start=1):
        line = re.sub(r"<!--|-->", " ", re.sub(r"^\s*(?:>\s?)+", "", line))
        ends = not line.strip() or BLOCK_START.match(line) or DECLARED.match(line)
        # A line of prose right below "Operator-approved deferrals: _none_" is its own.
        beside = parts and DECLARED.match(parts[0]) and not (
            WRAPS.search(parts[-1][-400:]) or re.match(r"\s*[a-z(]|\s{2,}\S", line)
        )
        if parts and (ends or beside or _title(parts[-1])):
            joined = " ".join(parts)
            shown = _plain(joined.replace("`", '"')) if quotes else _plain(joined).replace('"', "")
            found.append((start, shown))
            parts = []
        if line.strip():
            start = start if parts else number
            parts.append(line)
    return found


def _cuts(text: str) -> list[tuple[int, str, str]]:
    """Each declared cut as ``(line, sentence, kind)``."""
    cuts: list[tuple[int, str, str]] = []
    statements = _statements(text)
    for index, (number, statement) in enumerate(statements):
        sentences = re.split(r"(?<=[.!?;])\s+", statement)
        label = sentences[-1]
        opened = CUT_OPEN.search(label)
        kind = _cut_kind(label) if opened else ""
        # "A web page. Deferred to a later release." speaks for the sentence before it.
        first = all(re.fullmatch(r"[\s#>+-]*\d{1,9}\.", before) for before in sentences[:-1])
        alone = bool(opened) and first and not label[: opened.start()].strip(" #>+-")
        if opened and kind and (alone or opened["end"] not in (None, ".")):
            sentences.pop()
            under = _under(statements, index)
            cuts.extend(
                (line, f"{label.lstrip('# ')} {BULLET.sub('', item, count=1)}", kind)
                for line, item in under
                if not _cuts_nothing(item)
            )
            if not under and (not alone or opened["about"]):
                cuts.append((number, label, kind))
        for sentence in sentences:
            kind = _cut_kind(sentence)
            if kind:
                cuts.append((number, sentence, kind))
    return list(dict.fromkeys(cuts))


def _under(statements: list[tuple[int, str]], index: int) -> list[tuple[int, str]]:
    """What a label speaks for: the rest of its section when it is a heading, otherwise the
    list or the one paragraph that follows."""
    label = _title(statements[index][1])
    found: list[tuple[int, str]] = []
    for line, item in statements[index + 1 :]:
        heading = _title(item)
        if heading and (not label or heading[0] <= label[0]):
            break
        if heading:
            continue
        if not label and found and not BULLET.match(item):
            break
        found.append((line, item))
        if not label and not BULLET.match(item):
            break
    return found


def _cuts_nothing(item: str) -> bool:
    """Whether text under a cut label only says that there is no cut or bans it."""

    def harmless(sentence: str) -> bool:
        said = sentence.strip(" _.!;")
        return (
            said.casefold() in NOTHING
            or bool(CUT_NOTHING.fullmatch(said))
            or (bool(CUT_MARK.search(said)) and not _cut_kind(sentence))
        )

    item = BULLET.sub("", item, count=1)
    return all(harmless(sentence) for sentence in re.split(r"(?<=[.!?;])\s+", item))


def _cut_kind(sentence: str) -> str:
    """What the sentence cuts, or an empty string when it cuts nothing or bans the cut."""
    for mark in CUT_MARK.finditer(sentence):
        label = CUT_LABEL.match(sentence, mark.end())
        if label and label[1] and label[1].strip(" _.").casefold() in NOTHING:
            continue
        before = _clause_before(sentence, mark.start())
        if label:
            before = re.split(r",|\band\b", before)[-1]
        elif BAN_AFTER.match(sentence, mark.end()) or re.search(r"\bunapproved\s+$", before):
            continue
        if not BAN_BEFORE.search(before):
            return "Known limit" if re.search(_LIMIT, mark[0], re.IGNORECASE) else (
                "file custody deferral"
            )
    reason = CUSTODY_REASON.search(sentence)
    later = LATER_WORK.search(sentence)
    if not reason and not later:
        return ""
    for verb in CUT_VERB.finditer(sentence):
        before = _clause_before(sentence, verb.start())
        negated = re.search(
            r"\b(?:never|not|cannot|\w+n't|avoid|without|rather\s+than|instead\s+of)\s+"
            r"(?:\w+ly\s+)?(?:be\s+)?$"
            r"|\b(?:no|nothing|none)\b[^,]*\b(?:is|are|be|was|were|gets?)\s+$",
            before,
            re.IGNORECASE,
        )
        # "The next release finishes the proposals that were deferred" defers nothing to it.
        near = later and len(sentence[later.end() : verb.start()].split()) <= 6
        if not reason and not near:
            continue
        condemned = any(said and BAN_AFTER.match(sentence, said.end()) for said in (reason, later))
        if not (negated or condemned or BAN_BEFORE.search(before)):
            return "file custody deferral" if reason else "deferral to later work"
    return ""


def _spelled(text: str) -> str:
    """The text in one plain spelling: lower case, without quotation marks, with one space
    for each run of blanks and for a hyphen or `_` inside a word."""
    text = re.sub(r"(?<![^\W_])'|_|(?<=[^\W\d])-(?=[^\W\d])", " ", text.lower().replace('"', ""))
    return " ".join(text.split())


def _without_mentions(sentence: str) -> str:
    """The sentence without the phrases it only quotes: 'the check accepts "..."'. In a list
    of quoted phrases, the word in front of the first one speaks for them all."""
    kept: list[str] = []
    end = 0
    listed = False
    for quoted in QUOTED.finditer(sentence):
        between = sentence[end : quoted.start()]
        listed = (listed and bool(re.fullmatch(r"[\s,]*(?:or|and)?\s*", between))) or bool(
            MENTION.search(sentence, max(end, quoted.start() - 40), quoted.start())
        )
        kept += [between, " it " if listed and " " in quoted[0] else quoted[0]]
        end = quoted.end()
    return "".join([*kept, sentence[end:]])


_Name = tuple[str, ...]
_WHOLE = ""  # in front of a name that means nothing else than all its words


def _stem(word: str) -> str:
    """The word without the endings that tell "selection", "selections" and "selected"
    apart."""
    word = re.sub(r"'s?$", "", word)
    word = re.sub(r"(?<=[sxz])es$|(?<=[cs]h)es$|(?<![is])s$", "", re.sub(r"ies$", "y", word))
    return re.sub(r"(?<=\w\w)(?:ence|ent|ing|ion|ed|e)$", "", word)


def _names(words: list[str], *, after_verb: bool = False) -> list[_Name]:
    """The things that the words name first, each as the stems of its words with the
    main one last: "the chart filter and the selections to disk" names two. After a
    verb, a preposition in front of any name means that the verb has no object."""
    names: list[list[str]] = [[]]
    for word in words:
        described = bool(names[-1] and PARTICIPLE.fullmatch(names[-1][-1]))
        if word in {",", "&", "and", "or", "plus"}:
            names += [[]] if names[-1] else []
        elif word == "of" and names[-1] and all(map(WEAK_NOUN.fullmatch, names[-1])):
            names[-1] = []  # "the list of drafts" is the drafts
        elif ARTICLE.fullmatch(word):
            if names[-1] and not described:
                # "Save the filter and draw the chart": "draw" was a verb.
                names = names[:-1] or names
                break
        elif MECHANISM.fullmatch(word) or re.search(r"\d|/|\.\w", word):
            if described and word.isalpha() and not GENERAL_NOUN.fullmatch(word):
                names[-1].append(word)  # "the selected file" is a file
        elif ENDS_NAME.fullmatch(word) or ADVERB.fullmatch(word) or HANDLES.fullmatch(word):
            if any(names) or (
                after_verb and word not in {"of", "for"} and not ADVERB.fullmatch(word)
            ):
                break
        else:
            names[-1].append(word)
    things = [name for name in names if name]
    for name in things:
        while len(name) > 1 and PARTICIPLE.fullmatch(name[-1]):
            name.pop()  # "the screenshot selected here" is a screenshot
    # "The selected and cropped screenshot" names one thing.
    named = [name for name in things if not PARTICIPLE.fullmatch(name[-1])]
    return [
        tuple(
            _stem(word)
            for before, word in zip(["", *name], name, strict=False)
            if not WEAK_NOUN.fullmatch(word)
            or (PARTICIPLE.fullmatch(before) and not GENERAL_NOUN.fullmatch(word))
        )
        or tuple(map(_stem, name))
        for name in named or things
    ]


def _about(clause: str) -> list[_Name]:
    """What a clause is about: the object of its last verb that has one, or its subject."""
    words = NAME_TOKEN.findall(CONJUNCTIONS.sub("", clause))[-_REACH:]
    for index in range(len(words) - 1, -1, -1):
        if HANDLES.fullmatch(words[index]) and not _is_noun(words[:index]):
            names = _names(words[index + 1 :], after_verb=True)
            if names:
                return names
    return _names(words)


def _is_noun(before: list[str]) -> bool:
    """Whether the word after these is a noun, as "save" is in "the save file"."""
    last = before[-1] if before else ""
    return bool(
        ARTICLE.fullmatch(last) or MECHANISM.fullmatch(last) or last.endswith("'s")
    )


def _missing(text: str, less: re.Match[str], held: re.Match[str]) -> tuple[str, list[_Name]]:
    """The clause that says that less is delivered, and what it is about. "Selections:
    memory only" and "keep the filter, selections and zoom in memory" go on to the left. The
    name of a field, as in "Notes: memory only", is not what it is about."""
    lead = max(0, less.start() - _REACH)
    behind = CLAUSE_PART.search(text, less.end(), less.end() + _REACH)
    stop = behind.start() if behind else less.end() + _REACH
    second = NEXT_CUT.search(text, less.end(), stop)
    ends_cut = second.start() if second else stop
    clause, names = "", list[_Name]()
    for mark in reversed([None, *CLAUSE_PART.finditer(text, lead, less.start())]):
        start = mark.end() if mark else lead
        if clause and start <= held.start() < less.start():
            break
        colon = text.find(":", start, less.start()) if clause else -1
        if colon >= 0 and FIELD_LABEL.search(text[max(0, colon - _FIELD_REACH) : colon]):
            break
        clause = text[start:stop]
        # "Keep it in memory and leave the chart to Unit 3" is about the first half.
        names = _about(clause[: ends_cut - start] if start < ends_cut else clause) or _about(clause)
        listed = mark is not None and mark[0] == "," and not any(
            ENDS_NAME.fullmatch(word) or HANDLES.fullmatch(word)
            for word in NAME_TOKEN.findall(text[start : less.start()])
        )
        if (names and not listed) or (mark and mark[0] not in ",:(|"):
            break
    return clause, names


class PlainCut(NamedTuple):
    """A custody cut in plain words: the clause that says that less is delivered, what is
    missing, and whether that lacks "storing" or "wiring"."""

    line: int
    sentence: str
    clause: str
    missing: tuple[_Name, ...]
    kind: str


def _plain_cuts(text: str, found: set[str]) -> list[PlainCut]:
    """Each custody cut in plain words, in one sentence or in two that follow each other.
    ``found`` holds the sentences that `_cut_kind` already refuses."""
    cuts: list[PlainCut] = []
    statements = _statements(text, quotes=True)
    for index, (number, statement) in enumerate(statements):
        sentences = re.split(r"(?<=[.!?;])\s+", statement)
        # "- Selections: in memory only" and then "- Why: Unit 1 owns the file".
        following = statements[index + 1][1] if index + 1 < len(statements) else ""
        if GIVES_REASON.match(_spelled(following).lstrip("-+ ")):
            sentences.append(BULLET.sub("", following, count=1))
        before: tuple[str, str, bool, bool] | None = None
        for sentence in sentences:
            said = sentence.replace('"', "")
            words = _spelled(_without_mentions(sentence))
            less, held = bool(LESS_DELIVERED.search(words)), bool(HELD_ELSEWHERE.search(words))
            if said in found:
                before = None
                continue
            declared = list(_less_delivered(words)) if less and held else []
            whole = said
            if not declared and before and ((before[2] and held) or (before[3] and less)):
                opening = before[1].rstrip(".;! ")
                joint = "; "
                if GIVES_REASON.match(words):
                    joint = " because "
                elif GIVES_RESULT.match(words):
                    joint = " so "
                declared = list(_less_delivered(f"{opening}{joint}{words}", len(opening) + 1))
                whole = f"{before[0]} {said}"
            cuts += [PlainCut(number, whole, *cut) for cut in dict.fromkeys(declared)]
            before = None if declared else (said, words, less, held)
    return cuts


def _less_delivered(text: str, second: int = 0) -> Iterator[tuple[str, tuple[_Name, ...], str]]:
    """The clause, the missing things and the kind of each `PlainCut` in the text. With
    ``second``, where the second of two sentences starts, each half comes from its own."""
    holds = list(HELD_ELSEWHERE.finditer(text))
    starts = [held.start() for held in holds]
    ends = [held.end() for held in holds]
    # A report of the past names no requirement. Read once: a line can hold many pairs.
    may_report = bool(holds) and not _named(text.upper())
    for less in LESS_DELIVERED.finditer(text) if holds else ():
        after = bisect_left(starts, less.start())
        near = range(
            bisect_left(ends, less.start() - _REACH), bisect_right(starts, less.end() + _REACH)
        )
        # "Until Unit 3 owns the file, as Unit 1 owns it": the nearest owner may be no reason.
        for held in (holds[at] for at in sorted(near, key=lambda at: abs(2 * (at - after) + 1))):
            apart = max(less.start(), held.start()) - min(less.end(), held.end())
            if (
                0 <= apart <= _REACH
                and not (second and (less.start() < second) == (held.start() < second))
                and _is_reason(text, less, held)
                and not _is_harmless(text, less, held, may_report)
            ):
                clause, missing = _missing(text, less, held)
                kind = "wiring" if less.lastgroup == "wiring" else ""
                if less.lastgroup in ("memory", "plain") or TO_STORAGE.search(
                    re.sub(r"\bsav(?:e|es|ing)\b", "persist", clause)
                ):
                    kind = "storing"
                yield clause, tuple(missing), kind
                break


def _is_reason(text: str, less: re.Match[str], held: re.Match[str]) -> bool:
    """Whether the custody is why less is delivered. A `;` in the text also marks where one
    sentence ended and the next one began."""
    first, last = sorted((less, held), key=re.Match.start)
    gap = text[first.end() : last.start()]
    if NO_REASON.search(f"{gap} {held[0]}"):
        return False
    if held["itself"]:
        return True
    if first is less:
        reason = REASON.search(JOINT.split(gap)[-1])
        spent = REASON.search(gap) and re.search(r"\b(?:but|or|which)\b|;", gap)
    else:
        given = REASON_FIRST.search(text, max(0, held.start() - 160), held.start())
        reason = RESULT.search(gap) or (given and "," in gap and ";" not in gap)
        spent = given
    if reason:
        return True
    # Without a joining word the file has to be the one that the missing part needs, and
    # neither half may have a reason, or be a reason, of its own.
    fits = FITS.get(str(less.lastgroup))
    lead = max(0, held.start() - 400)
    start = max(lead, *(text.rfind(mark, lead, held.start()) + 1 for mark in ",;:(|"))
    if not fits or held["loose"] or spent or not fits.search(text, start, held.end()):
        return False
    # Nor may they be about different things: "Cache the schema only in memory. Unit 1 owns
    # the persistence file and saves the selections."
    clause, missing = _missing(text, less, held)
    owner = OWNER_DOES.match(text, held.end())
    theirs = _names(NAME_TOKEN.findall(owner["work"]), after_verb=True) if owner else []
    apart = missing and theirs and not any(_is_same(a, b) for a in missing for b in theirs)
    return not (apart or CACHES.search(clause))


def _is_same(one: _Name, other: _Name) -> bool:
    """Whether two names mean the same thing: "selections" and "chart selections" do,
    "chart selections" and "legend selections" or "selection count" do not."""
    if _WHOLE in one or _WHOLE in other:
        return {_WHOLE, *one} == {_WHOLE, *other}
    return one[-1] == other[-1] and (
        len(one) == 1 or len(other) == 1 or bool(set(one[:-1]) & set(other[:-1]))
    )


def _is_harmless(
    text: str, less: re.Match[str], held: re.Match[str], may_report: bool
) -> bool:
    """Whether the sentence bans, rejects or reports the cut, orders the units, or speaks of
    a test."""
    before = text[max(0, less.start() - 400) : less.start()]
    end = max(less.end(), held.end())
    between = text[min(less.end(), held.end()) : max(less.start(), held.start())]
    if AGAINST.search(before) or CONDEMNS.search(text[end : end + 160]):
        return True
    if less.lastgroup == "later" and ORDERED_LATER.search(text[less.end() : end + 160]):
        return True
    if less.end() <= held.start():
        # "Until Unit 3 saves them in a test fixture" does not put the cut in a test.
        between = re.split(
            r"\b(?:until|till|once|and (?:leave|hand|pass|defer|give|move|postpone))\b", between
        )[0]
    if IN_TESTS.search(between) or TESTS_DO.search(before[-80:]):
        return True
    if less[0].startswith("into") and LOADS.search(before[-80:]):
        return True
    if less.lastgroup in ("memory", "plain") and REBUILT.search(f"{before[-120:]}{less[0]}"):
        return True
    if not may_report:
        return False
    # A report is in the past tense in both halves.
    clause = re.split(r"[,;:(\u2014\u2013]", text[max(0, less.start() - 200) : less.end()])[-1]
    verb = max(NEAREST_VERB.finditer(clause), key=re.Match.start, default=None)
    if not verb or not verb["past"] or NOT_YET_PAST.search(clause[: verb.start()]):
        return False
    lead = text[max(0, held.start() - 80) : held.start()]
    return any(held[name] for name in ("past", "was", "had")) or bool(
        re.search(r"\b(?:was|were|had been) (?:\w+ly )?$", lead)
    )


def _clause_before(sentence: str, end: int) -> str:
    """The part of the clause that leads up to ``end``."""
    before = sentence[max(0, end - 400) : end]
    breaks = [match.end() for match in CLAUSE_BREAK.finditer(before)]
    if breaks:
        return before[breaks[-1] :]
    return before if end <= 400 else f"... {before}"


GIVEN_TO_UNIT = re.compile(
    r"\b(?:to|by|in|into|until|for)\s+(?:the\s+)?unit\s+(\d{1,9})\b", re.IGNORECASE
)
UNIT_HOLDS = re.compile(
    r"\bunit\s+(\d{1,9})\b\s*(?:\([^()]*\))?\s*(?:owns|holds|wires|adds|integrates|takes|writes"
    # "When Unit 1 finishes" gives it no work.
    r"|finishes(?!\s*(?:$|[,.;:)]|(?:as|because|since|so|and|but|while|given)\b)))\b",
    re.IGNORECASE,
)


def _combine_unit(
    sentence: str, inside: int | None, units: dict[int, str], ancestors: dict[int, set[int]]
) -> tuple[int, str]:
    """The Combine unit a sentence hands its work to, or 0, and what is wrong with it.

    ``inside`` is the unit whose text holds the sentence. The Combine unit has to wait for
    that unit too, whether or not the sentence repeats its number.
    """
    named: set[int] = set()
    for mention in UNIT_MENTION.finditer(sentence):
        named |= _dependency_ids(sentence[mention.end() : mention.end() + 400], set(units))
    handed = named & {
        int(number)
        for pattern in (GIVEN_TO_UNIT, UNIT_HOLDS)
        for number in pattern.findall(sentence)
        if number == str(int(number))
    }
    if len(handed) != 1:
        return 0, ""
    (target,) = handed
    if not re.search(r"\bcombine\b", units.get(target, ""), re.IGNORECASE):
        return target, f"unit {target} is not a Combine unit of this plan"
    earlier = ancestors.get(target, set()) & units.keys()
    sources = (named | ({inside} if inside else set())) - {target}
    if not sources:
        # Nothing says whose work this is, so it can be the work of any unit that does not
        # itself come after the Combine unit.
        sources = {n for n in units if n != target and target not in ancestors.get(n, set())}
    waiting = sources - earlier
    if any(n in ancestors.get(n, set()) for n in earlier | {target}):
        return target, f"unit {target} ({units[target]}) waits for units that wait for each other"
    if not earlier or waiting:
        missing = " and ".join(f"unit {number}" for number in sorted(waiting)) or "an earlier unit"
        return target, f"unit {target} ({units[target]}) does not depend on {missing}"
    return target, ""


class Action(NamedTuple):
    """One verb of a step with the words around it: ``near`` in front of it, ``lead`` in front of
    it in its own clause, and ``rest`` for what it is done to. ``place`` says where that goes:
    "storage", "shown" for a preview or a log, "other", or "" when nothing says it. ``lost`` is
    what the sentence throws away or keeps in memory, and ``only`` names what alone it saves."""

    near: str
    lead: str
    rest: str
    place: str
    saves: bool
    writes: bool
    lost: tuple[_Name, ...]
    only: tuple[_Name, ...]

    def leaves_out(self, name: _Name) -> bool:
        """Whether the sentence takes the thing back, or never meant it."""
        return any(_is_same(name, other) for other in self.lost) or bool(
            self.only and not any(_is_same(name, other) for other in self.only)
        )


class Work(NamedTuple):
    """One thing that a step of a unit does: what it saves or wires, and whether the step
    waits for something. ``chosen`` marks "the selected filter", named as a filter selection."""

    name: _Name
    storing: bool
    wiring: bool
    waits: bool
    chosen: bool = False


def _entries(lines: list[str]) -> list[tuple[str, str]]:
    """Each line of the unit's text with the lines that it wraps onto, after the name of the
    heading or field that keeps it from being a step, such as "Out of scope", "Tests" or
    "Notes". A step has an empty name. Headings, quotes and table rows are left out."""
    entries: list[tuple[str, str]] = []
    aside = name = ""
    level = 0  # of the heading that is no step, which its subheadings do not end
    joinable = False
    # The field that is no step: how deep it stands, and whether bullets beside it are its own.
    closed: tuple[int, bool] | None = None
    for line in lines:
        depth = len(line) - len(line.lstrip())
        if not line.strip():
            joinable = False
            continue
        if heading := _title(line):
            if not aside or heading[0] <= level:
                title = _spelled(heading[1]).strip("# .:")
                aside, level = (title, heading[0]) if ASIDE.fullmatch(title) else ("", 0)
            closed, joinable = None, False
            continue
        bullet, field = BULLET.match(line), STEP_FIELD.match(line)
        text = line[bullet.end() :] if bullet else line
        if text.lstrip().startswith((">", "|")):
            continue
        wraps = joinable and not BLOCK_START.match(line) and not field
        if aside:
            entries.append((aside, text))
            joinable = True
            continue
        if closed and (
            ((joinable or bullet) and not BLOCK_START.match(line) and not field)
            or depth > closed[0]
            or (bullet and closed[1])
        ):
            entries.append((name, text))
            joinable = True
            continue
        closed = None
        label = _spelled(_plain(field["name"])) if field else ""
        spelled = _spelled(_plain(text))
        # "If time permits:" leaves open the steps under it.
        if (field and ASIDE.fullmatch(label)) or _is_tentative(spelled):
            name = label if field and ASIDE.fullmatch(label) else spelled
            rest = field["rest"] if field else ""
            closed = (depth, not bullet and not rest.strip(" *_`"))
            entries.append((name, rest))
            joinable = True
        elif wraps and entries:
            entries[-1] = ("", f"{entries[-1][1]} {line.strip()}")
        else:
            entries.append(("", text))
            joinable = True
    return entries


def _said_in(entry: str) -> list[str]:
    """The sentences of an entry in their plain spelling."""
    kept = re.sub(r"~~.{1,1000}?~~", " ", entry)
    return [
        _spelled(_without_mentions(_plain(sentence.replace("`", '"'))))
        for sentence in re.split(r"(?<=[.!?;])\s+", kept)
    ]


def _listed_units(text: str) -> set[int]:
    """The units that the text names, with each range written out."""
    named: set[int] = set()
    for listed in UNIT_LIST.finditer(text):
        for first, last in re.findall(
            r"(\d+)(?:\s*(?:-|\u2013|to|through)\s*(?:units?\s*|u)?(\d+))?", listed[0].lower()
        ):
            named.update(range(int(first), min(int(last or first), int(first) + 200) + 1))
    return named


def _is_aside(line: str) -> bool:
    """Whether a heading or the lead-in of a list holds nothing that this unit waits for, as
    "Out of scope:" and "Notes:" do. "Dependencies" is no step, but it says what comes first."""
    field = STEP_FIELD.match(line)
    if heading := _title(line):
        name = _spelled(heading[1]).strip("# .:")
    else:
        name = _spelled(_plain(field["name"])) if field else ""
    if ASIDE.fullmatch(name):
        return not name.startswith("depend") or bool(NO_SCOPE.search(name))
    text = BULLET.sub("", line, count=1)
    return not heading and _is_tentative(_spelled(_plain(text)))


def _live(lines: list[str]) -> Iterator[str]:
    """The lines, with a blank for each one in a section or list that is an aside, by the same
    bounds as for the steps: a subheading does not end it, and a heading beside it does."""
    level = 0
    closed: tuple[int, bool] | None = None
    for line in lines:
        depth = len(line) - len(line.lstrip())
        aside = bool(line.strip()) and _is_aside(line)
        if heading := _title(line):
            if not level or heading[0] <= level:
                level = heading[0] if aside else 0
            closed = None
            yield line
            continue
        bullet = BULLET.match(line)
        if closed and line.strip() and not (depth > closed[0] or (bullet and closed[1])):
            closed = None
        held = bool(level or closed)
        if aside and not held:
            field = STEP_FIELD.match(line)
            closed = (depth, not bullet and not (field and field["rest"].strip(" *_`")))
        yield "" if held else line


def _dependency_entries(lines: list[str]) -> list[tuple[int, str]]:
    """What the unit's `Depends on:` fields say: the value, a wrapped line, and the bullets
    nested under it, each with how deep it stands. A bullet beside the field, or "none",
    ends it."""
    said: list[tuple[int, str]] = []

    def go_on(words: str) -> None:
        said[-1] = (said[-1][0], said[-1][1] + words)

    indent = -1
    reverse: int | None = None  # how deep a nested "Dependents:" stands
    bulleted = wants = joinable = choice = False
    for line in _live(lines):
        bullet = BULLET.match(line)
        depth = len(line) - len(line.lstrip())
        if bullet and indent >= 0 and (depth > indent or (wants and not bulleted)):
            joinable = reverse is None or depth <= reverse
            if joinable:
                entry = line[bullet.end() :]
                reverse = depth if entry.rstrip(" *_`").endswith(":") else None
                # "One of:" and "or" make the bullets one choice.
                if choice or OFFERS.match(entry) or OR_LAST.search(said[-1][1][-20:]):
                    go_on(f" or {entry}")
                elif _qualifies(entry):
                    go_on(f"; {entry}")  # "- Unit 2" and under it "- only if time permits"
                else:
                    said.append((depth, entry))
            continue
        field = STEP_FIELD.match(line)
        if field and PREREQUISITES.fullmatch(field["name"].strip()):
            note, value = field["note"] or "", field["rest"].strip(" *_`")
            if lead := re.match(r"\(([^()]*)\)\s*:\s*", value):  # "**Depends on** (optional): 2"
                note, value = lead[1], value[lead.end() :]
            indent, bulleted, reverse = len(field["indent"]), bool(field["bullet"]), None
            joinable = bool(value)
            wants = not value or value.endswith(":")
            choice = bool(CHOICE.search(value))
            # "Depends on (optional):" and "Depends on (one of):" require none of their units.
            if (
                re.match(r"\W*(?:none|nothing|no|not|nil|n/a)\b", value, re.IGNORECASE)
                or _is_optional(note)
                or CHOICE.search(f"{note} of")
                or (value.endswith(":") and _is_optional(value))
            ):
                indent = -1
            else:
                said.append((indent, value))
        elif not line.strip():
            joinable = False
        elif joinable and indent >= 0 and not (
            BLOCK_START.match(line) or field or LABEL_LINE.match(line)
        ):
            go_on(f" {line.strip()}")
        else:
            indent = -1
    return said


def _waits_for(lines: list[str], number: int) -> set[int]:
    """The units that the `Depends on:` field of unit ``number`` waits for. The lane check, the
    Combine check and the search for finished work all read it here."""
    lines = [_for_this_unit(line, number) for line in lines]
    entries = [
        (depth, _settled(_for_this_unit(entry, number)))
        for depth, entry in _dependency_entries(lines)
    ]
    kept, replaced = _whole_statements(entries)
    return {unit for entry in kept for unit in _awaited(entry)} - replaced


def _for_this_unit(text: str, number: int) -> str:
    """The text of a `Depends on:` field with what it says about the unit ``number`` itself, which
    holds the field, in plain words: "Unit 2 (not required by Unit 3)" is optional for Unit 3,
    and "not required by Unit 1" says nothing about it."""

    def this_unit(said: re.Match[str]) -> str:
        units = said["units"] or said["one"]
        if number not in _listed_units(units):
            return said[0]
        neither = "but not " if units.lower().startswith("neither") else ""
        return f"{neither}{said['to'] or ''}this unit"

    text = SHORT_NOT.sub(lambda said: f"{(said[1] or 'can').replace('ca', 'can')} not", text)
    text = NOT_OURS.sub(
        lambda said: " are optional " if PLURAL.search(said[0][-5:]) or "them" in said[0]
        else " optional ",
        CONSUMERS.sub(this_unit, text),
    )
    text = OPTIONAL_THERE.sub(" ", OTHERS_ONLY.sub(", optional ", text))
    text = REQUIRED_THERE.sub(" ", text)
    return re.sub(r"(?i)\b(?:required|needed|necessary) (?:by|for) this unit\b", "required", text)


def _is_optional(words: str) -> bool:
    """Whether words about a unit leave open that it comes first: "optional", "storage, not
    required", "is required only if time permits". A field, a lead-in, a remark in brackets and
    the clause around the unit are all read here. What follows another unit is about that one."""
    said = STILL_REQUIRED.sub(" ", _spelled(re.sub(r"[\0\1]", " optional ", words)))
    parts = re.split(r"[,;:()|/\[\]\u2014\u2013]| - ", CONTRAST.sub(",", said))
    heads = (UNIT_NAME.split(part, maxsplit=1) for part in parts)
    about = ", ".join(f"{head[0]}#" if len(head) > 1 else head[0] for head in heads)
    return any(sign.search(about) for sign in (OPTIONAL, CONDITION, LEFT_OPEN))


def _negated(said: re.Match[str]) -> str:
    """"Unit 2 is not required" is optional, and so are both units of "are not required"."""
    return " are optional" if PLURAL.search(_spelled(said[0])) else " optional"


def _remark(said: re.Match[str]) -> str:
    """What a remark in brackets says about the units before it: that one or all of them are
    optional, or one of a choice. Any other remark, such as "(see Unit 1)", says nothing."""
    words = said[0][1:-1]
    if _is_optional(words) or NO_ORDER.search(words):
        return _ALL_OPTIONAL if PLURAL.search(_spelled(words)) else _OPTIONAL
    last = max((unit.end() for unit in UNIT_NAME.finditer(words)), default=0)
    for part in REMARK_PART.finditer(words):
        # "(status, or contract)" is no choice between units.
        if (not part.start() or last > part.end()) and OFFERS.match(words, part.end()):
            return " or unit 0"
    if SWAPPED.search(words) or _replaced(words) is not None:
        return " or unit 0"
    return _REQUIRED if re.match(r"\W*(?:required|mandatory)\b", words, re.IGNORECASE) else " "


def _lead_in(said: re.Match[str]) -> str:
    """"Optional:" is a condition on the units behind it, and "Required:" ends one. "Unit 1,
    optional: the view" is about the unit in front."""
    ahead = said[0][0] != "," or re.match(
        r"\s*(?:units?\s*|u)?\d", said.string[said.end() : said.end() + 20], re.IGNORECASE
    )
    if ahead and _is_optional(said[1]):
        return "; if,"
    return ";" if re.match(r"\W*(?:required|mandatory)\b", said[1], re.IGNORECASE) else said[0]


def _qualifies(statement: str) -> bool:
    """Whether a statement such as "Only if time permits" or "It is optional" is about the units
    in front of it."""
    words = _spelled(statement)
    lead = QUALIFIES.match(words)
    # "Optional for this release", "Both are optional", "Storage, not required".
    status = re.search(
        r"(?:^|[,;])\W*(?:(?:but|and|though|it|they|this|that|these|those|both|all|each|is|are|also"
        r"|still|only|just|required|needed|an?|the) )*"
        rf"(?:(?:{_OPTIONAL_WORD}|{_ADVISED})(?=\W*(?:$|[,;])| (?:{_LINK}|here|if|when|unless|for"
        r"|in"
        rf"|until|as|because|since)\b)|{_NEGATED})(?!.*:.*\d)",
        words,
    )
    about_all = re.match(r"\W*(?:neither|none)\b", words) and _is_optional(statement)
    return bool(
        (lead and (lead["sure"] or _is_optional(statement)))
        or ((status or about_all) and not AWAITED.match(statement))
        or NO_ORDER.match(statement.strip())
    )


def _replaced(statement: str) -> tuple[set[int], set[int]] | None:
    """What a statement such as "If Unit 2 slips, use Unit 1 instead" puts in the place of a
    prerequisite: the units that it says are replaced, and the other ones it names. None when it
    replaces nothing, as "if Unit 2 slips, wait for it" does."""
    late = IF_LATE.search(statement)
    rest = f"{statement[: late.start()]}, {statement[late.end() :]}" if late else statement
    rest = FORBIDS.sub(" ", rest)
    others = UNIT_NAME.search(rest)
    if not (
        (others and REPLACES.search(rest))
        or (late and RELEASES.search(rest))
        or (late and others and not KEEPS_WAITING.search(rest))
    ):
        return None
    named = " ".join(
        [
            late[0] if late else "",
            *(said["it"] or said["was"] for said in REPLACED_UNIT.finditer(rest)),
        ]
    )
    replaced = set(_listed_units(named))
    return replaced, set(_listed_units(statement)) - replaced


def _whole_statements(entries: list[tuple[int, str]]) -> tuple[list[str], set[int]]:
    """The entries of a field, with how deep each one stands, after what is said of a whole
    statement, and the units that another one can replace. "Unit 2 or no dependency" and "Unit 2.
    Or Unit 1." require nothing, and "Unit 2. Only if time permits." is one statement. A nested
    bullet speaks of the entry above it as the next sentence does."""
    kept: list[str] = []
    replaced: set[int] = set()
    above: list[tuple[int, set[int]]] = []  # the last units named at each depth, outermost first
    for depth, entry in entries:
        while above and above[-1][0] > depth:
            above.pop()
        said = re.split(r"(;|[.](?=\s))", entry)
        before = 0  # the last statement that names a unit of its own
        for at in range(0, len(said), 2):
            allowed = FORBIDS.sub(" ", said[at])
            if REPLACES.search(said[at]) and not REPLACES.search(allowed):
                said[at] = allowed  # "never use Unit 1 instead"
            # "Unit 1 works instead" speaks of the unit in the statement before it as well.
            swapped = SWAPPED.search(said[at]) and len(UNIT_NAME.findall(said[at]))
            # "Unit 2 or Unit 1 instead" in the first one is a choice of its own.
            alone = at or (above and not ALTERNATIVE.search(said[at]))
            offer = _replaced(said[at])
            if not alone:
                # "Unit 2, but Unit 1 will do" leaves both open.
                swapped = swapped or (offer and not offer[0] and not IF_LATE.search(said[at]))
                offer = None
            if at and (OFFERS.match(said[at]) or (swapped == 1 and not offer)):
                said[before] = said[at] = " - "
            elif offer:
                those, others = offer
                replaced |= those or (above[-1][1] - others if above else set())
                said[at] = " - "
            elif at and _qualifies(said[at]):
                said[before] += ", if"
                said[at] = " "
            elif swapped or NO_ORDER.search(said[at]):
                said[at] = " - "
            if UNIT_NAME.search(said[at]):
                before = at
                if above and above[-1][0] == depth:
                    above.pop()
                above.append((depth, set(_listed_units(said[at]))))
        kept.append("".join(said))
    return kept, replaced


def _before_remark(entry: str) -> str:
    """The entry up to where a unit is only spoken of, as in "Unit 1, not Unit 2". "But only if
    time permits" and "except when it is late" still count for the units in front."""
    stop = NOT_AWAITED.search(entry)
    if not stop:
        return entry
    clause = re.split(r"[;.]|\d[a-z]?\b", entry[: stop.start()])[-1]
    clause += re.split(r"[;.]", entry[stop.start() :], maxsplit=1)[0]
    before = entry[: stop.start()]
    return f"{before.rstrip(' ,')}, if" if _is_optional(clause) else before


def _settled(entry: str) -> str:
    """An entry of `Depends on:` in plain text, with a mark for each remark that says whether a
    unit is optional."""
    entry = re.sub(r"\[([^\[\]]*)\]\([^()]*\)", r"\1", re.sub(r"[*`]|__", "", entry)).strip(" .")
    if re.fullmatch(r"\([^()]*\)", entry):
        entry = entry[1:-1]
    # "The status contract (U7)" waits for Unit 7, but "Unit 1 (Unit 2)" is a remark.
    entry = re.sub(
        rf"(?<=[a-z]) \(((?:units?\s*|u){_NUMBERS})\)", r", \1", entry, flags=re.IGNORECASE
    )
    # Whether a unit is optional is settled before any remark, label, choice or "not" goes.
    for _ in range(3):
        entry = REMARK.sub(_remark, entry)
    entry = re.sub(r" {2,}", " ", entry)
    return NEGATED.sub(_negated, NEITHER.sub(" - ", entry))


def _awaited(entry: str) -> set[int]:
    """The units that one entry of `Depends on:` waits for. "Unit 1 (see Unit 2)", "Unit 1, not
    Unit 2", "Unit 1; Unit 2 reads it too" and "Unit 1; Unit 2 (optional)" wait for one."""
    entry = LEAD_IN.sub(_lead_in, entry)
    joined = re.split(r"(;|[.](?=\s)|&|\+|\band\b(?!/or)|\bplus\b)", CHOICE.sub(" - ", entry))
    entry = "".join(" - " if ALTERNATIVE.search(part) else part for part in joined)
    # "Storage: Unit 1" says what the unit is awaited for.
    entry = ASIDE_CLAUSE.sub(
        lambda aside: _OPTIONAL if _is_optional(aside[0]) else " ", re.split(r"[(\[]", entry)[0]
    )
    entry = re.sub(
        r"^\s*(?!(?:units?|u|#)?\s*\d)[\w /-]{1,40}:\s", "", _before_remark(entry), flags=re.I
    )
    # "Unit 2, (optional)" and "Unit 2, which is optional" are about Unit 2.
    entry = re.sub(r",\s*([\0\1])(?=\s*(?:$|[,;.]))", r"\1", entry)
    named: set[int] = set()
    settled: set[int] = set()  # by the statements before this one
    group: set[int] = set()  # the units that one "Units" speaks of
    loose: set[int] = set()  # those of this statement that nothing is said of yet
    listing = True
    ends = previous = ""  # the marks that end a condition on the units behind it
    pieces = re.split(r"([,;+/&\0\1]|[.](?=\s)|\band\b|\bplus\b)", entry)
    marks = ["", *pieces[1::2], ""]
    names_unit = [bool(UNIT_NAME.search(part)) for part in pieces[::2]]
    leads = [False] * len(names_unit)  # whether a unit follows in the same statement
    for at in range(len(leads) - 2, -1, -1):
        leads[at] = marks[at + 1] not in (";", ".") and (names_unit[at + 1] or leads[at + 1])
    for at, (mark, part, after) in enumerate(zip(marks[:-1], pieces[::2], marks[1:], strict=True)):
        if mark in (";", "."):
            settled |= named
            named, loose = set(), set()
        if mark in ends:
            ends = ""
        goes_on, previous = mark == "," and bool(previous.strip()), part
        if ends:
            continue
        is_required = _REQUIRED in part
        part = part.replace(_REQUIRED, " ")
        unit = AWAITED.match(part)
        lead = part[: unit.end("units")] if unit else ""
        bare = not re.search(r"\bu(?:nits?\b|\d)", lead, re.IGNORECASE)
        if unit and bare and not listing:
            unit = None
        other = None if unit else re.search(r"\bu(?:nits?\s*|(?=\d))\d+", part, re.IGNORECASE)
        about = lead or part[: other.end() if other else None]
        marked = after in (_OPTIONAL, _ALL_OPTIONAL)
        if unit and (marked or _is_optional(unit["more"])):
            # "Unit 1 (optional)" says nothing about the next unit. "Units 1 and 2 if time
            # permits" and "Unit 1 and Unit 2 are optional" speak of both.
            if after == _ALL_OPTIONAL or (
                not marked
                and (
                    PLURAL.search(_spelled(unit["more"]))
                    # "Unit 1 and Unit 2 if time permits" can mean both. "Unit 1 and Unit 2 when
                    # Unit 2 is included" cannot.
                    or not (mark in ("", ",") or re.search(rf"{_OPTIONAL_WORD}|\d", unit["more"]))
                )
            ):
                named -= loose
                loose = set()
            if bare:
                named -= group
                group = set()
            ends = "" if marked else ",;."
        elif _is_optional(about) or (marked and part.strip()):
            alone = re.match(
                rf"\W*(?:an? |the )?(?:{_OPTIONAL_WORD}|{_ADVISED})\b", part, re.IGNORECASE
            )
            if alone and (unit or other):
                ends = ",;."  # "Optional Unit 1, Unit 2" leaves out one
                continue
            polish = alone and part[alone.end() :].strip()  # "Unit 1 and optional polish"
            if goes_on or not (mark in ("", ";", ".", ",") or leads[at] or polish):
                named = set()  # "Unit 1, if time permits"
                listing = False
            # "If available, Unit 2" and "if Unit 1 is late, Unit 2"
            ends = "" if alone and goes_on else ";."
        elif unit and not (bare and unit["more"].strip()):
            if SPOKEN_OF.match(unit["more"]):
                # "Unit 1 - Unit 2 reads the same file" is no range.
                named.update(map(int, re.findall(r"\d+", unit["units"])[:-1]))
                break
            listed = _listed_units(f"units {unit['units']}")
            group = group if bare else set()
            group |= listed
            named |= listed
            # "Unit 4 is required, Unit 1 and Unit 2 are optional" leaves out two.
            sure = is_required or re.search(r"\b(?:required|mandatory|needed)\b", unit["more"])
            if sure:
                loose = set()
            else:
                loose.update(listed)
        elif other:
            break
        elif part.strip():
            listing = False  # "2" after "Unit 1" is a unit, but not after other words
        elif marked:
            ends = ",;."  # "(optional) Unit 2"
    return settled | named


def _is_tentative(words: str) -> bool:
    """Whether a lead-in such as "If time permits:" leaves open what stands under it."""
    lead = CONDITION.match(words) or TENTATIVE.search(words)
    return bool(lead and (words.endswith(":") or (lead.start() == 0 and "," not in words)))


def _on_condition(words: str) -> list[tuple[int, int]]:
    """The stretches of a sentence that happen only on a condition, by where they start. An
    end never lies before the one of an earlier stretch."""
    spans: list[tuple[int, int]] = []
    for part in re.finditer(r"[^;]+", words):
        text, start = part[0], part.start()
        if TENTATIVE.search(text):
            spans.append(part.span())
            continue
        commas = [*(m.start() for m in re.finditer(",", text)), len(text)]
        tells = (step.start() for step in NEXT_STEP.finditer(text) if step["tells"])
        steps = sorted({0, *(m.start() for m in OWN_STEP.finditer(text)), *tells})
        for condition in CONDITION.finditer(text):
            at = condition.start() + len(condition[0]) - len(condition[0].lstrip(" ,:("))
            lead = text[max(0, at - 12) : at]
            comma = commas[bisect_left(commas, condition.end())]
            alone = not text[comma + 1 :].strip(" .!")
            joint = re.search(r"\b(?:and|but|or|then|so)\W*$|:\W*$", lead)
            own = steps[bisect_left(steps, at + 1) - 1]
            if at <= 12 and not re.search(r"\w", lead):
                spans.append((start, part.end()))  # "If the owner agrees, persist it"
            elif joint or re.search(r"[,(|\u2014\u2013]\W*$", lead):
                spans.append((start + at, part.end()))
                # "Persist it, if the owner agrees", but not "persist it, and if that fails, retry"
                hope = condition["hope"] and text[condition.end() :].strip(" .!)")
                if not hope and (not joint or (alone and not joint[0].startswith(("and", "then")))):
                    spans.append((start + own, start + at))
            else:
                spans.append((start + own, start + comma))
    spans.sort()
    ends = accumulate((end for _start, end in spans), max)
    return [(first, end) for (first, _end), end in zip(spans, ends, strict=True)]


def _is_open(lines: list[str], title: str) -> bool:
    """Whether the plan leaves the whole unit open, as in "Combine (if time permits)"."""
    shown = (_spelled(_plain(line)) for line in lines[1:])
    return bool(TENTATIVE.search(_spelled(title))) or any(
        WHOLE_UNIT.search(line) and TENTATIVE.search(line) for line in shown
    )


def _work(lines: list[str], title: str, number: int) -> Iterator[Work]:
    """What the unit's steps save or wire, unless the unit or the step is left open."""
    steps = [_said_in(entry) for name, entry in _entries(lines) if not name]
    if _is_open(lines, title):
        return
    said = [words for step in steps for words in step]
    lost = [tail for step in steps for tail in _taken_back(step)]
    for before, words, tail, behind in zip(["", *said], said, lost, [*said[1:], ""], strict=False):
        # "Persist it. Only if time permits."
        open_step = QUALIFIES.match(behind)
        if not (open_step and (open_step["sure"] or TENTATIVE.search(behind))):
            yield from _work_in(words, before, tail, number)


def _taken_back(said: list[str]) -> list[str]:
    """What the later sentences of a step take back from each one: "Save selections and drafts.
    Then delete the drafts." and "Save selections. Only for tests."."""
    tails: list[str] = []
    losses: deque[str] = deque(maxlen=8)
    behind = ""
    for words in reversed(said):
        limited = LIMITS.match(behind) or TEST_LIMIT.match(behind)
        tails.append("".join([f", {behind[:_REACH]}" if limited else "", *losses]))
        if LOSES.match(words) or ERASED.match(words):
            losses.appendleft(f", {words[:_REACH]}")
        behind = words
    return tails[::-1]


def _steps_in(words: str, main: str) -> list[int]:
    """Where each step of the sentence starts, a verb with an object of its own. Behind a ``main``
    verb such as "save", the verbs in "when the user adds or removes one" and in "before changing
    or sending it" are none."""
    starts = {0}
    last = 0
    for step in NEXT_STEP.finditer(words):
        is_or = re.match(r"\W*or\b", step[0])
        ending = "ing" if is_or and step[0].endswith("ing") else "s"
        since = max(last, step.start() - _REACH)
        inside = step[0].endswith(ending) and (
            (not main.endswith(ending) and SUBORDINATE.search(words, since, step.start()))
            or (is_or and ending == "s" and THE_USER.search(words, since, step.start()))
        )
        if not step["bans"] and not inside:
            last = step.start()
            starts.add(last)
    return sorted(starts)


def _until_next_step(words: str, start: int, stops: list[int]) -> str:
    """The words behind a verb up to the next step: "selections" in "selections and discard
    drafts". "Save and restore selections" has one object for both verbs."""
    end = start + _REACH
    for stop in stops[bisect_left(stops, start) :]:
        if stop >= end:
            break
        before = words[start:stop]
        if re.match(
            r" (?:(?:it|them|those|these|both|this|that|everything)\b|(?:the|its|their|an?) \w+)",
            before,
        ) or _names(NAME_TOKEN.findall(before), after_verb=True):
            return before
    return words[start:end]


def _objects(rest: str) -> list[_Name]:
    """The things that the words behind a verb name. In "selections and filter drafts", "filter"
    can be a verb, so the second name means the filter drafts and no other ones."""
    names = _names(NAME_TOKEN.findall(rest), after_verb=True)
    verbs = {_stem(said["verb"]) for said in VERB_OR_NOUN.finditer(rest)}
    first = 0 if JOINS.match(rest) else 1
    return [
        (_WHOLE, *name) if at >= first and len(name) > 1 and name[0] in verbs else name
        for at, name in enumerate(names)
    ]


def _place(rest: str) -> str:
    """The ``place`` of an `Action` with this ``rest``."""
    where = NOT_THERE.split(NOT_THE_PLACE.split(rest, maxsplit=1)[0], maxsplit=1)[0]
    where = FROM_THERE.sub(" ", where)
    left = SHOWN.sub(" ", where)
    if TO_STORAGE.search(left) or DURABLE.search(left):
        return "storage"
    return "shown" if SHOWN.search(where) else "other" if ELSEWHERE.search(where) else ""


def _level(words: str) -> str:
    """The sentence with a comma for each bracket and for the mark in "selections; only in tests",
    so that a limit reads the same in every spelling. Each word stays where it was."""
    words = NOT_ONLY.sub(" ", words)
    words = re.sub(r"[()\[\]]", ",", re.sub(r"\s[(\[]", f"{_NOTE},", words))
    return MARKS_LIMIT.sub(",", words)


class _Target:
    """Some things that one verb is done to, and where they go. ``place`` is None until the words
    name one. ``ended`` says that a phrase such as "for every chart" follows their names, and
    ``doubtful`` that they are one of a choice or only for tests."""

    def __init__(self, text: str, place: str | None, doubtful: bool = False) -> None:
        self.text, self.place, self.doubtful = text, place, doubtful
        self.ended = any(ENDS_NAME.fullmatch(w) for w in NAME_TOKEN.findall(text) if w != "of")
        self.waits = bool(NOT_THE_PLACE.search(text))

    def goes_to(self, place: str, *, either: bool, only: bool) -> None:
        """Another place. "To disk or the clipboard" may never reach the disk."""
        if self.place in (None, place) or only:
            self.place = place
        elif either:
            self.place = "shown"
        else:
            self.place = min(self.place, place, key=["storage", "shown", "other"].index)


def _with_piece(text: str, joint: str, piece: str) -> str:
    """The text with one more piece, and a space in front of an "and" that lost its own."""
    gap = " " if joint[:1].isalpha() and not text.endswith(" ") else ""
    return f"{text}{gap}{joint}{piece}"


def _targets(rest: str) -> tuple[list[tuple[str, str]], list[_Name]]:
    """The words behind a verb as the ``rest`` and ``place`` of one or more `Action`, and the
    names that they leave out. "Selections to the preview and drafts to disk" are two, each with
    its own place, and "selections and drafts to disk" are one. One of a choice is left away."""
    pieces = JOINS.split(COUNTED.sub(" ", rest))
    found = [_Target("", None)]
    left_out: list[_Name] = []
    is_or, marks = False, ""
    for mark, piece in zip(["", *pieces[1::2]], pieces[::2], strict=True):
        marks += mark
        is_or = is_or or mark.endswith("or")
        lead = LEADING.match(piece)
        bare = piece[lead.end() :] if lead else piece
        if not re.search(r"\w", bare):
            marks += piece
            continue
        joint, marks, last = marks, "", found[-1]
        if is_or and IF_IT_FAILS.match(bare):
            break  # "or, if that fails, retry"
        if is_or and CONDITION_FIRST.match(bare):
            continue  # "or, when the panel is open, in the preview"
        either, is_or = is_or, False
        if either and IF_IT_FAILS.search(bare) and _place(piece) != "shown":
            continue  # "or retry when it fails"
        if ban := BANNED.match(bare):
            names = _names(NAME_TOKEN.findall(bare[ban.end() :]), after_verb=True)
            left_out += names
            # "They save no ticks" saves nothing.
            last.doubtful |= not last.text or (
                not names and (either or bool(NOT_FOR_GOOD.match(bare, ban.end())))
            )
            continue
        if joint and TEST_LIMIT.match(piece):
            for target in found:
                target.doubtful = True
            continue
        plain = not STARTS_PLACE.match(bare) and not ONLY.search(piece)
        if joint.strip() == "or" and plain:
            places = chain(TO_STORAGE.finditer(last.text), DURABLE.finditer(last.text))
            where = max((place.end() for place in places), default=0)
            side = SIDE_PHRASE.search(last.text, where)
            if side and (where or not side["behind"]):
                continue
        names = _names(NAME_TOKEN.findall(bare), after_verb=True)
        if joint and not either and last.text:
            if behind := LEFT_BEHIND.search(bare):
                left_out += _names(NAME_TOKEN.findall(bare[: behind.start()]), after_verb=True)
                continue
            if there := ITS_PLACE.match(bare):
                last.place = _place(f"to {bare[there.end() :]}") or last.place
                continue
            if OWN_CLAUSE.match(bare) and _place(piece) != "shown":
                continue
        noun = PLACE_NOUN.match(bare)
        place = _place(piece)
        if noun and joint and place != "storage":
            place = "shown" if noun["shown"] else "storage"
        # "And the file is closed" says nothing about the place.
        says = bool(noun or STARTS_PLACE.match(bare) or (names and not last.waits))
        note = joint.startswith(_NOTE)
        only = bool(place and ONLY.search(piece))
        if not last.text and not note:
            found[-1] = _Target(joint + piece, place or last.place)
        elif last.place is not None and names and not (noun or note):
            last.doubtful |= either
            found.append(_Target(joint + piece, place or None, either))
        elif note or noun or not names:
            if place and (says or (last.place is None and not note and not last.waits)):
                last.goes_to(place, either=either, only=only)
            last.doubtful |= either and not last.ended and not place
            if not note:
                last.text = _with_piece(last.text, joint, piece)
        elif not last.ended and mark not in (",", "&", "+", "/", "and", "or", "plus") and not place:
            left_out += names  # "everything but drafts"
        else:
            last.doubtful |= either and (
                not last.ended or bool(place) or _Target(piece, None).ended
            )
            more = _Target(_with_piece(last.text, joint, piece), last.place, last.doubtful)
            more.waits |= last.waits
            if place and says:
                more.goes_to(place, either=either, only=only)
            found[-1] = more
    actions: list[tuple[str, str]] = []
    before = ""
    for target in found:
        before = target.place if target.place is not None else before
        if not target.doubtful:
            actions.append((target.text, before))
    return actions, left_out


def _thrown_away(words: str, starts: list[int]) -> tuple[dict[_Name, int], int]:
    """What the sentence deletes or passes over, each with the last place that says so, and the
    last place that says it of "them", or -1."""
    lost: dict[_Name, int] = {}
    all_gone = -1
    stops = [*starts, len(words)]
    for verb in LOSES.finditer(words):
        at = verb.end()
        behind = words[at : min(stops[bisect_left(stops, at)], at + _REACH)]
        if NOT_ERASED.search(behind):
            continue
        behind = THE_SAVED.sub(" ", ENDS_STEP.split(behind, maxsplit=1)[0])
        names = [
            name
            for piece in JOINS.split(behind)[::2]
            if not SPENT.search(piece)
            for name in _names(NAME_TOKEN.findall(piece), after_verb=True)
        ]
        pronoun = re.match(
            r"\W*(?:(?P<one>it|this|that)|them|those|these|both|all|everything)\b", behind
        )
        if not names and pronoun and pronoun["one"]:
            # "Take the lock, write them, and delete it" is about the lock.
            above = words[starts[max(0, bisect_right(starts, verb.start()) - 2)] : verb.start()]
            several = {_stem(word) for word in re.findall(r"\w+[^s\W]s\b", above)}
            names = [name for name in _about(above) if name[-1] not in several]
            if not names and re.search(r" (?:it|this|that)\b", above):
                all_gone = at  # "save it, then wipe it"
        elif not names and pronoun:
            all_gone = at
        lost.update(dict.fromkeys(names, at))
    for said in ERASED.finditer(words):
        if NOT_ERASED.search(words[said.end() : said.end() + _REACH].split(",")[0]):
            continue
        at, what = said.end(), said["what"]
        if re.fullmatch(r"(?:which|they|it|these|those|both|all) ", what):
            all_gone = at
        elif not SPENT.search(what):
            lost.update(dict.fromkeys(_names(NAME_TOKEN.findall(what)), at))
    return lost, all_gone


def _choices(words: str, starts: list[int]) -> dict[int, range]:
    """The steps that the sentence offers as a choice, as in "save them to disk or show them in the
    preview", by the number of each one."""
    ends = [*starts[1:], len(words)]
    found: dict[int, range] = {}
    first = joined = 0  # the choice that the last step belongs to starts and ends here
    for at in range(1, len(starts)):
        if SHARED_VERB.search(words, max(starts[at - 1], starts[at] - _REACH), starts[at]):
            continue
        if IS_OR.match(words, starts[at]) or OR_THEN.search(
            words, max(starts[at - 1], ends[at - 1] - _REACH), ends[at - 1]
        ):
            if joined != at - 1 or not joined:
                first = at - 1
                # "Save them, send them to the console, or show them" has three.
                while first > joined and re.match(
                    r"\W*,\W*(?!(?:and|then|but|also)\b)", words[starts[first] : starts[first] + 12]
                ):
                    first -= 1
            joined = at
            found[first] = range(first, at + 1)
    return {at: steps for steps in found.values() for at in steps}


def _is_as_good(one: Action, other: Action) -> bool:
    """Whether the other branch of a choice stores or wires the same things."""

    def stores(action: Action) -> bool:
        return action.place == "storage" or (action.saves and action.place != "shown")

    if stores(one) and not stores(other):
        return False
    names = _objects(other.rest)
    return (
        not names
        or bool(PRONOUN.match(one.rest))
        or all(any(_is_same(name, its) for its in names) for name in _objects(one.rest))
    )


def _actions(words: str, verbs: re.Pattern[str]) -> Iterator[Action]:
    """What a sentence does with one of the verbs. A ban, a question, a test, a wish, a condition
    and a later release do nothing, and neither does one branch of a choice unless each other one
    does the same. A unit's own steps and the promise "until Unit 3 saves them" are both read
    here."""
    if NO_SCOPE.search(words) or IN_TESTS_FIRST.match(words):
        return
    conditions = _on_condition(words)
    words = _level(words)
    first = verbs.search(words)
    if not first:
        return
    main = first[0]
    held: dict[_Name, None] = {}
    if _is_no_work(words):
        # "Save selections and leave drafts in memory" saves the selections.
        starts = _steps_in(words, main)
        steps = [words[start:end] for start, end in zip(starts, [*starts[1:], None], strict=True)]
        parts = [part for step in steps for part in OWN_SUBJECT.split(step)]
        idle = [part for part in parts if _is_no_work(part)]
        held = dict.fromkeys(name for part in idle for name in _about(part))
        # "Keep the state in memory" can be about the selections too.
        weak = any(WEAK_NOUN.fullmatch(word) for name in held for word in name)
        if len(parts) == len(idle) or not held or weak or conditions:
            return
        words = "".join(" " * len(part) if part in idle else part for part in parts)
    starts = _steps_in(words, main)
    lost, all_gone = _thrown_away(words, starts)
    only = dict.fromkeys(
        name
        for said in ONLY_THESE.finditer(words)
        for name in _names(NAME_TOKEN.findall(said[said.lastgroup or 0]))
    )
    if len(lost) + len(held) + len(only) > _MANY:
        return
    found: dict[int, list[Action]] = {}
    for verb in islice(verbs.finditer(words), _MANY * 10):
        near = words[max(0, verb.start() - _REACH) : verb.start()]
        lead = re.split(r"[,;:(|]|\b(?:but|so|then)\b", near)[-1]
        at = bisect_right(starts, verb.start()) - 1
        rest = ENDS_STEP.split(_until_next_step(words, verb.end(), starts), maxsplit=1)[0]
        nearest = bisect_left(conditions, (verb.start() + 1,)) - 1
        if (
            (nearest >= 0 and conditions[nearest][1] > verb.start())
            or all_gone > verb.start()
            or FOR_A_WHILE.search(words, verb.end(), verb.end() + _REACH)
            or _is_noun(lead.split())
            or NO_STEP.search(lead)
            or re.search(r"\b(?:later|eventually|some ?day|separately)\W*$", rest)
            or (verb[0].endswith("ing") and re.search(r"\b(?:is|are|remains?)\b", rest))
        ):
            continue
        saves, writes = (bool(re.match(stem, verb[0])) for stem in ("persist|sav", "stor|writ"))
        targets, left_out = _targets(rest)
        for text, place in targets:
            if NOT_DONE.search(text.split(",")[0]):
                continue
            gone = [name for name, last in lost.items() if last > verb.end() or PRONOUN.match(text)]
            without = (*gone, *left_out, *held)
            action = Action(near, lead, text, place, saves, writes, without, tuple(only))
            found.setdefault(at, []).append(action)
    ends = [*starts[1:], len(words)]
    choices = _choices(words, starts) if found else {}

    def branch(at: int) -> str:
        """One step of a choice, with "or, if that fails," in front of it."""
        opening = OR_THEN.search(words, max(0, starts[at] - _REACH), starts[at])
        begin = opening.start() if opening else starts[at]
        return words[begin : min(starts[at] + _REACH, ends[at])]

    for at, actions in found.items():
        others = [n for n in choices.get(at, ()) if n != at]
        if len(others) > _MANY:
            continue
        for action in actions:
            if all(
                any(_is_as_good(action, other) for other in found.get(n, ()))
                or _is_handler(branch(n), action)
                for n in others
            ):
                yield action


def _is_handler(step: str, action: Action) -> bool:
    """Whether "or show an error if the write fails" is what happens when the action fails."""
    failing = HANDLES_ERROR.search(step)
    if not failing or "unit" in failing[0]:
        return False
    if OR_IF_IT_FAILS.match(step):
        return True
    # In "or warn when it fails" and "or log it", "it" is the failure. In "or show it", it is not.
    step = step[: failing.start()] + re.sub(r"^[^,;]*", "", step[failing.end() :])
    step = re.sub(r"\b(?:log|report|record|retry|repeat) (?:it|that|this)\b", " ", step)
    return not (
        re.search(r"\b(?:it|them|those|these)\b", step)
        or any(_is_same(name, its) for name in _about(step) for its in _objects(action.rest))
    )


def _work_in(words: str, before: str, behind: str, number: int) -> Iterator[Work]:
    """What one sentence of unit ``number`` says that the unit does. Another unit's work is not
    that. ``before`` is the sentence in front of it, which "persist them" goes back to, and
    ``behind`` what `_taken_back` says of it."""
    waits = bool(ONCE_FREE.search(words))
    if behind and FINISHES.search(words):
        words = words.rstrip(" .;!") + behind
    for action in _actions(words, FINISHES):
        rest = action.rest
        doer = re.match(r"\W*(?:the )?(?:units? |u)(\d+)", action.lead)
        if doer and int(doer[1]) != number:
            continue
        names = _objects(rest)
        if not names and re.match(r" (?:it|them|those|these|both)\b", rest):
            above = CLAUSE_PART.split(before[:600])
            # "After Unit 1 lands, persist it" does not persist the landing.
            told = (
                part
                for part in (*reversed(CLAUSE_PART.split(action.near)), *above)
                if not ONCE_FREE.search(part)
            )
            names = next(filter(None, map(_about, told)), [])
        elif not names and not re.search(
            r"\bor\b|\b(?:after|before|while|when|once|on|upon)\b", action.lead
        ):
            names = _names(NAME_TOKEN.findall(re.split(r"\band\b", action.lead)[-1]))
        chosen = CHOSEN.match(rest) or CHOSEN_AFTER.match(rest)
        what = _names(chosen["what"].split()) if chosen else []
        storing = action.place == "storage" or (action.saves and action.place != "shown")
        wiring = not (action.saves or action.writes)
        if action.place == "shown" and not wiring:
            continue
        for name in dict.fromkeys(names):
            if not action.leaves_out(name):
                yield Work(name, storing, wiring, waits)
        if chosen and what:
            yield Work((*what[0], _stem(chosen["how"])), storing, wiring, waits, chosen=True)


def _does(work: Work, name: _Name, about: set[str]) -> bool:
    """Whether the work is on the thing with this name. "The selected filter" is the filter
    selection, and the plain "selection" of a unit ``about`` filters. It is no other one."""
    if not work.chosen:
        return _is_same(name, work.name)
    return name[-1] == work.name[-1] and work.name[-2] in (name[-2:-1] or about)


def _is_finished(
    cut: PlainCut,
    inside: int | None,
    units: dict[int, str],
    work: dict[int, list[Work]],
    ancestors: dict[int, set[int]],
) -> bool:
    """Whether the plan orders the work that the cut leaves out: a unit that waits for this one
    does it, or this unit does it once the unit it waits for is done. Everything the cut leaves
    out has to be named again. ``inside`` is None for a statement outside the units."""
    own = _own_units(cut, inside, units)
    later = {n for n in units if ancestors.get(n) and (not own or own & ancestors[n])}
    # "No persistence this release" leaves out what its unit is about.
    titles = _title_names(own, units)
    missing = cut.missing or titles
    about = {name[-1] for name in titles}
    done = [
        step
        for n in later | {n for n in own if ancestors.get(n)}
        for step in work.get(n, ())
        if (n not in own or step.waits) and (not cut.kind or getattr(step, cut.kind))
    ]
    return bool(missing) and all(any(_does(step, name, about) for step in done) for name in missing)


def _own_units(cut: PlainCut, inside: int | None, units: dict[int, str]) -> set[int]:
    return {inside} if inside else _listed_units(cut.clause) & units.keys()


def _title_names(numbers: set[int], units: dict[int, str]) -> tuple[_Name, ...]:
    """What the titles of the units name."""
    return tuple(
        name for n in numbers for name in _names(NAME_TOKEN.findall(_spelled(units[n])))
    )


def _goes_on(text: str, line: int, sentence: str) -> str:
    """What a statement says behind the ";" that ends one of its sentences."""
    if not sentence.endswith(";"):
        return ""
    for number, statement in _statements(text, quotes=True):
        said, found, behind = statement.replace('"', "").partition(sentence)
        if number == line and found:
            return re.split(r"(?<=[.!?])\s", behind.strip(), maxsplit=1)[0]
    return ""


def _left_out(line: int, sentence: str) -> list[PlainCut]:
    """What a cut in the words of `_cut_kind` leaves out, to compare it with a unit's work."""
    declared = list(_less_delivered(_spelled(_without_mentions(sentence))))
    return [PlainCut(line, sentence, *cut) for cut in dict.fromkeys(declared or [("", (), "")])]


def _broken_promise(
    sentence: str,
    behind: str,
    target: int,
    units: dict[int, str],
    lines: list[str],
    cuts: list[PlainCut],
    inside: int | None,
    *,
    works: bool,
) -> str:
    """Why the sentence does not hand the work over to a Combine unit whose steps do not name
    that work. "Until Unit 3 wires them" is a promise that a unit with no other work may keep.
    "Because Unit 3 owns the file" promises nothing. ``behind`` is what follows the sentence
    behind a ";", and ``works`` says that the unit has other work."""
    unit = f"unit {target} ({units[target]})"
    if works:
        return f"no step of {unit} finishes that work"
    left_out = [
        (name, cut.kind)
        for cut in cuts
        for name in cut.missing or _title_names(_own_units(cut, inside, units), units)
    ]
    missing = {name for name, _kind in left_out}
    words = _spelled(sentence)
    said = rf"\bunit {target}\b(?: \([^()]*\))? "
    whole = f"{words} {_spelled(behind)}"
    promised = [
        f" {WHY_CUT.sub(' because ', whole[action.end() : action.end() + _REACH * 16])}"
        for action in islice(
            re.finditer(
                rf"{said}(?:(?:owns|holds) [^.;:]{{0,80}}?\band )?"
                rf"(?=(?:{_ADVERBS}|will |then ){_DELIVERS})",
                whole,
            ),
            _FEW,
        )
    ]
    # "Because" stays where the custody was the reason.
    others = HELD_ELSEWHERE.sub(" ", WHY_CUT.sub(" because ", whole))
    vague = not all(cut.missing for cut in cuts)

    def is_handed_over(names: set[_Name], kinds: set[str]) -> bool:
        return any(_keeps(action, names, kinds, vague) for action in promised) or _hands_over(
            others, target, names, kinds, vague
        )

    # Everything the sentence leaves out has to go to the unit, as in `_is_finished`.
    if not (
        all(is_handed_over({name}, {kind}) for name, kind in left_out)
        if left_out
        else is_handed_over(set(), {cut.kind for cut in cuts})
    ):
        return f"no step of {unit} finishes that work, and owning the file promises none"
    if TENTATIVE.search(words) or re.search(rf"{said}(?:\w+ ){{0,3}}?{_HEDGED}", words):
        return f"the sentence leaves open whether {unit} does that work"
    if _is_open(lines, units[target]) or _rules_out(lines, missing, target):
        return f"{unit} rules that work out or leaves it open"
    return ""


def _is_that_work(what: str, missing: set[_Name]) -> bool:
    """Whether the words after "unit 3 wires" mean the missing work: "it", its name or nothing.
    In "all screenshots" and "the storage docs" another name says what the words are about."""
    clause = re.sub(r"\b(?:rest of|remaining|missing|outstanding) ", "", CLAUSE_PART.split(what)[0])
    names = _objects(clause)
    if any(_is_same(name, other) for name in names for other in missing):
        return True
    spoken = not clause.strip(" .") or SPOKEN_WORK.search(clause)
    is_pronoun = re.match(r"\W*(?:it|them)\b", clause)
    return bool(spoken and (is_pronoun or SPOKEN_NAMES.issuperset(names)))


def _is_no_work(words: str) -> bool:
    """Whether the words put nothing in place: they keep things in memory, or rule the work out.
    A unit's own steps and what a sentence promises for the unit are held to the same."""
    return bool(NO_SCOPE.search(words) or LESS_DELIVERED.search(REPLACED.sub(" ", words)))


def _told_of(words: str) -> str:
    """What the words behind "unit 3" say of it, without the reason for the cut and without what
    they say of the time until then: "as Unit 3 owns the file, and leaves drafts in memory" keeps
    the drafts. Empty when they go on for too long to be read."""
    told = re.sub(
        r" because (?=\W*(?:$|[,;.]|(?:and|but|while|though|although|yet)\b))",
        " ",
        words[: _REACH * 16],
    )
    told = MEANWHILE.sub(" ", RESULT.split(told, maxsplit=1)[0])
    if not re.match(r"(?:\W*\(.*?\))? (?:(?:will|to|can|should|must|then) )", told):
        # "Until Unit 3 saves them, and keep the filter in memory" turns to this unit.
        told = TURNS_HERE.split(told, maxsplit=1)[0]
    return told if len(told) < _REACH * 8 else ""


def _promised(words: str) -> str | None:
    """The words behind "unit 3" that belong to what is promised for it. None when they put it
    in a test, on a condition or after the release, or leave a part of it out."""
    found = PROMISE.match(words)
    said = found[0] if found else ""
    if BREAKS_PROMISE.search(said) or FOR_TESTS.search(said) or _on_condition(said):
        return None
    return said


def _keeps(behind: str, missing: set[_Name], kinds: set[str], vague: bool) -> bool:
    """Whether the words behind "unit 3" promise the missing work, as "saves it" does. They are
    held to the rules for that unit's own step, only "wires it" need not say where to. ``vague``
    says that the cut does not name what is missing, so that nothing may be left out."""
    if _promised(behind) is None:
        return False
    behind = _told_of(behind)
    before = BEFORE_VERB.match(behind)
    for action in _actions(behind[before.end() :] if before else behind, HANDED):
        left = {name for name in missing if not action.leaves_out(name)}
        stored = action.place in ("storage", "") or (action.saves and action.place == "other")
        done = {
            "storing": stored,
            "wiring": not action.saves or FITS["wiring"].search(action.rest),
        }
        if (
            (missing and not left)
            or (vague and (action.lost or action.only))
            or (action.place == "shown" and kinds != {"wiring"})
            or not all(done.get(kind, True) for kind in kinds)
        ):
            continue
        # "It" is the missing work only behind the first verb: "saves a screenshot and stores
        # it" goes on about the screenshot.
        names = _objects(action.rest)
        if not action.near:
            # "Saves and restores them" does both to them.
            what = AND_ANOTHER.sub("", action.rest)
            if _is_that_work(what, left) or _is_missing(names, what, left, kinds):
                return True
        elif names and _is_missing(names, "", left, kinds):
            return True
    return False


def _is_missing(names: list[_Name], what: str, missing: set[_Name], kinds: set[str]) -> bool:
    """Whether the names, or "the shared file" and "the registry entry", are the missing work."""
    if any(_is_same(name, other) for name in names for other in missing):
        return True
    return all(FITS["wiring"].search(" ".join(name)) for name in names) and any(
        (TO_STORAGE if kind == "storing" else FITS["wiring"]).search(what) for kind in kinds
    )


def _hands_over(
    words: str, target: int, missing: set[_Name], kinds: set[str], vague: bool
) -> bool:
    """Whether the sentence leaves the missing work to the unit: "deferred to unit 3", "until unit
    3 has saved it", "wired by unit 3". Another action or thing, as in "until unit 3 saves a
    screenshot" or "the changelog goes to unit 3", hands over nothing."""
    handed_to = re.finditer(rf"\b(to|by|in|into|until|for) (?:the )?unit {target}\b", words)
    for given in islice(handed_to, _FEW):
        behind = re.sub(r"^ \([^()]*\)", "", words[given.end() : given.end() + _REACH])
        rest = CLAUSE_PART.split(behind)[0].rstrip(" .")
        told = re.sub(r"^ \([^()]*\)", "", words[given.end() :])
        if rest and given[1] in ("until", "for"):
            if _keeps(told, missing, kinds, vague):
                return True
        elif not re.match(r" (?:owns|holds|has)\b", rest):
            lead = TRANSFER_PART.split(words[max(0, given.start() - _REACH) : given.start()])[-1]
            if given[1] == "by" and not re.search(
                rf"{HANDED.pattern}(?: (?:to|in|into|on) [\w ]{{1,60}})? $", lead
            ):
                continue
            # "Saved in memory by unit 3" and "to unit 3, in memory only" finish nothing. "Keep it
            # in memory and leave persistence to unit 3" has the cut in front of the handoff.
            *cut, handed = re.split(r"\band\b", lead)
            is_cut = any(
                less.lastgroup in ("memory", "plain") for less in LESS_DELIVERED.finditer(handed)
            )
            if is_cut and (cut or given[1] == "by"):
                continue
            # "To unit 3, which adds them to the preview" says what the unit does with them.
            goes_on = re.match(r"\W*(?:which|that|who|where it|to|so it can)\b(.*)", behind)
            later = goes_on[1] if goes_on else re.split(r"\band\b", behind)[0]
            later = _promised(re.sub(r"^\W*for\b", " to", later))
            if (
                later is None
                or _is_no_work(later)
                or LOSES.match(later)
                or ONLY_SHOWS.match(later)
                # "To unit 3, which leaves the drafts in memory" is the same as "until unit 3
                # wires them, and leaves the drafts in memory".
                or not _keeps(f" wires them{told}", missing, kinds, vague)
                or (
                    kinds != {"wiring"}
                    and "shown" in (_place(later), _place("" if is_cut else handed))
                )
            ):
                continue
            about = _about(GOES.sub("", lead))
            if SPOKEN_NAMES.issuperset(about) or _is_missing(about, lead, missing, kinds):
                return True
    return False


def _rules_out(lines: list[str], missing: set[_Name], number: int) -> bool:
    """Whether the unit's text excludes, bans or leaves open the work on one of the names."""

    # "Not saved until this unit runs" is what the unit changes.
    until_now = re.compile(rf"\b(?:until|before) (?:th(?:is|e) unit|unit {number}|now|then)\b")

    def speaks_of(words: str) -> bool:
        for part in CLAUSE_PART.split(words):
            names = _about(part)
            if any(_is_same(name, other) for name in names for other in missing):
                return True
            if not names and ONLY_STORAGE.fullmatch(part):
                return True
        return False

    for name, entry in _entries(lines):
        if name and NO_PROMISE.match(name):
            continue
        out = bool(name and EXCLUDES.match(name))
        for words in _said_in(entry):
            if until_now.search(words):
                continue
            if out or NO_SCOPE.search(words) or LESS_DELIVERED.search(REPLACED.sub(" ", words)):
                if speaks_of(words):
                    return True
                continue
            conditions = _on_condition(words)
            for verb in FINISHES.finditer(words):
                nearest = bisect_left(conditions, (verb.start() + 1,)) - 1
                lead = CLAUSE_PART.split(words[max(0, verb.start() - _REACH) : verb.start()])[-1]
                if (
                    nearest >= 0 and conditions[nearest][1] > verb.start()
                ) or RULED_OUT.search(lead):
                    if speaks_of(words[verb.start() : verb.end() + _REACH]):
                        return True
    return False


if __name__ == "__main__":
    sys.exit(main())
