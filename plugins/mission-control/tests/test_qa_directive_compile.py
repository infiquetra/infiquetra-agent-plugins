"""QA Directive validation and the team-hermod intake compiler (#439).

The payload tests validate against a copy of team-hermod's public job-payload schema at
ef575f3c05d71a8c818b554c1a0e8e5acb06cc0c. A missing fixture fails; it never skips.
Every credential below is synthetic, and is joined from two pieces so that no scanner
takes it for a real one.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PACKAGE_ROOT / "scripts"))

import qa_directive  # noqa: E402
import sdlc_manager  # noqa: E402

SCHEMA_PATH = PACKAGE_ROOT / "tests" / "fixtures" / "team_hermod_job_payload.schema.json"

BENCH_TAGS = [
    "env:utm-macos",
    "env:ios-sim",
    "env:ios-device",
    "env:ipados-device",
    "env:android-pixel",
    "env:mac-safari",
    "env:audio-mic",
    "env:macos-intel",
    "env:liquid-visual",
    "env:web-box",
    "env:linux-runner",
    "env:aws-nonprod",
]
TAG_GUIDE = f"(valid bench tags: {', '.join(BENCH_TAGS)})"
DIRECTIVE = """\
mode: hermod
environment: nonprod
bench_tags: env:web-box, env:aws-nonprod
personas: parent, student
journeys:
- Open the portfolio and see the whole badge
- [ ] Resize to a phone width
regression_ring: false"""
SECRET_ERROR = (
    "**QA Directive**: contains an inline secret or credential (value withheld); remove it "
    f"and name where the credential is stored instead {TAG_GUIDE}"
)
# (line as an author would write it, the part that must never be repeated)
SYNTHETIC_SECRETS = [
    ("Bearer " + "synthetic0value0one", "synthetic0value0one"),
    ("sk-" + "synthetic0value0two", "synthetic0value0two"),
    ("ghp_" + "synthetic0value0three", "synthetic0value0three"),
    ("github_pat_" + "synthetic0value0four", "synthetic0value0four"),
    ("AKIA" + "SYNTHETIC0VALUE5", "SYNTHETIC0VALUE5"),
    ("ASIA" + "SYNTHETIC0VALUE6", "SYNTHETIC0VALUE6"),
    ("-----BEGIN " + "OPENSSH PRIVATE KEY-----", "OPENSSH"),
    ("password: synthetic-seven", "synthetic-seven"),
    ("QA_PASSWORD=synthetic-seven", "synthetic-seven"),
    ('"token": "synthetic-eight"', "synthetic-eight"),
    ("api_key=synthetic-nine", "synthetic-nine"),
    ("client secret: synthetic-ten", "synthetic-ten"),
    ("access_code: 424242", "424242"),
    ("https://parent:" + "synthetic-eleven@app.example.com/", "synthetic-eleven"),
]


def _edited(pattern: str, replacement: str) -> str:
    text = re.sub(pattern, replacement, DIRECTIVE, count=1, flags=re.DOTALL)
    assert text != DIRECTIVE
    return text


def _issue(directive: str | None = DIRECTIVE, **changes: Any) -> dict[str, Any]:
    """A GitHub issue payload for a valid nine-section, low-risk defect."""
    sections = {
        "Objective": "Fix the clipped badge on the portfolio page",
        "Intent": "The badge text is cut off on narrow screens.",
        "Out-of-scope / non-goals": "- No other page changes",
        "Files expected to change": "src/views/PortfolioBadge.tsx",
        "Tests to add or update": "tests/PortfolioBadge.test.tsx",
        "Context library links": "_none_",
        "Acceptance criteria": "- [ ] `npm test` exits 0",
        "Verification": "```bash\nnpm test\n```",
        "Risk": "low\nStyling change on one page.",
    }
    if directive is not None:
        sections["QA Directive"] = directive
    sections.update(changes.pop("sections", {}))
    return {
        "title": "[DEFECT] Badge is clipped",
        "body": "\n\n".join(f"### {name}\n\n{text}" for name, text in sections.items()) + "\n",
        "labels": [{"name": "defect"}, {"name": "needs-plan"}],
    } | changes


def _compile(issue: dict[str, Any], *args: str, build: str = "1a2b3c4d") -> int:
    """Run the real command line against a mocked issue. Returns the exit code."""
    argv = ["sdlc_manager.py", "flow", "compile-qa-intake", "--repo", "campps-platform"]
    argv += ["--number", "42", "--build", build, *args]
    with (
        patch.object(sys, "argv", argv),
        patch.object(sdlc_manager, "_rest_get", return_value=issue) as rest_get,
        patch.object(sdlc_manager, "_gh", side_effect=AssertionError("unexpected GitHub call")),
    ):
        try:
            sdlc_manager.main()
        except SystemExit as exit_:
            return int(exit_.code or 0)
    rest_get.assert_called_once_with("repos/infiquetra/campps-platform/issues/42")
    return 0


def _assert_matches_team_hermod_schema(payload: dict[str, Any]) -> None:
    import jsonschema

    assert SCHEMA_PATH.is_file(), f"required fixture is missing: {SCHEMA_PATH}"
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.validators.validator_for(schema)
    validator.check_schema(schema)
    validator(schema).validate(payload)
    # The intake may ignore unknown keys; a misspelled one must still fail here.
    assert set(payload) <= set(schema["properties"])


def test_validates_twelve_hermod_bench_tags_qa_required_gate_and_secret_redaction(
    capfd: pytest.CaptureFixture[str],
) -> None:
    def check(text: str | None, *labels: str) -> list[str]:
        return qa_directive.check_qa_directive(text, labels)[1]

    assert list(qa_directive.QA_BENCH_TAGS) == BENCH_TAGS
    for tag in BENCH_TAGS:
        text = _edited("env:web-box, env:aws-nonprod", tag)
        directive, failures = qa_directive.check_qa_directive(text, ["qa:required"])
        assert failures == []
        assert directive is not None and directive["bench_tags"] == [tag]
    assert check("mode: self-verify", "qa:required") == []
    assert check("mode: self-verify\nenvironment: staging\nbench_tags: env:ios-sim") == []
    assert check("mode: none") == check("_none_") == check("") == check(None) == []

    modes = "(use one of: hermod, self-verify, none)"
    environments = "(use one of: nonprod, staging)"
    cases = {
        _edited("bench_tags:.*?\n", ""): f"mode hermod needs at least one bench tag {TAG_GUIDE}",
        _edited(
            "bench_tags:.*?\n", "bench_tags:\n"
        ): f"mode hermod needs at least one bench tag {TAG_GUIDE}",
        _edited(
            "env:web-box", "env:ios-simulator"
        ): f"unknown bench tag env:ios-simulator {TAG_GUIDE}",
        _edited("mode: hermod", "mode: hermes"): f"mode is not valid {modes}",
        _edited("mode: hermod\n", ""): f"mode is required {modes}",
        _edited("nonprod\n", "sandbox\n"): f"environment is not valid {environments}",
        _edited("environment: nonprod\n", ""): f"mode hermod needs environment {environments}",
        _edited(
            "journeys:.*width\n", ""
        ): "mode hermod needs at least one journey (a bullet under `journeys:`)",
        _edited("ring: false", "ring: maybe"): "regression_ring is not valid (use true or false)",
        "mode: self-verify\nbench_tags: env:nope": f"unknown bench tag env:nope {TAG_GUIDE}",
    }
    for text, failure in cases.items():
        assert check(text) == [f"**QA Directive**: {failure}"], text

    for missing, state in (
        (None, "the section is missing"),
        ("", "the section is empty"),
        ("_No response_", "the section is empty"),
        ("_none_", "the section is declared `_none_`"),
        ("mode: none", "the directive says `mode: none`"),
    ):
        assert check(missing, "qa:required") == [
            "**QA Directive**: label `qa:required` needs mode hermod or self-verify, but "
            f"{state} {TAG_GUIDE}"
        ]

    for line, value in SYNTHETIC_SECRETS:
        for text in (
            _edited("regression_ring: false", f"- Sign in with {line}"),
            f"mode: {line}",
            f"bench_tags: {line}",
        ):
            assert check(text) == [SECRET_ERROR], line
            issue = _issue(text)
            with patch.object(sdlc_manager, "_rest_get", return_value=issue):
                for fmt in ("text", "json"):
                    with pytest.raises(sdlc_manager.CardValidationError) as raised:
                        sdlc_manager.flow_validate_card("campps-platform", 42, fmt)
                    assert raised.value.errors == [SECRET_ERROR]
                    assert value not in str(raised.value)
            assert _compile(issue) != 0
            printed = capfd.readouterr()
            assert value not in printed.out + printed.err


def test_compiles_hermod_qa_intake_markdown_and_job_payload_json_with_bench_tags(
    capfd: pytest.CaptureFixture[str],
) -> None:
    assert _compile(_issue(), "--requester", "release-captain", "--format", "json") == 0
    payload = json.loads(capfd.readouterr().out)
    assert payload == {
        "type": "e2e",
        "title": "[DEFECT] Badge is clipped",
        "system": "infiquetra/campps-platform",
        "environment": "nonprod",
        "priority": "P2",
        "requester": "release-captain",
        "build": "1a2b3c4d",
        "desired_outcomes": [
            "Open the portfolio and see the whole badge",
            "Resize to a phone width",
        ],
        "personas": ["parent", "student"],
        "target_issues": ["infiquetra/campps-platform#42"],
        "regression_ring": False,
        "bench_tags": ["env:web-box", "env:aws-nonprod"],
    }
    _assert_matches_team_hermod_schema(payload)

    for arguments in ([], ["--format", "markdown"]):
        assert _compile(_issue(), *arguments) == 0
        printed = capfd.readouterr()
        assert printed.err == ""
        brief = printed.out
        assert "\nBench tags: env:web-box, env:aws-nonprod\n" in brief
        assert len(re.findall(r"^Bench tags:", brief, re.MULTILINE)) == 1
        for expected in (
            "### System / product\n\ninfiquetra/campps-platform\n",
            "- Build: `1a2b3c4d`\n",
            "Commit https://github.com/infiquetra/campps-platform/commit/1a2b3c4d\n",
            "### Environment\n\nnonprod\n",
            "- Open the portfolio and see the whole badge\n- Resize to a phone width\n",
            "- parent\n- student\n",
            "### Regression ring\n\nNo\n",
            "https://github.com/infiquetra/campps-platform/issues/42\n",
            "No secrets",
        ):
            assert expected in brief
        assert not qa_directive.contains_secret(brief)

    # A valid directive does not rescue an invalid card.
    broken = _issue(sections={"Verification": "Run the tests."})
    assert qa_directive.check_qa_directive(DIRECTIVE, [])[1] == []
    assert _compile(broken, "--format", "json") != 0
    printed = capfd.readouterr()
    assert printed.out == ""
    assert "Verification" in printed.err


def test_global_json_format_selects_the_payload(capfd: pytest.CaptureFixture[str]) -> None:
    argv = ["sdlc_manager.py", "--format", "json", "flow", "compile-qa-intake"]
    argv += ["--repo", "infiquetra/campps-platform", "--number", "42", "--build", "v1.2.3"]
    with (
        patch.object(sys, "argv", argv),
        patch.object(sdlc_manager, "_rest_get", return_value=_issue()),
    ):
        sdlc_manager.main()
    assert json.loads(capfd.readouterr().out)["build"] == "v1.2.3"


def test_directive_and_labels_choose_type_system_and_priority(
    capfd: pytest.CaptureFixture[str],
) -> None:
    def payload(directive: str, *labels: str) -> dict[str, Any]:
        issue = _issue(directive, labels=[{"name": name} for name in ("defect", *labels)])
        assert _compile(issue, "--format", "json") == 0
        compiled = json.loads(capfd.readouterr().out)
        _assert_matches_team_hermod_schema(compiled)
        return compiled

    for job_type in ("engagement", "e2e", "security-privacy", "retest"):
        assert payload(f"{DIRECTIVE}\ntype: {job_type}")["type"] == job_type
    assert payload(f"{DIRECTIVE}\nsystem: CAMPPS portfolio")["system"] == "CAMPPS portfolio"
    assert payload(f"{DIRECTIVE}\nrepo: infiquetra/other")["system"] == "infiquetra/other"
    assert payload(DIRECTIVE, "high-priority")["priority"] == "P1"
    assert payload(DIRECTIVE, "high-priority", "critical")["priority"] == "P0"
    assert payload(f"{DIRECTIVE}\npriority: P3", "critical")["priority"] == "P3"

    minimal = payload("mode: hermod\nenvironment: staging\nbench_tags: env:ios-sim\njourneys: a; b")
    assert minimal["personas"] == []
    assert minimal["regression_ring"] is True
    assert minimal["desired_outcomes"] == ["a", "b"]
    repeated = payload(_edited("env:aws-nonprod", "env:ios-sim, env:web-box"))
    assert repeated["bench_tags"] == ["env:web-box", "env:ios-sim"]


def test_an_unknown_request_type_warns_and_falls_back(capfd: pytest.CaptureFixture[str]) -> None:
    assert _compile(_issue(f"{DIRECTIVE}\ntype: smoke"), "--format", "json") == 0
    printed = capfd.readouterr()
    assert json.loads(printed.out)["type"] == "e2e"
    assert "compiling an e2e request" in printed.err


@pytest.mark.parametrize("directive", [None, "_none_", "mode: self-verify", "mode: none"])
def test_refuses_a_card_that_does_not_route_to_team_hermod(
    directive: str | None, capfd: pytest.CaptureFixture[str]
) -> None:
    assert _compile(_issue(directive)) != 0
    printed = capfd.readouterr()
    assert printed.out == ""
    assert "no QA Directive with mode hermod" in printed.err


def test_refuses_an_invalid_directive(capfd: pytest.CaptureFixture[str]) -> None:
    assert _compile(_issue(_edited("env:web-box", "env:ios-simulator"))) != 0
    printed = capfd.readouterr()
    assert printed.out == ""
    assert "unknown bench tag env:ios-simulator" in printed.err


def _directive_with(old: str, new: str) -> str:
    assert old in DIRECTIVE
    return DIRECTIVE.replace(old, new)


JOURNEY_BLOCK = """\
journeys:
- Open the portfolio and see the whole badge
- [ ] Resize to a phone width
"""
NO_JOURNEY = "mode hermod needs at least one journey"
FLAT_DIRECTIVE = "- mode: hermod\n- environment: staging\n- bench_tags: env:web-box\n"
UNKNOWN_TAG = f"unknown bench tag (value withheld) {TAG_GUIDE}"
NOT_BOOLEAN = "regression_ring is not valid (use true or false)"


@pytest.mark.parametrize("output", ["markdown", "json"])
@pytest.mark.parametrize(
    ("issue", "reason"),
    [
        (_issue(_directive_with("ring: false", "ring:")), NOT_BOOLEAN),
        (_issue("mode: self-verify\nregression_ring:"), NOT_BOOLEAN),
        (_issue("mode: none\nregression_ring:"), NOT_BOOLEAN),
        (_issue(_directive_with(JOURNEY_BLOCK, "journeys: []\n")), NO_JOURNEY),
        (_issue(_directive_with(JOURNEY_BLOCK, "desired_outcomes: []\n")), NO_JOURNEY),
        (_issue(_directive_with(JOURNEY_BLOCK, "journeys:\n- []\n")), NO_JOURNEY),
        (
            _issue(_directive_with("env:web-box, env:aws-nonprod", "[]")),
            "mode hermod needs at least one bench tag",
        ),
        (_issue(_directive_with("env:aws-nonprod", "???")), UNKNOWN_TAG),
        (_issue("mode: self-verify\nbench_tags: env:web-box, ???"), UNKNOWN_TAG),
        (_issue("mode: none\nbench_tags: env:web-box, ???"), UNKNOWN_TAG),
        (_issue(f"{FLAT_DIRECTIVE}- journeys:\n- urls: []"), NO_JOURNEY),
        (
            _issue(title="[DEFECT] Billing badge", sections={"Context library links": "None"}),
            "supply context_library_links",
        ),
        (
            _issue(
                labels=[{"name": "qa:required"}],
                sections={"Risk": "high\nSeveral services change."},
            ),
            "Inputs inventory",
        ),
        (_issue(sections={"Risk": "low"}), "justification"),
    ],
    ids=[
        "blank-ring-hermod",
        "blank-ring-self-verify",
        "blank-ring-none",
        "empty-journeys",
        "empty-outcomes",
        "empty-journey-bullet",
        "empty-bench-tags",
        "malformed-tag-hermod",
        "malformed-tag-self-verify",
        "malformed-tag-none",
        "only-an-unknown-empty-field",
        "bare-context-none",
        "untyped-high-risk",
        "unjustified-risk",
    ],
)
def test_refuses_with_empty_stdout_in_both_formats(
    issue: dict[str, Any], reason: str, output: str, capfd: pytest.CaptureFixture[str]
) -> None:
    assert _compile(issue, "--format", output) == 1
    printed = capfd.readouterr()
    assert printed.out == ""
    assert reason in printed.err


@pytest.mark.parametrize("key", ["journeys", "desired_outcomes"])
def test_a_flat_list_compiles_every_step(key: str, capfd: pytest.CaptureFixture[str]) -> None:
    steps = ["Open the app", "Search: enter a term", "Close the app"]
    issue = _issue(f"{FLAT_DIRECTIVE}- {key}:\n- " + "\n- ".join(steps))
    assert _compile(issue, "--format", "json") == 0
    payload = json.loads(capfd.readouterr().out)
    assert payload["desired_outcomes"] == steps
    _assert_matches_team_hermod_schema(payload)
    assert _compile(issue, "--format", "markdown") == 0
    assert "- " + "\n- ".join(steps) + "\n" in capfd.readouterr().out


def test_empty_personas_and_an_omitted_ring_still_compile(
    capfd: pytest.CaptureFixture[str],
) -> None:
    directive = _directive_with("parent, student", "[]").replace("\nregression_ring: false", "")
    assert _compile(_issue(directive), "--format", "json") == 0
    payload = json.loads(capfd.readouterr().out)
    assert payload["personas"] == []
    assert payload["regression_ring"] is True
    _assert_matches_team_hermod_schema(payload)


def test_build_title_and_requester_stay_inside_the_intake_limits(
    capfd: pytest.CaptureFixture[str],
) -> None:
    assert _compile(_issue(title="x" * 400), "--format", "json", build="b" * 300) == 0
    payload = json.loads(capfd.readouterr().out)
    assert payload["title"] == "x" * 300
    _assert_matches_team_hermod_schema(payload)

    refused = [
        {"build": "  "},
        {"build": "b" * 301},
        {"build": "https://app.example.com/?token=synthetic-twelve"},
        {"issue": _issue(title="[DEFECT] password: synthetic-twelve")},
    ]
    for case in refused:
        assert _compile(case.get("issue") or _issue(), build=case.get("build", "1a2b3c4d")) != 0
        printed = capfd.readouterr()
        assert printed.out == ""
        assert "Cannot compile a QA intake" in printed.err
        assert "synthetic-twelve" not in printed.err
    assert _compile(_issue(), "--requester", " ") != 0
    many = "\n".join(f"- journey {number}" for number in range(51))
    assert _compile(_issue(_edited("- Open.*width", many))) != 0
    assert capfd.readouterr().out == ""


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        (
            "https://nonprod.example.com/app",
            "Open or install it from https://nonprod.example.com/app",
        ),
        ("a" * 40, f"/commit/{'a' * 40}"),
        ("20261223", "Version `20261223` of https://github.com/infiquetra/campps-platform"),
        ("v1.2.3", "Version `v1.2.3` of https://github.com/infiquetra/campps-platform"),
    ],
)
def test_brief_says_how_to_reach_the_build(
    build: str, expected: str, capfd: pytest.CaptureFixture[str]
) -> None:
    assert _compile(_issue(), build=build) == 0
    assert expected in capfd.readouterr().out


def test_team_hermod_schema_fixture_is_public_safe() -> None:
    """The fixture is a contract, not a copy of the private repository around it."""
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    assert re.findall(r"https?://[^\s\"]+", text) == [
        "https://json-schema.org/draft/2020-12/schema"
    ]
    assert not re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|/(?:home|Users)/|\.(?:local|lan)\b", text)
    assert not qa_directive.contains_secret(text)
    tags = json.loads(text)["properties"]["bench_tags"]["items"]["enum"]
    assert tags == BENCH_TAGS
