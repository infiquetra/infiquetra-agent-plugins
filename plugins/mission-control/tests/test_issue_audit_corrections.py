"""Issue audit: "Corrections after the code review of 25 December 2026" (AUDIT-BUILD-SPEC.md).

The names and seams are those at the top of ``test_issue_audit.py``. Added here:

* Visibility is read with ``GET repos/{owner}/{repo}``. A visibility that cannot be read refuses.
* ``skipped`` also names an issue that was posted and not found again, with a reason that says
  the result is "uncertain".
* The batch example in ``sdlc-operator.md`` is run as written, with ``<N>``, ``<repo>`` and
  ``<board>`` filled in, ``$SCRIPT`` standing for ``sdlc_manager.py`` and a harmless ``gh``.

A few tests are guards that the corrections must not break, so they pass before the change. Their
names begin with ``test_guard_``.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from issue_audit_fakes import (  # noqa: E402
    VALID_BODY,
    World,
    finding,
    load,
    raw_record,
    record,
    verdict,
)

A, B = "infiquetra/alpha#1", "infiquetra/beta#2"
PACKAGE = Path(__file__).resolve().parents[1]
ADAPTER = PACKAGE / "com.infiquetra.claude"


@pytest.fixture
def world(tmp_path, monkeypatch):
    made = World(tmp_path, monkeypatch)
    yield made
    assert made.github["violations"] == [], "wrote something other than a comment to GitHub"


@pytest.fixture
def pair(world):
    world.issue(A)
    world.issue(B, labels=("enhancement",))
    return world


def state_of(ref: str = A) -> str:
    (entry,) = load().check_issues([ref])["issues"]
    return entry["state"]


def states(*refs: str) -> list[dict]:
    return load().check_issues(list(refs))["issues"]


def answers() -> tuple[dict, dict]:
    return verdict(A), verdict(B)


def run_main(monkeypatch, capsys, *args: str) -> tuple[object, str, str]:
    """``sdlc_manager.py`` in this process: exit code, standard output, standard error."""
    manager = importlib.import_module("sdlc_manager")
    monkeypatch.setattr(sys, "argv", ["sdlc_manager.py", *args])
    try:
        manager.main()
        code: object = 0
    except SystemExit as exc:
        code = exc.code or 0
    captured = capsys.readouterr()
    return code, captured.out, captured.err


RUN = ("issue", "audit-run", "--issue", "alpha#1", "--issue", "beta#2")


# -- 1. one rule for a complete record ------------------------------------------------------


def stored(world, entry_edit: Callable[[dict], object]) -> str:
    """The state after filing a complete record for A that ``entry_edit`` has changed."""
    world.issue(A)
    issue = world.github["issues"][A]
    entry = record(A, load().fingerprint(issue["title"], issue["body"]))
    entry_edit(entry)
    world.comment(A, raw_record(entry))
    return state_of()


def checks_edit(change: Callable[[list], object]) -> Callable[[dict], object]:
    return lambda entry: change(entry["checks_with_outcome"])


BROKEN_RECORDS: dict[str, Callable[[dict], object]] = {
    "seven-checks": checks_edit(lambda c: c.pop()),
    "one-check-twice": checks_edit(lambda c: c.append(dict(c[0]))),
    "no-outcome": checks_edit(lambda c: c[2].pop("outcome")),
    "unknown-outcome": checks_edit(lambda c: c[2].update(outcome="maybe")),
    "no-note": checks_edit(lambda c: c[2].pop("note")),
    "empty-note": checks_edit(lambda c: c[2].update(note="")),
    "no-company": lambda e: e["reviewer"].pop("company"),
    "no-model": lambda e: e["reviewer"].pop("model"),
    "empty-effort": lambda e: e["reviewer"].update(effort=""),
    "not-in-its-own-set": lambda e: e.update(set=[B]),
    "no-commit": lambda e: e.update(commits={}),
    "only-another-repositorys-commit": lambda e: e.update(commits={"infiquetra/beta": "a" * 40}),
    "failed-check-without-finding": checks_edit(lambda c: c[0].update(outcome="fail")),
    "failed-check-with-only-a-question": lambda e: (
        e["checks_with_outcome"][0].update(outcome="fail"),
        e.update(verdict="not ready", questions=["Which?"]),
    ),
    "ready-with-a-stopping-finding": lambda e: e.update(findings=[finding()]),
    "ready-with-a-question": lambda e: e.update(questions=["Which?"]),
    "not-ready-with-nothing": lambda e: e.update(verdict="not ready"),
}


@pytest.mark.parametrize("edit", BROKEN_RECORDS.values(), ids=BROKEN_RECORDS)
def test_a_stored_record_that_breaks_the_rule_could_not_be_checked(world, edit):
    assert stored(world, edit) == "could_not_check"


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        (lambda e: None, "valid"),
        (lambda e: e["reviewer"].update(company="Google", model="gemini-3-pro"), "valid"),
        (lambda e: e["reviewer"].update(company="google", model="gemini-3-pro"), "valid"),
        (checks_edit(lambda c: c[6].update(outcome="not applicable")), "valid"),
        (lambda e: e.update(findings=[finding(stops_work=False)]), "valid"),
        (lambda e: e.update(verdict="not ready", questions=["Which?"]), "waiting_for_jeff"),
    ],
    ids=[
        "complete",
        "google-authoring-session",
        "google-lower-case",
        "not-applicable",
        "small-finding",
        "not-ready-with-a-question",
    ],
)
def test_guard_a_record_that_keeps_the_rule_is_read(world, edit, expected):
    assert stored(world, edit) == expected


def answer_edit(change: Callable[[dict], object]) -> dict:
    entry = verdict(A)
    change(entry)
    return entry


BROKEN_ANSWERS: dict[str, Callable[[dict], object]] = {
    name: BROKEN_RECORDS[name]
    for name in (
        "one-check-twice",
        "no-outcome",
        "unknown-outcome",
        "no-note",
        "empty-note",
        "failed-check-without-finding",
        "failed-check-with-only-a-question",
        "not-ready-with-nothing",
    )
}


@pytest.mark.parametrize("edit", BROKEN_ANSWERS.values(), ids=BROKEN_ANSWERS)
def test_an_answer_that_breaks_the_rule_records_nothing(pair, edit):
    audit = pair.seams(answer_edit(edit), verdict(B))
    with pytest.raises(RuntimeError):
        audit.run_audit([A, B])
    assert pair.posts == []


def test_a_repository_without_a_commit_records_nothing(pair, monkeypatch):
    audit = pair.seams(*answers())
    real = audit.fetch_repo

    def fetch_repo(repo, dest):
        real(repo, dest)
        return ""

    monkeypatch.setattr(audit, "fetch_repo", fetch_repo)
    try:
        audit.run_audit([A, B])
    except RuntimeError:
        pass  # refusing the run and skipping each issue both record nothing
    assert pair.posts == []


@pytest.mark.parametrize(
    ("extra", "expected"),
    [({"findings": [finding()]}, "not_ready"), ({"questions": ["Which?"]}, "waiting_for_jeff")],
    ids=["stopping-finding", "question"],
)
def test_guard_ready_beside_a_finding_or_question_is_recorded_as_not_ready(world, extra, expected):
    world.issue(A)
    audit = world.seams(verdict(A, "ready", **extra))
    audit.run_audit([A])
    assert world.records_posted()[A]["verdict"] == "not ready"
    assert state_of() == expected


# -- 2. a damaged newer record never revives an older one -----------------------------------


def older_ready(world) -> str:
    world.issue(A)
    world.file_record(A)
    assert state_of() == "valid"
    return load().fingerprint(world.github["issues"][A]["title"], VALID_BODY)


@pytest.mark.parametrize(
    ("opening", "closing"),
    [("```json   ", "```"), ("```JSON", "```"), ("``` json", "```"), ("~~~json", "~~~")],
    ids=["spaces-after", "capitals", "space-before", "tildes"],
)
def test_a_newer_record_in_any_json_fence_counts(world, opening, closing):
    newer = record(A, older_ready(world), "not ready")
    body = raw_record(newer, fence=opening)
    world.comment(A, body[: body.rindex("```")] + closing + "\n")
    assert state_of() in ("not_ready", "could_not_check")


@pytest.mark.parametrize("second", ["ready", "not ready"], ids=["same", "conflicting"])
def test_two_json_blocks_in_one_record_could_not_be_checked(world, second):
    fingerprint = older_ready(world)
    body = raw_record(record(A, fingerprint))
    body += f"\n```json\n{json.dumps(record(A, fingerprint, second))}\n```\n"
    world.comment(A, body)
    assert state_of() == "could_not_check"


# -- 3. the last read before posting repeats the whole check ---------------------------------

CHANGES = {
    "closed-as-completed": {"state": "closed", "state_reason": "completed"},
    "closed-as-not-planned": {"state": "closed", "state_reason": "not_planned"},
    "became-an-exploration": {"labels": ["exploration"]},
    "lost-its-type-label": {"labels": []},
    "new-validator-error": {"labels": ["enhancement", "risk:high"]},
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES)
def test_an_issue_that_no_longer_qualifies_at_posting_gets_no_record(pair, change):
    audit = pair.seams(*answers())
    pair.during_review = lambda: pair.set_issue(B, **change)
    result = audit.run_audit([A, B])
    assert set(pair.records_posted()) == {A}
    assert [r["issue"] for r in result["records"]] == [A]
    (skipped,) = result["skipped"]
    assert skipped["issue"] == B and skipped["reason"].strip()


def test_guard_another_audited_label_at_posting_still_records(pair):
    audit = pair.seams(*answers())
    pair.during_review = lambda: pair.set_issue(B, labels=["capability"])
    audit.run_audit([A, B])
    assert set(pair.records_posted()) == {A, B}


# -- 4. read back after posting --------------------------------------------------------------


@pytest.mark.parametrize("trouble", ["drop_posts", "hide_after_post"])
def test_a_record_that_cannot_be_found_again_is_uncertain(pair, trouble):
    pair.change(lambda s: s[trouble].append(B))
    audit = pair.seams(*answers())
    result = audit.run_audit([A, B])
    assert [r["issue"] for r in result["records"]] == [A]
    (skipped,) = result["skipped"]
    assert skipped["issue"] == B
    assert "uncertain" in skipped["reason"].lower()


@pytest.mark.parametrize("trouble", ["drop_posts", "hide_after_post"])
def test_an_uncertain_result_exits_one_and_says_so(pair, monkeypatch, capsys, trouble):
    pair.change(lambda s: s[trouble].append(B))
    pair.seams(*answers())
    code, out, err = run_main(monkeypatch, capsys, *RUN)
    assert code == 1, out + err
    assert "uncertain" in (out + err).lower() and "beta#2" in out + err


# -- 5. public and private are never mixed ---------------------------------------------------


def related(world, link: str, ref: str) -> None:
    """Make ``infiquetra/gamma#70`` the parent or the blocker of ``ref``."""
    world.issue("gamma#70", title="PRIVATE-TITLE")
    value: object = "infiquetra/gamma#70"
    if link == "blocked_by":
        value = [value]
    world.change(lambda s: s[link].__setitem__(ref, value))


