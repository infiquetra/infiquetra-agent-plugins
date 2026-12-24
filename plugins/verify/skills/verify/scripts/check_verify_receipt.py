#!/usr/bin/env python3
"""Check an ``outcome-receipt.v1`` file against Git, a trusted inventory and the pinned issue.

The receipt is a claim. This script works out for itself what changed between the base and the
head, which rubrics, verify skills and gates that change touched, and which verify playbooks the
base commit holds for it. It then rejects a receipt that disagrees, leaves out a requirement,
or has a row that did not pass on real proof.

It cannot tell whether the cited proof is true. Someone still has to run the product.

Exit 0 accepts and exit 1 rejects. Either way it prints one JSON object with ``verdict``,
``errors``, ``rubricAudit``, ``nestedVerifySkillsFound`` and ``playbooks``. It writes nothing.
Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
from collections import deque
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

SCHEMA = "outcome-receipt.v1"
INVENTORY_SCHEMA = "expected-inventory.v1"
BUILDER, INDEPENDENT = "builder-pre-pr", "independent-verifier"
VERDICTS = ("PASS", "FAIL", "WATERED_DOWN", "NOT_RUN", "ENVIRONMENT_BLOCKED")
PROOF_TYPES = ("real-app", "ablation", "live-service", "unit")

# The shared classifier. The same patterns are in infiquetra-sdlc config/sdlc-schema.json at
# issue_fields.anti_dilution_rules.frozen_rubric_rule.judge_path_patterns: (pattern, exception).
JUDGE_PATH_PATTERNS: dict[str, tuple[str, str | None]] = {
    "verify_skill": (r"(?i:(?:^|/)\.(?:claude|agents)/skills/(?:.*/)?verify(?:/|$))", None),
    "rubric_directory": (r"(?i:(?:^|/)rubrics/)", None),
    "gate_file": (r"(?i:(?:qa_gate|eval_gate)[^/]*$)", None),
    "rubric_file": (r"(?i:rubric[^/]*$)", r"(?:^|/)tests/test_[^/]+\.py$"),
}
PLAYBOOK = re.compile(
    r"(?i)(?P<folder>(?:.*?/)?)\.(?P<home>claude|agents)/skills/(?:.*/)?verify/SKILL\.md"
)

# Different names for one vendor must not make a verifier look independent.
VENDOR_NAMES = {
    "claude": ("claude", "anthropic", "opus", "sonnet", "haiku", "fable"),
    "codex": ("codex", "openai", "gpt", "chatgpt"),
    "agy": ("agy", "antigravity", "gemini", "google"),
    "grok": ("grok", "xai"),
    "muse": ("muse", "meta"),
}

TEXT, FLAG, WHOLE, LIST, OBJECT = "text", "true or false", "a whole number", "a list", "an object"
RECEIPT_FIELDS = {
    "schema": TEXT, "receiptId": TEXT, "workspaceId": TEXT, "planId": TEXT, "planRevision": WHOLE,
    "repo": TEXT, "issueNumber": WHOLE, "storageKey": TEXT, "generatedAt": TEXT, "mode": TEXT,
    "verifier": OBJECT, "builderVendorFamilies": LIST, "revisions": OBJECT, "originDoc": OBJECT,
    "expectedInventorySource": TEXT, "expectedInventory": OBJECT, "nestedVerifySkillsFound": LIST,
    "fallbackProtocolExecuted": FLAG, "rubricAudit": OBJECT, "originRequirements": LIST,
    "acceptanceCriteria": LIST, "knownLimits": LIST, "summary": OBJECT,
}  # fmt: skip
VERIFIER_FIELDS = {
    "role": TEXT, "vendorFamily": TEXT, "model": TEXT, "host": TEXT, "guiCapable": FLAG,
}  # fmt: skip
ORIGIN_FIELDS = {"ref": TEXT, "revision": TEXT, "issueSnapshotSha256": TEXT}
AUDIT_FIELDS = {
    "baseCommit": TEXT, "judgeCommit": TEXT, "rubricFilesTouched": LIST,
    "existingRubricFilesModified": LIST, "rubricFilesModified": FLAG,
    "issueFilesExpectedSource": TEXT, "authorizedRubricFilesFromIssue": LIST,
    "unauthorizedRubricFiles": LIST,
}  # fmt: skip
INVENTORY_FIELDS = {
    "schema": TEXT, "workspaceId": TEXT, "planId": TEXT, "planRevision": WHOLE, "repo": TEXT,
    "issueNumber": WHOLE, "issueSnapshotSha256": TEXT, "preMergeBaseSha": TEXT,
}  # fmt: skip

LINK, SUBMODULE = "120000", "160000"
FULL_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
MAX_NAMES = 5000


class Problem(Exception):
    """Something that stops a whole part of the check."""


# -- Git, read only ------------------------------------------------------------------------------


class Change(NamedTuple):
    """One changed path. ``before`` and ``after`` are ``(mode, object ID)``, or None if absent."""

    path: str
    before: tuple[str, str] | None
    after: tuple[str, str] | None


class Git:
    def __init__(self, folder: Path):
        self.folder = folder
        # A variable or a replacement object must not swap in another repository or commit.
        kept = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("GIT_") or key.startswith("GIT_CONFIG")
        }
        self.env = {
            **kept,
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_GRAFT_FILE": os.devnull,
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "LC_ALL": "C",
        }

    def run(self, *args: str, stdin: bytes = b"") -> bytes:
        try:
            done = subprocess.run(
                ["git", "-C", str(self.folder), *args],
                input=stdin, env=self.env, capture_output=True, timeout=120, check=False,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired) as error:
            raise Problem(f"git {args[0]} could not run: {error}") from error
        if done.returncode:
            reason = done.stderr.decode(errors="replace").strip() or f"exit {done.returncode}"
            raise Problem(f"git {args[0]} failed in {self.folder}: {reason}")
        return done.stdout

    def commit(self, revision: str) -> str:
        found = self.run("rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}")
        return found.decode().strip()

    def fork_point(self, base: str, head: str) -> str:
        """Where the change left the base, as in ``git diff base...head``."""
        try:
            return self.run("merge-base", base, head).decode().split()[0]
        except (Problem, IndexError) as error:
            raise Problem(f"base {base} and head {head} share no history here") from error

    def changes(self, before: str, after: str) -> list[Change]:
        # diff-tree ignores the user's diff settings, and a rename shows as both of its paths.
        raw = self.run(
            "diff-tree", "-r", "-z", "--raw", "--no-renames", "--full-index",
            "--ignore-submodules=none", before, after,
        )  # fmt: skip
        fields = raw.split(b"\0")
        found = []
        for meta, path in zip(fields[::2], fields[1::2], strict=False):
            old_mode, new_mode, old, new, _status = meta.decode().lstrip(":").split()
            found.append(
                Change(
                    os.fsdecode(path),
                    None if old_mode == "000000" else (old_mode, old),
                    None if new_mode == "000000" else (new_mode, new),
                )
            )
        return found

    def tree(self, commit: str) -> Tree:
        files: dict[str, tuple[str, str]] = {}
        for record in self.run("ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0"):
            if record:
                meta, _, path = record.partition(b"\t")
                mode, _kind, name = meta.decode().split()
                files[os.fsdecode(path)] = (mode, name)
        targets = {
            path: os.fsdecode(self.blob(name)) for path, (mode, name) in files.items()
            if mode == LINK
        }  # fmt: skip
        return Tree(files, targets)

    def blob(self, name: str) -> bytes:
        return self.run("cat-file", "blob", name)


class Tree:
    """The files of one commit, and where its tracked links lead."""

    def __init__(self, files: dict[str, tuple[str, str]], targets: dict[str, str]):
        self.files, self.targets = files, targets
        self.links = {path: self.real_path(path) for path in targets}

    def real_path(self, path: str) -> str | None:
        """The path with every tracked link followed, or None if it leaves the repository."""
        todo, done, hops = deque(path.split("/")), [], 0
        while todo:
            part = todo.popleft()
            if part in ("", "."):
                continue
            if part == "..":
                if not done:
                    return None
                done.pop()
                continue
            done.append(part)
            target = self.targets.get("/".join(done))
            if target is not None:
                hops += 1
                if hops > 40 or target.startswith("/"):
                    return None
                done.pop()
                todo.extendleft(reversed(target.split("/")))
        return "/".join(done)

    def pairs(self) -> list[tuple[str, str]]:
        return [(link, target) for link, target in self.links.items() if target is not None]

    def under(self, folder: str) -> list[str]:
        """The part after ``folder`` of each file at it or in it."""
        if not folder:
            return [f"/{path}" for path in self.files]
        return [
            path[len(folder):] for path in self.files
            if path == folder or path.startswith(f"{folder}/")
        ]  # fmt: skip


def names_of(path: str, pairs: Iterable[tuple[str, str]]) -> set[str]:
    """Every name that opens ``path``, through any chain of links that uses each link once."""
    pairs = list(dict.fromkeys(pairs))
    found = {path}
    todo: list[tuple[str, frozenset[int]]] = [(path, frozenset())]
    while todo:
        name, used = todo.pop()
        for index, (link, target) in enumerate(pairs):
            if index in used:
                continue
            for here, there in ((link, target), (target, link)):
                inside = not here or name.casefold().startswith(f"{here}/".casefold())
                if name.casefold() == here.casefold():
                    other = there
                elif inside:
                    rest = name[len(here):] if here else f"/{name}"
                    other = f"{there}{rest}".lstrip("/")
                else:
                    continue
                if other not in found:
                    found.add(other)
                    todo.append((other, used | {index}))
        if len(found) > MAX_NAMES:
            raise Problem(f"too many tracked links lead to {path}; it cannot be classified")
    return found


# -- judge files ---------------------------------------------------------------------------------


def normal_path(path: str) -> str:
    """The path with forward slashes and without ``./``, ``//`` or ``..`` parts. A closing slash
    stays, because it marks a folder."""
    path = path.replace("\\", "/")
    if not path:
        return path
    normal = re.sub(r"^/+", "/", posixpath.normpath(path))
    return f"{normal}/" if path.endswith("/") and not normal.endswith("/") else normal


def is_judge_path(path: str) -> bool:
    """Whether a path by its own name is a verify skill, a rubric, a QA gate or an eval gate."""
    path = normal_path(path.strip())
    return any(
        re.search(pattern, path) and not (exception and re.search(exception, path))
        for pattern, exception in JUDGE_PATH_PATTERNS.values()
    )


class JudgeFiles(NamedTuple):
    touched: list[str]
    existing: list[str]
    authorized: list[str]
    unauthorized: list[str]


class Comparison:
    """What the change did to the files that grade it."""

    def __init__(self, git: Git, base: str, head: str):
        self.base, self.head = base, head
        fork = git.fork_point(base, head)
        self.changes = git.changes(fork, head)
        self.paths = [change.path for change in self.changes]
        self.at_base, self.after = git.tree(base), git.tree(head)
        self.before = self.at_base if fork == base else git.tree(fork)
        self.old_links = [*self.at_base.pairs(), *self.before.pairs()]
        self.all_links = [*self.old_links, *self.after.pairs()]

    def _is_judge(self, change: Change) -> bool:
        if any(is_judge_path(name) for name in names_of(change.path, self.all_links)):
            return True
        # A changed link or submodule can swap a judge file that it only leads to.
        for tree, side in ((self.before, change.before), (self.after, change.after)):
            if not side or side[0] not in (LINK, SUBMODULE):
                continue
            target = tree.links.get(change.path)
            inside = tree.under(target) if target is not None else []
            if not inside:  # its content is out of sight, so go by what the name could hold
                inside = ["/", "/verify/SKILL.md", "/skills/verify/SKILL.md"]
            pairs = tree.pairs()
            if any(
                is_judge_path(name)
                for rest in inside
                for name in names_of(change.path + rest, pairs)
            ):
                return True
        return False

    def _existed(self, change: Change) -> bool:
        return change.before is not None or change.path in self.at_base.files

    def _is_authorized(self, change: Change, listed: set[str]) -> bool:
        """Whether the issue names the file, or a link and its target of which it is one.

        A link that the change itself adds proves less. It can carry the issue's permission to a
        new file, and only from a name that is a judge file by itself. Otherwise a change could
        link a listed file to a rubric it was not allowed to edit.
        """
        if {normal_path(name) for name in names_of(change.path, self.old_links)} & listed:
            return True
        judges = {name for name in listed if is_judge_path(name)}
        names = {change.path}
        if not self._existed(change):
            names = names_of(change.path, self.all_links)
        names = {normal_path(name) for name in names}
        if names & judges:
            return True
        sides = [side[0] for side in (change.before, change.after) if side]
        return LINK in sides and any(
            judge.startswith(f"{name}/") for name in names if name for judge in judges
        )

    def judge_files(self, listed: set[str]) -> JudgeFiles:
        touched = [change for change in self.changes if self._is_judge(change)]
        allowed = {change.path for change in touched if self._is_authorized(change, listed)}
        return JudgeFiles(
            touched=sorted(change.path for change in touched),
            existing=sorted(change.path for change in touched if self._existed(change)),
            authorized=sorted(allowed),
            unauthorized=sorted({change.path for change in touched} - allowed),
        )

    def playbooks(self) -> tuple[dict[str, str], list[str]]:
        """Each verify playbook at the base that covers a changed path, as path to real file, and
        the verify links that cannot be read there. A copy that the change made never counts."""
        pairs = self.at_base.pairs()
        changed = {name for path in self.paths for name in names_of(path, pairs)}
        found: dict[str, str] = {}
        for real, (mode, _name) in self.at_base.files.items():
            if mode in (LINK, SUBMODULE):
                continue
            names = names_of(real, pairs) if pairs else {real}
            covering = []
            for name in names:
                match = PLAYBOOK.fullmatch(name)
                if match and any(path.startswith(match["folder"]) for path in changed):
                    second = match["home"].lower() != "claude"
                    covering.append((second, name != real, name))
            if covering:
                found[min(covering)[2]] = real
        lost = [
            link for link, target in self.at_base.links.items()
            if is_judge_path(link) and not (target is not None and self.at_base.under(target))
        ]  # fmt: skip
        return dict(sorted(found.items())), sorted(lost)


# -- the issue's Files expected to change --------------------------------------------------------

HEADING = re.compile(r" {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"\s*(?:[-*+]\s+)?(`{3,}(?!.*`)|~{3,})")
BULLET = re.compile(r"(\s*)(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?")
# A quoted name may hold spaces. A bare one ends at the first.
NAME = re.compile(
    r"""[*_]{0,2}(?:(?<!\w)(?P<quote>`+|"|')(?P<quoted>.+?)(?P=quote)"""
    r"""|(?P<bare>[^\s`"',;()*]*[/.][^\s`"',;()*]*))[*_]{0,2}"""
)
IS_PATH = re.compile(r"[/\\]|\.\w+$")
AND = re.compile(r"\s*(?:,\s*(?:and\s+)?|&|\+|and\s)\s*")
# A word that turns "this file will change" into something else. It withholds permission.
CONDITION = re.compile(
    r"(?i)\b(?:not|never|no|none|cannot|\w+n['\u2019]t|without|except|unless|unchanged|untouched"
    r"|unmodified|read[\s-]only|reference[\s-]only|leave|keep|avoid|exclud\w+|forbidden|prohibit\w*"
    r"|disallow\w*|banned|off[\s-]limits|out[\s-]of[\s-]scope|instead|rather)\b"
)
# "Files to change:" after a prohibition starts a list of its own.
INTRODUCES = re.compile(
    r"(?i)(?=.*\b(?:edit|chang|updat|modif|add|creat|delet|remov|allow|permit|authori[sz])\w*)"
    r"(?:.*:[*_\s]*|\*\*.*\*\*)"
)
# "Do not edit this file." speaks of the entry above it.
FILE_ABOVE = re.compile(
    r"(?i)\b(?:edit|chang|touch|modif|alter|updat)\w*\s+(?:it\b|th(?:is|at)\s+(?:file|rubric|gate)\b"
    r"|(?P<all>them\b|th(?:e|o)se\s+(?:files|rubrics|gates)\b))"
)


def visible_lines(text: str) -> list[str]:
    """Each line that Markdown shows as text. Comments and struck text go, and a line of a code
    block is blank, because a code block is an example and lists nothing."""
    lines: list[str] = []
    closing: re.Pattern[str] | None = None
    hidden = False
    for line in text.splitlines():
        if closing:
            if closing.search(line):
                closing = None
            lines.append("")
            continue
        shown = ""
        while line:
            mark = "-->" if hidden else "<!--"
            part, found, line = line.partition(mark)
            shown += "" if hidden else part
            hidden = hidden != bool(found)
        if fence := FENCE.match(shown):
            closing = re.compile(rf"^\s*{re.escape(fence[1][0])}{{{len(fence[1])},}}\s*$")
            shown = ""
        elif re.search(r"(?i)<pre\b", shown):
            closing = None if re.search(r"(?i)</pre", shown) else re.compile(r"(?i)</pre")
            shown = ""
        lines.append(re.sub(r"~~.*?~~|(?i:<(del|s|strike)>.*?</\1>)", "", shown))
    return lines


def list_entries(lines: list[str]) -> list[tuple[int, str]]:
    """Each heading, paragraph and list entry as ``(depth, text)``, with its wrapped lines and its
    own paragraphs joined to it. A heading is above every paragraph (-1), and a paragraph is above
    every list entry, whose depth is its indent."""
    entries: list[tuple[int, str]] = []
    after_blank = True
    for line in lines:
        if not line.strip():
            after_blank = True
            continue
        heading, bullet = HEADING.match(line), BULLET.match(line)
        indent = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())
        if heading:
            entries.append((len(heading[1]) - 100, heading[2]))
        elif bullet and (indent < 4 or (entries and entries[-1][0] >= 0)):
            entries.append((indent, line[bullet.end() :].strip()))
        elif bullet and after_blank:
            continue  # indented this far outside a list, it is a code block
        else:
            owner = len(entries) - 1
            while after_blank and owner >= 0 and entries[owner][0] >= indent:
                owner -= 1
            depth, text = entries[owner] if owner >= 0 else (-100, "")
            # After a blank line, only an indented line still belongs to a list entry.
            if depth >= (0 if after_blank else -1):
                entries[owner] = (depth, f"{text} {line.strip()}")
            else:
                entries.append((-1, line.strip()))
        after_blank = False
    return entries


