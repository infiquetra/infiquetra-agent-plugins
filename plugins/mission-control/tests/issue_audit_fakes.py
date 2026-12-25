"""Stateful fake GitHub, Codex and Claude for the issue-audit tests.

The fakes are executables on ``PATH``, so they serve in-process calls and a real
``sdlc_manager.py`` subprocess alike, however the code under test starts them. All state lives in
one JSON file. The contract the fakes assume is documented at the top of ``test_issue_audit.py``.
"""

from __future__ import annotations

import fcntl
import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "scripts"
MANAGER = SCRIPTS / "sdlc_manager.py"
MAPPINGS = TESTS.parent / "config" / "project-mappings.json"

ORG = "infiquetra"
LOGIN = "audit-account"
HEADING = "### Handoff: The Issue Reviewer's result at the Shaping exit (issue-review-result)"
STATUS = "Ready for Planning"
RECENT = "2026-12-20T00:00:00Z"

# Passes the card validator for defect, capability and enhancement labels.
VALID_BODY = """### Objective

Make the example summary list every row.

### Intent

Origin requirements: _standalone_

### Out-of-scope / non-goals

No other report changes.

### Inputs inventory

- src/summary.py:10

### Files expected to change

- `src/summary.py`

### Tests to add or update

tests/test_summary.py lists every row.

### Failure modes / pre-mortem

The filter drops a row.

### Stop conditions

Stop if the cited line no longer matches.

### Context library links

_none_

### Notes / conventions

None beyond the repository rules.

### Acceptance criteria

- [ ] `pytest tests/test_summary.py` passes

### Verification

```sh
pytest tests/test_summary.py
```

### Risk

low

One report, no data change."""


def full(ref: str) -> str:
    """``repo#n`` or ``owner/repo#n`` as ``owner/repo#n``."""
    return ref if "/" in ref else f"{ORG}/{ref}"


def sha_of(repo: str) -> str:
    return hashlib.sha1(repo.encode()).hexdigest()


def url_of(ref: str) -> str:
    repo, number = full(ref).split("#")
    return f"https://github.com/{repo}/issues/{number}"


def empty_state() -> dict:
    return {
        "login": LOGIN,
        "issues": {},
        "comments": {},
        "parents": {},
        "blocked_by": {},
        "boards": {},
        "status": {},
        "page_size": 100,
        "fail": [],
        "fail_boards": [],
        "fail_posts": [],
        "drop_posts": [],  # POST answers success and stores nothing
        "garble_posts": [],  # POST answers with something that is not JSON and stores nothing
        "garble_issues": [],  # the issue answers without its title, text or address
        "hide_after_post": [],  # once a record is posted, the comments cannot be read
        "private": [],  # repository names
        "outage": None,  # "signed-out" or "rate-limit": every call fails that way
        "seq": 0,
        "log": [],
        "writes": [],
        "violations": [],
        "graphql": [],
    }


