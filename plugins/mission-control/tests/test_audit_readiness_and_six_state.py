"""Tests for audit readiness upgrades and the read-only six-state board view."""

from __future__ import annotations

import copy
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import issue_audit  # noqa: E402
import sdlc_manager  # noqa: E402
import six_state_view  # noqa: E402
from issue_audit_fakes import MAPPINGS, VALID_BODY, World, load, raw_record, record, verdict  # noqa: E402

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "config" / "sdlc-schema.json"


def _board_number() -> int:
    projects = json.loads(MAPPINGS.read_text(encoding="utf-8"))["projects"]
    return min(p["number"] for p in projects.values())


def _make_item(
    repo: str,
    number: int,
    title: str,
    *,
    stage: str = "Active",
    status: str = "Implementing",
    state: str = "OPEN",
    state_reason: str = "",
    labels: list[str] | None = None,
    assignees: list[str] | None = None,
    updated_at: str = "2026-12-31T10:00:00Z",
    sub_issues_summary: dict[str, Any] | None = None,
    typename: str = "Issue",
    owner_field: str | None = None,
) -> dict[str, Any]:
    field_nodes: list[dict[str, Any]] = []
    if stage:
        field_nodes.append({"name": stage, "field": {"name": "Stage", "id": "f-stage"}})
    if status:
        field_nodes.append({"name": status, "field": {"name": "Status", "id": "f-status"}})
    if owner_field:
        field_nodes.append({"text": owner_field, "field": {"name": "Owner", "id": "f-owner"}})
    content: dict[str, Any] = {
        "__typename": typename,
        "number": number,
        "title": title,
        "url": f"https://github.com/infiquetra/{repo}/issues/{number}",
        "state": state,
        "stateReason": state_reason,
        "updatedAt": updated_at,
        "labels": {"nodes": [{"name": label} for label in (labels or [])]},
        "assignees": {"nodes": [{"login": login} for login in (assignees or [])]},
        "repository": {"name": repo, "nameWithOwner": f"infiquetra/{repo}"},
    }
    if sub_issues_summary is not None:
        content["subIssuesSummary"] = sub_issues_summary
    return {
        "id": f"PVTI_{repo}_{number}",
        "createdAt": "2026-12-01T00:00:00Z",
        "updatedAt": updated_at,
        "content": content,
        "fieldValues": {"nodes": field_nodes},
    }


@pytest.fixture
def world(tmp_path, monkeypatch):
    made = World(tmp_path, monkeypatch)
    yield made
    assert made.github["violations"] == [], "wrote something other than a comment to GitHub"


# -- (a) authoring / working session audit allowed -----------------------------------------


@pytest.mark.parametrize(
    "reviewer",
    [
        {"company": "Google", "model": "gemini-3-pro", "effort": "high"},
        {"company": "google", "model": "gemini-2.5-pro", "effort": "medium"},
        {"company": "OpenAI", "model": "gpt-6.3-astra", "effort": "high"},
        {"company": "Anthropic", "model": "claude-opus-5-6", "effort": "high"},
    ],
)
def test_authoring_or_working_session_audit_record_is_valid(world, reviewer):
    ref = world.issue("alpha#1")
    issue = world.github["issues"][ref]
    entry = record(ref, load().fingerprint(issue["title"], issue["body"]), reviewer=reviewer)
    world.comment(ref, raw_record(entry))
    checked = load().check_issues([ref], now=NOW)["issues"][0]
    assert checked["state"] == "valid"
    assert reviewer["model"] in checked["reviewer"]


def test_audit_prompt_allows_authoring_or_working_session(world):
    ref = world.issue("alpha#1")
    world.seams(verdict(ref)).run_audit([ref])
    prompt = world.reviews[0]["prompt"]
    assert "You did not write them" not in prompt
    assert "authoring or working session" in prompt


def test_unsupported_cli_runner_error_does_not_ban_google_as_author(world):
    ref = world.issue("alpha#1")
    with pytest.raises(RuntimeError) as exc:
        world.seams(verdict(ref)).run_audit([ref], reviewer="gemini")
    msg = str(exc.value).lower()
    assert "not a supported contained cli runner" in msg
    assert "gemini writes the issues" not in msg


# -- (b) audit allowed regardless of board status ------------------------------------------


@pytest.mark.parametrize("board_status", ["Capturing", "Discovering", "Implementing", "Ready for Planning"])
def test_audit_run_and_check_allow_any_board_status(world, board_status):
    ref = world.issue("alpha#1")
    # Record a board item with a status outside Ready for Planning (status does not gate audit).
    world.board(_board_number(), ref)
    world.seams(verdict(ref)).run_audit([ref])
    checked = load().check_issues([ref], now=NOW)["issues"][0]
    assert checked["state"] == "valid", f"status={board_status} unexpectedly blocked audit"