def written(match: re.Match[str]) -> str:
    return (match["quoted"] or match["bare"].rstrip(".")).strip()


def leading_names(entry: str) -> list[str]:
    """The names that open an entry, as written."""
    names, place = [], 0
    while match := NAME.match(entry, place):
        names.append(written(match))
        more = AND.match(entry, match.end())
        if not more:
            break
        place = more.end()
    return names


def expected_files(text: str) -> set[str]:
    """The paths that the issue's one ``Files expected to change`` section says will change.

    Only a path that opens a list entry counts, and only if nothing in the section takes the
    permission back. A code block, a paragraph and a folder name no file.
    """
    sections: list[list[str]] = []
    level = 0
    for line in visible_lines(text):
        heading = HEADING.match(line)
        if heading and heading[2].strip(" *_:").casefold() == "files expected to change":
            level = len(heading[1])
            sections.append([])
        elif heading and len(heading[1]) <= level:
            level = 0
        elif level:
            sections[-1].append(line)
    if len(sections) > 1:
        raise Problem("the issue has more than one 'Files expected to change' section")

    def paths(names: Iterable[str]) -> set[str]:
        plain = (re.sub(r":\d+(?:-\d+)?$", "", name) for name in names)
        return {normal_path(name) for name in plain if name and not name.endswith(("/", "\\"))}

    granted: list[set[str]] = []
    denied: set[str] = set()
    barred: int | None = None  # a prohibition covers what follows, up to an entry this high
    for depth, entry in list_entries(sections[0] if sections else []):
        entry = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", entry)
        # A word such as "not" inside a file's name prohibits nothing.
        prose = NAME.sub(lambda name: " " if IS_PATH.search(written(name)) else name[0], entry)
        prohibits = bool(CONDITION.search(prose))
        if barred is not None and (
            depth <= barred or (depth == -1 and not prohibits and INTRODUCES.fullmatch(entry))
        ):
            barred = None
        names = leading_names(entry)
        if not prohibits and barred is None:
            if depth >= 0:
                granted.append(paths(names))
            continue
        names = names or [name for name in map(written, NAME.finditer(entry)) if IS_PATH.search(name)]
        denied |= paths(names)
        above = FILE_ABOVE.search(prose) if prohibits and depth == -1 and not names else None
        if above and not entry.endswith(":"):
            denied |= set().union(*(granted if above["all"] else granted[-1:]))
        if barred is None:
            # A paragraph covers the rest of its heading. "- Do not edit:" covers its siblings too.
            barred = -2 if depth == -1 else depth - (depth >= 0 and entry.endswith(":"))
    return set().union(*granted) - denied


