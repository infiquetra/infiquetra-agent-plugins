"""Tests for the card_validator shim.

The shim mirrors home-lab/.../card_validator.py's always-required, body-only
checks: the required H3 headers (incl. the U8 Intent + Context library links and
the #1000 common Risk field),
AC has >=1 checklist item AND names a runnable check (executable acceptance,
R2/KTD8), Verification has >=1 fenced code block, Files-expected has >=1 path-like
line, no placeholder-only sections (the Context library links `_none_`
declaration excepted). Given an issue type, it also applies the generated matrix keyed
by the body's Risk tier, including the five-section fast track for a low-risk defect.
"""

import base64
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Make scripts importable as a package: tests/ is sibling of scripts/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import sdlc_manager  # noqa: E402

# Updated 2026-06-14 for the U8 context-package contract expansion: the card now
# carries the new always-required Intent (R1), the acceptance criteria name a
# runnable check (R2/KTD8 — `code spans`), and Context library links is required
# (R4). Without an issue type the shim enforces the always-required headers +
# executable acceptance; the risk-conditional fields (R5-R7) need the type.
VALID_BODY = """### Objective
Add schema validator that gates plan-review on structured card fields.

### Intent
Cold agents waste planner rounds on malformed cards; gate at ingest so a card
either carries the contract or never reaches the planner.

### Acceptance criteria
- [ ] `pytest tests/test_card_validator.py` exits 0 on a well-formed card
- [ ] Cards missing required fields get a `needs-author-action` label

### Out-of-scope / non-goals
- Do NOT change the planner prompt in this card
- Do NOT add new required fields beyond those in the plan spec

### Files expected to change
ansible/roles/hermes_orchestrator/files/card_validator.py
ansible/roles/hermes_orchestrator/files/handlers.py

### Tests to add or update
tests/test_card_validator.py::test_accepts_fully_populated_card

### Verification
```bash
cd ansible/roles/hermes_orchestrator/files
pytest tests/test_card_validator.py -v
```

### Risk
medium
The change is confined to the card validator gate.

### Notes / conventions
- GitHub issue forms render fields as `### <Field Label>` headers

### Context library links
- architecture_decisions: https://github.com/infiquetra/blueprint/adr/042.md
"""


def test_accepts_fully_populated_card() -> None:
    is_valid, errors = sdlc_manager.validate_card_body(VALID_BODY)
    assert is_valid, f"Expected valid; got errors: {errors}"
    assert errors == []


def test_rejects_missing_required_header() -> None:
    body = VALID_BODY.replace("### Verification\n", "### Removed\n", 1)
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert not is_valid
    assert any("Missing required H3 sections" in e and "Verification" in e for e in errors)


def test_rejects_missing_checklist_in_acceptance_criteria() -> None:
    body = VALID_BODY.replace(
        "- [ ] `pytest tests/test_card_validator.py` exits 0 on a well-formed card\n"
        "- [ ] Cards missing required fields get a `needs-author-action` label",
        "Validator runs on webhook events. Cards without required fields fail.",
    )
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert not is_valid
    assert any("Acceptance criteria" in e and "checklist" in e for e in errors)


def test_rejects_missing_code_block_in_verification() -> None:
    body = VALID_BODY.replace(
        "```bash\ncd ansible/roles/hermes_orchestrator/files\n"
        "pytest tests/test_card_validator.py -v\n```",
        "Run pytest in the orchestrator role directory.",
    )
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert not is_valid
    assert any("Verification" in e and "fenced code block" in e for e in errors)


def test_rejects_missing_path_line_in_files_expected() -> None:
    body = VALID_BODY.replace(
        "ansible/roles/hermes_orchestrator/files/card_validator.py\n"
        "ansible/roles/hermes_orchestrator/files/handlers.py",
        "TBD — will figure out at implementation time",
    )
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert not is_valid
    assert any("Files expected to change" in e and "path-like" in e for e in errors)


def test_rejects_placeholder_only_section() -> None:
    body = VALID_BODY.replace(
        "Add schema validator that gates plan-review on structured card fields.",
        "_No response_",
    )
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert not is_valid
    assert any("Objective" in e and "placeholder" in e for e in errors)


def test_rejects_empty_required_section() -> None:
    body = VALID_BODY.replace(
        "### Intent\n"
        "Cold agents waste planner rounds on malformed cards; gate at ingest so a card\n"
        "either carries the contract or never reaches the planner.\n\n",
        "### Intent\n\n",
    )
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert not is_valid
    assert any("Intent" in e and "empty" in e for e in errors)