class FakeGitHub:
    """Answer ``gh`` argument lists from ``state``."""

    def __init__(self, state: dict):
        self.state = state

    # -- entry -----------------------------------------------------------------

    def handle(self, argv: list[str], stdin: str | None) -> tuple[int, str, str]:
        self.state["log"].append(argv)
        if self.state["outage"] == "signed-out":
            return 4, "", "To get started with GitHub CLI, please run:  gh auth login\n"
        if self.state["outage"] == "rate-limit":
            message = "API rate limit exceeded for user ID 1."
            out = json.dumps({"message": message, "status": "403"})
            return 1, out, f"gh: {message} (HTTP 403)\n"
        for needle in self.state["fail"]:
            if needle in " ".join(argv) + " " + (stdin or ""):
                return self._error(502, "Bad Gateway")
        if not argv or argv[0] != "api":
            self.state["violations"].append(["gh", *argv])
            return 1, "", f"fake gh: unsupported command {argv}\n"
        method, path, jq, fields, has_input = None, None, None, {}, False
        args = iter(argv[1:])
        for arg in args:
            if arg in ("--method", "-X"):
                method = next(args).upper()
            elif arg == "--jq":
                jq = next(args)
            elif arg == "--input":
                next(args)
                has_input = True
            elif arg in ("-H", "--header", "--cache"):
                next(args)
            elif arg in ("-f", "-F", "--field", "--raw-field"):
                key, _, value = next(args).partition("=")
                fields[key] = int(value) if arg == "-F" and value.isdigit() else value
            elif not arg.startswith("-"):
                path = arg
        body = json.loads(stdin) if has_input and stdin else dict(fields)
        if path == "graphql":
            return self._graphql(body, fields)
        method = method or ("POST" if has_input or fields else "GET")
        if "--paginate" in argv and path:
            path += ("&" if "?" in path else "?") + "per_page=100000&page=1"
        code, payload = self._rest(method, (path or "").lstrip("/"), body)
        if payload == "<garbled>":
            return 0, "<html>Bad Gateway</html>", ""
        if code != 200:
            return self._error(code, "Not Found" if code == 404 else "Refused")
        if jq:
            payload = payload.get(jq.lstrip(".")) if isinstance(payload, dict) else payload
            return 0, f"{payload}\n", ""
        return 0, json.dumps(payload), ""

    def _error(self, code: int, message: str) -> tuple[int, str, str]:
        out = json.dumps({"message": message, "status": str(code)})
        return 1, out, f"gh: {message} (HTTP {code})\n"

    # -- REST ------------------------------------------------------------------

    def _rest(self, method: str, raw: str, body: dict) -> tuple[int, object]:
        split = urlsplit(raw)
        parts = split.path.split("/")
        query = parse_qs(split.query)
        if method != "GET":
            is_comment = (
                method == "POST"
                and len(parts) == 6
                and parts[0] == "repos"
                and parts[3] == "issues"
                and parts[5] == "comments"
            )
            if not is_comment:
                self.state["violations"].append([method, raw, body])
                return 403, None
            ref = self.known(f"{parts[1]}/{parts[2]}#{parts[4]}")
            if ref is None:
                return 404, None
            if ref in self.state["fail_posts"]:
                return 502, None
            if ref in self.state["garble_posts"]:
                return 200, "<garbled>"
            if ref in self.state["drop_posts"]:
                return 200, {"id": 0, "body": body["body"], "html_url": url_of(ref)}
            comment = self.add_comment(ref, body["body"], self.state["login"])
            self.state["writes"].append({"issue": ref, "body": body["body"]})
            return 200, comment
        if parts == ["user"]:
            return 200, {"login": self.state["login"]}
        if len(parts) == 3 and parts[0] == "repos":
            name = f"{parts[1]}/{parts[2]}".lower()
            private = name in [r.lower() for r in self.state["private"]]
            return 200, {
                "full_name": name,
                "default_branch": "main",
                "private": private,
                "visibility": "private" if private else "public",
            }
        if len(parts) < 5 or parts[0] != "repos" or parts[3] != "issues" or not parts[4].isdigit():
            return 404, None
        ref = self.known(f"{parts[1]}/{parts[2]}#{parts[4]}")
        if ref is None:
            return 404, None
        tail = parts[5:]
        if not tail:
            if ref in self.state["garble_issues"]:
                return 200, {"number": int(parts[4]), "state": "open"}
            return 200, self.issue_json(ref)
        if tail == ["comments"]:
            posted = any(write["issue"] == ref for write in self.state["writes"])
            if posted and ref in self.state["hide_after_post"]:
                return 502, None
            return 200, self._page(self.state["comments"].get(ref, []), query)
        if tail == ["parent"]:
            parent = self.state["parents"].get(ref)
            return (200, self.issue_json(parent)) if parent else (404, None)
        if tail == ["dependencies", "blocked_by"]:
            refs = self.state["blocked_by"].get(ref, [])
            return 200, self._page([self.issue_json(r) for r in refs], query)
        return 404, None

    def _page(self, items: list, query: dict) -> list:
        size = int(query.get("per_page", ["30"])[-1])
        page = int(query.get("page", ["1"])[-1])
        return items[(page - 1) * size : page * size]

    def known(self, ref: str) -> str | None:
        """The stored name of an issue. GitHub ignores case in owner and repository names."""
        return next((r for r in self.state["issues"] if r.lower() == ref.lower()), None)

    def issue_json(self, ref: str) -> dict:
        issue = self.state["issues"][ref]
        repo, number = ref.split("#")
        return {
            "number": int(number),
            "node_id": f"node-{ref}",
            "title": issue["title"],
            "body": issue["body"],
            "state": issue["state"],
            "state_reason": issue["state_reason"],
            "labels": [{"name": name} for name in issue["labels"]],
            "html_url": url_of(ref),
            "url": f"https://api.github.com/repos/{repo}/issues/{number}",
            "repository_url": f"https://api.github.com/repos/{repo}",
        }

    def add_comment(
        self, ref: str, body: str, login: str, *, edited: bool = False, at: str | None = None
    ) -> dict:
        self.state["seq"] += 1
        seq = self.state["seq"]
        created = at or (datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=seq)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        comment = {
            "id": seq,
            "body": body,
            "user": {"login": login},
            "created_at": created,
            "updated_at": "2026-12-24T23:59:59Z" if edited else created,
            "html_url": f"{url_of(ref)}#issuecomment-{seq}",
        }
        self.state["comments"].setdefault(ref, []).append(comment)
        return comment

    # -- GraphQL (viewer and board listing only) --------------------------------

    def _graphql(self, payload: dict, fields: dict) -> tuple[int, str, str]:
        query = payload.get("query") or fields.get("query") or ""
        variables = payload.get("variables") or {
            k: v for k, v in (fields or payload).items() if k != "query"
        }
        self.state["graphql"].append({"query": query, "variables": variables})
        if "mutation" in query:
            self.state["violations"].append(["graphql", query])
            return 1, "", "fake gh: mutations are forbidden\n"
        data: dict = {}
        if "viewer" in query:
            data["viewer"] = {"login": self.state["login"]}
        if "projectV2" in query:
            number = str(variables.get("number", ""))
            if number in self.state["fail_boards"]:
                return self._error(502, "Bad Gateway")
            cursor = variables.get("cursor") or variables.get("after")
            start = int(cursor) if cursor else 0
            refs = self.state["boards"].get(number, [])
            size = self.state["page_size"]
            end = start + size
            data["organization"] = {
                "projectV2": {
                    "id": f"board-{number}",
                    "number": int(number or 0),
                    "title": f"Board {number}",
                    "items": {
                        "totalCount": len(refs),
                        "pageInfo": {
                            "hasNextPage": end < len(refs),
                            "endCursor": str(end) if end < len(refs) else None,
                        },
                        "nodes": [self._item(number, ref, query) for ref in refs[start:end]],
                    },
                }
            }
        if not data:
            return 1, "", "fake gh: unsupported GraphQL query; read issues through REST\n"
        return 0, json.dumps({"data": data}), ""

    def _item(self, number: str, ref: str, query: str = "") -> dict:
        issue = self.state["issues"][ref]
        repo, issue_number = ref.split("#")
        owner, name = repo.split("/")
        status_at = self.state["status"].get(f"{number}|{ref}", RECENT)
        # Item and issue timestamps are deliberately not the status timestamp.
        old = status_at is not None and status_at < "2026-12-01"
        other = "2026-12-24T00:00:00Z" if old else "2026-01-01T00:00:00Z"
        value = None
        if status_at is not None:
            value = {"name": STATUS, "updatedAt": status_at, "field": {"name": "Status"}}
        comments = [
            {
                "body": c["body"],
                "url": c["html_url"],
                "author": c["user"],
                "createdAt": c["created_at"],
                "updatedAt": c["updated_at"],
                "lastEditedAt": c["updated_at"] if c["updated_at"] != c["created_at"] else None,
                "includesCreatedEdit": False,
            }
            for c in self.state["comments"].get(ref, [])
        ]
        return {
            "id": f"item-{number}-{ref}",
            "type": "ISSUE",
            "createdAt": other,
            "updatedAt": other,
            "status": value,
            "fieldValueByName": value,
            "fieldValues": {"nodes": [value] if value else []},
            "content": {
                "__typename": "Issue",
                "number": int(issue_number),
                "title": issue["title"],
                "body": issue["body"],
                "url": url_of(ref),
                "state": issue["state"].upper(),
                "stateReason": (issue["state_reason"] or "").upper() or None,
                "createdAt": other,
                "updatedAt": other,
                "repository": {"name": name, "nameWithOwner": repo, "owner": {"login": owner}},
                "labels": {"nodes": [{"name": label} for label in issue["labels"]]},
                "comments": _connection(comments, query),
            },
        }


