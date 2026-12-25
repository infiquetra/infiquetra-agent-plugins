"""Drive the audit-ingest CLI against stateful issue and board fixtures."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sdlc_manager as manager  # noqa: E402

REPO = "example-org/example-repo"
OBJECTIVE = "example-objective"


def record(verdict, fp="example:record", severity="medium"):
    location = {"file": "src/summary.py", "line": 10, "description": "The example filter."}
    common = {
        "fingerprint": fp,
        "verdict": verdict,
        "title": "Example summary",
        "description": "The summary omits an example row.",
        "evidence": [location],
        "trace": [dict(location, kind="sink", scope="summary")],
    }
    if verdict != "confirmed":
        common["claimed_root_cause"] = "The example row is filtered."
        if verdict == "rejected":
            return dict(common, reason="The example row is already included.")
        return dict(
            common,
            blockers=["Check whether this row belongs in the summary."],
            validation_plan={"local": "Review the example fixture."},
        )
    return {
        **common,
        "root_cause": "The wrong example filter is applied.",
        "intended_behavior": "List all example rows.",
        "remediation": {"strategy": "Correct the example filter."},
        "conditions": [],
        "execution": {
            "attacker_perspective": "A reader of the sample report.",
            "payloads": ["example row"],
            "instructions": ["Read the sample summary."],
            "observed_result": "One row was omitted.",
        },
        "confidence": {"score": "high", "reason": "The sample summary was checked."},
        "severity": {
            "overall_severity": severity,
            "impact": {"score": severity, "reason": "An example row is omitted."},
            "likelihood": {"score": severity, "reason": "The sample uses this filter."},
        },
    }


@pytest.fixture
def github(tmp_path, monkeypatch, capsys):
    base = f"repos/{REPO}/issues"
    issues, comments, events, values = {}, {}, [], {}
    state = SimpleNamespace(
        values=values,
        issues=issues,
        comments=comments,
        events=events,
        corrupt=False,
        failures=0,
        label_error=None,
    )
    fields = {
        "Stage": ["Shaping", "Intake", "Retro"],
        "Status": ["Ready for Planning", "Defining requirements", "Triage", "Ready to close"],
        "Objective": [OBJECTIVE],
        "Priority": ["P0", "P1", "P2", "P3"],
    }
    mapping = {
        "organization": "example-org",
        "projects": {
            "example": {"name": "example", "number": 24, "repositories": ["example-repo"]}
        },
    }
    monkeypatch.setattr(manager, "ORG", "example-org")
    monkeypatch.setattr(manager, "_resolve_project_mappings", lambda path: mapping)
    monkeypatch.setattr(
        manager,
        "get_project_fields",
        lambda number: (
            "board",
            [
                {"id": name, "name": name, "options": [{"id": v, "name": v} for v in options]}
                for name, options in fields.items()
            ],
        ),
    )
    monkeypatch.setattr(manager, "_gh", Mock(side_effect=AssertionError("unexpected live gh call")))
    monkeypatch.setattr(manager.time, "sleep", lambda n: events.append(("sleep", n)))

    def list_items(path):
        if path == base + "?state=all":
            return list(issues.values())
        assert path.endswith("/comments")
        return comments.get(int(path.split("/")[-2]), [])

    def get(path):
        if "/labels/" in path:
            if state.label_error:
                raise state.label_error
            return {"name": path.split("/")[-1]}
        issue = issues[int(path.split("/")[-1])].copy()
        issue["labels"] = [{"name": label} for label in issue["labels"]]
        return issue

    def post(path, body):
        if path == base:
            n = len(issues) + 1
            issue = dict(body, number=n, state="open", node_id=f"issue{n}")
            issues[n] = issue
            events.append(("create", n))
            return issue
        assert path.endswith("/comments")
        n = int(path.split("/")[-2])
        comment = dict(body, id=n)
        comments.setdefault(n, []).append(comment)
        events.append(("comment", n))
        return comment

    def patch(path, body):
        n = int(path.split("/")[-1])
        target = comments[n][-1] if "/comments/" in path else issues[n]
        target.update(body)
        events.append(("close" if "state" in body else "finish", n))
        return target

    def graphql(query, variables):
        if query == manager.QUERY_ADD_ITEM_TO_PROJECT:
            if state.failures:
                state.failures -= 1
                raise manager.GhApiError("gateway", status_code=502)
            item = variables["contentId"]
            events.append(("add", item))
            return {"addProjectV2ItemById": {"item": {"id": item}}}
        if query == manager.QUERY_SET_FIELD_VALUE:
            values.setdefault(variables["itemId"], {})[variables["fieldId"].lower()] = {
                "optionId": variables["optionId"]
            }
            return {}
        assert query == manager._AUDIT_READBACK
        item = variables["item"]
        events.append(("readback", item))
        result = dict(values[item], project={"id": "board"}, content={"id": item})
        if state.corrupt:
            result["status"] = None
        return {"node": result}

    for name, stub in [
        ("_rest_get", get),
        ("_rest_post", post),
        ("_rest_patch", patch),
        ("_rest_list_paginated", list_items),
        ("_graphql", graphql),
    ]:
        monkeypatch.setattr(manager, name, stub)

    def run(records, *flags):
        path = tmp_path / "findings.json"
        path.write_text(json.dumps(records))
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "sdlc_manager.py",
                "audit-ingest",
                "--findings",
                str(path),
                "--repo",
                REPO,
                "--objective",
                OBJECTIVE,
                *flags,
            ],
        )
        manager.main()
        return json.loads(capsys.readouterr().out)

    state.run = run
    return state


@pytest.mark.parametrize(
    ("severity", "priority"),
    [("critical", "P0"), ("high", "P1"), ("medium", "P2"), ("low", "P3"), ("informational", "P3")],
)
def test_confirmed_record_renders_13_section_defect_and_routes_to_defining_requirements(
    github, severity, priority
):
    report = github.run([record("confirmed", severity=severity)])
    assert report["dry_run"] and report["board"] == 24 and not github.events
    draft = report["actions"][0]
    assert draft["title"].startswith("[DEFECT] ")
    assert draft["labels"] == ["defect", "needs-plan"]
    assert len(manager._split_sections(draft["body"])) == 13
    assert manager.validate_card_body(draft["body"]) == (True, [])
    assert "<!-- security-audit:fingerprint=example:record -->" in draft["body"]
    assert draft["fields"] == {
        "Stage": "Shaping",
        "Status": "Defining requirements",
        "Objective": OBJECTIVE,
        "Priority": priority,
    }


def test_needs_validation_record_renders_exploration_and_routes_to_intake_triage(github):
    draft = github.run([record("needs_validation")], "--apply")["actions"][0]
    assert github.issues[1]["title"].startswith("[EXPLORATION] ")
    assert github.issues[1]["labels"] == ["exploration", "research"]
    assert set(manager._split_sections(draft["body"])) >= {
        "Research Question",
        "Context",
        "Success Criteria",
        "Timebox",
        "Deliverables",
        "Key Questions to Answer",
    }
    assert draft["fields"] == {"Stage": "Intake", "Status": "Triage", "Objective": OBJECTIVE}
    assert github.events[-2:] == [("readback", "issue1"), ("finish", 1)]


def test_rejected_record_never_creates_issue_and_retires_matching_open_exploration(github):
    rejected = record("rejected")
    assert github.run([rejected], "--apply", "--retire-rejected")["actions"][0]["action"] == "skip"
    assert not github.issues
    github.run([record("needs_validation")], "--apply")
    github.issues[2] = dict(github.issues[1], number=2, body="same title, no marker")
    github.events.clear()
    github.run([rejected], "--apply")
    github.run([rejected], "--dry-run", "--retire-rejected")
    assert not github.events
    github.corrupt = True
    with pytest.raises(SystemExit):
        github.run([rejected], "--apply", "--retire-rejected")
    assert github.events == [
        ("comment", 1),
        ("close", 1),
        ("add", "issue1"),
        ("readback", "issue1"),
    ]
    assert github.issues[1]["state_reason"] == "not_planned"
    assert github.issues[2]["state"] == "open"
    github.corrupt = False
    fields = github.run([rejected], "--apply", "--retire-rejected")["actions"][0]["fields"]
    assert fields == {"Stage": "Retro", "Status": "Ready to close"}
    (comment,) = github.comments[1]
    assert "Disposition: rejected\nClosure reason: NOT_PLANNED" in comment["body"]
    assert github.run([rejected], "--apply", "--retire-rejected")["actions"][0]["action"] == "skip"


def test_fingerprint_idempotency_chunk_pacing_and_readback_verification(github):
    rows = [record("confirmed", f"example:{n}") for n in range(10)]
    github.corrupt = True
    with pytest.raises(SystemExit):
        github.run(rows, "--apply")
    assert len(github.issues) == 1
    github.events.clear()
    github.corrupt = False
    github.failures = 2
    result = github.run([*rows, rows[-1]], "--apply")
    assert [r["action"] for r in result["actions"]] == ["resume"] + ["create"] * 9
    assert len(github.issues) == 10
    assert [name for name, _ in github.events[:2]] == ["sleep", "sleep"]
    assert 0.5 <= github.events[0][1] <= 1 and 1 <= github.events[1][1] <= 2
    assert github.events.index(("readback", "issue8")) < github.events.index(("sleep", 1), 2)
    assert github.events.index(("sleep", 1), 2) < github.events.index(("add", "issue9"))
    github.events.clear()
    assert all(r["action"] == "skip" for r in github.run(rows, "--apply")["actions"])
    assert not github.events


@pytest.mark.parametrize("code", [401, 403, 404, 502])
def test_label_errors_prevent_all_writes(github, code, capsys):
    github.label_error = manager._classify_gh_error(f"gh: HTTP {code}", 1)
    with pytest.raises(SystemExit):
        github.run([record("needs_validation")], "--dry-run" if code == 404 else "--apply")
    error = capsys.readouterr().err
    assert ("Missing label" in error) == (code == 404)
    assert not github.events


def test_apply_provisions_only_missing_canonical_labels(github, monkeypatch):
    github.label_error = manager.ApiNotFoundError("HTTP 404", status_code=404)
    monkeypatch.setattr(
        manager,
        "load_config",
        lambda: {
            "labels": {
                "labels": [
                    {"name": "exploration", "color": "abcdef"},
                    {"name": "research", "color": "135790"},
                ]
            }
        },
    )
    create_label = Mock()
    monkeypatch.setattr(manager, "_create_missing_label", create_label)
    github.run([record("needs_validation")], "--apply")
    assert [call.args for call in create_label.call_args_list] == [
        ("example-repo", "exploration", "abcdef", None),
        ("example-repo", "research", "135790", None),
    ]


def test_conflicting_fingerprints_fail_before_writes(github):
    with pytest.raises(SystemExit):
        github.run([record("confirmed"), record("rejected")], "--apply")
    assert not github.events


def test_applying_a_confirmed_record_leaves_the_card_in_defining_requirements(github):
    github.run([record("confirmed")], "--apply")
    assert github.values["issue1"]["status"] == {"optionId": "Defining requirements"}