def test_handles_empty_body() -> None:
    is_valid, errors = sdlc_manager.validate_card_body("")
    assert not is_valid
    # Every required H3 section missing
    assert any("Missing required H3" in e for e in errors)


def test_section_split_handles_h3_with_trailing_whitespace() -> None:
    # Some GitHub markdown renderers add trailing whitespace after the title;
    # the parser must accept it.
    body = VALID_BODY.replace("### Objective\n", "### Objective   \n", 1)
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert is_valid, f"Expected valid even with trailing whitespace; got: {errors}"


def test_h2_headers_do_not_match_h3_parser() -> None:
    # An H2 with the same name should NOT be treated as an H3 section
    body = VALID_BODY.replace("### Objective", "## Objective")
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert not is_valid
    assert any("Missing required H3 sections" in e and "Objective" in e for e in errors)


def test_optional_sections_not_required() -> None:
    # Strip the truly-optional Notes section — body should still validate.
    # Context library links is NOT optional anymore (U8/R4: required-or-`_none_`),
    # so it stays; only Notes is removed here.
    body = VALID_BODY.replace(
        "### Notes / conventions\n"
        "- GitHub issue forms render fields as `### <Field Label>` headers\n\n",
        "",
    )
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert is_valid, f"Expected valid without optional sections; got: {errors}"


def test_required_headers_match_actual_issue_templates() -> None:
    """Drift guard: the validator's _REQUIRED_H3_HEADERS list must match the
    `label:` fields in `infiquetra-sdlc/.github/ISSUE_TEMPLATE/{capability,
    enhancement,defect}.yml`. If a template adds/renames a section, this
    test fails so the validator can be updated in the same PR.

    This is the test that PR #114's review caught was missing — the original
    validator used 'Out-of-scope or non-goals' (with 'or') while the actual
    templates use 'Out-of-scope / non-goals' (with '/'), and no test was
    pinning the contract end-to-end."""
    import os

    sdlc_path = Path(
        os.environ.get("INFIQUETRA_SDLC_PATH", Path.home() / "workspace/infiquetra/infiquetra-sdlc")
    )
    template_dir = sdlc_path / ".github" / "ISSUE_TEMPLATE"
    if not template_dir.exists():
        # Skip if running outside the developer's workspace (e.g., on a
        # build agent without the sibling repo). The drift guard runs in
        # CI when the repos are checked out together.
        import pytest

        pytest.skip(f"Templates not at {template_dir}; skipping drift check")

    # Extract `label:` strings from the 3 actionable templates
    import re as _re

    template_headers: dict[str, set[str]] = {}
    for tmpl in ("capability.yml", "enhancement.yml", "defect.yml"):
        text = (template_dir / tmpl).read_text()
        labels = set(_re.findall(r"^\s+label:\s*(.+?)\s*$", text, _re.MULTILINE))
        template_headers[tmpl] = labels

    # Every required validator header must appear as a label in every
    # actionable template
    for tmpl, labels in template_headers.items():
        for required in sdlc_manager._REQUIRED_H3_HEADERS:
            assert required in labels, (
                f"Validator requires '{required}' but {tmpl} doesn't have a "
                f"matching `label:` field. Templates have: {sorted(labels)}"
            )


# ─── U8: context-package shim checks (Intent + executable AC + `_none_`) ──────
#
# The shim is a pre-flight on the body alone (no Risk/issue-type input), so it
# mirrors the home-lab validator's ALWAYS-required surface: the new Intent (R1)
# and Context library links (R4) headers + the executable-acceptance check
# (R2/KTD8). The risk-conditional matrix (R5-R7) is enforced by the home-lab gate.


def test_intent_now_required() -> None:
    """R1: Intent is an always-required header the shim enforces."""
    body = VALID_BODY.replace(
        "### Intent\n"
        "Cold agents waste planner rounds on malformed cards; gate at ingest so a card\n"
        "either carries the contract or never reaches the planner.\n\n",
        "",
    )
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert not is_valid
    assert any("Missing required H3 sections" in e and "Intent" in e for e in errors)


def test_context_links_now_required() -> None:
    """R4: Context library links is required (was optional)."""
    body = VALID_BODY.replace(
        "### Context library links\n"
        "- architecture_decisions: https://github.com/infiquetra/blueprint/adr/042.md\n",
        "",
    )
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert not is_valid
    assert any("Missing required H3 sections" in e and "Context library links" in e for e in errors)


