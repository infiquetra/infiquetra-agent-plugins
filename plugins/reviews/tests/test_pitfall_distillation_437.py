"""Tests for issue #437 pitfall distillation: Semgrep rules, dual-runner proof, calibration."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

PLUGIN = Path(__file__).resolve().parents[1]
REPO = PLUGIN.parents[1]
SCRIPTS = PLUGIN / "scripts"
SEMGREP_DIR = PLUGIN / "references" / "semgrep"
BANKS_DIR = PLUGIN / "references" / "question-banks"
NEW_RULES = (
    ("swallowed-error-return-ok.yaml", "saga.swallowed-error-return-ok", "correctness.pattern.swallowed-error"),
    ("silent-skip-return-empty.yaml", "saga.silent-skip-return-empty", "correctness.pattern.silent-skip"),
)
NEW_QUESTION_IDS: dict[str, tuple[str, ...]] = {
    "correctness": (
        "correctness.warm-snapshot-bypasses-validation",
        "correctness.parser-bypasses-sibling-paths",
        "correctness.widened-enum-reaches-wrong-handler",
        "correctness.durable-sentinel-unverified-identity",
        "correctness.required-check-skips-green",
        "correctness.generated-or-pinned-surface-drift",
    ),
    "security": (
        "security.path-or-symlink-race-escapes-root",
        "security.token-class-identity-mismatch",
        "security.stale-head-or-closed-state-write",
        "security.removed-guard-drops-fail-closed-check",
    ),
    "testing": (
        "testing.env-scrub-leaks-sibling-variable",
        "testing.test-fixture-masks-production-signal",
    ),
    "architecture-maintainability": (
        "architecture-maintainability.narrow-predicate-duplicates-resolver",
        "architecture-maintainability.plan-or-child-artifacts-diverge",
    ),
}


def _load_script(name: str) -> ModuleType:
    """Load a reviews script under a private module name without polluting bare sys.modules."""
    key = f"infiquetra_reviews.{name}"
    existing = sys.modules.get(key)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(key, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


builder_record = _load_script("builder_record")
question_banks = _load_script("question_banks")
review_calibration = _load_script("review_calibration")
review_formula = _load_script("review_formula")
review_records = _load_script("review_records")


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return proc.stdout.strip()


def _init_fixture_repo(repo: Path) -> tuple[str, str]:
    repo.mkdir(parents=True)
    _git(repo, "init", "--quiet")
    (repo / "README.md").write_text("# fixture\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "base", "--quiet")
    base = _git(repo, "rev-parse", "HEAD")

    (repo / "sample_bad.py").write_text(
        (SEMGREP_DIR / "swallowed-error-return-ok.py").read_text(encoding="utf-8")
        + "\n"
        + (SEMGREP_DIR / "silent-skip-return-empty.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (repo / "sample_bad.ts").write_text(
        (SEMGREP_DIR / "swallowed-error-return-ok.ts").read_text(encoding="utf-8")
        + "\n"
        + (SEMGREP_DIR / "silent-skip-return-empty.ts").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    _git(repo, "add", "sample_bad.py", "sample_bad.ts")
    _git(repo, "commit", "-m", "add fixtures", "--quiet")
    head = _git(repo, "rev-parse", "HEAD")
    return base, head


def test_new_semgrep_rules_target_allowed_rows_and_are_registered_in_components() -> None:
    allowed_rows = {f"correctness.pattern.{name}" for name in review_formula._PATTERN_CHECKS}
    all_yamls = sorted(SEMGREP_DIR.glob("*.yaml"))
    for yaml_path in all_yamls:
        rel = yaml_path.relative_to(REPO).as_posix()
        assert rel in review_calibration.COMPONENTS, f"{rel} missing from review_calibration.COMPONENTS"

    for filename, expected_id, expected_row in NEW_RULES:
        yaml_path = SEMGREP_DIR / filename
        assert yaml_path.is_file()
        assert (SEMGREP_DIR / (yaml_path.stem + ".py")).is_file()
        assert (SEMGREP_DIR / (yaml_path.stem + ".ts")).is_file()
        doc = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        rules = doc["rules"]
        assert len(rules) == 1
        rule = rules[0]
        assert rule["id"] == expected_id
        row = rule["metadata"]["row"]
        assert row == expected_row
        assert row in allowed_rows

    calibration = json.loads((PLUGIN / "references" / "review-calibration.json").read_text(encoding="utf-8"))
    assert calibration["corpus_run"] == "no-run"
    assert review_calibration.check(REPO) == []


def _load_jev_sweep():
    path = PLUGIN / "runtime" / "_bundled" / "jev_sweep.py"
    spec = importlib.util.spec_from_file_location("jev_sweep_437", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_question_banks_and_builder_record_policy_load_cleanly() -> None:
    policy = question_banks.load_policy(PLUGIN)
    assert policy["schema"] == "policy_questions.v1"
    for lens in question_banks.LENSES:
        bank = question_banks.load_bank(lens, PLUGIN)
        assert bank["schema"] == "question_bank.v1"
        assert bank["questions"]
        assert all(q["lens"] == lens for q in bank["questions"])
        ids = {q["id"] for q in bank["questions"]}
        for expected_id in NEW_QUESTION_IDS[lens]:
            assert expected_id in ids, f"{expected_id} missing from {lens} bank"
        raw = json.loads((BANKS_DIR / f"{lens}.json").read_text(encoding="utf-8"))
        lens_policy = [entry for entry in policy["questions"] if entry["lens"] == lens]
        assert raw["approval"]["date"] == "2026-12-27"
        assert raw["approval"]["fingerprint"] == question_banks.fingerprint_of(raw, lens_policy)
    code, policy_ids = builder_record._policy_ids()
    assert code == 0
    assert len(policy_ids) == len(policy["questions"])


def test_new_question_bank_entries_diff_trigger_selection() -> None:
    jev_sweep = _load_jev_sweep()
    new_questions: dict[str, dict] = {}
    for lens, expected_ids in NEW_QUESTION_IDS.items():
        bank = question_banks.load_bank(lens, PLUGIN)
        by_id = {q["id"]: q for q in bank["questions"]}
        for qid in expected_ids:
            new_questions[qid] = by_id[qid]
    assert len(new_questions) == 14

    def selected(kind: str, language: str, path: str) -> set[str]:
        piece = {"kind": kind, "language": language, "path": path}
        return {
            qid
            for qid, question in new_questions.items()
            if jev_sweep._eligible(question, piece, set())
        }

    # Python functions trigger all 14 new questions.
    assert selected("function", "python", "scripts/worker.py") == set(new_questions)

    # Markdown pieces trigger doc/drift + language-agnostic testing questions only.
    assert selected("function", "markdown", "docs/plan.md") == {
        "correctness.generated-or-pinned-surface-drift",
        "architecture-maintainability.plan-or-child-artifacts-diverge",
        "testing.env-scrub-leaks-sibling-variable",
        "testing.test-fixture-masks-production-signal",
    }

    # GitHub workflow pieces trigger pinned-surface-drift + language-agnostic testing questions.
    assert selected("function", "github-workflow", ".github/workflows/ci.yml") == {
        "correctness.generated-or-pinned-surface-drift",
        "testing.env-scrub-leaks-sibling-variable",
        "testing.test-fixture-masks-production-signal",
    }

    # Non-function pieces do not trigger function-scoped questions.
    assert selected("file", "python", "scripts/worker.py") == set()


@pytest.mark.skipif(shutil.which("semgrep") is None, reason="semgrep executable not installed")
def test_new_semgrep_rules_pass_semgrep_test_and_dual_runners_deterministically(tmp_path: Path) -> None:
    # 1. Paired positive + clean-negative .py/.ts fixture verification via semgrep --test
    test_proc = subprocess.run(
        ["semgrep", "--test", "--config", str(SEMGREP_DIR), str(SEMGREP_DIR)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert test_proc.returncode == 0, test_proc.stdout + test_proc.stderr

    # 2. End-to-end dual-runner verification: review_command.py AND security_scan.py
    repo = tmp_path / "fixture-repo"
    base, head = _init_fixture_repo(repo)
    home = tmp_path / "home"
    home.mkdir()
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"schema": "repository_profile.v1"}) + "\n", encoding="utf-8")
    builder = tmp_path / "builder.json"
    builder.write_text(
        json.dumps(
            {
                "kind": "builder_record",
                "schema": "review_records.v1",
                "unit": "U437",
                "acceptance_criteria": [
                    {"id": "AC-1", "text": "Positive Semgrep fixtures are flagged.", "checks": ["semgrep"]}
                ],
                "declarations": [],
                "reasons": [],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    identities_by_run: list[dict[str, set[str]]] = []
    for idx in (1, 2):
        packet = tmp_path / f"packet-{idx}"
        prep = subprocess.run(
            [
                sys.executable,
                str(PLUGIN / "scripts" / "review_command.py"),
                "prepare",
                "--repo",
                str(repo),
                "--base",
                base,
                "--head",
                head,
                "--profile",
                str(profile),
                "--builder-record",
                str(builder),
                "--out",
                str(packet),
                "--home",
                str(home),
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        assert prep.returncode == 0, prep.stdout + prep.stderr
        findings = json.loads((packet / "findings.json").read_text(encoding="utf-8"))
        assert findings, "review_command.py produced zero findings on positive fixtures"
        for item in findings:
            assert review_records.validate(item) == [], item
        by_ref: dict[str, set[str]] = {}
        for item in findings:
            ref = item["rule"]["ref"]
            by_ref.setdefault(ref, set()).add(item["id"])
        for _filename, rule_id, _row in NEW_RULES:
            assert rule_id in by_ref, f"{rule_id} missing from review_command.py findings: {by_ref}"
        identities_by_run.append(by_ref)

    # Finding identities must be identical across repeated runs (temp prefix stripped via saga.<name>)
    for _filename, rule_id, _row in NEW_RULES:
        assert identities_by_run[0][rule_id] == identities_by_run[1][rule_id]

    # security_scan.py end-to-end verification
    scan_out = tmp_path / "security-scan"
    scanned = subprocess.run(
        [
            sys.executable,
            str(PLUGIN / "scripts" / "security_scan.py"),
            "--repo",
            str(repo),
            "--output",
            str(scan_out),
            "--commit",
            head,
        ],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert scanned.returncode in (1, 2), scanned.stdout + scanned.stderr
    summary = json.loads((scan_out / "summary.json").read_text(encoding="utf-8"))
    saga_row = next(row for row in summary["rows"] if row["id"] == "semgrep-saga")
    assert saga_row["status"] == "ran", saga_row
    scan_findings = json.loads((scan_out / "findings.json").read_text(encoding="utf-8"))
    scan_refs: dict[str, set[str]] = {}
    for item in scan_findings:
        assert review_records.validate(item) == [], item
        scan_refs.setdefault(item["rule"]["ref"], set()).add(item["id"])
    summary_md = (scan_out / "summary.md").read_text(encoding="utf-8")
    for _filename, rule_id, _row in NEW_RULES:
        assert rule_id in scan_refs, f"{rule_id} missing from security_scan.py findings: {scan_refs}"
        assert rule_id in summary_md
        # Identities from security_scan.py must match review_command.py on the exact same fixture files
        assert scan_refs[rule_id] == identities_by_run[0][rule_id]


def test_readme_manifest_accounts_for_all_62_pitfalls_1_to_1() -> None:
    readme = (PLUGIN / "README.md").read_text(encoding="utf-8")
    rows: dict[str, tuple[str, str, str, str]] = {}
    for line in readme.splitlines():
        if not line.startswith("| "):
            continue
        parts = [cell.strip() for cell in line.strip("|").split("|")]
        if len(parts) != 5:
            continue
        item_id, slug, disposition, route, target = parts
        if item_id.startswith(("E", "B")) and item_id[1:].isdigit():
            rows[item_id] = (
                slug.strip("`"),
                disposition.strip("`"),
                route.strip("`"),
                target.strip("`"),
            )
    expected_ids = {f"E{i:02d}" for i in range(1, 40)} | {f"B{i:02d}" for i in range(1, 24)}
    assert set(rows) == expected_ids
    assert len(rows) == 62
    loaded_question_ids = {
        q["id"]
        for lens in question_banks.LENSES
        for q in question_banks.load_bank(lens, PLUGIN)["questions"]
    }
    loaded_semgrep_ids = {
        rule["id"]
        for yaml_path in SEMGREP_DIR.glob("*.yaml")
        for rule in yaml.safe_load(yaml_path.read_text(encoding="utf-8"))["rules"]
    }
    referenced_targets: set[str] = set()
    for item_id, (_slug, disposition, route, target) in rows.items():
        assert disposition in {"semgrep-rule", "question-bank", "already-covered-duplicate"}, item_id
        assert route in {"review_command.py", "security_scan.py", "both"}, item_id
        assert target, item_id
        referenced_targets.add(target)
        if disposition == "semgrep-rule":
            assert target in loaded_semgrep_ids, f"{item_id}: unknown Semgrep rule {target}"
        else:
            assert target in loaded_question_ids, f"{item_id}: unknown question ID {target}"

    all_new_ids = {qid for ids in NEW_QUESTION_IDS.values() for qid in ids}
    assert all_new_ids <= referenced_targets