# -- reading the three files ---------------------------------------------------------------------


def _no_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    document = dict(pairs)
    if len(document) != len(pairs):
        raise ValueError("an object repeats a key")
    return document


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def read_json(path: Path, what: str) -> dict[str, Any]:
    try:
        document = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_no_repeated_keys,
            parse_constant=_no_constant,
        )
    except (OSError, ValueError, RecursionError) as error:
        raise Problem(f"the {what} cannot be read: {error}") from error
    if not isinstance(document, dict):
        raise Problem(f"the {what} is not a JSON object")
    return document


def is_kind(value: Any, kind: str) -> bool:
    if kind == TEXT:
        return isinstance(value, str) and bool(value.strip())
    if kind == WHOLE:
        return type(value) is int
    return isinstance(value, {FLAG: bool, LIST: list, OBJECT: dict}[kind])


def shape(document: dict[str, Any], fields: dict[str, str], what: str) -> list[str]:
    return [
        f"{what}.{name} must be {kind if kind != TEXT else 'text that is not empty'}"
        for name, kind in fields.items()
        if not is_kind(document.get(name), kind)
    ]


def inventory_ids(inventory: dict[str, Any], name: str) -> list[str]:
    """A list of expected IDs, under either of the two names the published inventories use."""
    spellings = [name, f"expected{name[0].upper()}{name[1:]}"]
    present = [inventory[key] for key in spellings if key in inventory]
    if not present or any(value != present[0] for value in present):
        raise Problem(f"the expected inventory must give {name} once")
    ids = present[0]
    if not isinstance(ids, list) or not all(is_kind(item, TEXT) for item in ids):
        raise Problem(f"the expected inventory's {name} must be a list of IDs")
    if len(set(ids)) != len(ids):
        raise Problem(f"the expected inventory's {name} repeats an ID")
    return ids