def test_context_links_bare_none_accepted() -> None:
    """R4: a whole-field `_none_` declaration satisfies the requirement (it is
    NOT flagged as placeholder-only)."""
    body = VALID_BODY.replace(
        "### Context library links\n"
        "- architecture_decisions: https://github.com/infiquetra/blueprint/adr/042.md\n",
        "### Context library links\n_none_\n",
    )
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert is_valid, f"Expected `_none_` to satisfy context-links; got: {errors}"


def test_non_executable_acceptance_rejected() -> None:
    """R2/KTD8: a checklist whose items name no runnable check is rejected."""
    body = VALID_BODY.replace(
        "- [ ] `pytest tests/test_card_validator.py` exits 0 on a well-formed card\n"
        "- [ ] Cards missing required fields get a `needs-author-action` label",
        "- [ ] The validator works\n- [ ] Nothing regresses",
    )
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert not is_valid
    assert any("Acceptance criteria" in e and "executable" in e for e in errors)


def test_executable_acceptance_via_fenced_block_accepted() -> None:
    """A fenced ``` block inside the acceptance section is executable evidence."""
    body = VALID_BODY.replace(
        "- [ ] `pytest tests/test_card_validator.py` exits 0 on a well-formed card\n"
        "- [ ] Cards missing required fields get a `needs-author-action` label",
        "- [ ] Running the suite passes:\n```\npytest -q\n```\n- [ ] No regressions",
    )
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert is_valid, f"Expected fenced-block AC to be executable; got: {errors}"


def _with_risk(tier: str, body: str = VALID_BODY) -> str:
    """`body` with its Risk tier replaced; the body's tier decides what a card needs."""
    assert "### Risk\nmedium\n" in body
    return body.replace("### Risk\nmedium\n", f"### Risk\n{tier}\n")


def test_context_aware_validator_keeps_low_risk_body_compatible() -> None:
    is_valid, errors = sdlc_manager.validate_card_body_for_context(
        _with_risk("low"), issue_type="capability", risk="low"
    )

    assert is_valid, f"Expected low-risk card to pass; got: {errors}"


def test_context_aware_validator_requires_high_risk_sections() -> None:
    is_valid, errors = sdlc_manager.validate_card_body_for_context(
        _with_risk("high"), issue_type="capability", risk="high"
    )

    assert not is_valid
    assert any("Inputs inventory" in err for err in errors)
    assert any("Failure modes / pre-mortem" in err for err in errors)
    assert any("Stop conditions" in err for err in errors)


def test_context_aware_validator_rejects_empty_high_risk_section() -> None:
    body = (
        _with_risk("high")
        + "\n\n### Inputs inventory\n\n### Failure modes / pre-mortem\n_No response_\n\n### Stop conditions\n_No response_\n"
    )

    is_valid, errors = sdlc_manager.validate_card_body_for_context(
        body, issue_type="capability", risk="high"
    )

    assert not is_valid
    assert any("Inputs inventory" in err and "empty" in err for err in errors)


# --- Retired tier band (#94) ------------------------------------------------

_ISSUE_TYPES = ("capability", "enhancement", "defect", "exploration", "context-update")


def test_compiled_body_carries_no_tier_band() -> None:
    """#94: the compile path no longer stamps an issue-type tier band on any type."""
    for issue_type in _ISSUE_TYPES:
        body = sdlc_manager._source_to_issue_body(
            "Add a widget", issue_type, "campps", "infiquetra/widgets", None, None
        )
        assert sdlc_manager._RETIRED_TIER_BAND_SECTION not in body, issue_type


def test_validator_still_accepts_a_legacy_band_section() -> None:
    """#94: existing issues keep their old band section, and it stays valid (inert)."""
    body = VALID_BODY + f"\n\n{sdlc_manager._RETIRED_TIER_BAND_SECTION}\nopus/high\n"
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert is_valid, f"Expected valid with the legacy band section; got errors: {errors}"


def test_tier_band_stamping_helpers_are_gone() -> None:
    """#94: the type-to-band map and the stamping helpers were removed.

    Two names are assembled from parts so the card's acceptance grep for them
    finds only the changelog and the documented legacy strip constant.
    """
    retired = (
        "derive_" + "tier_band",
        "_ISSUE_TYPE_" + "TIER_BANDS",
        "_TIER_BAND_HEADER",
        "_append_tier_band",
        "_has_tier_band_section",
        "_open_fence_closer",
        "_source_to_issue_body_unstamped",
    )
    for name in retired:
        assert not hasattr(sdlc_manager, name), name


