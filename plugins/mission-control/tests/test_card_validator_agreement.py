"""Agreement tests between mission-control and home-lab card validators (#830, #439).

This module dynamically loads the authoritative home-lab card validator
(`home-lab/ansible/roles/hermes_orchestrator/files/card_validator.py`) at test time
and asserts that `sdlc_manager.validate_card_body` (and `validate_card_body_for_context`)
returns the identical valid/invalid verdict across a comprehensive test corpus.

Operator ruling (C1, 2026-08-26):
  This is a local-only agreement guard. Drift between the two implementations is
  caught locally when the home-lab authority checkout is present -- NOT by this
  repository's CI. CI workflows in this repository do not check out the home-lab
  repository, and no second copy of the validator is vendored. When the authority
  checkout is absent, tests in this module skip loudly naming the expected path.

Wording (#439):
  Risk conflicts with a label, the Tier-0 security boundary and the QA Directive are shared
  checks: `_assert_diagnostic_agreement` compares their messages word for word and in order.
  The older presence and shape checks keep each repository's own wording, so for those the
  same helper compares which sections each validator names.

Known divergence on unclosed Verification fences:
  When a Verification fence never closes, both parsers treat every later heading as part of
  the code block, so the sections after it go missing and both validators reject the card.
  When Verification is the last section nothing goes missing. There home-lab accepts a lone
  opening ``` and mission-control still requires the closing one, so mission-control is the
  stricter of the two. `test_unclosed_final_verification_fence_is_stricter_here` pins that.
"""

from __future__ import annotations

import importlib.util
import itertools
import os
import re
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest


def _find_package_root(start: Path | None = None) -> Path:
    """Discover the mission-control package root containing .claude-plugin/plugin.json."""
    current = start or Path(__file__)
    for parent in current.resolve().parents:
        if (parent / ".claude-plugin" / "plugin.json").is_file():
            return parent
    raise RuntimeError(
        f"package root containing .claude-plugin/plugin.json not found from {current.resolve()}"
    )


PACKAGE_ROOT = _find_package_root()
SCRIPTS_DIR = PACKAGE_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import qa_directive  # noqa: E402
import sdlc_manager  # noqa: E402

EXPECTED_AUTHORITY_REL = Path("ansible/roles/hermes_orchestrator/files/card_validator.py")


def _find_home_lab_card_validator() -> tuple[Path | None, Path]:
    """Locate home-lab card_validator.py authority checkout or return default expected path."""
    env_path = os.environ.get("HOME_LAB_PATH") or os.environ.get("INFIQUETRA_HOME_LAB_PATH")
    candidates: list[Path] = []
    if env_path:
        candidates.append(Path(env_path) / EXPECTED_AUTHORITY_REL)

    workspace_dirs = [
        Path.home() / "workspace" / "infiquetra" / "home-lab",
        Path.home() / "workspace" / "home-lab",
    ]

    try:
        repo_root = PACKAGE_ROOT.parent.parent
        workspace_dirs.append(repo_root.parent / "home-lab")
        workspace_dirs.append(repo_root.parent / "infiquetra" / "home-lab")
    except Exception:
        pass

    for wd in workspace_dirs:
        candidates.append(wd / EXPECTED_AUTHORITY_REL)

    for candidate in candidates:
        if candidate.is_file():
            return candidate, candidate

    default_expected = (
        candidates[0]
        if candidates
        else Path.home() / "workspace" / "infiquetra" / "home-lab" / EXPECTED_AUTHORITY_REL
    )
    return None, default_expected