def refused(world, audit, refs: list[str]) -> str:
    with pytest.raises(RuntimeError) as failure:
        audit.run_audit(refs)
    assert world.reviews == [], "the reviewer was started"
    assert world.posts == []
    return str(failure.value)


def test_a_public_and_a_private_issue_are_not_audited_together(pair):
    pair.change(lambda s: s["private"].append("infiquetra/beta"))
    message = refused(pair, pair.seams(*answers()), [A, B])
    assert "beta#2" in message and "separate" in message.lower(), message


@pytest.mark.parametrize("link", ["parents", "blocked_by"], ids=["parent", "blocker"])
def test_a_private_parent_or_blocker_of_a_public_issue_is_refused(world, link):
    world.issue(A)
    related(world, link, A)
    world.change(lambda s: s["private"].append("infiquetra/gamma"))
    message = refused(world, world.seams(verdict(A)), [A])
    assert "gamma" in message, message


def test_a_visibility_that_cannot_be_read_refuses(pair):
    pair.change(lambda s: s["fail"].append("repos/infiquetra/beta "))
    refused(pair, pair.seams(*answers()), [A, B])


def test_guard_an_all_private_run_is_allowed(pair):
    related(pair, "parents", A)
    pair.change(lambda s: s["blocked_by"].__setitem__(B, ["infiquetra/gamma#70"]))
    repos = [f"infiquetra/{name}" for name in ("alpha", "beta", "gamma")]
    pair.change(lambda s: s["private"].extend(repos))
    audit = pair.seams(*answers())
    audit.run_audit([A, B])
    assert set(pair.records_posted()) == {A, B}
    assert "PRIVATE-TITLE" in pair.reviews[0]["files"]