# -- the receipt ---------------------------------------------------------------------------------


def _same_set(claimed: Any, real: Iterable[str]) -> bool:
    real = list(real)
    return (
        isinstance(claimed, list)
        and all(isinstance(item, str) for item in claimed)
        and sorted(claimed) == sorted(real)
    )


def _difference(claimed: Any, real: Iterable[str]) -> str:
    said = {item for item in claimed if isinstance(item, str)} if isinstance(claimed, list) else set()
    real = set(real)
    parts = [
        f"{word} {', '.join(sorted(items)[:8])}{' and more' if len(items) > 8 else ''}"
        for word, items in (("it leaves out", real - said), ("it adds", said - real))
        if items
    ]
    return "; ".join(parts) or "it repeats an entry or is not a list of text"


def vendor_family(name: Any) -> str:
    words = re.findall(r"[a-z]+", str(name).casefold())
    for family, names in VENDOR_NAMES.items():
        if any(word in names for word in words):
            return family
    return str(name).strip().casefold()


def check_identity(
    receipt: dict[str, Any], inventory: dict[str, Any], digest: str
) -> list[str]:
    """The receipt is for this card, this revision of the plan and this copy of the issue."""
    errors = []
    for name in ("workspaceId", "planId", "planRevision", "repo", "issueNumber"):
        if receipt.get(name) != inventory.get(name):
            errors.append(
                f"{name} is {receipt.get(name)!r}, but the expected inventory is for "
                f"{inventory.get(name)!r}"
            )
    key = f"{str(inventory.get('repo')).replace('/', '__')}__{inventory.get('issueNumber')}.json"
    for what, value in (
        ("storageKey", receipt.get("storageKey")),
        ("the expected inventory's storageKey", inventory.get("storageKey", key)),
    ):
        if value != key:
            errors.append(f"{what} is {value!r}, but this card's storage key is {key!r}")
    try:
        if datetime.fromisoformat(str(receipt.get("generatedAt"))).tzinfo is None:
            raise ValueError
    except ValueError:
        errors.append("generatedAt must be a date and time with a time zone")

    origin = receipt.get("originDoc") or {}
    if origin.get("issueSnapshotSha256") != digest:
        errors.append(f"originDoc.issueSnapshotSha256 is not the issue snapshot's sha256, {digest}")
    card = f"{inventory.get('repo')}#{inventory.get('issueNumber')}"
    revision = str(origin.get("revision"))
    if card in str(origin.get("ref")) and revision.startswith("sha256:"):
        if revision != f"sha256:{digest}":
            errors.append(f"originDoc.revision is not the issue snapshot's sha256, {digest}")
    source = str((receipt.get("rubricAudit") or {}).get("issueFilesExpectedSource"))
    if not re.search(rf"(?<![\w./-]){re.escape(card)}(?!\d)", source) or digest not in source:
        errors.append(
            f"rubricAudit.issueFilesExpectedSource must name {card} and the snapshot's sha256"
        )
    return errors