# -- a real sandbox the tests control -------------------------------------------------

SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")


def seatbelt(
    outside: Path,
    inside: Path | None = None,
    *,
    writes: bool = False,
    reads: bool = False,
    network: bool = False,
) -> list[str]:
    """A ``sandbox-exec`` prefix. Each flag set to True leaves that one hole open.

    The network hole reaches this machine only, so no test can contact another host.
    """
    rules = ["(version 1)", "(allow default)", "(deny network*)"]
    if network:
        rules.append('(allow network* (remote ip "localhost:*"))')
    if not writes:
        rules += ["(deny file-write*)", '(allow file-write* (subpath "/dev"))']
    if not reads:
        rules.append(f'(deny file-read-data (subpath "{outside.resolve()}"))')
        if inside:
            rules.append(f'(allow file-read-data (subpath "{inside.resolve()}"))')
    return [str(SANDBOX_EXEC), "-p", "".join(rules)]


def _connection(comments: list, query: str) -> dict:
    """``comments(last: N)`` or ``(first: N)`` as GitHub cuts it."""
    asked = re.search(r"comments\s*\(\s*(last|first)\s*:\s*(\d+)", query)
    end, size = (asked[1], int(asked[2])) if asked else ("last", 100)
    cut = len(comments) > size
    return {
        "totalCount": len(comments),
        "pageInfo": {
            "hasPreviousPage": cut and end == "last",
            "hasNextPage": cut and end == "first",
        },
        "nodes": comments[-size:] if end == "last" else comments[:size],
    }


