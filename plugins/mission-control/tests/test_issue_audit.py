"""Issue audit: states, fingerprint, the record, ``audit-check`` and ``audit-list``.

Spec: ``AUDIT-BUILD-SPEC.md`` sections 1 and 3 (infiquetra-agent-operations, lifecycle redesign).

CONTRACT the tests assume, beyond the spec (``scripts/issue_audit.py``, standard library only)
----------------------------------------------------------------------------------------------
Public names: ``fingerprint(title, body) -> str`` (lower-case hex), ``check_issues(refs, now=None)``
(``now`` is an aware ``datetime``), ``run_audit(refs, reviewer="codex", dry_run=False,
max_budget_usd=None)``, ``list_unaudited(since=None)`` (``since`` is ``"YYYY-MM-DD"``),
``codex_command(folder, schema_path, home)``, ``prove_contained(command_builder, folder)``,
``ReviewerNotContained`` (a ``RuntimeError``), ``render_record(record)``, ``parse_record(body)``.

* A record (the fenced ``json`` block) has the keys ``schemaVersion`` (1), ``issue``
  (``owner/repo#n``), ``verdict`` (``"ready"`` / ``"not ready"``, the role's words),
  ``checks_with_outcome``, ``findings`` (each ``problem``, ``evidence``, ``fix``, ``stops_work``),
  ``questions``, ``dependencies``, ``set``, ``round``, ``reviewer`` (``company``, ``model``,
  ``effort``), ``commits`` (``owner/repo`` -> sha), ``auditedAt``, ``fingerprint``.
  ``parse_record`` of a malformed record raises ``ValueError`` or ``RuntimeError``.
* ``run_audit`` returns ``{"records": [record, ...], "skipped": [{"issue", "reason"}, ...]}``.
  ``skipped`` names every issue left without a record although the reviewer answered: its text
  changed, or posting its record failed (``records`` then holds only what was posted). Records are
  posted in the order the issues were named. It raises ``RuntimeError`` (or a subclass) when the
  run fails before anything is posted. ``audit-run`` exits 1 whenever a named issue got no record,
  and its output names each such issue and why.
* Repository visibility is read with ``GET repos/{owner}/{repo}`` (``private`` / ``visibility``).
* ``list_unaudited`` returns ``{"issues": [{"issue", "state", ...}, ...]}``.

Seams, all module-level names that ``run_audit`` looks up at call time:

* ``fetch_repo(repo, dest) -> sha``: put a fresh copy of ``owner/name``'s default branch in
  ``dest``, a directory inside the run folder.
* ``run_reviewer(reviewer, folder, prompt, schema_path, timeout, max_budget_usd=None) -> dict``:
  start the reviewer and return its answer,
  ``{"issues": [{"issue", "verdict", "checks_with_outcome", "findings", "questions",
  "dependencies"}]}``. ``timeout`` is in seconds. It reads the answer from the process's last
  message (stdout, or ``-o`` / ``--output-format json``).
* ``prove_contained(command_builder, folder)``: ``command_builder(probe_argv) -> argv`` wraps a
  probe command in the reviewer's own settings. The proof runs each probe with ``subprocess``,
  from ``folder``: a write, a read outside ``folder`` and a network connection must all fail. The
  outside-read canary lives under ``tempfile.gettempdir()`` and the network probe connects to a
  listener the proof opens on ``127.0.0.1`` (no outside host). A builder that cannot run even a
  harmless command proves nothing, so it is refused. For Codex the builder uses
  ``codex sandbox`` with the same ``-c`` permission settings as ``codex_command``.

GitHub: everything goes through ``gh``. Issues, comments, parent
(``issues/n/parent``), blocked-by (``issues/n/dependencies/blocked_by``) and the signed-in login
are read through REST (``gh api``), records are posted with ``POST .../issues/n/comments``, and the
board listing is GraphQL under ``organization.projectV2(number:).items`` with variables ``number``
and ``cursor``/``after``. The CLI spend limit is ``--max-budget-usd``.

The fakes are in ``issue_audit_fakes.py``. Every test fails if anything other than a new comment
is written to GitHub.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from issue_audit_fakes import (  # noqa: E402
    HEADING,
    MAPPINGS,
    VALID_BODY,
    World,
    finding,
    load,
    raw_record,
    record,
    sha_of,
    url_of,
)

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
REF = "infiquetra/alpha#1"
REPO = "infiquetra/alpha"
FIELDS = {"issue", "state", "reason", "auditedAt", "commit", "reviewer", "recordUrl"}
ROLE_FILE = Path(__file__).resolve().parents[2] / "agent-launcher" / "roles" / "issue-reviewer.md"


@pytest.fixture
def world(tmp_path, monkeypatch):
    made = World(tmp_path, monkeypatch)
    yield made
    assert made.github["violations"] == [], "wrote something other than a comment to GitHub"


def check(*refs: str) -> dict[str, dict]:
    """``check_issues`` keyed by issue, with the parts every answer must have."""
    result = load().check_issues(list(refs), now=NOW)
    assert set(result) == {"schemaVersion", "checkedAt", "issues"}
    assert result["schemaVersion"] == 1
    assert result["checkedAt"].startswith("2026-12-25T12:00:00")
    for entry in result["issues"]:
        assert set(entry) == FIELDS
        assert entry["reason"].strip()
    return {entry["issue"]: entry for entry in result["issues"]}


def state_of(ref: str = REF) -> str:
    return check(ref)[ref]["state"]


# -- the states ------------------------------------------------------------------------


def test_no_record_is_missing_with_null_audit_fields(world):
    world.issue(REF)
    entry = check("alpha#1")[REF]
    assert entry["state"] == "missing"
    assert [entry[k] for k in ("auditedAt", "commit", "reviewer", "recordUrl")] == [None] * 4
    assert world.posts == []


def test_ready_record_with_unchanged_text_is_valid_and_reports_the_audit(world):
    world.issue(REF)
    other = sha_of("infiquetra/other")
    _, comment = world.file_record(REF, commits={"infiquetra/other": other, REPO: sha_of(REPO)})
    entry = check(REF)[REF]
    assert entry["state"] == "valid"
    assert entry["auditedAt"] == "2026-12-22T10:00:00Z"
    assert entry["commit"] == sha_of(REPO)
    assert entry["recordUrl"] == comment["html_url"]
    for part in ("OpenAI", "gpt-6.3-astra", "high"):
        assert part in entry["reviewer"]
    assert world.posts == []


def test_not_ready_record_is_not_ready(world):
    world.issue(REF)
    world.file_record(REF, "not ready", findings=[finding()])
    assert state_of() == "not_ready"


def test_a_question_for_jeff_is_waiting_for_jeff(world):
    world.issue(REF)
    world.file_record(REF, "not ready", questions=["Keep the old report?"])
    assert state_of() == "waiting_for_jeff"


@pytest.mark.parametrize(
    "edit",
    [
        {"title": "[DEFECT] A different title"},
        {"body": VALID_BODY.replace("every row", "most rows")},
    ],
    ids=["title", "text"],
)
def test_editing_title_or_text_turns_valid_into_changed(world, edit):
    world.issue(REF)
    world.file_record(REF)
    assert state_of() == "valid"
    world.set_issue(REF, **edit)
    assert state_of() == "changed"


def test_ticking_a_box_or_relabelling_does_not_change_it(world):
    world.issue(REF)
    world.file_record(REF)
    ticked = VALID_BODY.replace("- [ ]", "- [x]").replace("\n", "\r\n") + "\r\n\r\n"
    assert ticked != VALID_BODY
    world.set_issue(REF, body=ticked, labels=["defect", "needs-plan"])
    assert state_of() == "valid"


def test_changed_wins_over_questions_and_not_ready(world):
    world.issue(REF)
    world.file_record(REF, "not ready", questions=["Which report?"])
    world.set_issue(REF, body="rewritten")
    assert state_of() == "changed"


def test_a_change_to_another_issue_in_the_set_does_not_cancel_it(world):
    world.issue(REF)
    world.issue("alpha#2")
    world.file_record(REF, set=[REF, "infiquetra/alpha#2"])
    world.set_issue("alpha#2", body="rewritten")
    assert state_of() == "valid"


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        (("exploration",), "exempt"),
        (("exploration", "research"), "exempt"),
        (("context-update", "documentation"), "exempt"),
        (("capability", "exploration"), "missing"),
        (("exploration", "enhancement"), "missing"),
        (("context-update", "defect"), "missing"),
        ((), "missing"),
        (("documentation",), "missing"),
        (("research",), "missing"),
        (("needs-plan",), "missing"),
    ],
)
def test_exemption_is_decided_by_type_label(world, labels, expected):
    world.issue(REF, title="[EXPLORATION] Titles do not decide", labels=labels)
    assert state_of() == expected


@pytest.mark.parametrize("value", ["ready", "not ready"])
def test_exempt_wins_over_any_record(world, value):
    world.issue(REF, labels=("exploration",))
    world.file_record(REF, value, questions=["Which report?"] if value != "ready" else [])
    world.set_issue(REF, body="rewritten")
    assert state_of() == "exempt"


@pytest.mark.parametrize("labels", [("defect",), ("exploration",)])
def test_closed_as_completed_is_finished_without_a_record(world, labels):
    world.issue(REF, labels=labels, state="closed", state_reason="completed")
    assert state_of() == "finished"


def test_finished_wins_over_a_not_ready_record_and_changed_text(world):
    world.issue(REF)
    world.file_record(REF, "not ready", questions=["Which report?"])
    world.set_issue(REF, state="closed", state_reason="completed", body="rewritten")
    assert state_of() == "finished"


@pytest.mark.parametrize("labels", [("defect",), ("exploration",)])
def test_closed_as_not_planned_could_not_be_checked(world, labels):
    world.issue(REF, labels=labels)
    world.file_record(REF)
    world.set_issue(REF, state="closed", state_reason="not_planned")
    assert state_of() == "could_not_check"


def test_an_issue_that_does_not_exist_could_not_be_checked(world):
    world.issue(REF)
    states = check(REF, "alpha#404")
    assert states["infiquetra/alpha#404"]["state"] == "could_not_check"
    assert states[REF]["state"] == "missing"


@pytest.mark.parametrize(
    "broken",
    ["issues/1 ", "issues/1/comments"],
    ids=["reading-the-issue", "reading-the-comments"],
)
def test_a_github_failure_on_one_issue_is_could_not_check_for_that_issue_only(world, broken):
    world.issue(REF)
    world.issue("beta#2", labels=("exploration",))
    world.file_record(REF)
    path = f"repos/infiquetra/alpha/{broken}"
    world.change(lambda s: s["fail"].append(path))
    states = check(REF, "beta#2")
    assert states[REF]["state"] == "could_not_check"
    assert states["infiquetra/beta#2"]["state"] == "exempt"


def test_not_knowing_the_signed_in_account_is_could_not_check(world):
    world.issue(REF)
    world.file_record(REF)
    world.change(lambda s: s["fail"].extend(["api user", "viewer"]))
    assert state_of() == "could_not_check"


def test_refs_take_either_form_and_any_number_of_them(world):
    refs = [world.issue(f"alpha#{n}", labels=("exploration",)) for n in range(1, 26)]
    short = [r.removeprefix("infiquetra/") for r in refs[:10]]
    states = check(*short, *refs[10:])
    assert set(states) == set(refs)
    assert {e["state"] for e in states.values()} == {"exempt"}


# -- records that count ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [("ready", "not ready", "not_ready"), ("not ready", "ready", "valid")],
)
def test_the_newest_record_wins(world, first, second, expected):
    world.issue(REF)
    world.file_record(REF, first, auditedAt="2026-12-20T10:00:00Z")
    _, newest = world.file_record(REF, second, auditedAt="2026-12-23T10:00:00Z")
    world.comment(REF, "Thanks, noted.")
    entry = check(REF)[REF]
    assert entry["state"] == expected
    assert entry["recordUrl"] == newest["html_url"]


def test_a_newest_record_beyond_the_first_page_of_comments_is_found(world):
    world.issue(REF)
    world.file_record(REF, "ready")
    for n in range(105):
        world.comment(REF, f"chatter {n}")
    world.file_record(REF, "not ready")
    assert state_of() == "not_ready"


def test_only_the_signed_in_account_counts(world):
    world.issue(REF)
    world.file_record(REF, "ready", login="somebody-else")
    assert state_of() == "missing"
    _, mine = world.file_record(REF, "ready")
    world.file_record(REF, "not ready", login="somebody-else", edited=True)
    entry = check(REF)[REF]
    assert entry["state"] == "valid"
    assert entry["recordUrl"] == mine["html_url"]


def test_the_signed_in_account_is_read_and_not_assumed(world):
    world.change(lambda s: s.__setitem__("login", "another-login"))
    world.issue(REF)
    world.file_record(REF, login="another-login")
    assert state_of() == "valid"


def test_a_record_edited_after_posting_could_not_be_checked(world):
    world.issue(REF)
    world.file_record(REF, edited=True)
    assert state_of() == "could_not_check"


def test_an_edited_ordinary_comment_changes_nothing(world):
    world.issue(REF)
    world.file_record(REF)
    world.comment(REF, "Waiting on the issue-review-result for #2.", edited=True)
    assert state_of() == "valid"


def test_prose_that_mentions_the_result_is_not_a_record(world):
    world.issue(REF)
    world.comment(REF, "The issue-review-result should say ready.")
    assert state_of() == "missing"


def _block(payload: str) -> str:
    return f"{HEADING}\n\n**Revision.** abc\n\n```json\n{payload}\n```\n"


def _without(key: str) -> str:
    entry = record(REF, "0" * 64)
    del entry[key]
    return _block(json.dumps(entry))


MALFORMED = {
    "not-json": _block('{"schemaVersion": 1, "verdict": "ready",'),
    "not-an-object": _block('["ready"]'),
    "no-verdict": _without("verdict"),
    "no-fingerprint": _without("fingerprint"),
    "unknown-verdict": _block(json.dumps(record(REF, "0" * 64, "probably"))),
}


@pytest.mark.parametrize("body", MALFORMED.values(), ids=MALFORMED)
def test_a_malformed_record_could_not_be_checked_even_over_a_good_one(world, body):
    world.issue(REF)
    world.file_record(REF)
    world.comment(REF, body)
    assert state_of() == "could_not_check"


def test_a_damaged_record_does_not_matter_on_a_finished_issue(world):
    world.issue(REF, state="closed", state_reason="completed")
    world.comment(REF, MALFORMED["not-json"])
    assert state_of() == "finished"


def test_a_damaged_record_does_not_matter_on_an_exempt_issue(world):
    world.issue(REF, labels=("exploration",))
    world.comment(REF, MALFORMED["not-json"])
    assert state_of() == "exempt"


@pytest.mark.parametrize(
    "extra",
    [{"issue": "infiquetra/alpha#2", "set": ["infiquetra/alpha#2"]}, {"schemaVersion": 99}],
    ids=["another-issues-record", "unknown-schema-version"],
)
def test_a_record_that_is_not_this_issues_or_not_understood_is_not_valid(world, extra):
    world.issue(REF)
    title, body = world.github["issues"][REF]["title"], VALID_BODY
    entry = record(REF, load().fingerprint(title, body), **extra)
    world.comment(REF, raw_record(entry))
    assert state_of() != "valid"


def test_an_issue_with_no_text_is_checked(world):
    world.issue(REF, body=None)
    assert state_of() == "missing"


def test_the_heading_without_a_json_block_is_not_a_record(world):
    world.issue(REF)
    old_handoff = f"{HEADING}\n\n**Revision.** abc\n\nverdict: ready\n"
    world.comment(REF, old_handoff, edited=True)
    assert state_of() == "missing"
    world.file_record(REF)
    world.comment(REF, old_handoff)
    assert state_of() == "valid"


def test_a_json_block_without_the_heading_is_not_a_record(world):
    world.issue(REF)
    title = world.github["issues"][REF]["title"]
    entry = record(REF, load().fingerprint(title, VALID_BODY))
    world.comment(REF, f"Example:\n\n```json\n{json.dumps(entry)}\n```\n")
    assert state_of() == "missing"


@pytest.mark.parametrize("older", ["edited-ready", "edited-not-ready", "unreadable"])
def test_an_older_record_is_ignored_even_if_edited(world, older):
    world.issue(REF)
    if older == "unreadable":
        world.comment(REF, MALFORMED["not-json"], edited=True)
    else:
        value = "ready" if older == "edited-ready" else "not ready"
        world.file_record(REF, value, edited=True)
    _, newest = world.file_record(REF)
    entry = check(REF)[REF]
    assert entry["state"] == "valid"
    assert entry["recordUrl"] == newest["html_url"]


def test_an_edit_to_the_newest_record_counts_over_a_clean_older_one(world):
    world.issue(REF)
    world.file_record(REF)
    world.file_record(REF, edited=True)
    assert state_of() == "could_not_check"


# -- fingerprint ---------------------------------------------------------------------------


def sha(title: str, text: str) -> str:
    return hashlib.sha256(f"{title}\n{text}".encode()).hexdigest()


def test_fingerprint_is_sha256_of_title_newline_text():
    assert load().fingerprint("Title é", "Body\n\n  indented") == sha(
        "Title é", "Body\n\n  indented"
    )


@pytest.mark.parametrize(
    ("raw", "normal"),
    [
        ("a\r\nb\r\n\r\nc", "a\nb\n\nc"),
        ("a   \nb  \nc", "a\nb\nc"),
        ("a  \r\nb", "a\nb"),
        ("   a\nb   ", "a\nb"),
        ("a\nb\n\n", "a\nb"),
        ("- [x] one\n- [X] two", "- [ ] one\n- [ ] two"),
        ("* [x] one\n  - [x] sub", "* [ ] one\n  - [ ] sub"),
    ],
    ids=["crlf", "line-ends", "crlf-and-spaces", "both-ends", "final-newlines", "ticks", "nested"],
)
def test_fingerprint_ignores_endings_and_ticks(raw, normal):
    fingerprint = load().fingerprint
    assert fingerprint("T", raw) == sha("T", normal)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (("T", "a b"), ("T", "a  b")),
        (("T", "x\n  code"), ("T", "x\ncode")),
        (("T", "x\n\ny"), ("T", "x\ny")),
        (("T", "use m[x] here"), ("T", "use m[ ] here")),
        (("T", "text [x] mid-line"), ("T", "text [ ] mid-line")),
        (("T", "- [ ] one\n- [ ] two"), ("T", "- [ ] one")),
        (("T", "Body"), ("T", "body")),
        (("Title", "body"), ("title", "body")),
    ],
)
def test_fingerprint_keeps_every_other_difference(first, second):
    fingerprint = load().fingerprint
    assert fingerprint(*first) != fingerprint(*second)


# -- the record ------------------------------------------------------------------------------


def rich_record(**extra) -> dict:
    awkward = 'Line one\n```json\n{"verdict": "ready"}\n```\n### not a heading ``` é'
    return record(
        REF,
        "f" * 64,
        "not ready",
        findings=[finding(awkward), finding("Second.", stops_work=False)],
        questions=["Which report ```?"],
        dependencies=["infiquetra/beta#9"],
        set=[REF, "infiquetra/beta#2"],
        round=3,
        commits={"infiquetra/beta": sha_of("infiquetra/beta"), REPO: sha_of(REPO)},
        **extra,
    )


def test_a_record_survives_render_and_parse():
    audit = load()
    entry = rich_record()
    assert audit.parse_record(audit.render_record(entry)) == entry


def test_the_comment_has_the_roles_form_and_one_json_block():
    entry = rich_record(findings_note="kept")
    entry["findings"] = [finding()]
    entry["questions"] = []
    del entry["findings_note"]
    body = load().render_record(entry)
    assert HEADING in ROLE_FILE.read_text(encoding="utf-8")
    assert body.startswith(HEADING + "\n")
    lines = body.splitlines()
    assert f"**Revision.** {sha_of(REPO)}" in body
    artifact = next(line for line in lines if line.startswith("**Artifact.**"))
    assert url_of(REF) in artifact
    assert "**Assigned.** Human operator, Product, Architect" in lines
    assert any(line.startswith("**Next.** ") for line in lines)
    blocks = re.findall(r"^```json\n(.*?)^```$", body, re.MULTILINE | re.DOTALL)
    assert len(blocks) == 1
    assert json.loads(blocks[0]) == entry


@pytest.mark.parametrize("body", MALFORMED.values(), ids=MALFORMED)
def test_parsing_a_malformed_record_raises(body):
    audit = load()
    with pytest.raises((ValueError, RuntimeError)):
        audit.parse_record(body)


def test_a_comment_over_60000_characters_is_an_error_and_never_cut():
    audit = load()

    def render(length: int) -> str | None:
        entry = record(REF, "f" * 64, "not ready", findings=[finding("p" * length)])
        try:
            body = audit.render_record(entry)
        except (ValueError, RuntimeError):
            return None
        assert audit.parse_record(body) == entry, "the record was cut"
        return body

    assert render(30_000) is not None
    assert render(70_000) is None
    low, high = 30_000, 70_000
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if render(middle) is not None else (low, middle)
    longest = render(low)
    assert longest is not None
    assert 59_990 <= len(longest) <= 60_000


# -- audit-list ----------------------------------------------------------------------------


def boards() -> list[int]:
    projects = json.loads(MAPPINGS.read_text(encoding="utf-8"))["projects"]
    return sorted(p["number"] for p in projects.values())


def listed(since: str | None = None) -> list[str]:
    return [entry["issue"] for entry in load().list_unaudited(since=since)["issues"]]


def test_list_reads_every_board_with_githubs_own_filter(world):
    listed()
    calls = [c for c in world.github["graphql"] if "projectV2" in c["query"]]
    assert {int(c["variables"]["number"]) for c in calls} == set(boards())
    assert len(boards()) > 10
    for call in calls:
        sent = [call["query"], *(v for v in call["variables"].values() if isinstance(v, str))]
        assert any(
            "items(" in call["query"]
            and "is:open" in text
            and re.search(r'status:\\*"Ready for Planning', text, re.IGNORECASE)
            for text in sent
        ), call


def test_list_names_only_cards_without_a_valid_audit_once_each(world):
    missing = world.issue("alpha#1")
    valid = world.issue("alpha#2")
    changed = world.issue("alpha#3")
    refused = world.issue("beta#4")
    waiting = world.issue("beta#5")
    exempt = world.issue("beta#6", labels=("exploration",))
    world.file_record(valid)
    world.file_record(changed)
    world.set_issue(changed, body="rewritten")
    world.file_record(refused, "not ready")
    world.file_record(waiting, "not ready", questions=["Which?"])
    first, second, last = boards()[0], boards()[1], boards()[-1]
    world.board(first, missing, valid, changed)
    world.board(second, refused, missing, exempt)
    world.board(last, waiting, refused)
    result = load().list_unaudited()["issues"]
    assert sorted(e["issue"] for e in result) == sorted([missing, changed, refused, waiting])
    assert {e["issue"]: e["state"] for e in result} == {
        missing: "missing",
        changed: "changed",
        refused: "not_ready",
        waiting: "waiting_for_jeff",
    }
    assert world.posts == []
    assert world.tool_calls() == [], "audit-list uses no AI"


def test_list_reads_every_page_of_a_board(world):
    refs = [world.issue(f"alpha#{n}") for n in range(1, 8)]
    world.change(lambda s: s.__setitem__("page_size", 3))
    world.board(boards()[0], *refs)
    assert sorted(listed()) == sorted(refs)


def test_since_uses_the_time_the_status_was_last_set(world):
    old = world.issue("alpha#1")
    on_the_day = world.issue("alpha#2")
    new = world.issue("alpha#3")
    number = boards()[0]
    world.board(number, old, status_at="2026-11-30T23:00:00Z")
    world.board(number, on_the_day, status_at="2026-12-10T09:00:00Z")
    world.board(number, new, status_at="2026-12-20T09:00:00Z")
    assert sorted(listed("2026-12-10")) == sorted([on_the_day, new])
    assert sorted(listed()) == sorted([old, on_the_day, new])


def test_a_board_that_cannot_be_read_fails_the_list_rather_than_shortening_it(world):
    world.board(boards()[0], world.issue("alpha#1"))
    world.change(lambda s: s["fail_boards"].append(str(boards()[1])))
    load()
    with pytest.raises(RuntimeError):
        listed()


# -- the command as a user runs it -----------------------------------------------------------


def parsed(completed) -> dict[str, str]:
    assert completed.stdout.strip(), completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["schemaVersion"] == 1
    assert payload["checkedAt"]
    return {entry["issue"]: entry["state"] for entry in payload["issues"]}


@pytest.mark.parametrize("state", ["valid", "exempt", "finished"])
def test_cli_exits_zero_when_every_issue_passes(world, state):
    ref = world.issue(REF, labels=("exploration",) if state == "exempt" else ("defect",))
    if state == "valid":
        world.file_record(ref)
    if state == "finished":
        world.set_issue(ref, state="closed", state_reason="completed")
    done = world.cli("--format", "json", "issue", "audit-check", "--issue", "alpha#1")
    assert parsed(done) == {REF: state}
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    "state", ["missing", "changed", "not_ready", "waiting_for_jeff", "could_not_check"]
)
def test_cli_exits_non_zero_when_any_issue_does_not_pass(world, state):
    passing = world.issue("alpha#9", labels=("exploration",))
    if state != "could_not_check":
        world.issue(REF)
    if state in ("changed", "not_ready", "waiting_for_jeff"):
        questions = ["Which?"] if state == "waiting_for_jeff" else []
        world.file_record(REF, "ready" if state == "changed" else "not ready", questions=questions)
    if state == "changed":
        world.set_issue(REF, body="rewritten")
    done = world.cli(
        "--format", "json", "issue", "audit-check", "--issue", passing, "--issue", "alpha#1"
    )
    assert parsed(done) == {passing: "exempt", REF: state}
    assert done.returncode != 0


def test_cli_still_prints_json_when_github_is_unreachable(world):
    world.change(lambda s: s["fail"].append("api"))
    done = world.cli(
        "--format", "json", "issue", "audit-check", "--issue", "alpha#1", "--issue", "beta#2"
    )
    assert set(parsed(done).values()) == {"could_not_check"}
    assert len(parsed(done)) == 2
    assert done.returncode != 0


def test_cli_text_output_names_each_issue_and_state(world):
    world.issue(REF)
    done = world.cli("issue", "audit-check", "--issue", "alpha#1")
    assert "alpha#1" in done.stdout and "missing" in done.stdout, done.stderr
    assert done.returncode != 0


def test_cli_audit_list_with_since(world):
    number = boards()[0]
    world.board(number, world.issue("alpha#1"), status_at="2026-11-01T00:00:00Z")
    world.board(number, world.issue("alpha#2"), status_at="2026-12-20T00:00:00Z")
    done = world.cli("--format", "json", "issue", "audit-list", "--since", "2026-12-01")
    assert done.returncode == 0, done.stderr
    assert [e["issue"] for e in json.loads(done.stdout)["issues"]] == ["infiquetra/alpha#2"]


@pytest.mark.parametrize(
    ("command", "options"),
    [
        ("audit-check", ["--issue"]),
        ("audit-run", ["--issue", "--reviewer", "--dry-run", "--max-budget-usd"]),
        ("audit-list", ["--since"]),
    ],
)
def test_cli_help_lists_the_command_and_its_options(world, command, options):
    done = world.cli("issue", command, "--help")
    assert done.returncode == 0, done.stderr
    for option in options:
        assert option in done.stdout


def test_the_command_file_uses_the_standard_library_only():
    path = Path(str(load().__file__))
    imported = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported.add(node.module.split(".")[0])
    local = {p.stem for p in path.parent.glob("*.py")}
    assert imported
    assert imported - local - set(sys.stdlib_module_names) == set()
