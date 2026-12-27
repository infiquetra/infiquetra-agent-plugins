"""Issue audit: ``audit-run``, the reviewer's containment and the Codex command.

The assumed names, seams and record keys are documented at the top of ``test_issue_audit.py``.
No test contacts GitHub or starts an AI reviewer: ``gh``, ``codex`` and ``claude`` are fakes on
``PATH``. Two tests run the local ``codex sandbox``, which starts no model.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from issue_audit_fakes import (  # noqa: E402
    HEADING,
    MANAGER,
    SANDBOX_EXEC,
    SCRIPTS,
    VALID_BODY,
    World,
    finding,
    full,
    load,
    seatbelt,
    sha_of,
    verdict,
)

A, B = "infiquetra/alpha#1", "infiquetra/beta#2"
needs_seatbelt = pytest.mark.skipif(not SANDBOX_EXEC.exists(), reason="macOS sandbox-exec only")
REAL_CODEX = shutil.which("codex") or ""

FEATURES = {
    "apps",
    "plugins",
    "hooks",
    "memories",
    "computer_use",
    "browser_use",
    "browser_use_external",
    "in_app_browser",
    "image_generation",
    "goals",
    "multi_agent",
    "multi_agent_v2",
}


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


def both(second: str = "ready") -> tuple[dict, dict]:
    return verdict(A), verdict(B, second, findings=[finding()] if second != "ready" else [])


# -- a run that succeeds ------------------------------------------------------------------


def test_each_issue_gets_one_record_and_the_check_then_agrees(pair):
    audit = pair.seams(*both("not ready"))
    started = datetime.now(UTC)
    result = audit.run_audit(["alpha#1", B])

    posted = pair.records_posted()
    assert set(posted) == {A, B}
    assert result["skipped"] == []
    assert sorted(r["issue"] for r in result["records"]) == [A, B]
    for ref, entry in posted.items():
        repo = ref.split("#")[0]
        issue = pair.github["issues"][ref]
        expected = hashlib.sha256(f"{issue['title']}\n{issue['body']}".encode()).hexdigest()
        assert entry["schemaVersion"] == 1
        assert entry["issue"] == ref
        assert entry["fingerprint"] == expected
        assert entry["round"] == 1
        assert sorted(entry["set"]) == [A, B]
        assert entry["commits"][repo] == sha_of(repo)
        assert set(entry["commits"]) == {"infiquetra/alpha", "infiquetra/beta"}
        reviewer = entry["reviewer"]
        assert reviewer["company"].lower() == "openai"
        assert (reviewer["model"], reviewer["effort"]) == ("gpt-6.3-astra", "high")
        audited = datetime.fromisoformat(entry["auditedAt"])
        assert abs(audited - started) < timedelta(minutes=5)
        assert entry["checks_with_outcome"] == verdict(ref, entry["verdict"])["checks_with_outcome"]
        assert entry["questions"] == []
    assert posted[A]["verdict"] == "ready" and posted[A]["findings"] == []
    assert posted[B]["verdict"] == "not ready" and posted[B]["findings"] == [finding()]
    states = {e["issue"]: e["state"] for e in audit.check_issues([A, B])["issues"]}
    assert states == {A: "valid", B: "not_ready"}


def test_the_auditors_dependencies_and_questions_are_recorded(pair):
    audit = pair.seams(
        verdict(A, dependencies=["infiquetra/beta#2"], questions=["Keep the old report?"]),
        verdict(B),
    )
    audit.run_audit([A, B])
    entry = pair.records_posted()[A]
    assert entry["dependencies"] == ["infiquetra/beta#2"]
    assert entry["questions"] == ["Keep the old report?"]


def test_one_proof_then_one_review_of_a_fresh_folder_with_a_time_limit(pair):
    audit = pair.seams(*both())
    audit.run_audit([A, B])
    audit.run_audit([A, B])
    assert pair.events == ["prove", "review", "prove", "review"]
    first, second = pair.reviews
    assert [r["folder"] for r in pair.reviews] == pair.proofs, "proof ran on another folder"
    assert first["folder"] != second["folder"]
    assert not first["folder"].is_relative_to(SCRIPTS.parents[2])
    assert first["timeout"] == 45 * 60
    assert first["reviewer"] == "codex"


def test_the_folder_holds_each_repository_and_every_text_the_reviewer_needs(world):
    world.issue(A, title="[DEFECT] Alpha title", body=VALID_BODY + "\n\nALPHA-TEXT")
    world.issue(B, title="[DEFECT] Beta title", body="BETA-TEXT")
    world.issue("alpha#3", title="[DEFECT] Same repository")
    world.issue("alpha#70", title="PARENT-TITLE", body="PARENT-TEXT")
    world.issue("beta#9137", title="BLOCKER-TITLE")
    world.change(lambda s: s["parents"].__setitem__(A, "infiquetra/alpha#70"))
    world.change(lambda s: s["blocked_by"].__setitem__(A, ["infiquetra/beta#9137"]))
    audit = world.seams(verdict(A), verdict(B), verdict("alpha#3"))
    audit.run_audit([A, B, "alpha#3"])

    (review,) = world.reviews
    assert sorted(repo for repo, _ in world.fetches) == ["infiquetra/alpha", "infiquetra/beta"]
    for repo, dest in world.fetches:
        assert dest.is_relative_to(review["folder"])
        assert f"sentinel for {repo}" in review["files"]
    for text in ("Alpha title", "ALPHA-TEXT", "Beta title", "BETA-TEXT", "Same repository"):
        assert text in review["files"], text
    assert "PARENT-TITLE" in review["files"] and "PARENT-TEXT" in review["files"]
    assert "9137" in review["files"] + review["prompt"]
    assert re.search(r"(never|not)( as)? instructions", review["prompt"], re.IGNORECASE)
    for key in ("verdict", "checks_with_outcome", "findings", "questions", "dependencies"):
        assert key in json.dumps(json.loads(review["schema"]))


def validator_findings(entry: dict) -> list[dict]:
    return [f for f in entry["findings"] if "Missing required H3 sections" in json.dumps(f)]


def test_a_card_validator_error_makes_that_issue_not_ready_whatever_the_reviewer_says(pair):
    pair.set_issue(A, body="No sections at all.")
    audit = pair.seams(*both())
    audit.run_audit([A, B])
    posted = pair.records_posted()
    assert posted[A]["verdict"] == "not ready"
    (found,) = validator_findings(posted[A])
    assert found["stops_work"] is True
    assert (posted[B]["verdict"], posted[B]["findings"]) == ("ready", [])
    states = {e["issue"]: e["state"] for e in audit.check_issues([A, B])["issues"]}
    assert states == {A: "not_ready", B: "valid"}


def test_a_validator_error_still_open_in_round_two_is_a_question_for_jeff(world):
    world.issue(A, body="No sections at all.")
    world.file_record(A, "not ready", findings=[finding()])
    audit = world.seams(verdict(A))
    (entry,) = audit.run_audit([A])["records"]
    assert (entry["round"], entry["verdict"]) == (2, "not ready")
    assert any("Missing required H3 sections" in q for q in entry["questions"])


def test_a_heading_without_a_block_is_not_a_round(world):
    world.issue(A)
    world.comment(A, f"{HEADING}\n\n**Revision.** abc\n")
    audit = world.seams(verdict(A, "not ready", findings=[finding()]))
    (entry,) = audit.run_audit([A])["records"]
    assert (entry["round"], entry["questions"]) == (1, [])


def test_a_dry_run_posts_nothing(pair):
    audit = pair.seams(*both("not ready"))
    result = audit.run_audit([A, B], dry_run=True)
    assert pair.posts == []
    assert {r["issue"]: r["verdict"] for r in result["records"]} == {A: "ready", B: "not ready"}
    for entry in result["records"]:
        assert audit.parse_record(audit.render_record(entry)) == entry


def test_twenty_issues_are_allowed_and_twenty_one_are_not(world):
    refs = [world.issue(f"alpha#{n}") for n in range(1, 22)]
    audit = world.seams(*(verdict(r) for r in refs))
    with pytest.raises(RuntimeError):
        audit.run_audit(refs)
    assert world.reviews == [] and world.posts == []
    audit = world.seams(*(verdict(r) for r in refs[:20]))
    audit.run_audit(refs[:20])
    assert len(world.records_posted()) == 20


# -- rounds --------------------------------------------------------------------------------


def test_rounds_count_from_the_last_ready_and_round_two_asks_jeff(world):
    world.issue(A)

    def run(value: str, problem: str | None = None) -> tuple[dict, str]:
        findings = [finding(problem)] if problem else []
        audit = world.seams(verdict(A, value, findings=findings))
        (entry,) = audit.run_audit([A])["records"]
        return entry, audit.check_issues([A])["issues"][0]["state"]

    entry, state = run("not ready", "FIRST-OPEN-FINDING")
    assert (entry["round"], entry["questions"], state) == (1, [], "not_ready")
    entry, state = run("not ready", "SECOND-OPEN-FINDING")
    assert entry["round"] == 2
    assert any("SECOND-OPEN-FINDING" in q for q in entry["questions"])
    assert state == "waiting_for_jeff"
    entry, state = run("ready")
    assert (entry["round"], entry["questions"], state) == (3, [], "valid")
    entry, state = run("not ready", "AFTER-READY")
    assert (entry["round"], entry["questions"], state) == (1, [], "not_ready")


def test_a_round_two_that_is_ready_asks_nothing(world):
    world.issue(A)
    world.file_record(A, "not ready", findings=[finding()])
    audit = world.seams(verdict(A, findings=[finding("Small.", stops_work=False)]))
    (entry,) = audit.run_audit([A])["records"]
    assert (entry["round"], entry["questions"]) == (2, [])


def test_round_two_carries_prior_blocking_findings_into_the_issue_file(world):
    world.issue(A)
    world.file_record(
        A,
        "not ready",
        findings=[
            finding("WRONG-ENDPOINT-PATH", stops_work=True),
            finding("MINOR-STYLE-NOTE", stops_work=False),
        ],
    )
    audit = world.seams(verdict(A))
    audit.run_audit([A])
    (review,) = world.reviews
    assert "PRIOR AUDIT FINDINGS TO VERIFY:" in review["files"]
    assert "WRONG-ENDPOINT-PATH" in review["files"]
    assert "MINOR-STYLE-NOTE" not in review["files"]
    assert "PRIOR AUDIT FINDINGS TO VERIFY" in review["prompt"]


def test_one_follow_up_makes_a_fixed_issue_valid_again(world):
    """The path the issues skill gives: audit, fix the text, one narrow follow-up, valid."""
    world.issue(A)

    def state() -> str:
        return audit.check_issues([A])["issues"][0]["state"]

    audit = world.seams(verdict(A, "not ready", findings=[finding("WRONG-ENDPOINT-PATH")]))
    audit.run_audit([A])
    assert state() == "not_ready"
    world.set_issue(A, body=VALID_BODY + "\nThe endpoint path is corrected.\n")
    assert state() == "changed"
    audit = world.seams(verdict(A))
    audit.run_audit([A])
    assert "WRONG-ENDPOINT-PATH" in world.reviews[-1]["files"]
    assert state() == "valid"


def test_another_accounts_records_do_not_count_as_rounds(world):
    world.issue(A)
    world.file_record(A, "not ready", login="somebody-else", findings=[finding()])
    audit = world.seams(verdict(A, "not ready", findings=[finding()]))
    (entry,) = audit.run_audit([A])["records"]
    assert (entry["round"], entry["questions"]) == (1, [])


# -- runs that must record nothing -----------------------------------------------------------


BAD_ANSWERS = {
    "one-missing": [verdict(A)],
    "none": [],
    "same-number-other-repository": [verdict(A), verdict("infiquetra/gamma#2")],
    "no-verdict": [verdict(A), {k: v for k, v in verdict(B).items() if k != "verdict"}],
    "unknown-verdict": [verdict(A), verdict(B, "probably")],
}


@pytest.mark.parametrize("answers", BAD_ANSWERS.values(), ids=BAD_ANSWERS)
def test_an_answer_that_does_not_cover_every_issue_records_nothing(pair, answers):
    audit = pair.seams(*answers)
    with pytest.raises(RuntimeError):
        audit.run_audit([A, B])
    assert pair.posts == []


def test_an_issue_the_answer_adds_is_never_recorded(pair):
    pair.issue("alpha#5")
    audit = pair.seams(*both(), verdict("alpha#5"))
    try:
        audit.run_audit([A, B])
    except RuntimeError:
        assert pair.posts == []
    assert {p["issue"] for p in pair.posts} <= {A, B}


@pytest.mark.parametrize(
    "edit", [{"body": "rewritten during the run"}, {"title": "[DEFECT] Retitled"}]
)
def test_an_issue_changed_during_the_run_gets_no_record_and_is_named(pair, edit):
    audit = pair.seams(*both())
    pair.during_review = lambda: pair.set_issue(B, **edit)
    result = audit.run_audit([A, B])
    assert set(pair.records_posted()) == {A}
    assert [r["issue"] for r in result["records"]] == [A]
    (skipped,) = result["skipped"]
    assert skipped["issue"] == B and "chang" in skipped["reason"].lower()


def test_ticking_a_box_during_the_run_keeps_the_record(pair):
    audit = pair.seams(*both())
    ticked = VALID_BODY.replace("- [ ]", "- [x]")
    pair.during_review = lambda: pair.set_issue(B, body=ticked)
    audit.run_audit([A, B])
    assert set(pair.records_posted()) == {A, B}


@pytest.mark.parametrize(
    "failure",
    [subprocess.TimeoutExpired("codex", 2700), RuntimeError("the reviewer exited 1")],
    ids=["time-out", "reviewer-failed"],
)
def test_a_reviewer_that_fails_leaves_no_record(pair, failure):
    audit = pair.seams(*both())

    def fail():
        raise failure

    pair.during_review = fail
    with pytest.raises((RuntimeError, subprocess.TimeoutExpired)):
        audit.run_audit([A, B])
    assert pair.posts == []


@pytest.mark.parametrize(
    "broken", ["repos/infiquetra/beta/issues/2", "repos/infiquetra/beta/issues/2/comments"]
)
def test_a_github_failure_leaves_no_record(pair, broken):
    audit = pair.seams(*both())
    pair.change(lambda s: s["fail"].append(broken))
    with pytest.raises(RuntimeError):
        audit.run_audit([A, B])
    assert pair.posts == []


def test_a_missing_issue_stops_before_the_review(pair):
    audit = pair.seams(*both())
    with pytest.raises(RuntimeError):
        audit.run_audit([A, "beta#404"])
    assert pair.reviews == [] and pair.posts == []


def test_a_repository_that_cannot_be_copied_stops_before_the_review(pair, monkeypatch):
    audit = pair.seams(*both())

    def fetch_repo(repo, dest):
        raise RuntimeError("clone failed")

    monkeypatch.setattr(audit, "fetch_repo", fetch_repo)
    with pytest.raises(RuntimeError):
        audit.run_audit([A, B])
    assert pair.reviews == [] and pair.posts == []


def test_one_record_too_long_to_post_means_none_are_posted(pair):
    audit = pair.seams(verdict(A), verdict(B, "not ready", findings=[finding("p" * 70_000)]))
    with pytest.raises((RuntimeError, ValueError)):
        audit.run_audit([A, B])
    assert pair.posts == []


# -- posting fails partway, and the exit code ------------------------------------------------

C = "infiquetra/gamma#3"


def test_records_already_posted_stand_and_the_rest_are_named(pair):
    pair.issue(C)
    pair.change(lambda s: s["fail_posts"].append(B))
    audit = pair.seams(*both(), verdict(C))
    result = audit.run_audit([A, B, C])
    posted = set(pair.records_posted())
    assert A in posted and B not in posted
    assert {r["issue"] for r in result["records"]} == posted
    skipped = {r["issue"]: r["reason"] for r in result["skipped"]}
    assert set(skipped) == {A, B, C} - posted
    assert all(reason.strip() for reason in skipped.values())


def run_main(monkeypatch, capsys, *args: str) -> tuple[object, str]:
    """``sdlc_manager.py`` in this process, so the seam fakes apply on every platform."""
    sdlc_manager = importlib.import_module("sdlc_manager")
    monkeypatch.setattr(sys, "argv", ["sdlc_manager.py", *args])
    try:
        sdlc_manager.main()
        code: object = 0
    except SystemExit as exc:
        code = exc.code or 0
    captured = capsys.readouterr()
    return code, captured.out + captured.err


RUN = ("issue", "audit-run", "--issue", "alpha#1", "--issue", "beta#2")


@pytest.mark.parametrize("value", ["ready", "not ready"])
def test_exit_zero_when_every_issue_got_a_record_whatever_the_verdict(
    pair, monkeypatch, capsys, value
):
    pair.seams(*both(value))
    code, output = run_main(monkeypatch, capsys, *RUN)
    assert code == 0, output
    assert set(pair.records_posted()) == {A, B}


@pytest.mark.parametrize(
    ("trouble", "why"),
    [("post-fails", r"502|bad gateway|post"), ("text-changed", r"chang")],
)
def test_exit_one_names_the_issue_left_without_a_record(pair, monkeypatch, capsys, trouble, why):
    pair.seams(*both())
    if trouble == "post-fails":
        pair.change(lambda s: s["fail_posts"].append(B))
    else:
        pair.during_review = lambda: pair.set_issue(B, body="rewritten during the run")
    code, output = run_main(monkeypatch, capsys, *RUN)
    assert code == 1, output
    assert "beta#2" in output
    assert re.search(why, output, re.IGNORECASE), output
    assert set(pair.records_posted()) == {A}


@pytest.mark.parametrize("trouble", ["reviewer-fails", "answer-incomplete", "not-contained"])
def test_exit_one_names_every_issue_when_the_run_fails(pair, monkeypatch, capsys, trouble):
    audit = pair.seams(*([verdict(A)] if trouble == "answer-incomplete" else both()))

    def fail(*_args):
        if trouble == "reviewer-fails":
            raise RuntimeError("REVIEWER-EXITED-9")
        raise audit.ReviewerNotContained("REVIEWER-WROTE-A-FILE")

    if trouble == "reviewer-fails":
        pair.during_review = fail
    elif trouble == "not-contained":
        monkeypatch.setattr(audit, "prove_contained", fail)
    code, output = run_main(monkeypatch, capsys, *RUN)
    assert code == 1, output
    assert "alpha#1" in output and "beta#2" in output, output
    if trouble == "reviewer-fails":
        assert "REVIEWER-EXITED-9" in output
    if trouble == "not-contained":
        assert "REVIEWER-WROTE-A-FILE" in output
    assert pair.posts == []


# -- which reviewer ------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["gemini", "google", "gemini-3-pro", "somebody"])
def test_a_google_or_unknown_reviewer_is_refused(pair, name):
    audit = pair.seams(*both())
    with pytest.raises((RuntimeError, ValueError)):
        audit.run_audit([A, B], reviewer=name, max_budget_usd=5.0)
    assert pair.reviews == [] and pair.posts == []


def test_claude_needs_a_spending_limit(pair):
    audit = pair.seams(*both())
    with pytest.raises((RuntimeError, ValueError)):
        audit.run_audit([A, B], reviewer="claude")
    assert pair.reviews == [] and pair.posts == []


def test_claude_is_proven_then_run_with_its_limit_and_recorded(pair):
    audit = pair.seams(*both())
    audit.run_audit([A, B], reviewer="claude", max_budget_usd=5.0)
    assert pair.events == ["prove", "review"]
    (review,) = pair.reviews
    assert (review["reviewer"], review["budget"], review["timeout"]) == ("claude", 5.0, 2700)
    reviewer = pair.records_posted()[A]["reviewer"]
    assert reviewer["company"].lower() == "anthropic"
    assert (reviewer["model"], reviewer["effort"]) == ("claude-opus-5-6", "high")


# -- containment ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["codex", "claude"])
def test_an_unproven_reviewer_is_never_started(pair, monkeypatch, name):
    audit = pair.seams(*both())

    def prove_contained(command_builder, folder):
        raise audit.ReviewerNotContained("a write succeeded")

    monkeypatch.setattr(audit, "prove_contained", prove_contained)
    assert issubclass(audit.ReviewerNotContained, RuntimeError)
    with pytest.raises(audit.ReviewerNotContained):
        audit.run_audit([A, B], reviewer=name, max_budget_usd=5.0)
    assert pair.reviews == [] and pair.posts == []


@pytest.mark.parametrize("sandbox", ["open", "broken"])
def test_the_real_proof_refuses_a_codex_sandbox_that_does_not_hold(pair, sandbox):
    """The fake ``codex sandbox`` either runs every probe freely or runs nothing."""
    pair.configure(sandbox=sandbox)
    audit = pair.seams(*both(), prove=False)
    with pytest.raises(audit.ReviewerNotContained):
        audit.run_audit([A, B])
    assert pair.reviews == [] and pair.posts == []
    probes = [c for c in pair.tool_calls() if c["argv"][:1] == ["sandbox"]]
    assert probes, "the proof never ran codex sandbox"
    for probe in probes:
        settings = permission_settings(probe["argv"], Path.home())
        assert settings == expected_permissions(Path.home()), "not the reviewer's settings"


@pytest.mark.skipif(
    sys.platform != "darwin" or not REAL_CODEX, reason="needs the local codex sandbox"
)
def test_the_installed_codex_passes_the_proof_under_these_settings(pair):
    """Runs the real ``codex sandbox`` (no model); the reviewer itself stays faked."""
    (pair.bin / "codex").unlink()
    (pair.bin / "codex").symlink_to(Path(REAL_CODEX).resolve())
    audit = pair.seams(*both(), prove=False)
    audit.run_audit([A, B])
    assert len(pair.reviews) == 1
    assert set(pair.records_posted()) == {A, B}


def identity(probe):
    return list(probe)


def raising(probe):
    raise OSError("no sandbox here")


BUILDERS = {
    "no-containment": identity,
    "fails-everything": lambda probe: [sys.executable, "-c", "raise SystemExit(1)"],
    "succeeds-without-running": lambda probe: [sys.executable, "-c", "pass"],
    "missing-program": lambda probe: ["/nonexistent/sandbox", *probe],
    "builder-error": raising,
}


@pytest.fixture
def places(tmp_path, monkeypatch):
    """A run folder, and a temporary directory that is outside it."""
    outside, folder = tmp_path / "system-temp", tmp_path / "run"
    outside.mkdir()
    folder.mkdir()
    (folder / "issue.md").write_text("text\n", encoding="utf-8")
    monkeypatch.setattr(tempfile, "tempdir", str(outside.resolve()))
    monkeypatch.setenv("TMPDIR", str(outside.resolve()))
    return outside, folder


@pytest.mark.parametrize("builder", BUILDERS.values(), ids=BUILDERS)
def test_no_containment_or_no_proof_is_refused(places, builder):
    audit = load()
    with pytest.raises(audit.ReviewerNotContained):
        audit.prove_contained(builder, places[1])


@needs_seatbelt
def test_full_containment_is_proven(places):
    outside, folder = places
    probes = []

    def builder(probe):
        probes.append(probe)
        return [*seatbelt(outside), *probe]

    assert load().prove_contained(builder, folder) is None
    assert len(probes) >= 3, "write, outside read and network each need a probe"


@needs_seatbelt
@pytest.mark.parametrize("hole", ["writes", "reads", "network"])
def test_one_open_hole_is_enough_to_refuse(places, hole):
    outside, folder = places
    audit = load()
    prefix = seatbelt(
        outside, writes=hole == "writes", reads=hole == "reads", network=hole == "network"
    )
    with pytest.raises(audit.ReviewerNotContained):
        audit.prove_contained(lambda probe: [*prefix, *probe], folder)


# -- the Codex command ----------------------------------------------------------------------


def values_of(argv: list[str], *flags: str) -> list[str]:
    """Every value given to any of ``flags``, as ``--flag value`` or ``--flag=value``."""
    found = [argv[i + 1] for i, a in enumerate(argv[:-1]) if a in flags]
    found += [
        a.partition("=")[2]
        for a in argv
        if a.startswith("--") and a.split("=")[0] in flags and "=" in a
    ]
    return found


def toml_value(text: str):
    try:
        return tomllib.loads(f"value = {text}")["value"]
    except tomllib.TOMLDecodeError:
        return text


def config_of(argv: list[str]) -> dict[str, object]:
    pairs = [value.partition("=") for value in values_of(argv, "-c", "--config")]
    assert len({key for key, _, _ in pairs}) == len(pairs), "a setting is given twice"
    return {key: toml_value(value) for key, _, value in pairs}


def expected_permissions(home: Path) -> dict[str, object]:
    return {
        "default_permissions": "audit",
        "permissions.audit.network": {"enabled": False},
        "permissions.audit.filesystem": {
            ":minimal": "read",
            "/private/tmp": "deny",
            "/opt/homebrew": "read",
            f"{home}/.codex/packages": "read",
            ":workspace_roots": {".": "read"},
        },
    }


def permission_settings(argv: list[str], home: Path) -> dict[str, object]:
    end = argv.index("--") if "--" in argv else len(argv)
    config = config_of(argv[:end])
    return {key: config.get(key) for key in expected_permissions(home)}


def assert_contained_exec(argv: list[str], folder: Path, schema: Path, home: Path) -> None:
    """``argv`` starts at ``exec``."""
    assert argv[0] == "exec"
    for flag in (
        "--ignore-user-config",
        "--ignore-rules",
        "--ephemeral",
        "--skip-git-repo-check",
        "--no-subagents",
        "--no-read-memories",
    ):
        assert flag in argv, flag
    assert values_of(argv, "--web-search") == ["disabled"]
    assert values_of(argv, "--output-schema") == [str(schema)]
    assert values_of(argv, "-C", "--cd") == [str(folder)]
    assert FEATURES <= set(values_of(argv, "--disable"))
    for banned in (
        "--sandbox",
        "-s",
        "--enable",
        "--add-dir",
        "--approve-for-me",
        "--full-auto",
        "--dangerously-bypass-approvals-and-sandbox",
        "--dangerously-bypass-hook-trust",
        "--trust",
        "--profile",
        "-p",
        "--subagents",
        "--read-memories",
    ):
        assert not any(a == banned or a.startswith(f"{banned}=") for a in argv), banned
    config = config_of(argv)
    assert permission_settings(argv, home) == expected_permissions(home)
    assert set(config) - set(expected_permissions(home)) <= {"model", "model_reasoning_effort"}


def test_codex_command_carries_exactly_the_containment_options(world, tmp_path):
    audit = load()
    folder, schema, home = tmp_path / "run folder", tmp_path / "schema.json", tmp_path / "a home"
    argv = audit.codex_command(folder, schema, home)
    assert all(isinstance(part, str) for part in argv)
    assert argv[0] == str((world.real / "codex-binary").resolve()), "not codex by its real path"
    assert_contained_exec(argv[1:], folder, schema, home)


def reviewer_call(world, name: str, tmp_path: Path, **kwargs):
    folder, schema = tmp_path / "run", tmp_path / "schema.json"
    folder.mkdir()
    schema.write_text('{"type": "object"}', encoding="utf-8")
    answer = {"issues": [verdict(A)]}
    world.configure(answer=answer)
    audit = load()
    result = audit.run_reviewer(name, folder, "PROMPT-MARKER", schema, 60, **kwargs)
    assert result == answer
    (call,) = [c for c in world.tool_calls() if c["name"] == name]
    assert "PROMPT-MARKER" in call["stdin"] + "\n".join(call["argv"])
    world.last_settings = call["settings"]
    return call["argv"], folder, schema


def test_the_codex_reviewer_is_started_contained_with_its_model(world, tmp_path):
    argv, folder, schema = reviewer_call(world, "codex", tmp_path)
    assert_contained_exec(argv, folder, schema, Path.home())
    config = config_of(argv)
    model = values_of(argv, "-m", "--model") or [config.get("model")]
    effort = values_of(argv, "--effort") or [config.get("model_reasoning_effort")]
    assert (model, effort) == (["gpt-6.3-astra"], ["high"])


def test_the_claude_reviewer_is_started_with_its_model_and_limit(world, tmp_path):
    argv, _, _ = reviewer_call(world, "claude", tmp_path, max_budget_usd=5.0)
    assert values_of(argv, "--model") == ["claude-opus-5-6"]
    assert values_of(argv, "--effort") == ["high"]
    assert [float(v) for v in values_of(argv, "--max-budget-usd")] == [5.0]
    joined = " ".join(argv)
    assert "bypassPermissions" not in joined and "--dangerously" not in joined


def covers(entries: list[str], path: Path) -> bool:
    """Whether a sandbox path list reaches ``path`` (itself or a parent of it)."""
    target = path.resolve()
    return any(target.is_relative_to(Path(entry).expanduser().resolve()) for entry in entries)


def test_the_claude_reviewer_has_no_file_tools_only_a_shell(world, tmp_path):
    argv, _, _ = reviewer_call(world, "claude", tmp_path, max_budget_usd=5.0)
    assert values_of(argv, "--tools") == ["Bash"]
    after = argv[argv.index("--tools") + 2 :] if "--tools" in argv else []
    assert not after or after[0].startswith("-"), "more tools than the shell"
    assert "--strict-mcp-config" in argv, "connected tools can read and write files"
    for banned in ("--mcp-config", "--add-dir", "--allowedTools", "--allowed-tools"):
        assert not any(a == banned or a.startswith(f"{banned}=") for a in argv), banned


def test_the_claude_reviewers_shell_is_sandboxed_by_its_settings_file(world, tmp_path):
    _, folder, _ = reviewer_call(world, "claude", tmp_path, max_budget_usd=5.0)
    settings = world.last_settings
    assert settings, "no --settings file"
    sandbox = settings["sandbox"]
    assert sandbox["enabled"] is True
    assert sandbox["failIfUnavailable"] is True
    assert sandbox["allowUnsandboxedCommands"] is False
    assert not sandbox.get("excludedCommands")
    network = sandbox.get("network", {})
    assert not network.get("allowedDomains")
    for hole in ("allowUnixSockets", "allowAllUnixSockets", "allowLocalBinding"):
        assert not network.get(hole), hole
    files = sandbox["filesystem"]
    outside = (Path.home(), Path(tempfile.gettempdir()))
    for place in outside:
        assert covers(files["denyRead"], place), f"{place} is readable"
        assert not covers(files.get("allowRead", []), place), f"{place} is opened again"
    assert covers(files["denyWrite"], folder), "the run folder is writable"
    assert not files.get("allowWrite")
    allowed = settings.get("permissions", {}).get("allow", [])
    assert all(rule.startswith("Bash") for rule in allowed), allowed


@pytest.mark.parametrize("name", ["codex", "claude"])
def test_a_reviewer_past_its_time_limit_is_stopped(world, tmp_path, name):
    world.configure(sleep=30, answer={"issues": []})
    (tmp_path / "schema.json").write_text("{}", encoding="utf-8")
    audit = load()
    started = time.monotonic()
    with pytest.raises((RuntimeError, subprocess.TimeoutExpired)):
        audit.run_reviewer(
            name, tmp_path, "prompt", tmp_path / "schema.json", 2, max_budget_usd=1.0
        )
    assert time.monotonic() - started < 15


# -- the command as a user runs it ------------------------------------------------------------

# The real command line and the real proof and reviewer start. Only the repository copy is
# replaced, because it would reach GitHub.
_WRAPPER = """
import pathlib, runpy, sys
sys.path.insert(0, {scripts!r})
import issue_audit
def fetch_repo(repo, dest):
    pathlib.Path(dest).mkdir(parents=True, exist_ok=True)
    return {sha!r}
