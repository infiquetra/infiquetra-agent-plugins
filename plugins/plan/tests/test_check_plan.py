"""Checker contract for skills/plan/scripts/check_plan.py."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

CHECK_PLAN = Path(__file__).resolve().parents[1] / "skills" / "plan" / "scripts" / "check_plan.py"

# A plan with no upstream requirements says so, which exempts it from the
# Origin Coverage section (issue #444).
COMPLETE_HEAD = """# Widget

Origin: _standalone_

## Summary

Add a local reader.

## Non-Goals

- No network calls.

## Key Decisions

- **Read from disk:** the input is already a local file.

## Units

"""

COMPLETE_TAIL = """
## Verification

Run the unit test named in the unit.
"""


def _run(root: Path, plan: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECK_PLAN), "--root", str(root), *options, str(plan)],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def _write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_valid_plan_passes_exit_zero(tmp_path: Path) -> None:
    help_run = subprocess.run(
        [sys.executable, str(CHECK_PLAN), "--help"],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert help_run.returncode == 0
    assert "usage:" in help_run.stdout.lower()

    _write(tmp_path, "pkg/reader.py", "reader\n")
    _write(tmp_path, "pkg/test_reader.py", "test\n")
    plan = _write(
        tmp_path,
        "docs/plans/2026-11-19-widget-plan.md",
        COMPLETE_HEAD
        + "- **Files:** `pkg/reader.py`, `pkg/widget.py` (new)\n"
        + "- **Tests:** empty input returns an empty list.\n"
        + "- **Verify:** `python3 -m unittest pkg/test_reader.py`\n"
        + COMPLETE_TAIL,
    )
    completed = _run(tmp_path, plan)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout == ""
    assert completed.stderr == ""


def test_flags_nonexistent_existing_file_reference_and_allows_new_marker(tmp_path: Path) -> None:
    _write(tmp_path, "pkg/reader.py", "reader\n")
    plan = _write(
        tmp_path,
        "docs/plans/2026-11-19-paths-plan.md",
        COMPLETE_HEAD
        + "- **Files:** `pkg/reader.py`, `pkg/missing.py`, `pkg/added.py` (new), "
        + "`ghost/file.py` (new)\n"
        + "- **Directory:** `nested/` (new), `nested/leaf.py` (new)\n"
        + "- **Create:** create `pkg/created.py`\n"
        + COMPLETE_TAIL,
    )
    completed = _run(tmp_path, plan)
    output = completed.stdout
    assert completed.returncode == 1, output
    assert "unmarked path does not exist: pkg/missing.py" in output
    assert "new path has no existing or planned parent: ghost/file.py" in output
    assert "pkg/reader.py" not in output
    assert "pkg/added.py" not in output
    assert "pkg/created.py" not in output
    assert "nested/leaf.py" not in output
    assert "nested/" not in output


def test_flags_missing_core_sections_and_vague_placeholders(tmp_path: Path) -> None:
    plan = _write(
        tmp_path,
        "docs/plans/2026-11-19-incomplete-plan.md",
        "# Draft\n\nDo this later. TBD. TODO. It edits \"several files\".\n",
    )
    completed = _run(tmp_path, plan)
    output = completed.stdout
    assert completed.returncode == 1, output
    for section in (
        "Summary",
        "Non-Goals or Scope",
        "Key Decisions",
        "Units or Steps",
        "Verification or Tests",
    ):
        assert f"missing section: {section}" in output
    assert 'placeholder TBD' in output
    assert "placeholder TODO" in output
    assert 'placeholder "several files"' in output


def test_citations_and_fenced_commands_keep_full_filenames(tmp_path: Path) -> None:
    _write(tmp_path, "pkg/reader.py", "reader\n")
    _write(tmp_path, "pkg/test_reader.py", "test\n")
    _write(tmp_path, "check_plan.py", "checker\n")
    plan = _write(
        tmp_path,
        "docs/plans/2026-11-19-citations-plan.md",
        COMPLETE_HEAD
        + "- **Files:** `pkg/reader.py`\n"
        + "- Cite pkg/reader.py:12 and check_plan.py:38 before editing.\n"
        + "- **Verify:**\n"
        + "\n```bash\n"
        + "python3 -m unittest pkg/test_reader.py\n"
        + "python3 check_plan.py --help\n"
        + "```\n"
        + COMPLETE_TAIL,
    )
    completed = _run(tmp_path, plan)
    output = completed.stdout
    assert completed.returncode == 0, output
    assert "pkg/reader" not in output
    assert "pkg/test_reader\n" not in output
    assert "does not exist: check_plan" not in output


def test_document_title_does_not_satisfy_required_sections(tmp_path: Path) -> None:
    plan = _write(
        tmp_path,
        "docs/plans/2026-11-19-title-plan.md",
        "# Summary Non-Goals Scope Key Decisions Units Steps Verification Tests\n"
        "\nThe title names every section, and this paragraph is not a section body.\n",
    )
    output = _run(tmp_path, plan).stdout
    for section in (
        "Summary",
        "Non-Goals or Scope",
        "Key Decisions",
        "Units or Steps",
        "Verification or Tests",
    ):
        assert f"missing section: {section}" in output


def test_empty_headings_and_incidental_words_do_not_cover_sections(tmp_path: Path) -> None:
    empty = _write(
        tmp_path,
        "docs/plans/2026-11-19-empty-plan.md",
        "# Title\n\n## Summary\n\n## Non-Goals\n\n## Key Decisions\n\n## Units\n\n## Verification\n",
    )
    empty_output = _run(tmp_path, empty).stdout
    for section in (
        "Summary",
        "Non-Goals or Scope",
        "Key Decisions",
        "Units or Steps",
        "Verification or Tests",
    ):
        assert f"missing section: {section}" in empty_output

    incidental = _write(
        tmp_path,
        "docs/plans/2026-11-19-incidental-plan.md",
        "# Title\n\n"
        "## Summary of the test plan, scope, decisions, units, and steps\n\n"
        "Only the summary has any content.\n",
    )
    incidental_output = _run(tmp_path, incidental).stdout
    assert "missing section: Summary" not in incidental_output
    for section in (
        "Non-Goals or Scope",
        "Key Decisions",
        "Units or Steps",
        "Verification or Tests",
    ):
        assert f"missing section: {section}" in incidental_output


def test_nested_new_file_anchors_under_existing_top_level_dir_and_flags_root_typo(tmp_path: Path) -> None:
    (tmp_path / "plugins").mkdir()
    files = "- Files: `plugins/added/nested/file.py` (new), `plugnis/file.py` (new)\n"
    plan = _write(tmp_path, "plan.md", COMPLETE_HEAD + files + COMPLETE_TAIL)
    result = _run(tmp_path, plan)
    assert result.returncode == 1
    assert len(result.stdout.splitlines()) == 1
    assert result.stdout.rstrip().endswith("parent: plugnis/file.py")
    plan.write_text(COMPLETE_HEAD + files + "- Directory: `plugnis/` (new)\n" + COMPLETE_TAIL)
    assert _run(tmp_path, plan).returncode == 0


def test_check_lanes_detects_same_wave_file_custody_collision(tmp_path: Path) -> None:
    for name in ("a.py", "b.py", "reader.py"):
        _write(tmp_path, f"pkg/{name}", "")
    units = """### 1. First