# -- 6. a failure on one issue never hides what was posted -----------------------------------


def break_second(world, trouble: str) -> None:
    """Break B in a way that is not an ordinary GitHub error."""
    if trouble == "post-answer-unreadable":
        world.change(lambda s: s["garble_posts"].append(B))
    else:
        world.during_review = lambda: world.change(lambda s: s["garble_issues"].append(B))


TROUBLES = ["post-answer-unreadable", "reread-answer-incomplete"]


@pytest.mark.parametrize("trouble", TROUBLES)
def test_any_kind_of_error_on_one_issue_keeps_what_was_posted(pair, trouble):
    audit = pair.seams(*answers())
    break_second(pair, trouble)
    result = audit.run_audit([A, B])
    assert [r["issue"] for r in result["records"]] == [A]
    assert [s["issue"] for s in result["skipped"]] == [B]


@pytest.mark.parametrize("trouble", TROUBLES)
def test_the_command_still_reports_what_was_posted(pair, monkeypatch, capsys, trouble):
    pair.seams(*answers())
    break_second(pair, trouble)
    code, out, err = run_main(monkeypatch, capsys, "--format", "json", *RUN)
    assert code == 1, out + err
    result = json.loads(out)
    assert [r["issue"] for r in result["records"]] == [A]
    assert [s["issue"] for s in result["skipped"]] == [B]


