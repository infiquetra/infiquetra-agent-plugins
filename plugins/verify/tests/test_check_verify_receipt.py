"""The ``verify`` package as this repository ships it (issue infiquetra-agent-plugins#445).

The checker's behaviour is tested beside the script, in standard library ``unittest`` so that an
installed copy can run it. These tests run under pytest in continuous integration and cover what
only the repository can see: that those tests are collected, the package surface, and the
``verifier`` staffing role.
"""

from __future__ import annotations

import ast
import json
import re
import sys
import unittest
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1]
CATALOG = PACKAGE.parents[1]
SKILL = PACKAGE / "skills" / "verify"
SCRIPTS = SKILL / "scripts"
FLEET_SCRIPTS = CATALOG / "plugins" / "fleet-core" / "scripts"


def _test_names(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _test_names(item)
        else:
            yield item.id()


def test_the_checker_tests_are_collected_by_unittest_discovery():
    names = list(_test_names(unittest.TestLoader().discover(str(SCRIPTS), pattern="test_*.py")))
    assert not [n for n in names if "_FailedTest" in n], names
    for required in (
        "test_nested_verify_discovery_walks_changed_paths_against_base_branch",
        "test_detects_modified_rubric_or_eval_files_without_authorization",
        "test_rejects_watered_down_or_known_limit_rows_in_outcome_receipt",
        "test_goal_without_plan_or_issue_passes_in_both_modes",
        "test_changed_goal_snapshot_fails_verification",
        "test_stale_or_not_ready_delivered_build_fails_verification",
        "test_missing_failed_or_stale_required_check_fails_verification",
    ):
        assert any(name.endswith("." + required) for name in names), required


def test_the_checker_is_a_standard_library_script():
    tree = ast.parse((SCRIPTS / "check_verify_receipt.py").read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names}
    imported |= {node.module for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) and node.level == 0}
    assert not {name.split(".")[0] for name in imported} - set(sys.stdlib_module_names)


@pytest.mark.parametrize("manifest", ["plugin.json", ".claude-plugin/plugin.json",
                                      "com.infiquetra.claude/plugin.json",
                                      ".codex-plugin/plugin.json"])
def test_every_manifest_names_the_package_at_one_version(manifest):
    document = json.loads((PACKAGE / manifest).read_text(encoding="utf-8"))
    root = json.loads((PACKAGE / "plugin.json").read_text(encoding="utf-8"))
    assert document["name"] == "verify"
    assert document["version"] == root["version"]
    assert f"## [{root['version']}]" in (PACKAGE / "CHANGELOG.md").read_text(encoding="utf-8")
    assert (PACKAGE / "README.md").is_file()


def test_the_port_installs_on_both_tiers_and_is_explicit_only():
    port = json.loads((CATALOG / "ports" / "verify.json").read_text(encoding="utf-8"))
    assert (port["package"], port["package_root"]) == ("verify", "plugins/verify")
    assert port["installation"]["tiers"] == ["full", "lean"]
    assert port["installation"]["explicit_only_skills"] == ["verify"]
    assert "disable-model-invocation: true" in _frontmatter()
    policy = (SKILL / "agents" / "openai.yaml").read_text(encoding="utf-8")
    assert "allow_implicit_invocation: false" in policy


def _frontmatter():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    return re.match(r"\A---\n(.*?)\n---\n", text, re.DOTALL)[1]


def test_the_skill_teaches_both_modes_and_the_real_checker_call():
    assert re.search(r"^name: verify$", _frontmatter(), re.MULTILINE)
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    for need in (r"builder[ -]pre-pr", r"independent[ -]verifier", r"check_verify_receipt\.py",
                 r"--base", r"--goal-snapshot", r"--issue-snapshot", r"--expected-inventory",
                 r"goal-receipt\.v1", r"deliveredBuild", r"requiredChecks",
                 r"outcome-receipt-template\.md", r"ENVIRONMENT_BLOCKED", r"nestedVerifySkillsFound",
                 r"origin requirements", r"\.claude/skills/verify", r"fallback",
                 r"(never|do not)[^.\n]*(edit|change|weaken)[^.\n]*(verify|gate|rubric)"):
        assert re.search(need, text, re.IGNORECASE), need


def test_the_receipt_template_carries_every_field_and_a_truth_table():
    text = (SKILL / "references" / "outcome-receipt-template.md").read_text(encoding="utf-8")
    for key in (
        "goal-receipt.v1", "goal-inventory.v1", "goalId", "goalSnapshotSha256", "deliveredBuild",
        "requiredChecks", "requiredChecksTotal", "requiredChecksPassCount",
        "outcome-receipt.v1", "receiptId", "workspaceId", "planId", "planRevision", "repo",
        "issueNumber", "storageKey", "generatedAt", "mode", "verifier", "builderVendorFamilies",
        "revisions", "baseCommit", "candidateCommit", "mergedCommit", "changedPaths", "originDoc",
        "issueSnapshotSha256", "expectedInventorySource", "expectedInventory",
        "nestedVerifySkillsFound", "fallbackProtocolExecuted", "rubricAudit", "judgeCommit",
        "unauthorizedRubricFiles", "originRequirements", "acceptanceCriteria", "proofType",
        "proofArtifacts", "knownLimits", "summary", "knownLimitsCount",
    ):
        assert key in text, key
    assert re.search(r"^\|[^\n]*Verdict[^\n]*Proof[^\n]*\|$", text, re.MULTILINE | re.IGNORECASE)


@pytest.fixture
def staffing():
    if str(FLEET_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(FLEET_SCRIPTS))
    from fleet_commons import staffing as module

    return module


def test_the_verifier_role_resolves_without_a_lens_and_on_another_vendor(staffing, tmp_path):
    verifier = staffing.resolve_role("verifier", root=tmp_path)
    builder = staffing.resolve_role("worker", root=tmp_path)
    assert (verifier.role, verifier.qualification) == ("verifier", None)
    assert verifier.vendor != builder.vendor, "the default verifier is not the builder's vendor"
    row = staffing.roles()["verifier"]
    assert row["emits"] == ["outcome-receipt"]
    assert staffing.roles()["functional-tester"] != row, "staging QA keeps its own role"


@pytest.mark.parametrize("bundle", ["mission-control/scripts/_bundled",
                                    "reviews/runtime/_bundled"])
def test_every_bundled_policy_carries_the_verifier_role(bundle):
    source = json.loads((FLEET_SCRIPTS / "fleet_commons" / "staffing.json").read_text("utf-8"))
    copy = json.loads((CATALOG / "plugins" / bundle / "staffing.json").read_text("utf-8"))
    assert "verifier" in source["roles"]
    assert copy["roles"]["verifier"] == source["roles"]["verifier"]
