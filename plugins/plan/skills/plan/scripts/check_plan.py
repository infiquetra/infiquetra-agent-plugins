#!/usr/bin/env python3
"""Check a saved plan for sections, origin coverage, file references, and placeholders.

Validation is read-only. Use --archive after merge to move a plan. It exits 0 when the plan is complete enough to hand
to a later session, and exits 1 with one finding per line otherwise.

``## Origin Coverage`` maps each upstream requirement and issue criterion to one
numbered unit and one proof type. A plan with no upstream source writes
``Origin: _standalone_`` instead. ``--issue`` also checks the table against the
issue's own acceptance checkboxes. A "Known limit" or file custody deferral
needs the requirement it cuts in ``Operator-approved deferrals:``. A plan under
``docs/plans/completed/`` keeps the format it was merged with.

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
from itertools import combinations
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
UNIT_FIELD = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?([\w -]+?)(?:\*\*)?:(?:\*\*)?\s*(.*)$")
WRITE_FIELDS = {"files", "files to change", "files to edit", "write targets", "write-targets",
                "writes", "write set"}
DEPENDENCY = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?(?:depends on|dependenc(?:y|ies))\b"
                        r"(?:\*\*)?\s*:?\s*(?:\*\*)?\s*(.*)$", re.IGNORECASE)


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
    fenced = False
    lines = text.splitlines()
    unit_numbers = {int(m[1]) for line in lines if (m := UNIT_HEADING.match(line))}
    for line in lines:
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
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
        dependency = DEPENDENCY.match(line)
        if dependency:
            dependencies[unit].update(_dependency_ids(dependency[1].strip("`"), unit_numbers))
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
    """The lines as a reader sees them. Fenced examples and comments become blank."""
    shown: list[str] = []
    fence = ""
    comment = False
    for line in text.splitlines():
        if fence:
            mark = line.strip()
            if len(mark) >= len(fence) and set(mark) == {fence[0]}:
                fence = ""
            shown.append("")
            continue
        kept, comment = _uncommented(line, comment)
        opened = FENCE_OPEN.match(kept)
        if opened:
            fence = opened[1]
        shown.append("" if opened else kept)
    return shown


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
        number = re.search(r"\d{1,6}", row.unit)
        if number:
            unit_at[row.line] = int(number[0])
    _writes, dependencies, _ = _unit_graph("\n".join(lines))
    ancestors = _ancestors(dependencies)
    findings = [
        f"unit {number} ({title}) combines earlier units, so name them under `Depends on:`"
        for number, title in units.items()
        if len(units) > 1
        and re.match(r"combine(?:\s+(?:integration|unit|wave)\b|\W*$)", title, re.IGNORECASE)
        and not ancestors.get(number, set()) & (units.keys() - {number})
    ]
    about_cuts = (CUT_MARK, CUSTODY_REASON, LATER_WORK)
    quoted = [
        criterion
        for criterion in (issue.criteria.values() if issue else ())
        if any(pattern.search(criterion) for pattern in about_cuts)
    ]
    for number, sentence, mark in _cuts(text, quoted):
        if not CUT_MARK.search(sentence) and mark == "file custody deferral":
            handed, problem = _combine_unit(sentence, unit_at.get(number), units, ancestors)
            if handed and not problem:
                continue
        else:
            problem = ""
        ids: list[Id] = []
        for named in _named(sentence):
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


def _statements(text: str) -> list[tuple[int, str]]:
    """Each heading, list item, table row and paragraph on one line, with its line number."""
    found: list[tuple[int, str]] = []
    parts: list[str] = []
    start = 0
    for number, line in enumerate([*text.splitlines(), ""], start=1):
        line = re.sub(r"<!--|-->", " ", re.sub(r"^\s*(?:>\s?)+", "", line))
        if parts and (not line.strip() or BLOCK_START.match(line) or _title(parts[-1])):
            found.append((start, _plain(" ".join(parts)).replace('"', "")))
            parts = []
        if line.strip():
            start = start if parts else number
            parts.append(line)
    return found


def _cuts(text: str, quoted: list[str]) -> list[tuple[int, str, str]]:
    """Each declared cut as ``(line, sentence, kind)``. ``quoted`` holds the issue's own
    criteria, which a coverage row may repeat word for word."""
    cuts: list[tuple[int, str, str]] = []
    statements = _statements(text)
    for index, (number, statement) in enumerate(statements):
        for criterion in quoted:
            statement = statement.replace(criterion.replace('"', ""), " ")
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


def _clause_before(sentence: str, end: int) -> str:
    """The part of the clause that leads up to ``end``."""
    before = sentence[max(0, end - 400) : end]
    breaks = [match.end() for match in CLAUSE_BREAK.finditer(before)]
    if breaks:
        return before[breaks[-1] :]
    return before if end <= 400 else f"... {before}"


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
    handed = [
        number
        for number in named
        if re.search(
            rf"\b(?:to|by|in|into|until|for)\s+(?:the\s+)?unit\s+{number}\b"
            rf"|\bunit\s+{number}\b\s*(?:\([^()]*\))?\s*(?:owns|holds|wires|adds|finishes"
            rf"|integrates|takes|writes)\b",
            sentence,
            re.IGNORECASE,
        )
    ]
    if len(handed) != 1:
        return 0, ""
    target = handed[0]
    if not re.search(r"\bcombine\b", units.get(target, ""), re.IGNORECASE):
        return target, f"unit {target} is not a Combine unit of this plan"
    earlier = ancestors.get(target, set()) & units.keys()
    sources = (named | ({inside} if inside else set())) - {target}
    if not sources:
        # Nothing says whose work this is, so it can be the work of any unit that does not
        # itself come after the Combine unit.
        sources = {n for n in units if n != target and target not in ancestors.get(n, set())}
    waiting = sources - earlier
    if target in ancestors.get(target, set()) or not earlier or waiting:
        missing = " and ".join(f"unit {number}" for number in sorted(waiting)) or "an earlier unit"
        return target, f"unit {target} ({units[target]}) does not depend on {missing}"
    return target, ""


if __name__ == "__main__":
    sys.exit(main())
