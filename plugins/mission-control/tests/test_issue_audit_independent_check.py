"""The faults the first independent check of 25 December 2026 found in the issue audit."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from issue_audit_fakes import World, load  # noqa: E402

GOOD = "infiquetra/alpha#1"
NOT_READ = "GitHub could not be read"


def rows(result: dict) -> dict[str, dict]:
    return {row["issue"]: row for row in result["issues"]}


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


@pytest.fixture
def audited(world):
    world.issue(GOOD)
    world.file_record(GOOD)
    return world


# -- 1. every board --------------------------------------------------------------------------


def older_list(world, monkeypatch, *numbers: int) -> None:
    """A local infiquetra-sdlc checkout whose board list is not the plugin's."""
    folder = world.tmp / "older-sdlc"
    (folder / "config").mkdir(parents=True)
    projects = {f"board-{n}": {"number": n, "name": f"Local {n}"} for n in numbers}
    (folder / "config" / "project-mappings.json").write_text(json.dumps({"projects": projects}))
    monkeypatch.setenv("INFIQUETRA_SDLC_PATH", str(folder))


def test_the_list_reads_the_boards_of_both_lists_and_names_them(audited, monkeypatch):
    older_list(audited, monkeypatch, 4, 99)
    audited.issue("beta#2")
    audited.issue("beta#3")
    audited.board(26, "beta#2")  # Only the plugin's own list has board 26.
    audited.board(99, "beta#3")  # Only the local list has board 99.
    result = load().list_unaudited()
    assert set(rows(result)) == {"infiquetra/beta#2", "infiquetra/beta#3"}
    boards = {board["number"]: board["name"] for board in result["boards"]}
    assert {4, 26, 99} <= set(boards)
    assert boards[26] == "Quality Assurance" and boards[99] == "Local 99"
    assert [b["number"] for b in result["boards"]] == sorted(boards), "each board once"


def test_the_printed_list_names_the_boards(audited, monkeypatch):
    older_list(audited, monkeypatch, 99)
    done = audited.cli("issue", "audit-list")
    assert done.returncode == 0, done.stderr
    assert "Quality Assurance (26)" in done.stdout and "Local 99 (99)" in done.stdout


# -- 2 and 3. one bad reference, and its true reason -----------------------------------------


@pytest.mark.parametrize(
    "bad, why",
    [
        ("alpha#x", "not written as repo#number"),
        ("alpha", "not written as repo#number"),
        ("", "not written as repo#number"),
        ("https://github.com/infiquetra/alpha/issues/1", "not written as repo#number"),
        ("octocat/hello-world#1", "outside the infiquetra organization"),
        ("alpha#404", "not found"),
    ],
)
def test_a_bad_reference_spoils_only_itself(audited, bad, why):
    done = audited.cli("--format", "json", "issue", "audit-check", "--issue", bad, GOOD)
    assert done.returncode == 1
    found = json.loads(done.stdout)["issues"]
    assert [row["state"] for row in found] == ["could_not_check", "valid"], done.stdout
    assert found[0]["issue"] in (bad, f"infiquetra/{bad}")
    assert why in found[0]["reason"] and NOT_READ not in found[0]["reason"]


def test_a_moved_issue_and_a_pull_request_say_so(audited, monkeypatch):
    audit = load()
    audited.issue("beta#2")
    audited.issue("beta#3")
    real, new_home = audit.sdlc._rest_get, "https://github.com/infiquetra/gamma/issues/9"

    def answer(path):
        issue = real(path)
        if path.endswith("beta/issues/2"):
            issue["html_url"] = new_home
        if path.endswith("beta/issues/3"):
            issue["pull_request"] = {"url": "x"}
        return issue

    monkeypatch.setattr(audit.sdlc, "_rest_get", answer)
    found = rows(audit.check_issues(["beta#2", "beta#3", GOOD]))
    assert found["infiquetra/beta#2"]["reason"] == f"it has moved to {new_home}"
    assert found["infiquetra/beta#3"]["reason"] == "it is a pull request, not an issue"
    assert found[GOOD]["state"] == "valid"


def test_a_bad_reference_keeps_its_reason_when_github_is_unreachable(audited):
    audited.change(lambda state: state.__setitem__("outage", "signed-out"))
    found = rows(load().check_issues(["alpha#x", GOOD]))
    assert "repo#number" in found["alpha#x"]["reason"]
    assert found[GOOD]["reason"].startswith(NOT_READ)


def test_a_failed_connection_reads_the_same_for_every_issue(audited, monkeypatch):
    audit = load()

    def refuse(path):
        cause = "dial tcp 127.0.0.1:1: connect: connection refused"
        raise audit.sdlc.GhApiError(
            f'gh command failed: Get "https://api.github.com/{path}": {cause}'
        )

    monkeypatch.setattr(audit.sdlc, "_rest_get", refuse)
    reasons = {row["reason"] for row in audit.check_issues(["beta#2", GOOD])["issues"]}
    assert reasons == {f"{NOT_READ}: dial tcp 127.0.0.1:1: connect: connection refused"}


def test_an_answer_that_makes_no_sense_is_not_called_a_failed_connection(audited):
    audited.change(lambda state: state["garble_issues"].append(GOOD))
    [row] = load().check_issues([GOOD])["issues"]
    assert row["state"] == "could_not_check"
    assert not re.search(NOT_READ, row["reason"]), row["reason"]


def test_a_run_still_refuses_a_bad_reference_and_names_it(audited):
    done = audited.cli("issue", "audit-run", "--dry-run", "--issue", "alpha#x", GOOD)
    assert done.returncode == 2 and "alpha#x" in done.stderr
    done = audited.cli("issue", "audit-run", "--dry-run", "--issue", "alpha#404", GOOD)
    assert (
        done.returncode == 1 and "infiquetra/alpha#404 was not found" in done.stderr + done.stdout
    )