# -- 7. the reviewer's children are stopped --------------------------------------------------


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("name", ["codex", "claude"])
@pytest.mark.parametrize(
    ("child", "status"),
    [("detached", 0), ("holding", 0), ("detached", 3)],
    ids=["exits-first", "child-keeps-the-pipes", "exits-with-an-error"],
)
def test_a_child_the_reviewer_leaves_behind_is_stopped(world, tmp_path, name, child, status):
    folder, schema, pid_file = tmp_path / "run", tmp_path / "schema.json", tmp_path / "child.pid"
    folder.mkdir()
    schema.write_text("{}", encoding="utf-8")
    world.configure(child=child, child_pid=str(pid_file), exit=status, answer={"issues": []})
    audit = load()
    pid = None
    try:
        try:
            audit.run_reviewer(name, folder, "prompt", schema, 5, max_budget_usd=1.0)
        except RuntimeError:
            pass
        pid = int(pid_file.read_text(encoding="utf-8"))
        deadline = time.monotonic() + 3
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not alive(pid), "the reviewer's child is still running"
    finally:
        if pid is None and pid_file.exists():
            pid = int(pid_file.read_text(encoding="utf-8"))
        if pid is not None and alive(pid):
            os.kill(pid, signal.SIGKILL)  # the sleeping child this test's fake started


# -- 8. say why GitHub could not be asked ----------------------------------------------------

WHY = {
    "signed-out": r"signed out|not signed in|gh auth login",
    "rate-limit": r"rate limit",
    "timeout": r"timed out|timeout|time out",
    "gh-missing": r"gh\b.{0,40}(not (found|installed)|missing)|install\b.{0,40}\bgh\b",
}