# --- Low-risk defect fast track and its security boundary (#439) -------------

FIVE_SECTIONS = {
    "Objective": "Fix the clipped badge on the portfolio page",
    "Files expected to change": "src/views/PortfolioBadge.tsx",
    "Acceptance criteria": "- [ ] `npm test` exits 0",
    "Verification": "```bash\nnpm test\n```",
    "Risk": "low\nStyling change on one page.",
}
RELAXED_SECTIONS = {
    "Intent": "The badge text is cut off on narrow screens.",
    "Out-of-scope / non-goals": "- No other page changes",
    "Tests to add or update": "tests/PortfolioBadge.test.tsx",
    "Context library links": "_none_",
}
RELAXED_KEYS = ("intent", "non_goals", "tests_required", "context_library_links")
# One harmless-looking term per boundary category, in contract order.
BOUNDARY_TERMS = {
    "auth_credentials": "Refresh the OAuth session",
    "iam_permissions": "Show the permissions list",
    "billing_payment": "Correct the invoice total",
    "destructive_operations": "Purge the stale cache",
    "production_configuration": "Update the production banner",
}
PLAIN_TITLE = "[DEFECT] Badge is clipped"


def _card(sections: dict[str, str]) -> str:
    return "\n\n".join(f"### {name}\n\n{text}" for name, text in sections.items()) + "\n"


def _boundary_error(categories: str, missing: str) -> str:
    return (
        f"C4 failed: the card touches the Tier-0 security boundary ({categories}), so it "
        f"does not get the low-risk defect fast track; supply {missing}; promote Risk to "
        "medium or higher and supply the full 9/12 sections"
    )


def _via_body(body: str, labels: list[str], title: str) -> list[str]:
    return sdlc_manager.validate_card_body(body, labels=labels, title=title)[1]


def _via_context(body: str, labels: list[str], title: str) -> list[str]:
    return sdlc_manager.validate_card_body_for_context(
        body, labels[0], None, labels=labels, title=title
    )[1]


def _via_flow(body: str, labels: list[str], title: str) -> list[str]:
    issue = {"title": title, "body": body, "labels": [{"name": name} for name in labels]}
    with patch.object(sdlc_manager, "_rest_get", return_value=issue):
        try:
            sdlc_manager.flow_validate_card("campps-platform", 42, "json")
        except sdlc_manager.CardValidationError as error:
            return error.errors
    return []


def _via_prepared(body: str, labels: list[str], title: str) -> list[str]:
    # A draft records its tier as metadata too, whether or not the body justifies it.
    risk = sdlc_manager._body_risk_tier(sdlc_manager._split_sections(body))
    issue = sdlc_manager.PreparedIssue(
        title=title,
        repo="campps-platform",
        issue_type=labels[0],
        team="campps",
        project="campps",
        status="Triage",
        labels=[*labels, "needs-plan"],
        risk=risk,
        mode=None,
        body=body,
        stage="Intake",
    )
    return sdlc_manager._readiness_for_prepared_issue(issue).blocking_gaps


def _via_interactive(body: str, labels: list[str], title: str) -> list[str]:
    issue = {"title": title, "body": body, "labels": labels}
    with (
        patch.object(sdlc_manager, "_rest_get", return_value=issue),
        patch.object(sdlc_manager, "_out") as out,
    ):
        if sdlc_manager._gate_created_issue_body("campps-platform", 42, labels[0], "json"):
            return []
    return out.call_args.args[0]["errors"]


ENTRY_POINTS = [_via_body, _via_context, _via_flow, _via_prepared, _via_interactive]