def check_people(receipt: dict[str, Any]) -> list[str]:
    """An independent verifier is a verifier, from a vendor that built none of the work."""
    verifier = receipt.get("verifier") or {}
    builders = receipt.get("builderVendorFamilies") or []
    errors = []
    if not builders or not all(is_kind(name, TEXT) for name in builders):
        errors.append("builderVendorFamilies must name the vendor of every builder")
    independent = receipt.get("mode") == INDEPENDENT
    if independent != (verifier.get("role") == "verifier"):
        wanted = "'verifier'" if independent else "the builder's own role, not 'verifier',"
        errors.append(f"verifier.role must be {wanted} in {receipt.get('mode')} mode")
    if independent:
        own = {vendor_family(verifier.get(name)) for name in ("vendorFamily", "model")}
        shared = own & {vendor_family(name) for name in builders}
        if shared:
            errors.append(
                f"the verifier shares a vendor with a builder ({', '.join(sorted(shared))}); an "
                "independent verifier comes from another one"
            )
    return errors


def check_revisions(
    receipt: dict[str, Any], inventory: dict[str, Any], git: Git, change: Comparison
) -> list[str]:
    """The receipt's commits are the ones compared, and the merge holds what was reviewed."""
    revisions = receipt.get("revisions") or {}
    errors = []
    base, candidate, merged = (
        revisions.get(name) for name in ("baseCommit", "candidateCommit", "mergedCommit")
    )
    if base != change.base:
        errors.append(f"revisions.baseCommit is {base!r}, but --base is {change.base}")
    if inventory.get("preMergeBaseSha") != change.base:
        errors.append(
            f"--base is {change.base}, but the expected inventory's preMergeBaseSha is "
            f"{inventory.get('preMergeBaseSha')!r}"
        )
    for name, value in (("candidateCommit", candidate), ("mergedCommit", merged)):
        pinned = inventory.get({"candidateCommit": "candidateHeadSha"}.get(name, "squashMergeSha"))
        if value is not None and pinned and value != pinned:
            errors.append(f"revisions.{name} is {value!r}, but the expected inventory has {pinned}")

    if receipt.get("mode") == BUILDER:
        if merged is not None or "mergedCommit" not in revisions:
            errors.append(f"revisions.mergedCommit must be null in {BUILDER} mode")
        if candidate != change.head:
            errors.append(f"revisions.candidateCommit is {candidate!r}, but --head is {change.head}")
    elif not isinstance(merged, str) or not FULL_ID.fullmatch(merged):
        errors.append(f"revisions.mergedCommit must be the full merged commit in {INDEPENDENT} mode")
    elif change.head not in (candidate, merged):
        errors.append(
            f"--head is {change.head}, but revisions.candidateCommit is {candidate!r} and "
            f"revisions.mergedCommit is {merged!r}"
        )
    else:
        wanted = {item.path: item.after for item in change.changes}
        for name, value in (("candidateCommit", candidate), ("mergedCommit", merged)):
            if value == change.head:
                continue
            try:
                if not isinstance(value, str) or not FULL_ID.fullmatch(value):
                    raise Problem("it is not a full commit ID")
                other = git.changes(git.fork_point(change.base, git.commit(value)), value)
            except Problem as error:
                errors.append(
                    f"revisions.{name} {value!r} cannot be compared with --head ({error}); fetch "
                    "it, for example with git fetch origin pull/<number>/head"
                )
                continue
            if {item.path: item.after for item in other} != wanted:
                errors.append(f"revisions.{name} {value} holds a different change from --head")

    claimed = revisions.get("changedPaths")
    if not _same_set(claimed, change.paths):
        errors.append(
            f"revisions.changedPaths is not what Git shows: {_difference(claimed, change.paths)}"
        )
    return errors