# -- reviewer answers ------------------------------------------------------------


def finding(problem: str = "The cause is wrong.", *, stops_work: bool = True) -> dict:
    return {
        "problem": problem,
        "evidence": "src/summary.py:10 filters the row",
        "fix": "Name the real filter.",
        "stops_work": stops_work,
    }


def checks(failed: bool = False) -> list[dict]:
    """All eight checks with notes. A failed one needs a finding beside it."""
    return [
        {
            "check": n,
            "outcome": "fail" if failed and n == 1 else "pass",
            "note": f"Read the code for check {n}.",
        }
        for n in range(1, 9)
    ]


def _complete(value: str, extra: dict) -> dict:
    """Findings and checks that agree with the verdict, unless the test sets them itself."""
    findings = extra.get("findings")
    if findings is None:
        findings = [finding()] if value != "ready" and not extra.get("questions") else []
    failed = value != "ready" and bool(findings)
    return {"findings": findings, "checks_with_outcome": checks(failed)}


def verdict(ref: str, value: str = "ready", **extra) -> dict:
    entry = {
        "issue": full(ref),
        "verdict": value,
        "questions": [],
        "dependencies": [],
        **_complete(value, extra),
    }
    return {**entry, **extra}


def record(ref: str, fingerprint: str, value: str = "ready", **extra) -> dict:
    ref = full(ref)
    repo = ref.split("#")[0]
    base = {
        "schemaVersion": 1,
        "issue": ref,
        "verdict": value,
        "questions": [],
        "dependencies": [],
        "set": [ref],
        "round": 1,
        "reviewer": {"company": "OpenAI", "model": "gpt-6.3-astra", "effort": "high"},
        "commits": {repo: sha_of(repo)},
        "auditedAt": "2026-12-22T10:00:00Z",
        "fingerprint": fingerprint,
        **_complete(value, extra),
    }
    return {**base, **extra}


def raw_record(entry: object, *, fence: str = "```json") -> str:
    """A record comment written by hand, so a broken one needs no help from the module."""
    return f"{HEADING}\n\n**Revision.** abc\n\n{fence}\n{json.dumps(entry)}\n```\n"


# -- executables ------------------------------------------------------------------

_GH = """#!{python}
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, {tests!r})
from issue_audit_fakes import gh_main
gh_main({state!r})
"""

_REVIEWER = """#!{python}
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, {tests!r})
from issue_audit_fakes import reviewer_main
reviewer_main({name!r}, {config!r})
"""