@pytest.mark.parametrize("validate", ENTRY_POINTS)
def test_validate_card_body_and_flow_validate_card_apply_reduced_matrix_and_reject_security_boundary_downgrades(  # noqa: E501
    validate, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every way into the validator gives a five-section card the same answer."""
    # A benign low-risk defect needs only five sections; nothing else does.
    assert validate(_card(FIVE_SECTIONS), ["defect"], PLAIN_TITLE) == []
    rejected = [(["defect"], tier) for tier in ("medium", "high", "very-high")]
    rejected += [
        (["enhancement"], "low"),
        (["capability"], "low"),
        (["defect", "capability"], "low"),
    ]
    for labels, tier in rejected:
        body = _card(FIVE_SECTIONS | {"Risk": f"{tier}\nWider change."})
        errors = validate(body, labels, PLAIN_TITLE)
        missing = [error for error in errors if error.startswith("Missing required H3 sections")]
        assert len(missing) == 1, (labels, tier, errors)
        for header in RELAXED_SECTIONS:
            assert header in missing[0]

    # A label cannot lower or raise the body's tier.
    assert validate(_card(FIVE_SECTIONS), ["defect", "risk:high"], PLAIN_TITLE) == [
        "**Risk**: body tier 'low' does not match label 'risk:high'; "
        "reconcile the body and label before planning"
    ]

    # Five, six, seven or eight sections inside the boundary are refused; nine are not.
    for category, term in BOUNDARY_TERMS.items():
        for title, sections in (
            (f"[DEFECT] {term}", FIVE_SECTIONS),
            (PLAIN_TITLE, FIVE_SECTIONS | {"Objective": term}),
        ):
            card = dict(sections)
            for count, (header, text) in enumerate(RELAXED_SECTIONS.items()):
                expected = [_boundary_error(category, ", ".join(RELAXED_KEYS[count:]))]
                assert validate(_card(card), ["defect"], title) == expected
                with_directive = _card(card | {"QA Directive": "_none_"})
                assert validate(with_directive, ["defect"], title) == expected
                placeholder = _card(card | {header: "_No response_"})
                assert validate(placeholder, ["defect"], title) == expected
                card[header] = text
            assert validate(_card(card), ["defect"], title) == []

    every_term = "[DEFECT] " + ", ".join(reversed(BOUNDARY_TERMS.values()))
    assert validate(_card(FIVE_SECTIONS), ["defect"], every_term) == [
        _boundary_error(", ".join(BOUNDARY_TERMS), ", ".join(RELAXED_KEYS))
    ]
    capsys.readouterr()


@pytest.mark.parametrize("validate", ENTRY_POINTS)
def test_every_entry_point_reads_context_none_and_risk_justification_alike(
    validate, capsys: pytest.CaptureFixture[str]
) -> None:
    complete = FIVE_SECTIONS | RELAXED_SECTIONS
    billing = "[DEFECT] Billing total"
    assert validate(_card(complete), ["defect"], billing) == []
    for bare in ("None", "none"):
        card = _card(complete | {"Context library links": bare})
        assert validate(card, ["defect"], billing) == [
            _boundary_error("billing_payment", "context_library_links")
        ]
        assert validate(card, ["defect"], PLAIN_TITLE) == []

    for risk in ("low", "low\n", "low\n\n_No response_", "low\nNone", "low\n- [ ]\n-"):
        for sections in (FIVE_SECTIONS, complete):
            errors = validate(_card(sections | {"Risk": risk}), ["defect"], PLAIN_TITLE)
            assert errors == [
                "Risk section is missing its justification: add a one-sentence "
                "rationale below the tier token."
            ], risk
    capsys.readouterr()


def test_any_metadata_turns_on_the_risk_checks() -> None:
    """A type, a risk value or a label each makes the caller's request a typed one."""
    unjustified = _card(FIVE_SECTIONS | RELAXED_SECTIONS | {"Risk": "low"})
    assert sdlc_manager.validate_card_body(unjustified) == (True, [])
    for metadata in ({"issue_type": "defect"}, {"risk": "low"}, {"labels": ["qa:required"]}):
        errors = sdlc_manager.validate_card_body(unjustified, **metadata)[1]
        assert any("missing its justification" in error for error in errors), metadata


@pytest.mark.parametrize("labels", [[], ["needs-plan"], ["qa:required"], ["exploration"]])
def test_an_issue_without_a_type_label_still_owes_its_high_risk_sections(
    labels: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    directive = {"QA Directive": "mode: self-verify"}
    complete = FIVE_SECTIONS | RELAXED_SECTIONS | directive
    for tier in ("high", "very-high"):
        errors = _via_flow(_card(complete | {"Risk": f"{tier}\nWider."}), labels, PLAIN_TITLE)
        assert errors == [
            "Missing required H3 sections: "
            "['Inputs inventory', 'Failure modes / pre-mortem', 'Stop conditions']"
        ]
    assert _via_flow(_card(complete), labels, PLAIN_TITLE) == []
    # Without a type there is no fast track, and Risk must still be well formed.
    errors = _via_flow(_card(FIVE_SECTIONS | directive), labels, PLAIN_TITLE)
    assert errors == [f"Missing required H3 sections: {list(RELAXED_SECTIONS)}"]
    errors = _via_flow(_card(complete | {"Risk": "low"}), labels, PLAIN_TITLE)
    assert len(errors) == 1 and "justification" in errors[0]
    # The body alone keeps its older, baseline-only answer.
    body = _card(complete | {"Risk": "high\nWider."})
    assert sdlc_manager.validate_card_body(body) == (True, [])
    capsys.readouterr()


def test_risk_metadata_never_opens_the_fast_track() -> None:
    body = _card(FIVE_SECTIONS | {"Risk": "medium\nTouches two pages."})
    errors = sdlc_manager.validate_card_body_for_context(body, "defect", "low")[1]
    assert errors[0] == (
        "**Risk**: body tier 'medium' does not match the risk metadata 'low'; "
        "reconcile the body and metadata before planning"
    )
    assert errors[1].startswith("Missing required H3 sections")
    # Without a real tier in the body, the card needs the baseline.
    for risk in ("UNKNOWN\nNot assessed yet.", "Low-ish\nProbably.", ""):
        body = _card(FIVE_SECTIONS | {"Risk": risk})
        errors = sdlc_manager.validate_card_body_for_context(body, "defect", "low")[1]
        assert errors[0].startswith("Missing required H3 sections"), risk


def test_a_fenced_example_heading_is_not_a_section() -> None:
    """An example that shows `### Risk` must not lower the card's own tier."""
    example = "Copy this:\n```markdown\n### Risk\nlow\nJust an example.\n```"
    card = FIVE_SECTIONS | {"Risk": "medium\nTouches two pages.", "Notes / conventions": example}
    errors = sdlc_manager.validate_card_body_for_context(_card(card), "defect", None)[1]
    assert errors[0].startswith("Missing required H3 sections")
    # The same example is harmless content on a complete card.
    is_valid, errors = sdlc_manager.validate_card_body(_card(card | RELAXED_SECTIONS))
    assert is_valid, errors


def test_contract_headings_match_in_any_letter_case() -> None:
    body = VALID_BODY.replace("### Objective", "### OBJECTIVE").replace("### Risk", "### risk")
    is_valid, errors = sdlc_manager.validate_card_body(body)
    assert is_valid, errors


def test_body_only_validation_still_needs_every_baseline_section() -> None:
    is_valid, errors = sdlc_manager.validate_card_body(_card(FIVE_SECTIONS))
    assert not is_valid
    assert errors == [f"Missing required H3 sections: {list(RELAXED_SECTIONS)}"]


def test_rollout_checks_for_and_deploys_the_fast_track_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    names = ["capability", "context-update", "defect", "enhancement", "exploration"]
    with (
        patch.object(sdlc_manager, "load_config", return_value={}),
        patch.object(sdlc_manager, "_rest_list_paginated", return_value=[]),
        patch.object(sdlc_manager, "_rest_get") as rest_get,
    ):
        rest_get.return_value = [{"name": f"{name}.yml"} for name in names]
        sdlc_manager.rollout_gap_analysis("campps-platform", "text")
        assert "Missing templates: defect-fast-track.yml" in capsys.readouterr().out
        rest_get.return_value.append({"name": "defect-fast-track.yml"})
        sdlc_manager.rollout_gap_analysis("campps-platform", "text")
        assert "All issue templates present" in capsys.readouterr().out

    template_dir = tmp_path / ".github" / "ISSUE_TEMPLATE"
    template_dir.mkdir(parents=True)
    for name in [*names, "defect-fast-track"]:
        (template_dir / f"{name}.yml").write_text(f"name: {name}\n", encoding="utf-8")
    monkeypatch.setenv("INFIQUETRA_SDLC_PATH", str(tmp_path))
    with (
        patch.object(sdlc_manager, "_rest_get", side_effect=RuntimeError("not there yet")),
        patch.object(sdlc_manager, "_rest_put") as rest_put,
    ):
        sdlc_manager.rollout_deploy_templates("campps-platform", "text")
    written = {call.args[0].rsplit("/", 1)[1]: call.args[1] for call in rest_put.call_args_list}
    assert sorted(written) == sorted(f"{name}.yml" for name in [*names, "defect-fast-track"])
    content = base64.b64decode(written["defect-fast-track.yml"]["content"]).decode()
    assert content == "name: defect-fast-track\n"
    assert "OK: defect-fast-track.yml" in capsys.readouterr().out