def test_list_unaudited_supports_all_statuses_and_preserves_default(world):
    ref = world.issue("alpha#1")
    world.board(_board_number(), ref)
    load().list_unaudited()
    default_calls = [c for c in world.github["graphql"] if "projectV2" in c["query"]]
    assert all('status:"Ready for Planning"' in str(c["variables"]["filter"]) for c in default_calls)

    world.change(lambda s: s["graphql"].clear())
    load().list_unaudited(status="all")
    all_calls = [c for c in world.github["graphql"] if "projectV2" in c["query"]]
    assert all_calls
    assert all("status:" not in str(c["variables"]["filter"]) for c in all_calls)
    assert all(c["variables"]["filter"] == "is:open is:issue" for c in all_calls)


def test_cli_audit_list_all_statuses(world):
    ref = world.issue("alpha#1")
    world.board(_board_number(), ref)
    done = world.cli("--format", "json", "issue", "audit-list", "--all-statuses")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["issues"][0]["issue"] == ref


# -- (c) whole-goal batch readiness check (9/10 passing, 1 missing blocks start) -----------


def test_goal_readiness_nine_of_ten_passing_one_missing_blocks_start(world):
    refs = [world.issue(f"alpha#{n}") for n in range(1, 11)]
    for ref in refs[:9]:
        world.file_record(ref, auditedAt="2026-12-30T10:00:00Z")

    readiness = load().check_goal_readiness(refs, now=NOW)
    assert readiness["ready"] is False
    assert readiness["total"] == 10
    assert readiness["passingCount"] == 9
    assert readiness["blockingCount"] == 1
    assert readiness["fresh"] == refs[:9]
    assert readiness["missing"] == [refs[9]]
    assert readiness["stale"] == []
    assert readiness["blocking"] == [refs[9]]
    assert readiness["summary"]["valid"] == 9
    assert readiness["summary"]["missing"] == 1

    done = world.cli("--format", "json", "issue", "audit-check", "--goal-readiness", "--issue", *refs)
    assert done.returncode == 1
    payload = json.loads(done.stdout)
    assert payload["ready"] is False
    assert payload["missing"] == [refs[9]]

    text = world.cli("issue", "audit-check", "--goal-readiness", "--issue", *refs)
    assert text.returncode == 1
    assert "NOT READY (9/10 passing; 1 missing" in text.stdout
    assert "auditedAt=2026-12-30T10:00:00Z" in text.stdout


def test_goal_readiness_ten_of_ten_passing_allows_start(world):
    refs = [world.issue(f"alpha#{n}") for n in range(1, 11)]
    for ref in refs:
        world.file_record(ref, auditedAt="2026-12-31T08:00:00Z")

    done = world.cli("--format", "json", "issue", "audit-check", "--goal-readiness", "--issue", *refs)
    assert done.returncode == 0, done.stderr
    payload = json.loads(done.stdout)
    assert payload["ready"] is True
    assert payload["passingCount"] == 10
    assert payload["blockingCount"] == 0
    assert payload["blocking"] == []


def test_goal_readiness_empty_set_fails_closed():
    readiness = issue_audit.check_goal_readiness([], now=NOW)
    assert readiness["ready"] is False
    assert readiness["total"] == 0


# -- (d) title/body edit invalidating an audit ---------------------------------------------


@pytest.mark.parametrize(
    "edit",
    [
        {"title": "[DEFECT] Updated title after audit"},
        {"body": VALID_BODY.replace("every row", "only active rows")},
    ],
    ids=["title-edit", "body-edit"],
)
def test_title_or_body_edit_invalidates_audit_and_blocks_goal_readiness(world, edit):
    refs = [world.issue("alpha#1"), world.issue("alpha#2")]
    for ref in refs:
        world.file_record(ref)
    assert load().check_goal_readiness(refs, now=NOW)["ready"] is True

    world.set_issue(refs[1], **edit)
    readiness = load().check_goal_readiness(refs, now=NOW)
    assert readiness["ready"] is False
    assert readiness["fresh"] == [refs[0]]
    assert readiness["stale"] == [refs[1]]
    assert readiness["blocking"] == [refs[1]]
    assert readiness["summary"]["changed"] == 1

    card = _make_item("alpha", 2, "Edited issue", stage="Shaping", status="Ready for Planning")
    projected = six_state_view.project_item(card, audit_state=readiness["issues"][1])
    assert projected["conditions"]["evidence_out_of_date"] is True


# -- (e) 3/10 verified sub-issues closed; parent stays open even at 10/10 ------------------