def gh_main(state_path: str) -> None:
    with open(state_path, "r+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        fake = FakeGitHub(json.load(handle))
        stdin = sys.stdin.read() if "--input" in sys.argv else None
        code, out, err = fake.handle(sys.argv[1:], stdin)
        handle.seek(0)
        handle.truncate()
        json.dump(fake.state, handle)
    sys.stdout.write(out)
    sys.stderr.write(err)
    raise SystemExit(code)


_VALUE_OPTIONS = {
    "-c",
    "--config",
    "--enable",
    "--disable",
    "-C",
    "--cd",
    "-P",
    "--permissions-profile",
    "--sandbox-state-json",
    "--sandbox-state-readable-root",
}


def _sandboxed_command(args: list[str]) -> list[str]:
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            return args[index + 1 :]
        if arg in _VALUE_OPTIONS:
            index += 2
        elif arg.startswith("-") or arg in ("macos", "seatbelt"):
            index += 1
        else:
            return args[index:]
    return []


def _settings(args: list[str]) -> dict | None:
    """The ``--settings`` given to the fake, read while the reviewer is still running."""
    values = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--settings"]
    values += [a.partition("=")[2] for a in args if a.startswith("--settings=")]
    if not values:
        return None
    text = values[-1]
    if not text.lstrip().startswith("{"):
        text = Path(text).read_text(encoding="utf-8")
    return json.loads(text)


def reviewer_main(name: str, config_path: str) -> None:
    """A fake ``codex`` or ``claude``. Its ``codex sandbox`` contains nothing."""
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    args = sys.argv[1:]
    if args in (["--version"], ["-V"]):
        print("codex-cli 0.180.0" if name == "codex" else "2.1.0 (Claude Code)")
        return
    sandbox = name == "codex" and "sandbox" in args[:1]
    stdin = "" if sandbox or sys.stdin.isatty() else sys.stdin.read()
    call = {"name": name, "argv": args, "stdin": stdin, "settings": _settings(args)}
    with open(config["log"], "a", encoding="utf-8") as log:
        log.write(json.dumps(call) + "\n")
    if sandbox:
        if config["sandbox"] == "broken":
            raise SystemExit(71)
        command = _sandboxed_command(args[1:])
        if command and config["sandbox"] == "contained":
            command = [*seatbelt(outside=Path(tempfile.gettempdir()), inside=Path.cwd()), *command]
        raise SystemExit(subprocess.run(command, check=False).returncode if command else 71)
    if config.get("child"):
        quiet = subprocess.DEVNULL if config["child"] == "detached" else None
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdin=subprocess.DEVNULL,
            stdout=quiet,
            stderr=quiet,
        )
        Path(config["child_pid"]).write_text(str(child.pid), encoding="utf-8")
    if config["sleep"]:
        time.sleep(config["sleep"])
    if config.get("exit"):
        raise SystemExit(config["exit"])
    answer = json.dumps(config["answer"])
    for flag in ("-o", "--output-last-message"):
        if flag in args:
            Path(args[args.index(flag) + 1]).write_text(answer, encoding="utf-8")
    if name == "claude" and "json" in args:
        print(
            json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "structured_output": config["answer"],
                    "result": answer,
                }
            )
        )
    else:
        print(answer)


# -- the world a test runs in -------------------------------------------------------


