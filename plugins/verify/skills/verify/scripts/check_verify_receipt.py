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
import fnmatch
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import unicodedata
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from itertools import takewhile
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

# How Markdown nests a text. Each pattern reads a line after its tabs have become spaces.
QUOTE = re.compile(r" {0,3}> ?")
MARKER = re.compile(r"( {0,3}(?:[-*+]|(?P<number>\d{1,9})[.)]))(?P<gap> +|$)")
RULE = re.compile(r" {0,3}([-*_])(?: *\1){2,} *$")
HEADING = re.compile(r" {0,3}(#{1,6})(?: +(.*?))??(?: +#+)? *$")
UNDERLINE = re.compile(r" {0,3}(=+|-+) *$")
FENCE = re.compile(r" {0,3}(`{3,}(?!.*`)|~{3,})")
RAW = re.compile(r"(?i) {0,3}<(?:!--|(pre|script|style|textarea)(?=[\s>]|$))")
TAG = re.compile(
    r"(?i) {0,3}</?(?:(?!(?:a|b|br|code|del|em|i|img|ins|kbd|mark|pre|s|script|small|span|strike"
    r"|strong|style|sub|sup|textarea|u)\b)[a-z][a-z0-9-]*(?=[\s/>]|$)"
    r"|(?P<alone>[a-z][a-z0-9-]*(?:[\s/][^<>]*)?> *$))"
)
HIDDEN = re.compile(r"(?i)<!--.*?-->|~~.*?~~|<(del|s|strike)\b[^>]*>.*?</\1\s*>")
VEIL = re.compile(r"(?i)<!--|<(?:del|s|strike)\b[^>]*>|(?P<lifts>-->|</(?:del|s|strike)\s*>)")

# A quoted name may hold spaces. A bare one ends at the first.
NAME = re.compile(
    r"""[*_]{0,2}(?:(?<!\w)(?P<quote>`+|"|')(?P<quoted>.+?)(?P=quote)"""
    r"""|(?P<bare>[^\s`"',;()*]*(?:/|\.(?=[^\s`"',;:()*_.]))[^\s`"',;()*]*))[*_]{0,2}"""
)
IS_PATH = re.compile(r"[/\\]|\.\w+$")
# Surely a file, unlike "e.g." or "and/or".
OTHER_FILE = re.compile(r"[`\"'].*[/\\.].*[`\"']|\w\.[A-Za-z]\w+\W*$")
AND = re.compile(r"\s*(?:,\s*(?:and\s+)?|&|\+|and\s)\s*")
# A word that turns "this file will change" into something else. It withholds permission.
CONDITION = re.compile(
    r"(?i)\b(?:not|never|no|none|nothing|neither|nor|cannot|dont|\w+n['\u2019]t|without|except"
    r"|unless|unchanged|untouched|unmodified|(?:read|view|reference|context)[\s-]only"
    r"|for[\s-]reference|leave|keep|avoid|refrain|exclud\w+|forbid\w*|prohibit\w*|disallow\w*"
    r"|banned|frozen|locked"
    r"|hands[\s-]off|off[\s-]limits|out[\s-]of[\s-]scope|as[\s-]is|instead|rather)\b"
)
# "Files to change:" after a prohibition starts a list of its own.
INTRODUCES = re.compile(
    r"(?i)(?=.*\b(?:edit|chang|updat|modif|add|creat|delet|remov|allow|permit|authori[sz])\w*)"
    r"(?:.*:[*_\s]*|\*\*.*\*\*)"
)
# What a prohibition says about files it does not name: "Do not edit this file", "Read-only."
EDIT = r"(?:edit|chang|touch|modif|alter|updat|rewrit|replac|delet|remov|renam|weaken)\w*"
STATE = (
    r"(?:(?:leave|keep)\b.*\b(?:alone|as[\s-]is|un\w+ed)|un(?:changed|touched|modified)"
    r"|frozen|locked|(?:read|view|reference|context)[\s-]only|hands[\s-]off"
    r"|off[\s-]limits|out[\s-]of[\s-]scope|as[\s-]is|excluded|forbidden|prohibited|disallowed|banned)"
)
KIND = r"(?:file|rubric|gate|skill|script|path|entr(?:y|ie)|one)"
ELSEWHERE = re.compile(
    r"(?i)\b(?:outside|beyond|besides|except|than|apart\s+from|but|only)\s+(?:of\s+|for\s+)?"
    r"(?:it|them|this|that|these|those|the)\b(?:\s+\w+){0,2}"
)
THE_FILES = re.compile(rf"(?i)\b(?:them|they|both|these|those|(?:the|all)\s+(?:\w+\s+)?{KIND}s)\b")
THE_FILE = re.compile(
    rf"(?i)\b(?:it|above|the\s+(?:\w+\s+)?{KIND})\b|\b(?:this|that)\b(?=\s*(?:[^\w\s]|$|{KIND}\b"
    r"|(?:is|must|should|may|can|cannot|shall|will|stays?|remains?)\b))"
)
NO_OBJECT = re.compile(
    r"(?i)(?:^|[.;:!]\s+)(?:please\s+)?"
    r"(?:(?:(?:must|should|may|shall|do)\s+)?(?:not|never|no)|cannot"
    rf"|dont|\w+n['\u2019]t)\s+(?:be\s+)?(?:\w+(?:,|/|\s+or|\s+and)\s*)*{EDIT}"
    r"(?:\s+(?:here|at\s+all|yet|now|allowed|permitted))?\s*(?:[^\w\s]|$)"
    rf"|(?:^|[.;:!]\s+)(?:(?:strictly|must|to)\s+)?{STATE}\s*(?:[^\w\s]|$)"
)