def check_playbooks(
    receipt: dict[str, Any], change: Comparison, found: dict[str, str], lost: list[str]
) -> list[str]:
    errors = [f"the verify skill link {link} leads to no file at the base commit" for link in lost]
    claimed = receipt.get("nestedVerifySkillsFound") or []
    # Naming a link or the file behind it names the same playbook.
    real = {
        change.at_base.real_path(normal_path(name)) or name if isinstance(name, str) else name
        for name in claimed
        if isinstance(name, str)
    }
    if real != set(found.values()) or not all(isinstance(name, str) for name in claimed):
        wanted = ", ".join(found) or "none"
        errors.append(
            f"nestedVerifySkillsFound must name each verify SKILL.md that covers the change at the "
            f"base commit: {wanted}; it has {claimed!r}"
        )
    if not found and receipt.get("fallbackProtocolExecuted") is not True:
        errors.append(
            "the base commit has no verify playbook for this change, so the fallback protocol "
            "must have run (fallbackProtocolExecuted: true)"
        )
    return errors


def check_audit(
    receipt: dict[str, Any], base: str, judges: JudgeFiles, listed: set[str]
) -> list[str]:
    """The receipt records the judge files truthfully, and none changed without permission."""
    errors = [
        f"{path} grades this kind of work and was changed, but the issue's Files expected to "
        "change does not name it as a file to change; restore it and escalate"
        for path in judges.unauthorized
    ]
    audit = receipt.get("rubricAudit") or {}
    if audit.get("baseCommit") != base:
        errors.append(f"rubricAudit.baseCommit is {audit.get('baseCommit')!r}, but --base is {base}")
    if audit.get("judgeCommit") != base:
        errors.append(
            f"rubricAudit.judgeCommit is {audit.get('judgeCommit')!r}; the base commit's judge "
            f"files, {base}, grade every change"
        )
    for name, real in (
        ("rubricFilesTouched", judges.touched),
        ("existingRubricFilesModified", judges.existing),
        ("unauthorizedRubricFiles", judges.unauthorized),
    ):
        if not _same_set(audit.get(name), real):
            errors.append(f"rubricAudit.{name} is untrue: {_difference(audit.get(name), real)}")
    if audit.get("rubricFilesModified") is not bool(judges.existing):
        errors.append(f"rubricAudit.rubricFilesModified must be {str(bool(judges.existing)).lower()}")
    # The receipt may also list a rubric that the issue allowed and the change left alone.
    claimed = audit.get("authorizedRubricFilesFromIssue")
    said = {str(name) for name in claimed} if isinstance(claimed, list) else set()
    allowed = {*judges.authorized, *(path for path in listed if is_judge_path(path))}
    if not set(judges.authorized) <= said or not said <= allowed:
        errors.append(
            "rubricAudit.authorizedRubricFilesFromIssue is untrue: "
            f"{_difference(claimed, judges.authorized)}"
        )
    return errors