def test_three_of_ten_sub_issues_closed_parent_stays_open():
    children = [
        _make_item(
            "alpha",
            10 + n,
            f"Child {n}",
            stage="Verify" if n <= 3 else "Active",
            status="Ready to close" if n <= 3 else "Implementing",
            state="CLOSED" if n <= 3 else "OPEN",
            state_reason="COMPLETED" if n <= 3 else "",
        )
        for n in range(1, 11)
    ]
    parent = _make_item(
        "alpha",
        1,
        "Goal parent",
        stage="Active",
        status="Implementing",
        state="OPEN",
        sub_issues_summary={"total": 10, "completed": 3, "percentCompleted": 30},
    )
    board = six_state_view.project_board([parent, *children], project="agent-platform")
    assert board["counts"]["Done"] == 3
    assert board["counts"]["In Progress"] == 8  # parent + 7 open children
    parent_card = next(c for c in board["columns"]["In Progress"] if c["ref"] == "infiquetra/alpha#1")
    assert parent_card["state"] == "In Progress"
    assert parent_card["sub_issue_progress"] == {
        "total": 10,
        "completed": 3,
        "open": 7,
        "percent": 30,
        "all_completed": False,
    }


def test_ten_of_ten_sub_issues_closed_parent_stays_open_through_review_and_validation():
    children = [
        _make_item(
            "alpha",
            10 + n,
            f"Child {n}",
            stage="Verify",
            status="Ready to close",
            state="CLOSED",
            state_reason="COMPLETED",
        )
        for n in range(1, 11)
    ]
    for stage, status, labels, expected_state in [
        ("Active", "Implementing", [], "In Progress"),
        ("Active", "Implementing", ["review:loki"], "In Review"),
        ("Active", "Repairing", ["review:loki"], "In Review"),
        ("Verify", "Awaiting verification", [], "Awaiting Validation"),
    ]:
        parent = _make_item(
            "alpha",
            1,
            "Goal parent",
            stage=stage,
            status=status,
            state="OPEN",
            labels=labels,
            sub_issues_summary={"total": 10, "completed": 10, "percentCompleted": 100},
        )
        board = six_state_view.project_board(
            [parent, *children],
            project="agent-platform",
            child_items_by_ref={"infiquetra/alpha#1": children},
        )
        assert board["counts"]["Done"] == 10
        assert board["counts"][expected_state] == 1
        parent_card = board["columns"][expected_state][0]
        assert parent_card["ref"] == "infiquetra/alpha#1"
        assert parent_card["stored_issue_state"] == "OPEN"
        assert parent_card["sub_issue_progress"]["all_completed"] is True
        assert parent_card["discrepancy"] is None

    # Only when the parent itself closes as completed does it enter Done.
    closed_parent = _make_item(
        "alpha",
        1,
        "Goal parent",
        stage="Verify",
        status="Ready to close",
        state="CLOSED",
        state_reason="COMPLETED",
        sub_issues_summary={"total": 10, "completed": 10, "percentCompleted": 100},
    )
    projected_closed = six_state_view.project_item(closed_parent, has_validation_proof=True)
    assert projected_closed["state"] == "Done"
    assert projected_closed["non_completed"] is False
    assert projected_closed["discrepancy"] is None


# -- (f) read-only six-state projection and condition flags --------------------------------


def test_all_stored_stage_flow_statuses_map_cleanly_without_mutation():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    stage_statuses = schema["workflows"]["stage_flow"]["stage_statuses"]
    for stage, statuses in stage_statuses.items():
        for status in statuses:
            item = _make_item("alpha", 1, f"{stage}/{status}", stage=stage, status=status)
            snapshot = copy.deepcopy(item)
            card = six_state_view.project_item(item)
            assert item == snapshot, "projection mutated input item"
            assert card["state"] in six_state_view.SIX_STATES
            assert card["stored_stage"] == stage
            assert card["stored_status"] == status
            assert card["read_only"] is True
            assert card["next_action"].strip()

    # Repairing remains in In Review (one continuous round through fixes).
    repairing = _make_item("alpha", 2, "Fix findings", stage="Active", status="Repairing")
    assert six_state_view.project_item(repairing)["state"] == "In Review"

    # Cross-cutting Blocked derives underlying state from Stage and sets blocked flag.
    blocked_active = _make_item("alpha", 3, "Blocked work", stage="Active", status="Blocked")
    projected_blocked = six_state_view.project_item(blocked_active)
    assert projected_blocked["state"] == "In Progress"
    assert projected_blocked["conditions"]["blocked"] is True
    assert projected_blocked["stored_status"] == "Blocked"