@dataclass(eq=False)
class Box:
    """A list entry, whose own text starts ``width`` columns in, or a quote, which has no width."""

    width: int
    empty: bool = True


class Block(NamedTuple):
    """A heading, a paragraph or a code block, and the entries and quotes around it."""

    inside: tuple[Box, ...]
    text: str
    level: int = 0  # of a heading that stands on its own
    opens: bool = False  # whether it is the first thing in a list entry
    code: bool = False


def outline(text: str) -> list[Block]:
    """The blocks of a Markdown text, nested as CommonMark nests them.

    Text that a comment or a strike-through hides, a quote and raw HTML open no entry.
    """
    found: list[Block] = []
    around: list[Box] = []
    in_text = veiled = False  # an open paragraph; an open comment or strike-through
    ends: re.Pattern[str] | None = None  # what closes the open code or HTML block

    def add(block: Block) -> None:
        opens = bool(around) and around[-1].empty and all(box.width for box in around)
        if around:
            around[-1].empty = False
        opens = opens and block.opens and not veiled
        found.append(block._replace(inside=tuple(around), opens=opens))

    def veil(line: str) -> None:
        nonlocal veiled
        for mark in VEIL.finditer(re.sub(r"`[^`]*`", "", line)):
            veiled = not mark["lifts"]

    for line in re.split(r"\r\n|\r|\n", text):
        rest, depth = line.expandtabs(4), 0
        for box in around:
            pad = len(rest) - len(rest.lstrip(" "))
            quote = QUOTE.match(rest)
            if box.width and (pad >= box.width if rest.strip(" ") else not box.empty):
                rest = rest[box.width :]
            elif not box.width and quote:
                rest = rest[quote.end() :]
            else:
                break
            depth += 1
        if ends and depth == len(around):
            if not found[-1].code and rest.strip(" "):
                veil(rest)
                found[-1] = found[-1]._replace(text=f"{found[-1].text} {rest.strip(' ')}")
            if ends.search(rest):
                ends = None
            continue
        ends = None

        # The entries and quotes that this line opens.
        while mark := QUOTE.match(rest) or (None if RULE.match(rest) else MARKER.match(rest)):
            width = 0
            if mark.re is MARKER:
                bare, gap = not rest[mark.end() :].strip(" "), len(mark["gap"])
                if in_text and depth == len(around) and (bare or int(mark["number"] or 1) != 1):
                    break  # inside a paragraph this is text
                width = len(mark[1]) + (1 if bare or gap > 4 else gap)
            del around[depth:]
            if around:
                around[-1].empty = False
            around.append(Box(width))
            rest, depth, in_text = rest[width or mark.end() :], depth + 1, False

        if not rest.strip(" "):
            del around[depth:]
            in_text = False
            continue
        if rest.startswith("    "):
            if not in_text:
                del around[depth:]
                add(Block((), "", code=True))
                continue
        elif in_text and depth == len(around) and (line_below := UNDERLINE.match(rest)):
            level = 0 if around else 1 + (line_below[1][0] == "-")
            found[-1] = found[-1]._replace(level=level, opens=False)
            in_text = False
            continue
        elif RULE.match(rest):
            del around[depth:]
            if around:
                around[-1].empty = False
            in_text = False
            continue
        elif heading := HEADING.match(rest):
            del around[depth:]
            add(Block((), heading[2] or "", level=0 if around else len(heading[1])))
            in_text = False
            continue
        elif fence := FENCE.match(rest):
            del around[depth:]
            add(Block((), "", code=True))
            ends = re.compile(rf"^ {{0,3}}{re.escape(fence[1][0])}{{{len(fence[1])},}} *$")
            in_text = False
            continue
        elif raw := RAW.match(rest):
            del around[depth:]
            ends = re.compile(r"(?i)</(?:pre|script|style|textarea)>" if raw[1] else "-->")
            if last := ends.search(rest):
                ends = None
            add(Block((), rest[last.end() :] if last else "", code=not last))
            in_text = False
            continue
        elif (tag := TAG.match(rest)) and not (tag["alone"] and in_text and depth == len(around)):
            del around[depth:]
            add(Block((), rest.strip()))
            veil(rest)
            ends, in_text = re.compile(r"^ *$"), False
            continue
        if in_text:
            found[-1] = found[-1]._replace(text=f"{found[-1].text} {rest.strip(' ')}")
        else:
            del around[depth:]
            add(Block((), rest.strip(" "), opens=True))
            in_text = True
        veil(rest)
    return found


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


