"""Issue 433. Drive both packet phases with the bundled client and an offline endpoint."""

from __future__ import annotations

import io
import json
import runpy
import subprocess
import urllib.error
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
load = runpy.run_path(str(SCRIPTS / "reviews_loader.py"))["load"]
MARKER = "private-provider-body"
HARM = "data-lost-or-corrupted"


def _write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return str(path)


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    root = tmp_path_factory.mktemp("review")

    def git(*args):
        subprocess.run(["git", *args], cwd=root, capture_output=True, check=True)

    git("init", "-b", "main")
    git("config", "user.name", "Review Test")
    git("config", "user.email", "review@example.invalid")
    git("commit", "--allow-empty", "-m", "base")
    (root / "app.py").write_text(
        "def save(rows):\n" + "".join(f"    rows.pop({i})\n" for i in range(5)),
        encoding="utf-8",
    )
    git("add", "app.py")
    git("commit", "-m", "change")
    return root


def _finding(index):
    return {
        "key": f"f{index}", "origin": "open-search", "lens": "correctness", "row": "judged",
        "location": {
            "scope": "lines", "file": "app.py", "function": "save",
            "anchor": f"rows.pop({index})", "lines": {"start": index + 2, "end": index + 2},
        },
        "language": "python", "statement": f"Saving drops row {index}.",
        "consequence": HARM, "trigger": "normal-use", "introduced": True,
        "evidence": "reproduced",
        "proof": {
            "test": f"test_save.py::test_row_{index}", "command": "pytest test_save.py",
            "output": f"AssertionError: lost row {index}",
        },
    }


def _response(outcome, questions):
    if isinstance(outcome, int):
        raise urllib.error.HTTPError(
            "https://example.invalid", outcome, MARKER, {"X-Detail": MARKER},
            io.BytesIO(MARKER.encode()),
        )
    if outcome == "timeout":
        raise TimeoutError(MARKER)
    if outcome == "refused":
        raise urllib.error.URLError(ConnectionRefusedError(MARKER))
    if outcome == "malformed":
        return io.BytesIO(MARKER.encode())
    if "consequence" in questions:
        answers = {"consequence": {"type": "choice", "choice": "style", "confidence": 0.95}}
    else:
        answers = {key: {"type": "noul", "noul": 0.01} for key in questions}
    return io.BytesIO(json.dumps({
        "model": "jev-test", "answers": answers, "usage": {"input_tokens": 10, "output_tokens": 2},
    }).encode())


@pytest.fixture
def review(tmp_path, repo, monkeypatch):
    command = load("review_command")
    client = load("bundled_fleet").load("typesafe_client")
    # Keep the reproduction evidence fixed across outages and never post a trace.
    monkeypatch.setattr(command, "_rerun_findings", lambda *args: [])
    monkeypatch.setattr(command, "_post_trace", lambda *args: None)
    home = tmp_path / "home"
    home.mkdir()
    packet = tmp_path / "packet"
    builder = _write(tmp_path / "builder.json", {
        "kind": "builder_record", "schema": command.review_records.SCHEMA, "unit": "save",
        "acceptance_criteria": [{"id": "save", "text": "Keep all rows.", "checks": ["line"]}],
        "declarations": [], "reasons": [],
    })
    profile = _write(tmp_path / "profile.json", {"schema": "repository_profile.v1"})
    bank = _write(tmp_path / "bank.json", {
        "schema": "question_bank.v1",
        "questions": [{
            "id": "correctness.save", "lens": "correctness", "kind": "yes-no", "piece": "function",
            "options": [{"id": "yes", "definition": "loses data"},
                        {"id": "no", "definition": "preserves data"}],
        }],
    })

    def run(sweep, picks, *, legacy=False, missing_bank=False):
        calls = []
        outcomes = iter(picks)

        def ask(state, questions, **kwargs):
            stage = "pick" if "consequence" in questions else "sweep"
            outcome = next(outcomes) if stage == "pick" else sweep
            env = {} if outcome == "no-key" else {client.KEY_ENV: "fixture"}

            def urlopen(request, timeout):
                calls.append(stage)
                return _response(outcome, questions)

            return client.ask(state, questions, transport="urllib", getenv=env.get,
                              urlopen=urlopen, max_attempts=1, **kwargs)

        assert command.main([
            "prepare", "--repo", str(repo), "--base", "HEAD^", "--head", "HEAD",
            "--profile", profile, "--builder-record", builder, "--home", str(home),
            "--bank", bank + ".missing" if missing_bank else bank, "--out", str(packet),
        ], adapters=[], ask=ask) == 0
        if legacy:
            (packet / "jev-sweep.json").unlink(missing_ok=True)
        where = json.loads((packet / "where-to-look.json").read_text())
        answer = _write(tmp_path / "answer.json", {
            "schema": command.reviewer_answer.ANSWER_SCHEMA,
            "items": [
                {"index": i, "file": item["location"]["file"],
                 "answer": {"kind": "cleared", "reason": "Checked separately."}}
                for i, item in enumerate(where)
            ],
            "findings": [_finding(i) for i in range(len(picks))],
        })
        result = _write(tmp_path / "result.json", {
            "session_id": "review", "agent_id": "", "vendor": "claude", "model": "opus",
            "effort": "high", "prompt_sha256": "ab" * 32, "configuration": {"fingerprint": "cd" * 32},
            "usage": {"input_tokens": 10, "cache_read_input_tokens": 1,
                      "cache_creation_input_tokens": 2, "output_tokens": 3,
                      "cost_usd": 0.5, "seconds": 1.5},
            "scratch": {"path": str(tmp_path), "changes": {"added": [], "modified": [], "deleted": []}},
        })
        assert command.main([
            "finish", "--packet", str(packet), "--home", str(home),
            "--answer", answer, "--result", result,
        ], ask=ask) == 0
        assert calls.count("sweep") == int(sweep not in ("no-key", "not-run"))
        assert calls.count("pick") == len(picks) - picks.count("no-key")
        return packet

    return run