def cut_off(world, monkeypatch, cause: str) -> None:
    if cause == "timeout":
        real = subprocess.run

        def run(argv, *args, **kwargs):
            if Path(str(argv[0])).name == "gh":
                raise subprocess.TimeoutExpired(argv, 60)
            return real(argv, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", run)
    elif cause == "gh-missing":
        empty = world.tmp / "no-programs"
        empty.mkdir()
        monkeypatch.setenv("PATH", str(empty))
    else:
        world.change(lambda s: s.__setitem__("outage", cause))


@pytest.mark.parametrize("cause", WHY)
def test_each_issue_says_why_github_could_not_be_asked(pair, monkeypatch, cause):
    load()
    cut_off(pair, monkeypatch, cause)
    entries = states(A, B)
    assert [e["state"] for e in entries] == ["could_not_check"] * 2
    for entry in entries:
        assert re.search(WHY[cause], entry["reason"], re.IGNORECASE), entry["reason"]


@pytest.mark.parametrize("cause", ["signed-out", "rate-limit"])
def test_the_run_and_the_list_say_why_too(pair, monkeypatch, capsys, cause):
    pair.seams(*answers())
    cut_off(pair, monkeypatch, cause)
    code, out, err = run_main(monkeypatch, capsys, *RUN)
    assert code == 1
    assert re.search(WHY[cause], out + err, re.IGNORECASE), out + err
    with pytest.raises(RuntimeError, match=f"(?i){WHY[cause]}"):
        load().list_unaudited()


def test_the_command_answers_for_each_issue_without_gh(world, monkeypatch):
    cut_off(world, monkeypatch, "gh-missing")
    done = world.cli(
        "--format", "json", "issue", "audit-check", "--issue", "alpha#1", "--issue", "beta#2"
    )
    assert done.stdout.strip(), done.stderr
    entries = json.loads(done.stdout)["issues"]
    assert [e["state"] for e in entries] == ["could_not_check"] * 2
    assert done.returncode == 1


# -- 9. what the reviewer is told ------------------------------------------------------------


def sentences(text: str) -> list[str]:
    """Sentences, lower-cased, without Markdown marks. A list item or heading ends one."""
    text = re.sub(r"^```.*?^```", "", text, flags=re.MULTILINE | re.DOTALL)
    blocks = re.split(r"\n\s*\n|\n(?=\s*(?:[-*+] |\d+\. |#|\|))", text)
    found = []
    for block in blocks:
        flat = " ".join(re.sub(r"[`*>]", " ", block).split()).lower()
        found += re.split(r"(?<=[.!?])\s+", flat)
    return found


def has_sentence(text: str, *patterns: str) -> bool:
    return any(all(re.search(p, s) for p in patterns) for s in sentences(text))


def prompt_of(world) -> str:
    world.issue(A)
    world.seams(verdict(A)).run_audit([A])
    return world.reviews[0]["prompt"]


def test_every_decision_for_jeff_goes_in_the_questions(world):
    prompt = prompt_of(world)
    assert not has_sentence(prompt, r"leave it empty when a finding")
    assert has_sentence(prompt, r"question", r"finding", r"\b(also|even)\b"), prompt


def test_something_the_reviewer_cannot_see_fails_its_check(world):
    prompt = prompt_of(world)
    unseen = r"submodule|cannot see|can't see"
    assert has_sentence(prompt, unseen, r"\bfail"), prompt
    assert has_sentence(prompt, unseen, r"\bfinding"), prompt


# -- 10. small ones ----------------------------------------------------------------------------


@pytest.mark.parametrize("amount", ["inf", "1e999"])
def test_the_spending_limit_must_be_finite(pair, monkeypatch, capsys, amount):
    pair.seams(*answers())
    code, out, err = run_main(
        monkeypatch, capsys, *RUN, "--reviewer", "claude", "--max-budget-usd", amount
    )
    assert code != 0, out + err
    assert pair.reviews == [] and pair.posts == []


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        (("exploration", "Defect"), "missing"),
        (("Capability", "exploration"), "missing"),
        (("context-update", "ENHANCEMENT"), "missing"),
        (("Exploration",), "exempt"),
        (("Context-Update",), "exempt"),
    ],
)
def test_labels_ignore_upper_and_lower_case(world, labels, expected):
    world.issue(A, labels=labels)
    assert state_of() == expected


@pytest.mark.parametrize("ref", ["ALPHA#1", "infiquetra/Alpha#1"])
def test_repository_names_ignore_upper_and_lower_case(world, ref):
    world.issue(A)
    world.file_record(A)
    assert state_of(ref) == "valid"


def test_one_issue_named_in_two_cases_is_audited_once(world):
    world.issue(A)
    audit = world.seams(verdict(A))
    audit.run_audit(["alpha#1", "ALPHA#1"])
    assert len(world.posts) == 1


def board_number() -> int:
    mappings = json.loads((PACKAGE / "config/project-mappings.json").read_text(encoding="utf-8"))
    return min(p["number"] for p in mappings["projects"].values())


def test_since_and_a_card_with_no_status_time_is_an_error(world):
    world.board(board_number(), world.issue(A), status_at=None)
    audit = load()
    assert [e["issue"] for e in audit.list_unaudited()["issues"]] == [A]
    with pytest.raises(RuntimeError):
        audit.list_unaudited(since="2026-12-01")