def files_in(entry: str) -> list[str]:
    """The names anywhere in an entry that look like paths."""
    return [name for name in map(written, NAME.finditer(entry)) if IS_PATH.search(name)]


def files_section(text: str) -> list[Block]:
    """The blocks of the issue's one ``Files expected to change`` section."""
    section: list[Block] = []
    level = sections = 0
    for block in outline(text):
        if block.level and block.text.strip(" *_:").casefold() == "files expected to change":
            level, sections = block.level, sections + 1
            continue
        if 0 < block.level <= level:
            level = 0
        if level:
            shown = HIDDEN.sub("", block.text)
            shown = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", shown.strip())
            section.append(block._replace(text=re.sub(r"^\[[ xX]\]\s+", "", shown)))
    if sections > 1:
        raise Problem("the issue has more than one 'Files expected to change' section")
    return section


def expected_files(text: str) -> set[str]:
    """The paths that the issue's one ``Files expected to change`` section says will change.

    Only a path that opens a list entry counts, and only if nothing in the section takes the
    permission back. A prohibition takes it from the files it names, or else from the entry it
    stands under, and from the entries it introduces. A doubtful wording counts as a prohibition:
    an issue can be reworded, but nobody would notice a judge that was wrongly weakened.
    """

    def paths(names: Iterable[str]) -> set[str]:
        plain = (re.sub(r":\d+(?:-\d+)?$", "", name) for name in names)
        return {normal_path(name) for name in plain if name}

    section = files_section(text)
    granted: list[tuple[tuple[Box, ...], set[str]]] = []
    denied: set[str] = set()
    mentioned: set[str] = set()  # in a prohibition's text, where a file name alone may stand
    owned: dict[Box, set[str]] = {}
    scope: tuple[Box, ...] | None = None  # a prohibition covers what follows inside this
    level, by_entry = 0, False
    for number, (inside, entry, heading, opens, code) in enumerate(section):
        if code:
            continue
        # A word such as "not" inside a file's name prohibits nothing.
        prose = NAME.sub(lambda name: " NAME " if IS_PATH.search(written(name)) else name[0], entry)
        prose = re.sub(r"(?<![^\W_])[*_]+|[*_]+(?![^\W_])", " ", prose).strip()
        prohibits = bool(CONDITION.search(prose))
        if scope is not None and (
            heading <= level
            if heading
            else inside[: len(scope)] != scope
            or (inside == scope and (by_entry or (not prohibits and INTRODUCES.fullmatch(entry))))
        ):
            scope = None
        names = leading_names(entry)
        if opens:
            owned[inside[-1]] = paths(names)
        if not prohibits and scope is None:
            if opens:
                granted.append((inside, paths(names)))
            continue
        mentioned |= paths(names or files_in(entry))
        if not prohibits:
            continue

        parent = inside[:-1] if opens else inside
        later = list(takewhile(lambda block: not block.level, section[number + 1 :]))
        if not names and not heading:
            prose = ELSEWHERE.sub(" ", prose)
            speaks = re.search(rf"(?i)\b(?:{EDIT}|{STATE})\b", prose)
            every = bool(speaks and THE_FILES.search(prose))
            this = bool(speaks and THE_FILE.search(prose))
            other = any(OTHER_FILE.search(name[0]) for name in NAME.finditer(entry))
            owner = next((box for box in reversed(parent) if owned.get(box)), None)
            introduces = entry.endswith(":") and any(
                files_in(block.text) or (block.code and not owner)
                for block in takewhile(lambda block: block.inside[: len(parent)] == parent, later)
            )
            back = every or this or bool((owner or not other) and NO_OBJECT.search(prose))
            if introduces:  # it speaks of what follows, unless it is about the entry it is under
                back = every = False
                other = not (owner and this)
            if owner and (back or not other):
                denied |= owned[owner]
            if back and (every or not owner):
                near = [
                    [files for boxes, files in granted if boxes[:size] == parent[:size]]
                    for size in range(len(parent), -1, -1)
                    if not owner or owner in parent[:size]
                ]
                above = next(filter(None, near), [])
                denied |= set().union(*(above if every else above[-1:]))
        if scope is None:
            # A paragraph covers the rest of its surroundings and an entry what is under it. An
            # entry such as "Do not edit:" with nothing under it covers the entries after it.
            scope, level, by_entry = inside, heading or 6, False
            under = any(block.opens and block.inside[: len(inside)] == inside for block in later)
            if opens and entry.endswith(":") and not under:
                scope, by_entry = parent, True
    files = set().union(*(files for _, files in granted)) - denied
    return {name for name in files if not name.endswith("/") and not _is_named(name, mentioned)}