def _read(packet, name):
    raw = (packet / f"{name}.json").read_text(encoding="utf-8")
    assert MARKER not in raw
    return json.loads(raw)


def test_bundled_request_preserves_metrics_and_scrubs_secrets():
    client = load("bundled_fleet").load("typesafe_client")
    captured = []

    def urlopen(request, timeout):
        captured.append(request)
        return _response("ok", {"check": {}})

    result = client.ask(
        {"token_budget": 640000, "access_token": "privatevalue",
         "diff": "token_delta = previous_total; bot_token=privatevalue"},
        {"check": {"type": "noul", "instructions": "Is this a metric?"}},
        transport="urllib", urlopen=urlopen, getenv={client.KEY_ENV: "fixture"}.get,
    )
    assert result.ok
    (request,) = captured
    state = json.loads(request.data)["state"]
    assert "privatevalue" not in json.dumps(state)
    assert state["token_budget"] == 640000
    assert "token_delta = previous_total;" in state["diff"]
    assert request.get_header("User-agent") == "infiquetra-typesafe-client/1.0"


def test_outage_keeps_reproduced_harm(review):
    packet = review(403, [403])
    run = _read(packet, "review-run")
    # Captured on 1451bfa9. Transport diagnostics must not change any grading input or outcome.
    finding = _finding(0)
    del finding["origin"], finding["key"], finding["row"]
    identity = "rf:68c2206fa9adcc9563540ed493b81b07"
    assert run["findings"] == [{
        **finding, "id": identity, "kind": "finding", "schema": "review_records.v1",
        "rule": {"ref": "open-search", "row": "judged"}, "subject": "code",
        "source": {"kind": "llm", "model": "unknown", "name": "targeted-reviewer:claude"},
        "severity": "blocks", "enforced": True, "unconfirmed": True, "degraded": False,
        "severity_basis": {"modifiers": ["always-blocks"], "row": "judged.harm-reproduced"},
        "consequence_jev": None, "consequence_jev_confidence": None,
        "flags": ["unconfirmed"], "merge_outcome": None,
    }]
    assert run["merge"] == {"allowed": False, "blocking": [identity], "report_only_blocks": []}
    assert run["may_block"] == {"correctness": {"none": False}}
    grade = {
        "kind": "lens_grade", "schema": "review_records.v1", "grade": "A", "blocks": 0,
        "fix_later": 0, "notes": 0, "may_block": {}, "degraded_inputs": [],
    }
    assert run["lens_grades"] == [
        {**grade, "lens": "correctness", "grade": "D", "blocks": 1,
         "may_block": {"none": False, "python": False}, "degraded_inputs": [_mapped("classifier")]},
        {**grade, "lens": "security"},
        {**grade, "lens": "testing"},
        {**grade, "lens": "architecture-maintainability"},
    ]
    assert run["jev_degraded"]["degraded"] is True


def _mapped(reason):
    return {"tool": "jev", "input": "sweep", "language": "none",
            "lens": "correctness", "reason": reason}


# Expected client status, HTTP status and exception class for each simulated response.
DIAGNOSTICS = {
    "ok": ("ok", None, None),
    403: ("error", 403, None),
    503: ("error", 503, None),
    "timeout": ("timeout", None, "TimeoutError"),
    "refused": ("error", None, "ConnectionRefusedError"),
    "malformed": ("malformed", None, None),
    "no-key": ("error", None, None),
}