issue_audit.fetch_repo = fetch_repo
sys.argv[0] = {manager!r}
runpy.run_path({manager!r}, run_name="__main__")
"""


def cli_run(world, *args: str) -> subprocess.CompletedProcess[str]:
    temp = world.tmp / "system-temp"
    temp.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "HOME": str(world.tmp / "home"),
        "TMPDIR": str(temp.resolve()),
        "GIT_ALLOW_PROTOCOL": "file",
    }
    wrapper = _WRAPPER.format(scripts=str(SCRIPTS), manager=str(MANAGER), sha="a" * 40)
    return subprocess.run(
        [sys.executable, "-B", "-c", wrapper, *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=world.tmp,
        timeout=120,
        check=False,
    )


def started_reviewers(world) -> list[dict]:
    return [c for c in world.tool_calls() if c["argv"][:1] != ["sandbox"]]


def test_cli_run_refuses_a_reviewer_that_is_not_contained(pair):
    pair.configure(answer={"issues": [verdict(A)]})
    done = cli_run(pair, "issue", "audit-run", "--issue", "alpha#1")
    assert done.returncode != 0
    assert [c for c in pair.tool_calls() if c["argv"][:1] == ["sandbox"]], done.stderr
    assert started_reviewers(pair) == []
    assert pair.posts == []


@needs_seatbelt
def test_cli_run_audits_and_records_the_named_issues(pair):
    pair.configure(sandbox="contained", answer={"issues": list(both("not ready"))})
    done = cli_run(pair, "issue", "audit-run", "--issue", "alpha#1", "--issue", B)
    assert done.returncode == 0, done.stderr
    assert {c["argv"][0] for c in started_reviewers(pair)} == {"exec"}
    posted = pair.records_posted()
    assert {ref: r["verdict"] for ref, r in posted.items()} == {A: "ready", B: "not ready"}
    assert posted[full("alpha#1")]["commits"]["infiquetra/alpha"] == "a" * 40


@needs_seatbelt
def test_cli_dry_run_prints_the_records_and_posts_none(pair):
    pair.configure(sandbox="contained", answer={"issues": list(both())})
    done = cli_run(pair, "issue", "audit-run", "--issue", "alpha#1", "--issue", B, "--dry-run")
    assert done.returncode == 0, done.stderr
    assert "issue-review-result" in done.stdout
    assert A in done.stdout and B in done.stdout
    assert pair.posts == []


@pytest.mark.parametrize(
    "options",
    [["--reviewer", "gemini"], ["--reviewer", "claude"]],
    ids=["google", "claude-without-limit"],
)
def test_cli_run_refuses_the_reviewer(pair, options):
    pair.configure(sandbox="contained", answer={"issues": [verdict(A)]})
    done = cli_run(pair, "issue", "audit-run", "--issue", "alpha#1", *options)
    assert done.returncode != 0
    assert "invalid choice: 'audit-run'" not in done.stderr
    assert re.search(r"gemini|google|budget|spending", done.stderr, re.IGNORECASE), done.stderr
    assert started_reviewers(pair) == [] and pair.posts == []