- **Files:** `pkg/a.py`
- Verify: `python pkg/reader.py`

### 2. Second
- Depends on: Unit 1
- Files:
  - `pkg/b.py`

### 3. Third
- Depends on: none
- Write targets: `./pkg/a.py`
- Verify: `python pkg/reader.py`
"""
    plan = _write(tmp_path, "plan.md", COMPLETE_HEAD + units + COMPLETE_TAIL)
    result = _run(tmp_path, plan, "--check-lanes")
    assert result.returncode == 1
    assert "pkg/a.py" in result.stdout and "pkg/reader.py" not in result.stdout
    assert _run(tmp_path, plan).returncode == 0
    for dependency in ("Unit 1", "2", "Units 1 and 2", "Units 1 through 2"):
        plan.write_text(COMPLETE_HEAD + units.replace("Depends on: none", f"Depends on: {dependency}") + COMPLETE_TAIL)
        assert _run(tmp_path, plan, "--check-lanes").returncode == 0
    plan.write_text(COMPLETE_HEAD + units.replace("./pkg/a.py", "pkg/reader.py") + COMPLETE_TAIL)
    assert _run(tmp_path, plan, "--check-lanes").returncode == 0


def test_archive_plan_moves_to_docs_plans_completed(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    plans = tmp_path / "docs/plans"
    for name, tracked in (("tracked.md", True), ("local.md", False)):
        plan = _write(tmp_path, f"docs/plans/{name}", "merged\n")
        if tracked:
            subprocess.run(["git", "-C", str(tmp_path), "add", str(plan)], check=True)
        result = _run(tmp_path, plan, "--archive")
        assert result.returncode == 0, result.stdout + result.stderr
        dest = plans / "completed" / name
        assert dest.read_text() == "merged\n" and not plan.exists()
        indexed = subprocess.run(["git", "-C", str(tmp_path), "ls-files", "--", str(dest)],
                                 capture_output=True, text=True, check=True)
        assert bool(indexed.stdout) == tracked
        plan.write_text("different plan\n")
        assert _run(tmp_path, plan, "--archive").returncode == 1
        assert plan.exists() and dest.read_text() == "merged\n"
    outside = _write(tmp_path, "notes.md", "notes")
    assert _run(tmp_path, outside, "--archive").returncode == 1
    assert outside.is_file()


# --- Issue #444: anti-dilution rules -----------------------------------------
#
# The scenarios live beside the checker so unittest and pytest run one copy.

_CONTRACT_SPEC = importlib.util.spec_from_file_location(
    "check_plan_anti_dilution_contract", CHECK_PLAN.with_name("test_check_plan.py")
)
assert _CONTRACT_SPEC is not None and _CONTRACT_SPEC.loader is not None
_CONTRACT = importlib.util.module_from_spec(_CONTRACT_SPEC)
_CONTRACT_SPEC.loader.exec_module(_CONTRACT)


def test_origin_coverage_matrix_required_and_validates_proof_types(tmp_path: Path) -> None:
    _CONTRACT.assert_origin_coverage_contract(tmp_path)


def test_check_plan_with_issue_flags_uncovered_acceptance_checkboxes(tmp_path: Path) -> None:
    _CONTRACT.assert_issue_checkbox_contract(tmp_path)


def test_check_plan_rejects_unapproved_known_limit_scope_cuts(tmp_path: Path) -> None:
    _CONTRACT.assert_known_limit_contract(tmp_path)


def test_coverage_table_is_read_strictly(tmp_path: Path) -> None:
    _CONTRACT.assert_strict_table_contract(tmp_path)


def test_approvals_and_scope_cuts_are_read_strictly(tmp_path: Path) -> None:
    _CONTRACT.assert_strict_approval_contract(tmp_path)


def test_plain_words_custody_cut_from_the_verifier_is_refused(tmp_path: Path) -> None:
    _CONTRACT.assert_plain_custody_repro_contract(tmp_path)


def test_plain_words_custody_cut_variants_are_refused(tmp_path: Path) -> None:
    _CONTRACT.assert_plain_custody_variants_contract(tmp_path)


def test_plain_words_custody_cut_is_excused_only_narrowly(tmp_path: Path) -> None:
    _CONTRACT.assert_plain_custody_excuses_are_narrow_contract(tmp_path)


def test_custody_cuts_already_refused_stay_refused(tmp_path: Path) -> None:
    _CONTRACT.assert_dropped_custody_cuts_contract(tmp_path)


def test_sentences_that_cut_nothing_still_pass(tmp_path: Path) -> None:
    _CONTRACT.assert_plain_custody_controls_contract(tmp_path)


def test_more_plain_words_for_the_custody_cut_are_refused(tmp_path: Path) -> None:
    _CONTRACT.assert_more_plain_custody_wordings_contract(tmp_path)


def test_only_a_later_unit_with_the_same_work_excuses_an_interim_step(tmp_path: Path) -> None:
    _CONTRACT.assert_a_later_unit_finishes_the_same_work_contract(tmp_path)


def test_plain_words_custody_cut_takes_its_requirement_from_its_heading(tmp_path: Path) -> None:
    _CONTRACT.assert_plain_custody_scope_contract(tmp_path)


def test_a_cut_belongs_to_the_heading_a_reader_sees_above_it(tmp_path: Path) -> None:
    _CONTRACT.assert_only_visible_headings_name_a_cut_contract(tmp_path)


def test_only_committed_work_in_order_finishes_a_cut(tmp_path: Path) -> None:
    _CONTRACT.assert_only_committed_work_in_order_finishes_a_cut_contract(tmp_path)


def test_issue_text_excuses_only_a_copy_in_a_coverage_cell(tmp_path: Path) -> None:
    _CONTRACT.assert_an_issue_excuses_only_its_own_words_contract(tmp_path)


def test_a_handoff_needs_a_promise_that_nothing_contradicts(tmp_path: Path) -> None:
    _CONTRACT.assert_a_handoff_needs_a_promise_contract(tmp_path)


def test_prerequisites_are_read_in_one_way(tmp_path: Path) -> None:
    _CONTRACT.assert_one_reading_of_prerequisites_contract(tmp_path)


def test_an_optional_prerequisite_orders_nothing(tmp_path: Path) -> None:
    _CONTRACT.assert_an_optional_prerequisite_orders_nothing_contract(tmp_path)


def test_long_lines_are_read_quickly(tmp_path: Path) -> None:
    _CONTRACT.assert_long_lines_are_read_quickly_contract(tmp_path)


def test_plan_template_passes_once_filled_in(tmp_path: Path) -> None:
    _CONTRACT.assert_template_contract(tmp_path)