TEST_RUN = re.compile(r"(?i)^\s*(?:\w*test|jest|mocha)\s*:|\b(?:pytest|unittest|jest|vitest|mocha)\b")
NO_PROOF = {"", "none", "n a", "na", "tbd", "todo", "pending", "unknown"}


def is_blank(citation: Any) -> bool:
    """Whether a citation says nothing, such as white space, ``cmd:`` alone or ``TBD``."""
    if not isinstance(citation, str):
        return True
    said = re.sub(r"^\s*[\w-]+:(?!//)", "", citation)
    return re.sub(r"[\W_]+", " ", said).strip().casefold() in NO_PROOF


def check_rows(
    receipt: dict[str, Any], section: str, text_key: str, expected: list[str]
) -> list[str]:
    """One passing row, with proof, for each expected ID and for nothing else."""
    rows = receipt.get(section)
    rows = rows if isinstance(rows, list) else []
    errors, seen = [], []
    fields = {
        "id": TEXT, text_key: TEXT, "verdict": TEXT, "proofType": TEXT, "proofArtifacts": LIST,
    }  # fmt: skip
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            errors.append(f"{section} row {number} is not an object")
            continue
        name = row.get("id") if is_kind(row.get("id"), TEXT) else f"{section} row {number}"
        seen.append(name)
        errors.extend(shape(row, fields, str(name)))
        for key in sorted(set(row) - {*fields, "notes"}):
            errors.append(f"{name} has a field that {SCHEMA} does not define: {key}")
        verdict, proof = row.get("verdict"), row.get("proofType")
        if verdict not in VERDICTS:
            errors.append(f"{name}: verdict {verdict!r} is not one of {', '.join(VERDICTS)}")
        elif verdict != "PASS":
            errors.append(f"{name} is {verdict}; every row must pass")
        if proof not in PROOF_TYPES:
            errors.append(f"{name}: proofType {proof!r} is not one of {', '.join(PROOF_TYPES)}")
        artifacts = row.get("proofArtifacts")
        artifacts = artifacts if isinstance(artifacts, list) else []
        if not artifacts or any(map(is_blank, artifacts)):
            errors.append(f"{name} cites no proof, or an empty one, in proofArtifacts")
        elif proof in ("real-app", "live-service") and all(map(TEST_RUN.search, artifacts)):
            errors.append(f"{name} claims {proof} proof but cites unit tests only")
    for name in expected:
        if name not in seen:
            errors.append(f"{section} has no row for {name}")
    for name in dict.fromkeys(seen):
        if name not in expected:
            errors.append(f"{section} has a row for {name}, which this card does not expect")
        elif seen.count(name) > 1:
            errors.append(f"{section} has {seen.count(name)} rows for {name}")
    return errors


def check_totals(receipt: dict[str, Any], judges: JudgeFiles) -> list[str]:
    """No known limits, some proof beyond unit tests, and a summary that adds up."""
    origins, criteria = (
        [row for row in receipt.get(name) or [] if isinstance(row, dict)]
        for name in ("originRequirements", "acceptanceCriteria")
    )
    rows, limits = [*origins, *criteria], receipt.get("knownLimits") or []
    errors = []
    if limits:
        errors.append(
            f"knownLimits has {len(limits)}; a known limit is undelivered work, so the receipt fails"
        )
    if rows and all(row.get("proofType") == "unit" for row in rows):
        errors.append("every row rests on unit tests; at least one needs proof from the real thing")

    def count(chosen: list[dict[str, Any]], verdict: str) -> int:
        return sum(row.get("verdict") == verdict for row in chosen)

    passed = count(rows, "PASS")
    clean = bool(rows) and passed == len(rows) and not limits and not judges.unauthorized
    summary = {
        "verdict": "PASS" if clean else "FAIL",
        "originTotal": len(origins),
        "originPassCount": count(origins, "PASS"),
        "acceptanceTotal": len(criteria),
        "acceptancePassCount": count(criteria, "PASS"),
        "passCount": passed,
        "failCount": count(rows, "FAIL"),
        "wateredDownCount": count(rows, "WATERED_DOWN"),
        "notRunCount": count(rows, "NOT_RUN"),
        "environmentBlockedCount": count(rows, "ENVIRONMENT_BLOCKED"),
        "knownLimitsCount": len(limits),
    }
    claimed = receipt.get("summary") or {}
    for name, value in summary.items():
        said = claimed.get(name)
        if type(said) is not type(value) or said != value:
            errors.append(f"summary.{name} is {said!r}, but the rows give {value!r}")
    errors += [f"summary has an unknown count: {name}" for name in sorted(set(claimed) - set(summary))]
    return errors