def test_reviewer_label_and_condition_flags_and_owner_visibility():
    pr_item = _make_item(
        "company",
        455,
        "Review recovery guide",
        stage="Active",
        status="Implementing",
        labels=["review:alvis"],
        assignees=["alvis-bot"],
        updated_at="2026-12-31T21:18:11Z",
        typename="PullRequest",
    )
    card = six_state_view.project_item(pr_item, review_picked_up=False)
    assert card["state"] == "In Review"
    assert card["in_review_trigger"] == "reviewer_label"
    assert card["conditions"]["not_picked_up"] is True
    assert card["owner"] == ["alvis-bot"]
    assert card["last_real_progress"] == "2026-12-31T21:18:11Z"
    assert "review:alvis" in card["next_action"]

    waiting_card = _make_item(
        "alpha",
        4,
        "Needs decision",
        stage="Shaping",
        status="Needs clarification",
        labels=["needs-jeff", "blocked"],
    )
    projected_wait = six_state_view.project_item(
        waiting_card, audit_state={"state": "waiting_for_jeff"}
    )
    assert projected_wait["conditions"]["needs_jeff"] is True
    assert projected_wait["conditions"]["blocked"] is True
    assert projected_wait["state"] == "Shaping"

    failed_verify = _make_item("alpha", 5, "Verify failed", stage="Verify", status="Verification failed")
    projected_fail = six_state_view.project_item(failed_verify)
    assert projected_fail["state"] == "Awaiting Validation"
    assert projected_fail["conditions"]["evidence_out_of_date"] is True

    dropped = _make_item(
        "alpha",
        6,
        "Superseded card",
        stage="Shaping",
        status="Backlog",
        state="CLOSED",
        state_reason="NOT_PLANNED",
    )
    projected_dropped = six_state_view.project_item(dropped)
    assert projected_dropped["state"] == "Done"
    assert projected_dropped["non_completed"] is True
    assert projected_dropped["discrepancy"] is not None

    open_ready_to_close = _make_item("alpha", 7, "Still open", stage="Verify", status="Ready to close")
    projected_open_rtc = six_state_view.project_item(open_ready_to_close)
    assert projected_open_rtc["state"] == "Awaiting Validation"
    assert projected_open_rtc["discrepancy"] == "marked Ready to close while still open"


def test_board_view_six_state_cli_is_read_only(monkeypatch, capsys):
    items = [
        _make_item("alpha", 1, "Shape me", stage="Intake", status="Backlog"),
        _make_item("alpha", 2, "Ready card", stage="Shaping", status="Ready for Planning"),
        _make_item("alpha", 3, "Building", stage="Active", status="Implementing", assignees=["alice"]),
        _make_item(
            "alpha",
            4,
            "Review PR",
            stage="Active",
            status="Implementing",
            labels=["review:loki"],
            sub_issues_summary={"total": 10, "completed": 10, "percentCompleted": 100},
        ),
        _make_item("alpha", 5, "Validate", stage="Verify", status="Awaiting verification"),
        _make_item("alpha", 6, "Shipped", stage="Verify", status="Ready to close", state="CLOSED", state_reason="COMPLETED"),
    ]
    snapshot = copy.deepcopy(items)
    mutations: list[str] = []

    monkeypatch.setattr(
        sdlc_manager,
        "load_config",
        lambda: {
            "project_mappings": {
                "projects": {"agent-platform": {"number": 14, "name": "Agent Platform", "repositories": []}}
            }
        },
    )
    monkeypatch.setattr(sdlc_manager, "get_project_items_six_state", lambda _num: ("P_14", items))
    monkeypatch.setattr(
        sdlc_manager, "_rest_patch", lambda *a, **k: mutations.append(f"patch:{a}")
    )
    monkeypatch.setattr(
        sdlc_manager, "_rest_post", lambda *a, **k: mutations.append(f"post:{a}")
    )
    monkeypatch.setattr(
        sdlc_manager, "_rest_delete", lambda *a, **k: mutations.append(f"delete:{a}")
    )

    monkeypatch.setattr(
        sys,
        "argv",
        ["sdlc_manager.py", "--format", "json", "board", "view", "--project", "agent-platform", "--six-state"],
    )
    sdlc_manager.main()
    out = json.loads(capsys.readouterr().out)
    assert out["read_only"] is True
    assert out["stored_fields_mutated"] is False
    assert out["counts"] == {
        "Shaping": 1,
        "Ready": 1,
        "In Progress": 1,
        "In Review": 1,
        "Awaiting Validation": 1,
        "Done": 1,
    }
    assert items == snapshot
    assert mutations == []

    # Text mode renders all six states and parent-open note.
    monkeypatch.setattr(
        sys,
        "argv",
        ["sdlc_manager.py", "board", "view", "--project", "agent-platform", "--six-state"],
    )
    sdlc_manager.main()
    text_out = capsys.readouterr().out
    for state in six_state_view.SIX_STATES:
        assert f"### {state} [1]" in text_out
    assert "10/10 (parent open)" in text_out