def _is_named(path: str, mentioned: set[str]) -> bool:
    """Whether one of the names means this file: its end, a folder it is in or a pattern."""
    path = path.casefold()
    names = {name.casefold() for name in mentioned}
    return any(
        f"/{path}".endswith(f"/{name}")
        or path.startswith(f"{name.rstrip('/')}/")
        or fnmatch.fnmatchcase(path, name)
        for name in names
    )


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
LABEL = re.compile(r"\s*[\w-]+\s*:(?!//)")
# Words that promise proof or put it off, and are none by themselves.
NO_PROOF = frozenset(
    "a artifact cmd command evidence file image link log n na none output path pending proof"
    " recording screenshot tbd todo trace unknown url video".split()
)


def readable(citation: str) -> str:
    """The text without characters that show nothing, and with one form of each letter and colon."""
    text = unicodedata.normalize("NFKC", citation)
    return "".join(
        mark for mark in text if unicodedata.category(mark) != "Cf" and mark not in "\u115f\u1160"
    )


def is_blank(citation: Any) -> bool:
    """Whether a citation says nothing, such as white space, ``cmd :`` alone or ``log: TBD``."""
    if not isinstance(citation, str):
        return True
    text = readable(citation)
    _, colon, after = re.sub(r":(?=//)", " ", text).partition(":")
    if colon and not re.search(r"[^\W_]", after):
        return True
    while label := LABEL.match(text):
        text = text[label.end() :]
    return set(re.findall(r"[^\W_]+", text.casefold())) <= NO_PROOF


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
        elif proof in ("real-app", "live-service") and all(
            TEST_RUN.search(readable(item)) for item in artifacts
        ):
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