class World:
    """One test's GitHub, reviewer executables and seam fakes."""

    def __init__(self, tmp_path: Path, monkeypatch):
        self.tmp = tmp_path
        self.monkeypatch = monkeypatch
        self.state_path = tmp_path / "github.json"
        self.config_path = tmp_path / "reviewer.json"
        self.log_path = tmp_path / "reviewer.log"
        self.bin = tmp_path / "bin"
        self.real = tmp_path / "real"
        for folder in (self.bin, self.real, tmp_path / "home", tmp_path / "no-sdlc"):
            folder.mkdir()
        self._save(empty_state())
        self.config = {"log": str(self.log_path), "sandbox": "open", "sleep": 0, "answer": {}}
        self._save_config()
        self._script(
            self.bin / "gh",
            _GH.format(python=sys.executable, tests=str(TESTS), state=str(self.state_path)),
        )
        for name in ("codex", "claude"):
            target = self.real / f"{name}-binary"
            self._script(
                target,
                _REVIEWER.format(
                    python=sys.executable,
                    tests=str(TESTS),
                    name=name,
                    config=str(self.config_path),
                ),
            )
            (self.bin / name).symlink_to(target)
        monkeypatch.setenv("PATH", f"{self.bin}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("INFIQUETRA_SDLC_PATH", str(tmp_path / "no-sdlc"))
        monkeypatch.setenv("INFIQUETRA_SDLC_SCHEMA_OFFLINE", "1")
        monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
        monkeypatch.setenv("GH_CONFIG_DIR", "/nonexistent-issue-audit-tests")
        for var in ("GH_TOKEN", "GITHUB_TOKEN", "GH_HOST", "GH_ENTERPRISE_TOKEN"):
            monkeypatch.delenv(var, raising=False)
        self.reviews: list[dict] = []
        self.proofs: list[Path] = []
        self.fetches: list[tuple[str, Path]] = []
        self.events: list[str] = []
        self.during_review = None

    def _script(self, path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def _save(self, state: dict) -> None:
        self.state_path.write_text(json.dumps(state), encoding="utf-8")

    def _save_config(self) -> None:
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")

    def configure(self, **values) -> None:
        self.config.update(values)
        self._save_config()

    def tool_calls(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in self.log_path.read_text().splitlines()]

    # -- GitHub ----------------------------------------------------------------

    @property
    def github(self) -> dict:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def change(self, edit) -> None:
        state = self.github
        edit(state)
        self._save(state)

    def issue(
        self,
        ref: str,
        *,
        title: str | None = None,
        body: str | None = VALID_BODY,
        labels: tuple[str, ...] = ("defect",),
        state: str = "open",
        state_reason: str | None = None,
    ) -> str:
        ref = full(ref)
        entry = {
            "title": title or f"[DEFECT] Example {ref.split('/')[-1]}",
            "body": body,
            "labels": list(labels),
            "state": state,
            "state_reason": state_reason,
        }
        self.change(lambda s: s["issues"].__setitem__(ref, entry))
        return ref

    def set_issue(self, ref: str, **values) -> None:
        self.change(lambda s: s["issues"][full(ref)].update(values))

    def comment(self, ref: str, body: str, *, login: str = LOGIN, edited: bool = False) -> dict:
        state = self.github
        comment = FakeGitHub(state).add_comment(full(ref), body, login, edited=edited)
        self._save(state)
        return comment

    def file_record(
        self, ref: str, value: str = "ready", *, login: str = LOGIN, edited: bool = False, **extra
    ) -> tuple[dict, dict]:
        """Post a record that matches the issue's current text, rendered by the module."""
        audit = load()
        issue = self.github["issues"][full(ref)]
        entry = record(ref, audit.fingerprint(issue["title"], issue["body"] or ""), value, **extra)
        return entry, self.comment(ref, audit.render_record(entry), login=login, edited=edited)

    def board(self, number: int, *refs: str, status_at: str | None = "") -> None:
        """``status_at=None`` gives a card with no status time."""

        def edit(state):
            state["boards"].setdefault(str(number), []).extend(full(r) for r in refs)
            for ref in refs:
                if status_at != "":
                    state["status"][f"{number}|{full(ref)}"] = status_at

        self.change(edit)

    @property
    def posts(self) -> list[dict]:
        return self.github["writes"]

    def records_posted(self) -> dict[str, dict]:
        audit = load()
        posted = {}
        for write in self.posts:
            assert write["issue"] not in posted, f"two records posted on {write['issue']}"
            posted[write["issue"]] = audit.parse_record(write["body"])
        return posted

    # -- seams of run_audit ------------------------------------------------------

    def seams(self, *answers: dict, prove: bool = True):
        """Fake ``fetch_repo``, ``run_reviewer`` and (unless ``prove=False``) the proof."""
        audit = load()

        def fetch_repo(repo, dest):
            dest = Path(dest)
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "SENTINEL.txt").write_text(f"sentinel for {repo}\n", encoding="utf-8")
            self.fetches.append((repo, dest.resolve()))
            return sha_of(repo)

        def prove_contained(command_builder, folder):
            assert callable(command_builder)
            self.events.append("prove")
            self.proofs.append(Path(folder).resolve())

        def run_reviewer(reviewer, folder, prompt, schema_path, timeout, max_budget_usd=None):
            self.events.append("review")
            folder = Path(folder).resolve()
            files = [p for p in sorted(folder.rglob("*")) if p.is_file()]
            self.reviews.append(
                {
                    "reviewer": reviewer,
                    "folder": folder,
                    "prompt": prompt,
                    "schema": Path(schema_path).read_text(encoding="utf-8"),
                    "timeout": timeout,
                    "budget": max_budget_usd,
                    "files": "\n".join(p.read_text(encoding="utf-8") for p in files),
                }
            )
            if self.during_review:
                self.during_review()
            return {"issues": list(answers)}

        self.monkeypatch.setattr(audit, "fetch_repo", fetch_repo)
        self.monkeypatch.setattr(audit, "run_reviewer", run_reviewer)
        if prove:
            self.monkeypatch.setattr(audit, "prove_contained", prove_contained)
        return audit

    # -- the CLI as a user runs it ----------------------------------------------

    def cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "HOME": str(self.tmp / "home")}
        return subprocess.run(
            [sys.executable, "-B", str(MANAGER), *args],
            capture_output=True,
            text=True,
            env=env,
            cwd=self.tmp,
            timeout=60,
            check=False,
        )


def load():
    """Import ``issue_audit`` when a test first needs it, so each test fails on its own."""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    return importlib.import_module("issue_audit")