@pytest.mark.parametrize("page_size", [100, 1], ids=["same-page", "across-pages"])
def test_a_board_that_returns_a_card_twice_is_an_error(world, page_size):
    ref = world.issue(A)
    world.change(lambda s: s.__setitem__("page_size", page_size))
    world.board(board_number(), ref, ref)
    audit = load()
    with pytest.raises(RuntimeError):
        audit.list_unaudited()


# -- 11. the instructions --------------------------------------------------------------------

_MANAGER_STUB = """
import json, sys
args = sys.argv[1:]
with open({log!r}, "a") as log:
    log.write(json.dumps(args) + "\\n")
if "audit-check" in args:
    state = {state!r}
    entry = {{"issue": "infiquetra/alpha#5", "state": state, "reason": "stub"}}
    if "json" in args:
        print(json.dumps({{"schemaVersion": 1, "checkedAt": "now", "issues": [entry]}}))
    else:
        print(f"infiquetra/alpha#5: {{state}} (stub)")
    sys.exit(0 if state in ("valid", "exempt", "finished") else 1)
"""


def batch_example() -> str:
    text = (ADAPTER / "agents/sdlc-operator.md").read_text(encoding="utf-8")
    blocks = re.findall(r"^```bash\n(.*?)^```", text, re.MULTILINE | re.DOTALL)
    (block,) = [b for b in blocks if "board move" in b and "audit-check" in b]
    return block


def run_batch_example(tmp_path: Path, state: str) -> list[list[str]]:
    """Run the example as written, and return what it asked ``sdlc_manager.py`` to do."""
    log, script, programs = tmp_path / "calls", tmp_path / "manager.py", tmp_path / "programs"
    script.write_text(_MANAGER_STUB.format(log=str(log), state=state), encoding="utf-8")
    programs.mkdir()
    (programs / "gh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (programs / "gh").chmod(0o755)
    block = batch_example()
    for name, value in (("<N>", "5"), ("<repo>", "alpha"), ("<board>", "campps")):
        block = block.replace(name, value)
    env = {**os.environ, "SCRIPT": str(script), "PATH": f"{programs}:{os.environ['PATH']}"}
    done = subprocess.run(
        ["bash", "-c", block],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert log.exists(), done.stderr
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert any("audit-check" in c for c in calls), done.stderr
    return calls


def moves(calls: list[list[str]]) -> list[list[str]]:
    return [
        c for c in calls if ("board" in c and "move" in c) or ("set-field" in c and "Shaping" in c)
    ]


@pytest.mark.parametrize("state", ["exempt", "finished", "missing", "not_ready"])
def test_the_batch_example_moves_no_card_that_is_not_valid(tmp_path, state):
    assert moves(run_batch_example(tmp_path, state)) == []


def test_guard_the_batch_example_moves_a_valid_card(tmp_path):
    calls = run_batch_example(tmp_path, "valid")
    assert any("Ready for Planning" in c for c in moves(calls)), calls


INSTRUCTIONS = [
    PACKAGE / "skills/issues/SKILL.md",
    PACKAGE / "skills/issues/references/issue-workflow.md",
    PACKAGE / "skills/board-ops/SKILL.md",
    PACKAGE / "skills/board-ops/references/kanban-workflow.md",
    ADAPTER / "agents/sdlc-operator.md",
    ADAPTER / "commands/triage.md",
    ADAPTER / "commands/issue.md",
]


def test_the_urgent_defect_fast_track_is_stated_once_and_still_needs_an_audit():
    found = [
        (path, sentence)
        for path in INSTRUCTIONS
        for sentence in sentences(path.read_text(encoding="utf-8"))
        if all(
            re.search(p, sentence) for p in (r"urgent|critical", r"defect", "ready for planning")
        )
    ]
    assert len(found) == 1, found
    text = found[0][0].read_text(encoding="utf-8")
    assert has_sentence(text, r"\baudit", r"\bplan\b", r"approv"), found[0][0].name


# -- 12. complete test data ------------------------------------------------------------------


def test_guard_a_record_older_than_the_last_thirty_comments_is_found_by_the_list(world):
    audited, unaudited = world.issue(A), world.issue(B)
    world.file_record(audited)
    for ref in (audited, unaudited):
        for n in range(35):
            world.comment(ref, f"chatter {n}")
    world.board(board_number(), audited, unaudited)
    assert [e["issue"] for e in load().list_unaudited()["issues"]] == [unaudited]
