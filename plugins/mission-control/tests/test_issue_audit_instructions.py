"""Issue audit, spec section 3: what agents are told, and the new version that ships it.

For the builder: you may edit the five existing ``2.23.0`` version pins when you raise the version.
They are in ``tests/test_mission_control_readme.py``, ``tests/test_mission_control_rule_audit.py``
(two), ``tests/test_sync_vendor_source.py`` and
``plugins/mission-control/tests/test_prompt_alignment.py``.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parents[1]
ADAPTER = PACKAGE / "com.infiquetra.claude"
SKILLS = {
    "issues": PACKAGE / "skills/issues/SKILL.md",
    "board-ops": PACKAGE / "skills/board-ops/SKILL.md",
}
GEMINI = {"issues": "infiquetra-issue-authoring", "board-ops": "infiquetra-board-ops"}
MOVERS = {
    "sdlc-operator": ADAPTER / "agents/sdlc-operator.md",
    "triage": ADAPTER / "commands/triage.md",
    "kanban-workflow": PACKAGE / "skills/board-ops/references/kanban-workflow.md",
}


def sentences(text: str) -> list[str]:
    """Sentences with Markdown emphasis and code marks removed, lower-cased."""
    flat = " ".join(re.sub(r"[`*_>]", lambda m: "_" if m[0] == "_" else " ", text).split())
    return re.split(r"(?<=[.!?])\s+", flat.lower())


def has_sentence(text: str, *patterns: str) -> bool:
    return any(all(re.search(p, s) for p in patterns) for s in sentences(text))


def assert_rules(text: str, where: str) -> None:
    assert has_sentence(text, r"ready for planning", r"\bonly\b", r"audit-check", r"\bvalid\b"), (
        f"{where}: ready for planning only when audit-check says valid"
    )
    assert has_sentence(text, r"\boffer\b", r"\baudit"), f"{where}: offer the audit"
    assert has_sentence(
        text, r"any agent", r"authoring|working session", r"\baudit"
    ), f"{where}: any agent including the authoring or working session may audit"
    assert has_sentence(text, r"audit-check", r"goal-readiness", r"goal|selected"), (
        f"{where}: check audit readiness across the whole selected goal set up front"
    )


@pytest.mark.parametrize("path", SKILLS.values(), ids=SKILLS)
def test_the_skill_states_the_audit_rules(path):
    assert_rules(path.read_text(encoding="utf-8"), path.parent.name)


@pytest.fixture(scope="module")
def gemini_build(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("gemini-desktop")
    built = subprocess.run(
        [
            sys.executable,
            "-B",
            str(ROOT / "scripts/build_gemini_desktop_skills.py"),
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    return out


@pytest.mark.parametrize("name", GEMINI.values(), ids=GEMINI)
def test_the_gemini_app_keeps_the_rules_and_asks_daily_operations(gemini_build, name):
    text = (gemini_build / name / "SKILL.md").read_text(encoding="utf-8")
    assert_rules(text, name)
    assert has_sentence(text, r"gemini", r"daily operations", r"\bask\b") or has_sentence(
        text, r"cannot (yet )?run", r"daily operations", r"\bask\b"
    ), f"{name}: ask Daily Operations to run audit-check"
    assert has_sentence(text, r"\bread\b", r"\bresult\b", r"\bissue\b"), (
        f"{name}: read the result from the issue"
    )


def test_the_gemini_app_keeps_every_requirement_when_it_fixes_findings(gemini_build):
    text = (gemini_build / GEMINI["issues"] / "SKILL.md").read_text(encoding="utf-8")
    assert has_sentence(text, r"fix the findings", r"newest audit comment", r"one set")
    assert has_sentence(text, r"compare each new text with the old one")
    assert has_sentence(text, r"keep every requirement", r"unless a finding")
    assert has_sentence(text, r"do not move cards")


def assert_one_follow_up(text: str, where: str) -> None:
    assert has_sentence(text, r"audit-run", r"\bonce\b", r"issues (you changed|whose text)"), (
        f"{where}: one follow-up audit on the issues that were fixed"
    )
    assert has_sentence(text, r"\bonly\b", r"stopping findings", r"new falsehood"), (
        f"{where}: the follow-up is narrow"
    )
    assert has_sentence(text, r"\bthird\b", r"\boperator\b", r"\basks\b"), (
        f"{where}: a third run needs the operator's word"
    )


@pytest.mark.parametrize(
    "path",
    [SKILLS["issues"], PACKAGE / "skills/issues/references/issue-workflow.md"],
    ids=["skill", "issue-workflow"],
)
def test_a_fixed_issue_gets_one_follow_up_audit_and_no_third(path):
    assert_one_follow_up(path.read_text(encoding="utf-8"), path.name)


def test_the_gemini_app_keeps_the_one_follow_up_rule(gemini_build):
    text = (gemini_build / GEMINI["issues"] / "SKILL.md").read_text(encoding="utf-8")
    assert_one_follow_up(text, GEMINI["issues"])


@pytest.mark.parametrize("path", MOVERS.values(), ids=MOVERS)
def test_a_complete_context_no_longer_moves_a_card(path):
    text = path.read_text(encoding="utf-8")
    flat = " ".join(re.sub(r"[`*#]", " ", text).split()).lower()
    assert not re.search(r"context( is|-)? ?complete|complete context", flat)
    assert "audit-check" in flat, "the move to Ready for Planning must name the audit"
    assert has_sentence(text, r"audit-check", r"\bvalid\b")


def test_mission_control_ships_under_a_new_version():
    manifests = [
        json.loads((PACKAGE / "plugin.json").read_text(encoding="utf-8")),
        json.loads((PACKAGE / ".claude-plugin/plugin.json").read_text(encoding="utf-8")),
    ]
    marketplace = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    manifests.append(next(p for p in marketplace["plugins"] if p["name"] == "mission-control"))
    versions = {m["version"] for m in manifests}
    assert len(versions) == 1, versions
    assert tuple(int(n) for n in versions.pop().split(".")) > (2, 23, 0)
