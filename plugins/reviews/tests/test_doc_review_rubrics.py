"""lifecycle_review.py lists and reads idea, spec, and issue rubrics on its own."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "plugins" / "reviews" / "scripts" / "lifecycle_review.py"
PHASES = ("idea", "spec", "issue")


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_lifecycle_review_lists_and_reads_all_phases_standalone(tmp_path: Path) -> None:
    for phase in PHASES:
        listed = _run("rubrics", "list-cores", "--phase", phase, "--json")
        assert listed.returncode == 0, listed.stderr
        slugs = json.loads(listed.stdout)
        assert slugs, phase
        read = _run("rubrics", "read", "--phase", phase, "--slug", slugs[0])
        assert read.returncode == 0, read.stderr
        assert read.stdout.startswith("---\n")
        assert len(read.stdout.strip()) > 20
        extras = _run("rubrics", "list-extras", "--phase", phase, "--json")
        assert extras.returncode == 0, extras.stderr
        extra_slugs = json.loads(extras.stdout)
        assert len(slugs + extra_slugs) == {"idea": 5, "spec": 5, "issue": 4}[phase]
        if phase == "idea":
            assert "problem_framing" in slugs
        if phase == "issue":
            assert extra_slugs == []
            assert {"prerequisite_mapping", "context_completeness"} <= set(slugs)
        for slug in slugs + extra_slugs:
            result = _run("rubrics", "read", "--phase", phase, "--slug", slug)
            assert result.returncode == 0, result.stderr
            assert all(word in result.stdout for word in ("PASS", "REVISE_WITH_QUOTE", "BLOCK"))
    assert not (tmp_path / ".claude").exists()
    skill = (ROOT / "plugins" / "reviews" / "skills" / "doc-review" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "does not continue into implementation" in skill


def test_writers_record_verdicts_and_preserve_numeric_scores(tmp_path: Path) -> None:
    target = tmp_path / "adr-001-storage.md"
    target.write_text("# Storage\n")
    evidence = 'Section 2 says "fast enough". Specify a measurable bound.'
    content = tmp_path / "review.md"
    content.write_text(evidence)
    for options, outcome in (
        (["--verdict", "PASS"], "PASS"),
        (["--verdict", "REVISE_WITH_QUOTE"], "REVISE_WITH_QUOTE"),
        (["--verdict", "BLOCK"], "BLOCK"),
        (["--score", "8"], "8.0"),
    ):
        log = _run("log", "append-section", str(target), "--reviewer", "reader",
                   "--headline", evidence, *options)
        assert log.returncode == 0, log.stderr
        assert f"({outcome})" in target.read_text()
        adr = _run("adr-review", "write", str(target), "--reviewer", outcome,
                   "--content-file", str(content), *options)
        assert adr.returncode == 0, adr.stderr
        record = next((tmp_path / "reviews/adr-001").glob(f"*-{outcome}.md")).read_text()
        assert evidence in record
        if options[0] == "--score":
            assert "score: 8.0\n" in record and "verdict: PROCEED\n" in record
        else:
            assert f"verdict: {outcome}\n" in record and "score:" not in record


def test_adr_write_accepts_legacy_score_and_verdict_together(tmp_path: Path) -> None:
    adr = tmp_path / "adr-002.md"
    adr.write_text("# Decision")
    body = tmp_path / "body.md"
    body.write_text("See missing prerequisite in section 2.")
    result = _run("adr-review", "write", str(adr), "--reviewer", "reader", "--score", "4.5",
                  "--verdict", "REVISE", "--content-file", str(body))
    assert result.returncode == 0, result.stderr
    saved = next((tmp_path / "reviews/adr-002").glob("*.md")).read_text()
    assert "score: 4.5\n" in saved and "verdict: REVISE\n" in saved


def test_explicit_ruling_survives_preformatted_review_body(tmp_path: Path) -> None:
    adr = tmp_path / "adr-003.md"
    adr.write_text("# Decision")
    content = tmp_path / "review.md"
    content.write_text("---\nreviewer: reader\nverdict: PROCEED\n---\n\nQuote in section 2.")
    cmd = ("adr-review", "write", str(adr), "--reviewer", "reader", "--content-file", str(content))
    assert _run(*cmd, "--verdict", "UNSUPPORTED").returncode != 0
    result = _run(*cmd, "--verdict", "BLOCK")
    assert result.returncode == 0, result.stderr
    record = next((tmp_path / "reviews/adr-003").glob("*.md")).read_text()
    assert record.count("verdict:") == 1 and "verdict: BLOCK" in record
    assert "reviewer: reader" in record and "Quote in section 2." in record