@pytest.mark.parametrize("outcome", [403, "refused", "no-key"])
def test_reviewer_projects_failed_pick(outcome):
    reviewer = load("reviewer_answer")
    client = load("bundled_fleet").load("typesafe_client")
    env = {} if outcome == "no-key" else {client.KEY_ENV: "fixture"}

    def ask(state, questions):
        return client.ask(
            state, questions, transport="urllib", getenv=env.get, max_attempts=1,
            urlopen=lambda request, timeout: _response(outcome, questions),
        )

    answer = {"schema": reviewer.ANSWER_SCHEMA, "items": [], "findings": [_finding(0)]}
    result = {"vendor": "claude", "scratch": {"changes": {}}}
    records = reviewer.to_records(answer, [], result, ask=ask)
    (pick,) = records["consequence_picks"]
    assert pick["jev_status"] == "request-failed"
    assert (pick["jev_request"], pick["jev_http_status"], pick["jev_transport_error"]) == (
        DIAGNOSTICS[outcome]
    )
    assert pick["jev_no_key"] is (outcome == "no-key")
    assert MARKER not in json.dumps(pick)


@pytest.mark.parametrize(("sweep", "picks"), [
    pytest.param(403, ["ok", "ok"], id="sweep-only"),
    pytest.param("ok", [503, 403, 503], id="picks-only"),
    pytest.param("ok", ["ok", "malformed", 403, "ok"], id="mixed"),
    pytest.param("no-key", ["no-key", "no-key"], id="no-key"),
    pytest.param("timeout", ["timeout", "refused", "timeout"], id="timeout"),
    pytest.param("refused", ["refused"], id="connection-refused"),
    pytest.param("malformed", ["malformed"], id="malformed"),
    pytest.param("ok", [], id="no-eligible-findings"),
    pytest.param("ok", ["ok", "ok"], id="success"),
])
def test_packet_diagnostics(review, sweep, picks):
    packet = review(sweep, picks)
    run = _read(packet, "review-run")
    entries = _read(packet, "consequence-picks")
    degraded = _read(packet, "degraded")
    assert load("review_records").validate(run) == []
    reason = None if sweep == "ok" else "no-key" if sweep == "no-key" else "classifier"
    mapped = [_mapped(reason)] if reason else []
    assert [d for d in degraded if d["tool"] == "jev"] == mapped
    assert [d for d in run["degraded_inputs"] if d["tool"] == "jev"] == mapped
    assert len(entries) == len(picks)
    for entry, outcome in zip(entries, picks, strict=True):
        request, code, error = DIAGNOSTICS[outcome]
        assert entry["status"] == ("accepted" if outcome == "ok" else "request-failed")
        assert entry["request"] == request
        assert entry["http_status"] == code
        assert entry["transport_error"] == error
        assert entry["no_key"] is (outcome == "no-key")

    status, code, error = DIAGNOSTICS[sweep]
    summary = {
        "known": True, "requests": int(sweep != "no-key"), "failed": int(sweep != "ok"),
        "reason": reason, "request": status if reason else None,
        "http_status": code, "transport_error": error,
    }
    assert _read(packet, "jev-sweep") == summary
    expected = [DIAGNOSTICS[outcome] for outcome in picks]
    requests = [request for request, _, _ in expected]
    assert run["jev_degraded"] == {
        "degraded": sweep != "ok" or any(outcome != "ok" for outcome in picks),
        "sweep": summary,
        "picks": {
            "eligible": len(picks), "requests": len(picks) - picks.count("no-key"),
            "failed": len(picks) - picks.count("ok"), "no_key": "no-key" in picks,
            "by_request": {k: requests.count(k) for k in ("ok", "error", "timeout", "malformed")},
            "http_status": sorted({code for _, code, _ in expected if code is not None}),
            "transport_error": sorted({err for _, _, err in expected if err is not None}),
        },
    }


def test_provider_text_never_reaches_any_packet_record(review):
    packet = review(403, [403, "malformed"])
    for name in ("degraded", "consequence-picks", "review-run", "jev-sweep"):
        _read(packet, name)


def test_older_packet_reports_unknown_sweep_counts(review):
    packet = review("ok", ["ok"], legacy=True)
    summary = _read(packet, "review-run")["jev_degraded"]["sweep"]
    assert summary["known"] is False
    assert summary["requests"] is None
    assert summary["failed"] is None


@pytest.mark.parametrize("cause", ["no-bank", "no-rate", "exception"])
def test_sweep_not_run(review, monkeypatch, cause):
    if cause == "no-rate":
        monkeypatch.setattr(load("review_command"), "_jev_rate", lambda: None)
    elif cause == "exception":
        def unavailable(*args, **kwargs):
            raise RuntimeError("classifier unavailable")

        monkeypatch.setattr(load("bundled_fleet").load("jev_sweep"), "sweep", unavailable)
    packet = review("not-run", ["ok"], missing_bank=cause == "no-bank")
    summary = _read(packet, "jev-sweep")
    assert summary["reason"] == "not-run"
    assert summary["requests"] == 0
    diagnostics = _read(packet, "review-run")["jev_degraded"]
    assert diagnostics["sweep"] == summary
    assert diagnostics["degraded"] is True