def check_receipt(
    receipt: dict[str, Any],
    inventory: dict[str, Any],
    snapshot: str,
    digest: str,
    git: Git,
    change: Comparison,
    judges: JudgeFiles,
    listed: set[str],
    found: dict[str, str],
    lost: list[str],
) -> list[str]:
    errors = shape(receipt, RECEIPT_FIELDS, "receipt")
    unknown = sorted(set(receipt) - set(RECEIPT_FIELDS))
    errors += [f"receipt has a field that {SCHEMA} does not define: {name}" for name in unknown]
    if receipt.get("schema") != SCHEMA:
        errors.append(f"schema is {receipt.get('schema')!r}, not {SCHEMA!r}")
    if receipt.get("mode") not in (BUILDER, INDEPENDENT):
        errors.append(f"mode is {receipt.get('mode')!r}, not {BUILDER!r} or {INDEPENDENT!r}")
    nested = {"verifier": VERIFIER_FIELDS, "originDoc": ORIGIN_FIELDS, "rubricAudit": AUDIT_FIELDS}
    receipt = {
        # A field of the wrong kind is reported above. Below, it counts as absent.
        name: value for name, value in receipt.items()
        if name not in RECEIPT_FIELDS or is_kind(value, RECEIPT_FIELDS[name])
    }  # fmt: skip
    for name, fields in nested.items():
        if name in receipt:
            errors += shape(receipt[name], fields, name)

    errors += shape(inventory, INVENTORY_FIELDS, "the expected inventory's ")
    if inventory.get("schema") != INVENTORY_SCHEMA:
        errors.append(f"the expected inventory's schema is not {INVENTORY_SCHEMA!r}")
    if inventory.get("issueSnapshotSha256") != digest:
        errors.append(
            f"the issue snapshot is not the pinned one: its sha256 is {digest}, but the expected "
            f"inventory has {inventory.get('issueSnapshotSha256')!r}"
        )
    origins = inventory_ids(inventory, "originRequirementIds")
    criteria = inventory_ids(inventory, "acceptanceCriterionIds")
    if not criteria:
        errors.append("the expected inventory lists no acceptance criterion")
    if not origins and not re.search(r"Origin requirements:[\s`*]*_standalone_", snapshot):
        errors.append(
            "the expected inventory lists no origin requirement, and the issue does not declare "
            "`Origin requirements: _standalone_`"
        )
    own = receipt.get("expectedInventory") or {}
    for name, ids in (("originRequirementIds", origins), ("acceptanceCriterionIds", criteria)):
        if not _same_set(own.get(name), ids):
            errors.append(
                f"expectedInventory.{name} is not the trusted list: {_difference(own.get(name), ids)}"
            )

    errors += check_identity(receipt, inventory, digest)
    errors += check_people(receipt)
    errors += check_revisions(receipt, inventory, git, change)
    errors += check_playbooks(receipt, change, found, lost)
    errors += check_audit(receipt, change.base, judges, listed)
    errors += check_rows(receipt, "originRequirements", "requirement", origins)
    errors += check_rows(receipt, "acceptanceCriteria", "criterion", criteria)
    errors += check_totals(receipt, judges)
    return errors


def check(args: argparse.Namespace) -> dict[str, Any]:
    """The whole report. Each part that can still be worked out is, whatever else fails."""
    report: dict[str, Any] = {
        "verdict": "FAIL", "errors": [], "rubricAudit": {}, "nestedVerifySkillsFound": [],
        "playbooks": [],
    }  # fmt: skip
    errors: list[str] = report["errors"]
    try:
        raw = args.issue_snapshot.read_bytes()
        snapshot, digest = raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()
        listed = expected_files(snapshot)
    except (OSError, ValueError, Problem) as error:
        errors.append(f"the issue snapshot cannot be read: {error}")
        snapshot, digest, listed = "", "", set()
    try:
        git = Git(args.repo)
        change = Comparison(git, git.commit(args.base), git.commit(args.head))
        if not change.changes:
            errors.append(
                f"the comparison is empty: no change from {args.base} to {args.head}. After a "
                "merge, compare from the frozen base commit"
            )
        judges = change.judge_files(listed)
        report["rubricAudit"] = {
            "baseCommit": change.base,
            "judgeCommit": change.base,
            "rubricFilesTouched": judges.touched,
            "existingRubricFilesModified": judges.existing,
            "rubricFilesModified": bool(judges.existing),
            "authorizedRubricFilesFromIssue": judges.authorized,
            "unauthorizedRubricFiles": judges.unauthorized,
        }
        found, lost = change.playbooks()
        report["nestedVerifySkillsFound"] = list(found)
        for path, target in found.items():
            content = git.blob(change.at_base.files[target][1])
            sha256 = hashlib.sha256(content).hexdigest()
            report["playbooks"].append({"path": path, "target": target, "sha256": sha256})
        receipt = read_json(args.receipt, "receipt")
        inventory = read_json(args.expected_inventory, "expected inventory")
        errors += check_receipt(
            receipt, inventory, snapshot, digest, git, change, judges, listed, found, lost
        )
    except Problem as error:
        errors.append(str(error))
    report["errors"] = list(dict.fromkeys(errors))
    report["verdict"] = "FAIL" if errors else "PASS"
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check an outcome-receipt.v1 file against Git, a trusted expected inventory "
        "and the pinned issue. Prints one JSON object. Exit 0 accepts, exit 1 rejects."
    )
    parser.add_argument("--repo", type=Path, required=True, help="the repository's checkout")
    parser.add_argument(
        "--base", required=True, help="the frozen base commit; its rubrics and playbooks grade"
    )
    parser.add_argument("--head", default="HEAD", help="the candidate or merged commit (HEAD)")
    parser.add_argument("--receipt", type=Path, required=True, help="the receipt to check")
    parser.add_argument(
        "--expected-inventory", type=Path, required=True,
        help="the published expected-inventory.v1 file; never one the builder wrote",
    )  # fmt: skip
    parser.add_argument(
        "--issue-snapshot", type=Path, required=True,
        help="the pinned issue body; its Files expected to change authorizes rubric edits",
    )  # fmt: skip
    parser.add_argument(
        "--allow-rubric-update", action="store_true",
        help="has no effect; only the pinned issue can authorize a rubric edit",
    )  # fmt: skip
    return parser


def main(argv: list[str] | None = None) -> int:
    report = check(build_parser().parse_args(argv))
    print(json.dumps(report, indent=2))
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