def _load_home_lab_authority(authority_path: Path) -> Any:
    """Dynamically load home-lab card_validator.py authority module."""
    spec = importlib.util.spec_from_file_location("card_validator_authority", authority_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load authority spec at {authority_path}")
    mod = importlib.util.module_from_spec(spec)
    # Register in sys.modules so dataclasses decorator functions across Python versions
    sys.modules["card_validator_authority"] = mod
    spec.loader.exec_module(mod)
    return mod


def _require_authority(override_path: Path | None = None) -> Any:
    """Load authority or skip loudly with expected path and C1 local-only ruling."""
    if override_path is not None:
        if not override_path.is_file():
            pytest.skip(
                f"Home-lab card_validator authority not found at expected path '{override_path}'. "
                "Drift between validate_card_body and the home-lab authority is caught locally "
                "when the home-lab checkout is present, not by this repository's CI (C1 ruling)."
            )
        return _load_home_lab_authority(override_path)

    found, expected = _find_home_lab_card_validator()
    if found is None:
        pytest.skip(
            f"Home-lab card_validator authority not found at expected path '{expected}'. "
            "Drift between validate_card_body and the home-lab authority is caught locally "
            "when the home-lab checkout is present, not by this repository's CI (C1 ruling)."
        )
    return _load_home_lab_authority(found)


VALID_CARD_CANONICAL = """### Objective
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


def _with_risk(tier: str) -> str:
    """The canonical card at another Risk tier; the body's tier decides what a card needs."""
    assert "### Risk\nmedium\n" in VALID_CARD_CANONICAL
    return VALID_CARD_CANONICAL.replace("### Risk\nmedium\n", f"### Risk\n{tier}\n")


def _eval_authority(
    authority: Any, body: str, labels: list[str] | None = None, title: str = ""
) -> tuple[bool, list[str]]:
    """Evaluate card body using home-lab authority validator."""
    lbls = labels if labels is not None else ["capability"]
    issue = {"title": title, "body": body, "user": {"login": "jefcox"}}
    config = type("Config", (), {"authorized_authors": ["jefcox", "test-user"]})()
    res = authority.validate_card(issue, lbls, config)
    return res.passed, res.failures


def _eval_portable(body: str) -> tuple[bool, list[str]]:
    """Evaluate card body using mission-control validate_card_body."""
    valid, errors = sdlc_manager.validate_card_body(body)
    return valid, errors


def _eval_portable_context(body: str, issue_type: str, risk: str | None) -> tuple[bool, list[str]]:
    """Evaluate card body using mission-control validate_card_body_for_context."""
    valid, errors = sdlc_manager.validate_card_body_for_context(body, issue_type, risk)
    return valid, errors


def _assert_verdict_agreement(
    auth_passed: bool,
    port_passed: bool,
    case_name: str,
    auth_errors: list[str] | None = None,
    port_errors: list[str] | None = None,
) -> None:
    """Assert agreement on verdict only, naming case and both verdicts on disagreement."""
    assert auth_passed == port_passed, (
        f"Verdict disagreement on case '{case_name}': "
        f"authority passed={auth_passed} (errors={auth_errors}), "
        f"portable passed={port_passed} (errors={port_errors})"
    )


# ─── 1. Absent Authority Skip Contract ─────────────────────────────────────────


def test_absent_authority_skips_loudly_with_expected_path() -> None:
    """When authority checkout is absent, skip loudly naming path and C1 ruling."""
    nonexistent = Path("/nonexistent/workspace/infiquetra/home-lab/ansible/roles/card_validator.py")
    with pytest.raises(pytest.skip.Exception) as exc_info:
        _require_authority(override_path=nonexistent)
    msg = str(exc_info.value)
    assert str(nonexistent) in msg
    assert "locally" in msg
    assert "CI" in msg
    assert "C1" in msg


# ─── 2. Mutation Proof ────────────────────────────────────────────────────────


def test_mutation_proves_verdict_disagreement_fails() -> None:
    """Asserting verdict agreement on mismatched verdicts fails naming case and verdicts."""
    with pytest.raises(AssertionError) as exc_info:
        _assert_verdict_agreement(
            auth_passed=True,
            port_passed=False,
            case_name="mutation-mismatch-proof",
            auth_errors=[],
            port_errors=["'Objective' is empty"],
        )
    msg = str(exc_info.value)
    assert "mutation-mismatch-proof" in msg
    assert "authority passed=True" in msg
    assert "portable passed=False" in msg


# ─── 3. Valid Variants Corpus ──────────────────────────────────────────────────


def test_verdict_agreement_canonical_card_passes() -> None:
    """Canonical valid issue body passes both validators."""
    auth = _require_authority()
    auth_passed, auth_fails = _eval_authority(auth, VALID_CARD_CANONICAL)
    port_passed, port_errs = _eval_portable(VALID_CARD_CANONICAL)
    _assert_verdict_agreement(
        auth_passed, port_passed, "canonical-valid-card", auth_fails, port_errs
    )
    assert auth_passed is True
    assert port_passed is True


def test_verdict_agreement_reordered_h3_headers() -> None:
    """Reordered H3 sections must be accepted by both implementations."""
    auth = _require_authority()
    reordered = """### Verification
```bash
pytest -v
```

### Risk
medium
The change is confined to the card validator gate.

### Objective
Add feature with reordered sections.

### Intent
Prove parser does not depend on fixed header order.

### Acceptance criteria
- [ ] `pytest tests/test_foo.py` passes

### Out-of-scope / non-goals
- No changes to other tools

### Files expected to change
plugins/mission-control/scripts/sdlc_manager.py

### Tests to add or update
tests/test_foo.py

### Context library links
_none_
"""
    auth_passed, auth_fails = _eval_authority(auth, reordered)
    port_passed, port_errs = _eval_portable(reordered)
    _assert_verdict_agreement(
        auth_passed, port_passed, "reordered-h3-headers", auth_fails, port_errs
    )
    assert auth_passed is True


def test_verdict_agreement_without_optional_notes() -> None:
    """Omitting optional Notes / conventions section passes both."""
    auth = _require_authority()
    body = VALID_CARD_CANONICAL.replace(
        "### Notes / conventions\n- GitHub issue forms render fields as `### <Field Label>` headers\n\n",
        "",
    )
    auth_passed, auth_fails = _eval_authority(auth, body)
    port_passed, port_errs = _eval_portable(body)
    _assert_verdict_agreement(
        auth_passed, port_passed, "without-optional-notes", auth_fails, port_errs
    )
    assert auth_passed is True


def test_verdict_agreement_with_extra_unrecognized_headers() -> None:
    """Extra custom headers added by authors pass both validators."""
    auth = _require_authority()
    body = VALID_CARD_CANONICAL + "\n\n### Extra Context Section\nSome arbitrary author notes.\n"
    auth_passed, auth_fails = _eval_authority(auth, body)
    port_passed, port_errs = _eval_portable(body)
    _assert_verdict_agreement(
        auth_passed, port_passed, "extra-unrecognized-headers", auth_fails, port_errs
    )
    assert auth_passed is True


def test_verdict_agreement_context_library_none_markers() -> None:
    """Explicit none markers (_none_, none, None, _NONE_) pass both."""
    auth = _require_authority()
    for marker in ("_none_", "none", "None", "_NONE_"):
        body = re.sub(
            r"### Context library links\n.*",
            f"### Context library links\n{marker}\n",
            VALID_CARD_CANONICAL,
            flags=re.DOTALL,
        )
        auth_passed, auth_fails = _eval_authority(auth, body)
        port_passed, port_errs = _eval_portable(body)
        _assert_verdict_agreement(
            auth_passed, port_passed, f"context-marker-{marker}", auth_fails, port_errs
        )
        assert auth_passed is True


def test_verdict_agreement_context_library_populated_links() -> None:
    """Populated single and multiple typed context links pass both."""
    auth = _require_authority()
    variants = [
        "- architecture_decisions: https://github.com/infiquetra/blueprint/adr/042.md",
        "- architecture_decisions: https://github.com/infiquetra/blueprint/adr/042.md, "
        "https://github.com/infiquetra/blueprint/adr/043.md",
        "- system_architecture: https://github.com/infiquetra/docs/arch.md\n"
        "- security_baseline: https://github.com/infiquetra/docs/sec.md",
    ]
    for idx, ctx in enumerate(variants):
        body = re.sub(
            r"### Context library links\n.*",
            f"### Context library links\n{ctx}\n",
            VALID_CARD_CANONICAL,
            flags=re.DOTALL,
        )
        auth_passed, auth_fails = _eval_authority(auth, body)
        port_passed, port_errs = _eval_portable(body)
        _assert_verdict_agreement(
            auth_passed, port_passed, f"context-links-variant-{idx}", auth_fails, port_errs
        )
        assert auth_passed is True


def test_verdict_agreement_acceptance_criteria_formats() -> None:
    """Various checklist markers and executable runnable checks pass both."""
    auth = _require_authority()
    ac_variants = [
        "- [ ] `pytest tests/test_card_validator.py` exits 0\n* [X] `git diff --check` clean",
        "- [x] `python3 scripts/check_repo.py` passes\n- [ ] `make test` runs",
        "- [ ] Verifying suite:\n```\npytest -q\n```\n- [ ] Clean output",
        "* [ ] `ruff check .` clean",
    ]
    for idx, ac in enumerate(ac_variants):
        body = re.sub(
            r"### Acceptance criteria\n.*?\n\n###",
            f"### Acceptance criteria\n{ac}\n\n###",
            VALID_CARD_CANONICAL,
            flags=re.DOTALL,
        )
        auth_passed, auth_fails = _eval_authority(auth, body)
        port_passed, port_errs = _eval_portable(body)
        _assert_verdict_agreement(
            auth_passed, port_passed, f"ac-variant-{idx}", auth_fails, port_errs
        )
        assert auth_passed is True


def test_verdict_agreement_files_expected_formats() -> None:
    """Plausible path formats pass both validators."""
    auth = _require_authority()
    file_variants = [
        "path/to/file.py",
        "ansible/roles/hermes_orchestrator/files/card_validator.py\nansible/roles/handlers.py",
        "- plugins/mission-control/scripts/sdlc_manager.py\n- tests/test_card_validator.py",
        "config.json",
        "card_validator.py",
    ]
    for idx, fv in enumerate(file_variants):
        body = re.sub(
            r"### Files expected to change\n.*?\n\n###",
            f"### Files expected to change\n{fv}\n\n###",
            VALID_CARD_CANONICAL,
            flags=re.DOTALL,
        )
        auth_passed, auth_fails = _eval_authority(auth, body)
        port_passed, port_errs = _eval_portable(body)
        _assert_verdict_agreement(
            auth_passed, port_passed, f"files-variant-{idx}", auth_fails, port_errs
        )
        assert auth_passed is True


def test_verdict_agreement_trailing_header_whitespace() -> None:
    """Trailing whitespace on H3 headers passes both."""
    auth = _require_authority()
    body = VALID_CARD_CANONICAL.replace("### Objective\n", "### Objective   \n")
    auth_passed, auth_fails = _eval_authority(auth, body)
    port_passed, port_errs = _eval_portable(body)
    _assert_verdict_agreement(
        auth_passed, port_passed, "trailing-header-whitespace", auth_fails, port_errs
    )
    assert auth_passed is True


# ─── 4. Missing and Reordered Headers Corpus ───────────────────────────────────


def test_verdict_agreement_missing_required_headers() -> None:
    """Missing each required H3 section individually fails both validators."""
    auth = _require_authority()
    required_headers = [
        "Objective",
        "Intent",
        "Out-of-scope / non-goals",
        "Files expected to change",
        "Tests to add or update",
        "Context library links",
        "Acceptance criteria",
        "Verification",
        "Risk",
    ]
    for header in required_headers:
        body = VALID_CARD_CANONICAL.replace(f"### {header}\n", f"### Omitted {header}\n", 1)
        auth_passed, auth_fails = _eval_authority(auth, body)
        port_passed, port_errs = _eval_portable(body)
        _assert_verdict_agreement(
            auth_passed, port_passed, f"missing-header-{header}", auth_fails, port_errs
        )
        assert auth_passed is False
        assert port_passed is False


def test_verdict_agreement_h2_headers_rejected() -> None:
    """H2 header replacing required H3 header is rejected by both."""
    auth = _require_authority()
    body = VALID_CARD_CANONICAL.replace("### Objective", "## Objective")
    auth_passed, auth_fails = _eval_authority(auth, body)
    port_passed, port_errs = _eval_portable(body)
    _assert_verdict_agreement(auth_passed, port_passed, "h2-header-rejected", auth_fails, port_errs)
    assert auth_passed is False
    assert port_passed is False


def test_verdict_agreement_misspelled_header_rejected() -> None:
    """Misspelled header 'Out-of-scope or non-goals' is rejected by both."""
    auth = _require_authority()
    body = VALID_CARD_CANONICAL.replace(
        "### Out-of-scope / non-goals", "### Out-of-scope or non-goals"
    )
    auth_passed, auth_fails = _eval_authority(auth, body)
    port_passed, port_errs = _eval_portable(body)
    _assert_verdict_agreement(
        auth_passed, port_passed, "misspelled-header-rejected", auth_fails, port_errs
    )
    assert auth_passed is False
    assert port_passed is False


# ─── 5. Empty / Placeholder Sections Corpus ────────────────────────────────────


def test_verdict_agreement_empty_body_rejected() -> None:
    """Empty string body is rejected by both."""
    auth = _require_authority()
    auth_passed, auth_fails = _eval_authority(auth, "")
    port_passed, port_errs = _eval_portable("")
    _assert_verdict_agreement(auth_passed, port_passed, "empty-body", auth_fails, port_errs)
    assert auth_passed is False
    assert port_passed is False


def test_verdict_agreement_empty_section_rejected() -> None:
    """Empty required section is rejected by both."""
    auth = _require_authority()
    body = VALID_CARD_CANONICAL.replace(
        "### Intent\nCold agents waste planner rounds on malformed cards; gate at ingest so a card\n"
        "either carries the contract or never reaches the planner.\n",
        "### Intent\n\n",
    )
    auth_passed, auth_fails = _eval_authority(auth, body)
    port_passed, port_errs = _eval_portable(body)
    _assert_verdict_agreement(
        auth_passed, port_passed, "empty-intent-section", auth_fails, port_errs
    )
    assert auth_passed is False
    assert port_passed is False


def test_verdict_agreement_whitespace_only_section_rejected() -> None:
    """Whitespace-only required section is rejected by both."""
    auth = _require_authority()
    body = VALID_CARD_CANONICAL.replace(
        "### Intent\nCold agents waste planner rounds on malformed cards; gate at ingest so a card\n"
        "either carries the contract or never reaches the planner.\n",
        "### Intent\n   \n\t  \n",
    )
    auth_passed, auth_fails = _eval_authority(auth, body)
    port_passed, port_errs = _eval_portable(body)
    _assert_verdict_agreement(
        auth_passed, port_passed, "whitespace-only-intent-section", auth_fails, port_errs
    )
    assert auth_passed is False
    assert port_passed is False


def test_verdict_agreement_placeholder_seeds_rejected() -> None:
    """Placeholder text seeds in required sections are rejected by both."""
    auth = _require_authority()
    placeholders = [
        "_No response_",
        "<!-- placeholder -->",
        "- [ ]",
        "-",
        "* [ ]",
        "*",
        "None",
    ]
    for ph in placeholders:
        body = re.sub(
            r"### Objective\n.*?\n\n###",
            f"### Objective\n{ph}\n\n###",
            VALID_CARD_CANONICAL,
            flags=re.DOTALL,
        )
        auth_passed, auth_fails = _eval_authority(auth, body)
        port_passed, port_errs = _eval_portable(body)
        _assert_verdict_agreement(
            auth_passed, port_passed, f"placeholder-objective-{ph}", auth_fails, port_errs
        )
        assert auth_passed is False
        assert port_passed is False


# ─── 6. Semantic Violations Corpus ────────────────────────────────────────────


def test_verdict_agreement_ac_missing_checklist() -> None:
    """Acceptance criteria with prose only (no `- [ ]` checklist) fails both."""
    auth = _require_authority()
    body = re.sub(
        r"### Acceptance criteria\n.*?\n\n###",
        "### Acceptance criteria\nWe will test everything thoroughly.\n\n###",
        VALID_CARD_CANONICAL,
        flags=re.DOTALL,
    )
    auth_passed, auth_fails = _eval_authority(auth, body)
    port_passed, port_errs = _eval_portable(body)
    _assert_verdict_agreement(
        auth_passed, port_passed, "ac-missing-checklist", auth_fails, port_errs
    )
    assert auth_passed is False
    assert port_passed is False


def test_verdict_agreement_ac_non_executable() -> None:
    """Acceptance criteria with checklist but no runnable code span/block fails both."""
    auth = _require_authority()
    body = re.sub(
        r"### Acceptance criteria\n.*?\n\n###",
        "### Acceptance criteria\n- [ ] The feature works\n- [ ] Tests pass\n\n###",
        VALID_CARD_CANONICAL,
        flags=re.DOTALL,
    )
    auth_passed, auth_fails = _eval_authority(auth, body)
    port_passed, port_errs = _eval_portable(body)
    _assert_verdict_agreement(auth_passed, port_passed, "ac-non-executable", auth_fails, port_errs)
    assert auth_passed is False
    assert port_passed is False


def test_verdict_agreement_files_expected_no_path() -> None:
    """Files expected without path separator `/` or file extension fails both."""
    auth = _require_authority()
    body = re.sub(
        r"### Files expected to change\n.*?\n\n###",
        "### Files expected to change\nVarious modules across the codebase\n\n###",
        VALID_CARD_CANONICAL,
        flags=re.DOTALL,
    )
    auth_passed, auth_fails = _eval_authority(auth, body)
    port_passed, port_errs = _eval_portable(body)
    _assert_verdict_agreement(
        auth_passed, port_passed, "files-expected-no-path", auth_fails, port_errs
    )
    assert auth_passed is False
    assert port_passed is False


def test_verdict_agreement_verification_no_code_block() -> None:
    """Verification without fenced code block fails both while keeping remaining sections."""
    auth = _require_authority()
    body = re.sub(
        r"### Verification\n.*?\n\n###",
        "### Verification\nRun pytest in the main directory\n\n###",
        VALID_CARD_CANONICAL,
        flags=re.DOTALL,
    )
    auth_passed, auth_fails = _eval_authority(auth, body)
    port_passed, port_errs = _eval_portable(body)
    _assert_verdict_agreement(
        auth_passed, port_passed, "verification-no-code-block", auth_fails, port_errs
    )
    assert auth_passed is False
    assert port_passed is False


def test_verdict_agreement_unclosed_verification_code_block() -> None:
    """A fence that never closes swallows the sections after it, and both reject the card."""
    auth = _require_authority()
    unclosed_body = re.sub(
        r"### Verification\n.*?\n\n###",
        "### Verification\n```bash\npytest -v\n\n###",
        VALID_CARD_CANONICAL,
        flags=re.DOTALL,
    )
    auth_passed, auth_fails = _eval_authority(auth, unclosed_body)
    port_passed, port_errs = _eval_portable(unclosed_body)
    _assert_verdict_agreement(
        auth_passed,
        port_passed,
        "unclosed-verification-code-block",
        auth_fails,
        port_errs,
    )
    assert auth_passed is False
    assert port_passed is False


def test_unclosed_final_verification_fence_is_stricter_here() -> None:
    """The remaining fence divergence: a lone opening fence in the card's last section."""
    auth = _require_authority()
    match = re.search(r"### Verification\n.*?\n\n(?=###)", VALID_CARD_CANONICAL, flags=re.DOTALL)
    assert match is not None
    body = (
        VALID_CARD_CANONICAL.replace(match.group(0), "") + "\n### Verification\n```bash\npytest\n"
    )
    assert _eval_authority(auth, body) == (True, [])
    port_passed, port_errs = _eval_portable(body)
    assert port_passed is False
    assert len(port_errs) == 1 and "Verification" in port_errs[0]
    # Closing the fence settles it.
    assert _eval_authority(auth, body + "```\n") == _eval_portable(body + "```\n") == (True, [])


# ─── 7. Risk-Tier Context Variants Corpus ─────────────────────────────────────


def test_verdict_agreement_low_risk_context_aware() -> None:
    """Low risk card passes without high-blast sections in both."""
    auth = _require_authority()
    low_body = _with_risk("low")
    auth_passed, auth_fails = _eval_authority(auth, low_body, ["capability", "risk:low"])
    port_passed, port_errs = _eval_portable_context(low_body, "capability", "low")
    _assert_verdict_agreement(
        auth_passed, port_passed, "low-risk-context-aware", auth_fails, port_errs
    )
    assert auth_passed is True
    assert port_passed is True


def test_verdict_agreement_high_risk_missing_sections() -> None:
    """High risk card missing high-blast sections is rejected by both."""
    auth = _require_authority()
    lean_body = _with_risk("high")
    auth_passed, auth_fails = _eval_authority(auth, lean_body, ["capability", "risk:high"])
    port_passed, port_errs = _eval_portable_context(lean_body, "capability", "high")
    _assert_verdict_agreement(
        auth_passed, port_passed, "high-risk-missing-sections", auth_fails, port_errs
    )
    assert auth_passed is False
    assert port_passed is False


def test_verdict_agreement_high_risk_populated_passes() -> None:
    """High risk card with Inputs, Failure modes, and Stop conditions passes both."""
    auth = _require_authority()
    high_body = (
        _with_risk("high")
        + """

### Inputs inventory
- config/sdlc-schema.json
- home-lab inventory

### Failure modes / pre-mortem
- network partition at ingest
- stale schema

### Stop conditions
- unrecoverable data loss detected
"""
    )
    auth_passed, auth_fails = _eval_authority(auth, high_body, ["capability", "risk:high"])
    port_passed, port_errs = _eval_portable_context(high_body, "capability", "high")
    _assert_verdict_agreement(
        auth_passed, port_passed, "high-risk-populated-passes", auth_fails, port_errs
    )
    assert auth_passed is True
    assert port_passed is True


def test_verdict_agreement_high_risk_placeholder_sections_rejected() -> None:
    """High risk card with placeholder in high-blast sections is rejected by both."""
    auth = _require_authority()
    high_body = (
        _with_risk("high")
        + """

### Inputs inventory
_No response_

### Failure modes / pre-mortem
_No response_

### Stop conditions
_No response_
"""
    )
    auth_passed, auth_fails = _eval_authority(auth, high_body, ["capability", "risk:high"])
    port_passed, port_errs = _eval_portable_context(high_body, "capability", "high")
    _assert_verdict_agreement(
        auth_passed, port_passed, "high-risk-placeholder-rejected", auth_fails, port_errs
    )
    assert auth_passed is False
    assert port_passed is False


# ─── 8. Shared Diagnostics: Risk Conflicts, Tier-0 Boundary, QA Directive (#439) ──

SHARED_PREFIXES = ("**Risk**: body tier", "C4 failed: ", "**QA Directive**: ")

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
BOUNDARY_TERMS = {
    "auth_credentials": "Refresh the OAuth session",
    "iam_permissions": "Show the permissions list",
    "billing_payment": "Correct the invoice total",
    "destructive_operations": "Purge the stale cache",
    "production_configuration": "Update the production banner",
}
PLAIN_TITLE = "[DEFECT] Badge is clipped"
TAG_GUIDE = (
    "(valid bench tags: env:utm-macos, env:ios-sim, env:ios-device, env:ipados-device, "
    "env:android-pixel, env:mac-safari, env:audio-mic, env:macos-intel, env:liquid-visual, "
    "env:web-box, env:linux-runner, env:aws-nonprod)"
)
DIRECTIVE = """\
mode: hermod
environment: nonprod
bench_tags: env:web-box, env:aws-nonprod
personas: parent, student
journeys:
- Open the portfolio and see the whole badge
regression_ring: true"""
SECRET_FAILURE = (
    "**QA Directive**: contains an inline secret or credential (value withheld); remove it "
    f"and name where the credential is stored instead {TAG_GUIDE}"
)


def _card(sections: dict[str, str]) -> str:
    return "\n\n".join(f"### {name}\n\n{text}" for name, text in sections.items()) + "\n"


def _boundary_failure(categories: str, missing: str) -> str:
    return (
        f"C4 failed: the card touches the Tier-0 security boundary ({categories}), so it "
        f"does not get the low-risk defect fast track; supply {missing}; promote Risk to "
        "medium or higher and supply the full 9/12 sections"
    )


def _qa_failure(problem: str) -> str:
    return f"**QA Directive**: {problem}"


def _required_failure(state: str) -> str:
    return _qa_failure(
        f"label `qa:required` needs mode hermod or self-verify, but {state} {TAG_GUIDE}"
    )


def _assert_diagnostic_agreement(
    auth_errors: list[str], port_errors: list[str], case_name: str
) -> list[str]:
    """Shared checks must agree word for word and in order; the older checks must name the
    same sections. Returns the shared messages."""
    shared = [
        [e for e in errs if e.startswith(SHARED_PREFIXES)] for errs in (auth_errors, port_errors)
    ]
    assert shared[0] == shared[1], (
        f"Diagnostic disagreement on case '{case_name}': authority={shared[0]}, portable={shared[1]}"
    )
    headers = sdlc_manager._CONTRACT_FIELD_HEADERS.values()
    named = [
        {
            header
            for header in headers
            for error in errors
            if not error.startswith(SHARED_PREFIXES)
            and (f"**{header}**" in error or f"'{header}'" in error or f"{header} section" in error)
        }
        for errors in (auth_errors, port_errors)
    ]
    assert named[0] == named[1], (
        f"Diagnostic disagreement on case '{case_name}': "
        f"authority names {named[0]}, portable names {named[1]}"
    )
    return shared[0]


def _agreed_diagnostics(
    authority: Any, sections: dict[str, str], labels: list[str], title: str, case_name: str
) -> tuple[bool, list[str]]:
    """Give one card to home-lab, both mission-control validators and `flow validate-card`.

    Returns the agreed verdict and the agreed shared messages.
    """
    body = _card(sections)
    auth_passed, auth_errors = _eval_authority(authority, body, labels, title)

    issue = {"title": title, "body": body, "labels": [{"name": name} for name in labels]}
    flow_errors: list[str] = []
    with (
        patch.object(sdlc_manager, "_rest_get", return_value=issue),
        patch.object(sdlc_manager, "_out"),
    ):
        try:
            sdlc_manager.flow_validate_card("campps-platform", 42, "json")
        except sdlc_manager.CardValidationError as error:
            flow_errors = error.errors
    portable = {
        "validate_card_body": sdlc_manager.validate_card_body(body, labels=labels, title=title)[1],
        "validate_card_body_for_context": sdlc_manager.validate_card_body_for_context(
            body, labels[0], None, labels=labels, title=title
        )[1],
        "flow_validate_card": flow_errors,
    }
    shared: list[str] = []
    for name, errors in portable.items():
        _assert_verdict_agreement(
            auth_passed, not errors, f"{case_name} via {name}", auth_errors, errors
        )
        shared = _assert_diagnostic_agreement(auth_errors, errors, f"{case_name} via {name}")
    return auth_passed, shared


def test_mutation_proves_a_wording_only_difference_fails() -> None:
    """Same verdict, same order, one word changed: the agreement check must fail."""
    agreed = [_boundary_failure("billing_payment", "intent"), SECRET_FAILURE]
    assert _assert_diagnostic_agreement(agreed, list(agreed), "identical") == agreed
    for mutated in (
        [agreed[0].replace("supply intent", "add intent"), agreed[1]],
        [agreed[0], agreed[1].replace("withheld", "hidden")],
        [agreed[1], agreed[0]],
        agreed[:1],
    ):
        with pytest.raises(AssertionError, match="Diagnostic disagreement on case 'mutated'"):
            _assert_diagnostic_agreement(agreed, mutated, "mutated")
    with pytest.raises(AssertionError, match="Diagnostic disagreement on case 'mutated'"):
        _assert_diagnostic_agreement(
            ["**Intent**: section not found in issue body"],
            ["Missing required H3 sections: ['Objective']"],
            "mutated",
        )


def test_a_wording_change_in_either_validator_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same proof through the real validators, not through hand-written lists."""
    auth = _require_authority()
    title = "[DEFECT] Billing total"
    _agreed_diagnostics(auth, FIVE_SECTIONS, ["defect"], title, "unchanged")
    original = qa_directive.tier0_boundary_failure
    monkeypatch.setattr(
        qa_directive,
        "tier0_boundary_failure",
        lambda *args: (original(*args) or "").replace("fast track", "fast lane") or None,
    )
    with pytest.raises(AssertionError, match="Diagnostic disagreement"):
        _agreed_diagnostics(auth, FIVE_SECTIONS, ["defect"], title, "changed")


def test_shared_checks_are_the_same_code_in_both_repositories() -> None:
    """Two copies, one text: an edit to one copy alone fails here."""
    auth = _require_authority()

    def block(path: str) -> str:
        text = Path(path).read_text(encoding="utf-8")
        start, end = "# BEGIN shared-card-checks\n", "# END shared-card-checks\n"
        assert text.count(start) == text.count(end) == 1, path
        return text[text.index(start) : text.index(end)]

    assert block(auth.__file__) == block(qa_directive.__file__)


def test_diagnostic_agreement_tier0_matrix() -> None:
    auth = _require_authority()
    assert _agreed_diagnostics(auth, FIVE_SECTIONS, ["defect"], PLAIN_TITLE, "five-low") == (
        True,
        [],
    )
    assert _agreed_diagnostics(
        auth, FIVE_SECTIONS, ["defect", "risk:low"], PLAIN_TITLE, "five-low-labelled"
    ) == (True, [])
    for labels in (["enhancement"], ["capability"], ["defect", "capability"]):
        case = "five-low-" + "-".join(labels)
        assert _agreed_diagnostics(auth, FIVE_SECTIONS, labels, PLAIN_TITLE, case) == (False, [])
    for tier in ("medium", "high", "very-high"):
        sections = FIVE_SECTIONS | {"Risk": f"{tier}\nWider change."}
        assert _agreed_diagnostics(auth, sections, ["defect"], PLAIN_TITLE, f"five-{tier}") == (
            False,
            [],
        )
    for label in ("risk:medium", "risk:high", "risk:very-high"):
        assert _agreed_diagnostics(
            auth, FIVE_SECTIONS, ["defect", label], PLAIN_TITLE, f"low-body-{label}"
        ) == (
            False,
            [
                f"**Risk**: body tier 'low' does not match label '{label}'; "
                "reconcile the body and label before planning"
            ],
        )


def test_diagnostic_agreement_security_boundary_matrix() -> None:
    auth = _require_authority()
    for category, term in BOUNDARY_TERMS.items():
        for place, title, sections in (
            ("title", f"[DEFECT] {term}", FIVE_SECTIONS),
            ("body", PLAIN_TITLE, FIVE_SECTIONS | {"Author remarks": term}),
        ):
            card = dict(sections)
            for count, (header, text) in enumerate(RELAXED_SECTIONS.items()):
                expected = _boundary_failure(category, ", ".join(RELAXED_KEYS[count:]))
                for extra in (
                    {},
                    {"QA Directive": "_none_"},
                    {"Notes / conventions": "- Keep the current font"},
                    {header: ""},
                    {header: "_No response_"},
                ):
                    case = f"{category}-{place}-{5 + count}-sections-{extra}"
                    assert _agreed_diagnostics(auth, card | extra, ["defect"], title, case) == (
                        False,
                        [expected],
                    )
                card[header] = text
            case = f"{category}-{place}-nine-sections"
            assert _agreed_diagnostics(auth, card, ["defect"], title, case) == (True, [])

    every_term = "[DEFECT] " + ", ".join(reversed(BOUNDARY_TERMS.values()))
    assert _agreed_diagnostics(auth, FIVE_SECTIONS, ["defect"], every_term, "all-categories") == (
        False,
        [_boundary_failure(", ".join(BOUNDARY_TERMS), ", ".join(RELAXED_KEYS))],
    )
    # Every shared check at once, in the shared order.
    assert _agreed_diagnostics(
        auth, FIVE_SECTIONS, ["defect", "risk:high", "qa:required"], every_term, "all-checks"
    ) == (
        False,
        [
            "**Risk**: body tier 'low' does not match label 'risk:high'; "
            "reconcile the body and label before planning",
            _boundary_failure(", ".join(BOUNDARY_TERMS), ", ".join(RELAXED_KEYS)),
            _required_failure("the section is missing"),
        ],
    )


def test_diagnostic_agreement_context_none_and_risk_justification() -> None:
    auth = _require_authority()
    complete = FIVE_SECTIONS | RELAXED_SECTIONS
    billing = "[DEFECT] Billing total"
    refusal = _boundary_failure("billing_payment", "context_library_links")
    for value, expected in (
        ("_none_", (True, [])),
        ("_NONE_", (True, [])),
        ("None", (False, [refusal])),
        ("none", (False, [refusal])),
        ("NONE", (False, [refusal])),
    ):
        sections = complete | {"Context library links": value}
        case = f"context-{value}"
        assert _agreed_diagnostics(auth, sections, ["defect"], billing, case) == expected
        # The same card outside the boundary passes, whatever the section says.
        assert _agreed_diagnostics(auth, sections, ["defect"], PLAIN_TITLE, case) == (True, [])

    for risk in ("low", "low\n_No response_", "low\nNone"):
        for name, base in (("five", FIVE_SECTIONS), ("nine", complete)):
            assert _agreed_diagnostics(
                auth, base | {"Risk": risk}, ["defect"], PLAIN_TITLE, f"{name}-{risk!r}"
            ) == (False, [])


def _directive_without(line_start: str) -> str:
    return "\n".join(line for line in DIRECTIVE.splitlines() if not line.startswith(line_start))


FLAT_DIRECTIVE = "- mode: hermod\n- environment: staging\n- bench_tags: env:web-box\n"
QA_CASES: list[tuple[str | None, str | None, str | None]] = [
    # (section, failure without qa:required, failure with it)
    (DIRECTIVE, None, None),
    ("mode: self-verify", None, None),
    ("mode: self-verify\nenvironment: staging\nbench_tags: env:ios-sim", None, None),
    (None, None, _required_failure("the section is missing")),
    ("", None, _required_failure("the section is empty")),
    ("_No response_", None, _required_failure("the section is empty")),
    ("_none_", None, _required_failure("the section is declared `_none_`")),
    ("mode: none", None, _required_failure("the directive says `mode: none`")),
    ("mode: self-verify\nregression_ring: false", None, None),
    (DIRECTIVE.replace("ring: true", "ring: false"), None, None),
    (DIRECTIVE.replace("\nregression_ring: true", ""), None, None),
    (DIRECTIVE.replace("parent, student", "[]"), None, None),
    (DIRECTIVE.replace("journeys:\n- ", "journeys: []\ndesired_outcomes: "), None, None),
    (
        f"{FLAT_DIRECTIVE}- journeys:\n- Open the app\n- Search: enter a term\n- Close the app",
        None,
        None,
    ),
    *(
        (section, _qa_failure(problem), _qa_failure(problem))
        for section, problem in (
            (
                DIRECTIVE.replace("hermod", "hermes"),
                "mode is not valid (use one of: hermod, self-verify, none)",
            ),
            (
                _directive_without("mode"),
                "mode is required (use one of: hermod, self-verify, none)",
            ),
            (
                DIRECTIVE.replace("environment: nonprod", "environment: sandbox"),
                "environment is not valid (use one of: nonprod, staging)",
            ),
            (
                _directive_without("environment"),
                "mode hermod needs environment (use one of: nonprod, staging)",
            ),
            (
                _directive_without("bench_tags"),
                f"mode hermod needs at least one bench tag {TAG_GUIDE}",
            ),
            (
                DIRECTIVE.replace("env:web-box, env:aws-nonprod", ""),
                f"mode hermod needs at least one bench tag {TAG_GUIDE}",
            ),
            (
                DIRECTIVE.replace("env:web-box", "env:ios-simulator"),
                f"unknown bench tag env:ios-simulator {TAG_GUIDE}",
            ),
            (
                DIRECTIVE.replace("- Open the portfolio and see the whole badge", ""),
                "mode hermod needs at least one journey (a bullet under `journeys:`)",
            ),
            (
                DIRECTIVE.replace("ring: true", "ring: sometimes"),
                "regression_ring is not valid (use true or false)",
            ),
            *(
                (blank, "regression_ring is not valid (use true or false)")
                for blank in (
                    DIRECTIVE.replace("ring: true", "ring:"),
                    "mode: self-verify\nregression_ring:",
                )
            ),
            *(
                (
                    DIRECTIVE.replace(
                        "journeys:\n- Open the portfolio and see the whole badge", empty
                    ),
                    "mode hermod needs at least one journey (a bullet under `journeys:`)",
                )
                for empty in (
                    "journeys: []",
                    "desired_outcomes: []",
                    "journeys: []\ndesired_outcomes: []",
                    'journeys: [""]',
                    "journeys: [None]",
                    "journeys:\n- []",
                    "journeys:\nurls: []",
                )
            ),
            (
                DIRECTIVE.replace("env:web-box, env:aws-nonprod", "[]"),
                f"mode hermod needs at least one bench tag {TAG_GUIDE}",
            ),
            (
                "mode: self-verify\nbench_tags: env:nope",
                f"unknown bench tag env:nope {TAG_GUIDE}",
            ),
            *(
                (malformed, f"unknown bench tag (value withheld) {TAG_GUIDE}")
                for malformed in (
                    DIRECTIVE.replace("env:aws-nonprod", "???"),
                    DIRECTIVE.replace("env:web-box, env:aws-nonprod", "???"),
                    DIRECTIVE.replace("env:aws-nonprod", "none"),
                    "mode: self-verify\nbench_tags: env:web-box, ???",
                )
            ),
            *(
                (
                    FLAT_DIRECTIVE + empty,
                    "mode hermod needs at least one journey (a bullet under `journeys:`)",
                )
                for empty in ("- journeys:\n- urls: []", "- journeys:\n  - urls: []")
            ),
        )
    ),
]


def test_diagnostic_agreement_qa_directive_matrix() -> None:
    auth = _require_authority()
    for section, plain_failure, required_failure in QA_CASES:
        sections = FIVE_SECTIONS if section is None else FIVE_SECTIONS | {"QA Directive": section}
        for labels, failure in (
            (["defect"], plain_failure),
            (["defect", "qa:required"], required_failure),
        ):
            expected = (failure is None, [] if failure is None else [failure])
            case = f"qa-{section!r}-{labels}"
            assert _agreed_diagnostics(auth, sections, labels, PLAIN_TITLE, case) == expected

    sections = FIVE_SECTIONS | {"QA Directive": "mode: none\nbench_tags: env:web-box, ???"}
    assert _agreed_diagnostics(auth, sections, ["defect"], PLAIN_TITLE, "none-malformed-tag") == (
        False,
        [_qa_failure(f"unknown bench tag (value withheld) {TAG_GUIDE}")],
    )

    # Mode none with a blank ring: both failures, the required label first.
    sections = FIVE_SECTIONS | {"QA Directive": "mode: none\nregression_ring:"}
    ring = _qa_failure("regression_ring is not valid (use true or false)")
    assert _agreed_diagnostics(auth, sections, ["defect"], PLAIN_TITLE, "none-ring") == (
        False,
        [ring],
    )
    assert _agreed_diagnostics(
        auth, sections, ["defect", "qa:required"], PLAIN_TITLE, "none-ring-required"
    ) == (False, [_required_failure("the directive says `mode: none`"), ring])


@pytest.mark.parametrize(
    ("line", "value"),
    [
        ("Bearer " + "synthetic0value0one", "synthetic0value0one"),
        ("sk-" + "synthetic0value0two", "synthetic0value0two"),
        ("ghp_" + "synthetic0value0three", "synthetic0value0three"),
        ("github_pat_" + "synthetic0value0four", "synthetic0value0four"),
        ("AKIA" + "SYNTHETIC0VALUE5", "SYNTHETIC0VALUE5"),
        ("ASIA" + "SYNTHETIC0VALUE6", "SYNTHETIC0VALUE6"),
        ("-----BEGIN " + "OPENSSH PRIVATE KEY-----", "OPENSSH"),
        ("password: synthetic-seven", "synthetic-seven"),
        ("token = synthetic-eight", "synthetic-eight"),
        ("api_key=synthetic-nine", "synthetic-nine"),
        ("secret: synthetic-ten", "synthetic-ten"),
        ("access_code: 424242", "424242"),
    ],
    # Numbered names keep these key-shaped (synthetic) values out of pytest's cache.
    ids=itertools.count(1),
)
def test_diagnostic_agreement_withholds_inline_secrets(
    line: str, value: str, capfd: pytest.CaptureFixture[str]
) -> None:
    auth = _require_authority()
    for directive in (f"{DIRECTIVE}\njourneys: sign in, {line}", f"mode: {line}"):
        sections = FIVE_SECTIONS | RELAXED_SECTIONS | {"QA Directive": directive}
        verdict = _agreed_diagnostics(
            auth, sections, ["defect", "qa:required"], PLAIN_TITLE, "inline-secret"
        )
        assert verdict == (False, [SECRET_FAILURE])
        assert value not in repr(_eval_authority(auth, _card(sections), ["defect"]))
        assert value not in repr(_eval_portable(_card(sections)))
    printed = capfd.readouterr()
    assert value not in printed.out + printed.err
