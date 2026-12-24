"""Anti-dilution contract for check_plan.py and the plan skill (issue #444).

Run it from the repository root:

    python3 -m unittest discover -s plugins/plan/skills/plan/scripts -p 'test_*.py' -v

The ``assert_*_contract`` functions are the single source for each scenario.
``plugins/plan/tests/test_check_plan.py`` runs the same functions under pytest,
so the two collectors cannot drift apart.

Each function collects every wrong outcome before failing, and pairs each
refusal with an accepted plan that differs only in the thing under test.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

CHECK_PLAN = Path(__file__).resolve().parent / "check_plan.py"
SKILL = CHECK_PLAN.parents[1] / "SKILL.md"
TEMPLATE = CHECK_PLAN.parents[1] / "references" / "plan-template.md"

PROOF_TYPES = ("real-app", "ablation", "live-service", "unit")

# (label cell, unit cell, proof type, invariant cell)
Row = tuple[str, str, str, str]

PLAIN_ROWS: tuple[Row, ...] = (
    ("R1: Empty input returns an empty list", "1", "unit", "An empty list, not an error"),
    ("R2: A missing file is reported by name", "2", "ablation", "Fails with the unit removed"),
)

CRITERIA = (
    "The `reader` returns an empty list for empty input",
    "A missing file is reported by name",
    "A second run changes nothing",
)
CRITERIA_ROWS: tuple[Row, ...] = (
    (f"AC1: {CRITERIA[0]}", "1", "unit", "An empty list, not an error"),
    (f"AC2: {CRITERIA[1]}", "2", "ablation", "Fails with the unit removed"),
    (f"AC3: {CRITERIA[2]}", "2", "real-app", "Run the command twice"),
)

UNITS = """
### 1. Reader

- **Depends on:** none
- **Files:** `pkg/reader.py`
- **Verify:** `python3 -m unittest pkg/test_reader.py`

### 2. Writer

- **Depends on:** Unit 1
- **Files:** `pkg/writer.py`
"""


def _coverage(rows: tuple[Row, ...]) -> str:
    body = "".join(f"| {label} | {unit} | {proof} | {why} |\n" for label, unit, proof, why in rows)
    return (
        "## Origin Coverage\n\n"
        "| Origin ID / Issue AC | Unit # | Proof Type | Anti-Shortcut Invariant |\n"
        "| --- | --- | --- | --- |\n" + body + "\n"
    )


def _plan(
    rows: tuple[Row, ...] | None = PLAIN_ROWS,
    *,
    declaration: str = "",
    non_goals: str = "- No network calls.",
    units: str = UNITS,
) -> str:
    """A plan that passes every check that exists today."""
    return (
        "# Widget\n\n"
        + (f"{declaration}\n\n" if declaration else "")
        + "## Summary\n\nAdd a local reader.\n\n"
        + f"## Non-Goals\n\n{non_goals}\n\n"
        + "## Key Decisions\n\n- **Read from disk:** the input is already a local file.\n\n"
        + ("" if rows is None else _coverage(rows))
        + f"## Units\n{units}\n"
        + "## Verification\n\nRun the unit test named in the unit.\n"
    )


def _fixture(root: Path) -> None:
    for name in ("reader.py", "writer.py", "registry.py", "test_reader.py"):
        path = root / "pkg" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture\n", encoding="utf-8")


def _check(
    root: Path,
    text: str,
    *options: str,
    relative: str = "docs/plans/2026-12-23-widget-plan.md",
) -> subprocess.CompletedProcess[str]:
    plan = root / relative
    plan.parent.mkdir(parents=True, exist_ok=True)
    plan.write_text(text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-B", str(CHECK_PLAN), "--root", str(root), *options, str(plan)],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def _expect(
    problems: list[str],
    label: str,
    result: subprocess.CompletedProcess[str],
    code: int,
    *patterns: str,
) -> None:
    output = result.stdout + result.stderr
    if result.returncode != code:
        problems.append(f"{label}: exit {result.returncode}, wanted {code}: {output.strip()[:200]}")
        return
    if "Traceback" in output:
        problems.append(f"{label}: crashed instead of reporting: {output[-300:]}")
    for pattern in patterns:
        if not re.search(pattern, output, re.IGNORECASE):
            problems.append(f"{label}: output lacks {pattern!r}: {output.strip()[:200]}")


def _report(problems: list[str]) -> None:
    assert not problems, "\n" + "\n".join(problems)


# --- Origin Coverage and Proof Type ------------------------------------------


def assert_origin_coverage_contract(root: Path) -> None:
    _fixture(root)
    problems: list[str] = []

    _expect(problems, "complete matrix", _check(root, _plan()), 0)
    spelled = tuple((label, f"Unit {unit}", proof, why) for label, unit, proof, why in PLAIN_ROWS)
    _expect(problems, "unit written as 'Unit 1'", _check(root, _plan(spelled)), 0)
    for proof in PROOF_TYPES:
        rows = (PLAIN_ROWS[0], (*PLAIN_ROWS[1][:2], proof, PLAIN_ROWS[1][3]))
        _expect(problems, f"proof type {proof}", _check(root, _plan(rows)), 0)

    for label, declaration in (
        ("no origin declaration", ""),
        ("declared origin requirements", "Origin requirements: R1, R2"),
    ):
        _expect(
            problems,
            f"missing section, {label}",
            _check(root, _plan(None, declaration=declaration)),
            1,
            r"origin coverage",
        )

    for invalid in ("manual", "e2e", "unit test", ""):
        rows = (PLAIN_ROWS[0], (*PLAIN_ROWS[1][:2], invalid, PLAIN_ROWS[1][3]))
        _expect(problems, f"proof type {invalid!r}", _check(root, _plan(rows)), 1, r"proof type")

    experiential = {
        "UI": "R1: The dashboard renders a treemap the reader can click",
        "live service": "R1: Events are written to the live ClickHouse service",
        "experiential": "R1: The user sees save progress on screen after a restart",
    }
    for kind, claim in experiential.items():
        unit_only = ((claim, "1", "unit", "A helper returns data"), PLAIN_ROWS[1])
        _expect(
            problems,
            f"{kind} claim proven by unit only",
            _check(root, _plan(unit_only)),
            1,
            r"\bunit\b",
            r"\bR1\b",
        )
        real = ((claim, "1", "real-app", "Observed in the running app"), PLAIN_ROWS[1])
        _expect(problems, f"{kind} claim with real-app proof", _check(root, _plan(real)), 0)

    justified = (
        (
            experiential["UI"],
            "1",
            "unit",
            "Justification: the renderer is headless here and Unit 2 drives the window",
        ),
        PLAIN_ROWS[1],
    )
    _expect(problems, "unit-only with justification", _check(root, _plan(justified)), 0)

    standalone = _plan(None, declaration="Origin: _standalone_")
    _expect(problems, "standalone plan without --issue", _check(root, standalone), 0)

    legacy = _plan(None)
    _expect(
        problems,
        "completed legacy plan",
        _check(root, legacy, relative="docs/plans/completed/2026-01-01-old-plan.md"),
        0,
    )
    _expect(
        problems,
        "--archive on a legacy plan",
        _check(root, legacy, "--archive", relative="docs/plans/2026-01-02-older-plan.md"),
        0,
    )

    skill = " ".join(SKILL.read_text(encoding="utf-8").split())
    if "When a unit's verify command exits 0, that unit is done" in skill:
        problems.append("SKILL.md still says exit 0 means the unit is done")
    for label, pattern in (
        ("check_plan.py --help command", r"scripts/check_plan\.py --help"),
        ("real-outcome verification", r"/verify|real[- ](runtime|app)|differential"),
        ("Known limit rule", r"known[- ]limit"),
        ("Combine unit guidance", r"combine"),
        ("Origin Coverage", r"origin coverage"),
    ):
        if not re.search(pattern, skill, re.IGNORECASE):
            problems.append(f"SKILL.md lacks the {label}")

    template = TEMPLATE.read_text(encoding="utf-8")
    if not re.search(r"^## Origin Coverage\s*$", template, re.MULTILINE):
        problems.append("plan-template.md has no '## Origin Coverage' section")
    if not re.search(
        r"\|\s*Origin ID / Issue AC\s*\|\s*Unit #\s*\|\s*Proof Type\s*\|"
        r"\s*Anti-Shortcut Invariant\s*\|",
        template,
    ):
        problems.append("plan-template.md lacks the four-column coverage table")
    for proof in PROOF_TYPES:
        if not re.search(rf"(?<![\w-]){proof}(?![\w-])", template):
            problems.append(f"plan-template.md does not name proof type {proof}")
    if "Combine" not in template:
        problems.append("plan-template.md has no Combine unit guidance")

    _report(problems)


# --- --issue checkbox coverage -----------------------------------------------


def _issue_body(criteria: tuple[str, ...] = CRITERIA) -> str:
    boxes = "".join(f"- [ ] {text}\n" for text in criteria)
    return (
        "### Objective\n\nAdd a local reader.\n\n"
        "### Acceptance criteria\n\n" + boxes + "\n"
        "### Stop conditions\n\n- [ ] Ask before deleting a file\n"
    )


def assert_issue_checkbox_contract(root: Path) -> None:
    _fixture(root)
    problems: list[str] = []
    markdown = root / "issue.md"
    markdown.write_text(_issue_body(), encoding="utf-8")
    github = root / "issue.json"
    github.write_text(
        json.dumps({"number": 7, "title": "Reader", "body": _issue_body()}), encoding="utf-8"
    )

    for form, issue in (("Markdown", markdown), ("GitHub JSON", github)):

        def run(rows: tuple[Row, ...], issue: Path = issue) -> subprocess.CompletedProcess[str]:
            return _check(root, _plan(rows), "--issue", str(issue))

        # The checkbox under Stop conditions is not an acceptance criterion.
        _expect(problems, f"{form}: all criteria mapped", run(CRITERIA_ROWS), 0)

        for index, text in enumerate(CRITERIA):
            omitted = CRITERIA_ROWS[:index] + CRITERIA_ROWS[index + 1 :]
            _expect(
                problems,
                f"{form}: AC{index + 1} omitted",
                run(omitted),
                1,
                re.escape(text.replace("`reader`", "").strip()[-30:]),
            )

        conflicting = (*CRITERIA_ROWS, (CRITERIA_ROWS[0][0], "2", "unit", "Mapped again"))
        _expect(problems, f"{form}: AC1 mapped to two units", run(conflicting), 1, r"AC1|reader")

        for unit in ("7", "0", "the reader"):
            bad = (*CRITERIA_ROWS[:2], (CRITERIA_ROWS[2][0], unit, "real-app", "Run it twice"))
            _expect(problems, f"{form}: AC3 mapped to unit {unit!r}", run(bad), 1, r"unit")

        invented = (*CRITERIA_ROWS, ("AC4: The reader emails a report", "1", "unit", "Sent"))
        _expect(problems, f"{form}: invented criterion", run(invented), 1, r"AC4|emails a report")

    empty = root / "empty.md"
    empty.write_text("", encoding="utf-8")
    empty_json = root / "empty.json"
    empty_json.write_text(json.dumps({"body": ""}), encoding="utf-8")
    for label, issue in (
        ("missing issue file", root / "absent.md"),
        ("empty issue file", empty),
        ("GitHub JSON with an empty body", empty_json),
    ):
        result = _check(root, _plan(CRITERIA_ROWS), "--issue", str(issue))
        _expect(problems, label, result, 1, r"issue")

    _report(problems)


# --- Known limit scope cuts --------------------------------------------------

COMBINE_UNIT = """
### 3. Combine Integration

- **Depends on:** Units 1 and 2
- **Files:** `pkg/registry.py`
"""


def assert_known_limit_contract(root: Path) -> None:
    _fixture(root)
    problems: list[str] = []
    reason = r"known[- ]limit|custody|deferr"

    declarations = {
        "Known limit": "- Known limit (R2): saved games are held in memory only.",
        "known limitation": "- A known limitation (R2) is that the chart is a text list.",
        "file custody": "- Registry wiring is deferred due to file custody (R2).",
        "Known limit that says 'no'": "- Known limit (R2): no persistence across restarts.",
        "known limitation that says 'not'": (
            "- Persistence is not wired; recorded as a known limitation (R2)."
        ),
    }
    for label, line in declarations.items():
        _expect(
            problems,
            f"{label}, no citation",
            _check(root, _plan(non_goals=line)),
            1,
            reason,
        )
        for citation in (
            "Operator-approved deferrals: _none_",
            "Operator-approved deferrals: `_none_`",
            "Operator-approved deferrals: R9 (operator ruling 2026-12-23)",
        ):
            _expect(
                problems,
                f"{label}, {citation}",
                _check(root, _plan(declaration=citation, non_goals=line)),
                1,
                reason,
            )
        for key in ("Operator-approved deferral", "Operator-approved deferrals"):
            approved = _plan(
                declaration=f"{key}: R2 (operator ruling 2026-12-23)", non_goals=line
            )
            _expect(problems, f"{label}, approved by '{key}'", _check(root, approved), 0)

    prohibitions = (
        "- Zero Known limit cuts.",
        "- Do not permit Known limits.",
        "- No known limitation is accepted in this plan.",
        "- Never defer shared wiring due to file custody.",
    )
    for line in prohibitions:
        _expect(problems, f"prohibition {line!r}", _check(root, _plan(non_goals=line)), 0)

    handoff = (
        "- Unit 1 leaves the registry unwired, deferred due to file custody "
        "to Unit 3 (Combine Integration)."
    )
    ordered = _plan(non_goals=handoff, units=UNITS + COMBINE_UNIT)
    _expect(problems, "handed to an ordered Combine unit", _check(root, ordered), 0)

    unordered = COMBINE_UNIT.replace("Units 1 and 2", "none")
    _expect(
        problems,
        "handed to a Combine unit with no dependencies",
        _check(root, _plan(non_goals=handoff, units=UNITS + unordered)),
        1,
        reason,
    )
    unrelated = _plan(
        non_goals=declarations["Known limit"], units=UNITS + COMBINE_UNIT
    )
    _expect(
        problems,
        "a Combine unit does not excuse an unrelated Known limit",
        _check(root, unrelated),
        1,
        reason,
    )

    _report(problems)


# --- What grants something is read strictly ----------------------------------


def assert_strict_table_contract(root: Path) -> None:
    """A row counts only when a reader sees it and it maps one ID to one real unit."""
    _fixture(root)
    problems: list[str] = []
    first, second = PLAIN_ROWS
    good = _plan()
    table = _coverage(PLAIN_ROWS)

    def one(label: str = "R1", unit: str = "1", proof: str = "unit", why: str = "A list") -> str:
        return _plan(((label, unit, proof, why),))

    accepted = {
        "code marks and bold": one("**R1**", "`1`", "`real-app`"),
        "an escaped pipe": one(why="Prints a \\| b"),
        "five columns in another order": good.replace(
            table,
            "## Origin Coverage\n\n"
            "| Proof Type | Unit | Linked Issue AC(s) | Origin ID | Invariant and Failure |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| unit | Unit 1 | `AC1`, `AC2` | R1 | A list |\n\n",
        ),
        "the same number in two layers": _plan(
            (("Layer-1:R1", "1", "unit", "A list"), ("Layer-2:R1", "2", "unit", "A name"))
        ),
        "a range that is fully mapped": _plan(declaration="Origin requirements: R1 through R2"),
        "a claim about what a document says": one(
            "R1: The review rubric instructs a reviewer to block a flattened dashboard"
        ),
    }
    for label, text in accepted.items():
        _expect(problems, label, _check(root, text), 0)

    refused = {
        "a grouped ID cell": (one("R1, R2"), "more than one ID"),
        "an ID range": (one("R1-R2"), "more than one ID"),
        "a grouped unit cell": (one(unit="1, 2"), "groups units"),
        "no unit": (one(unit="none"), "names no unit"),
        "a placeholder unit": (one(unit="TBD"), "names no unit"),
        "a unit that is not in the plan": (one(unit="3"), "unit 3"),
        "a number too long to be a unit": (one(unit="9" * 5000), "unit"),
        "an empty invariant": (one(why=""), "invariant"),
        "an invariant of none": (one(why="none"), "invariant"),
        "a repeated ID": (_plan((first, second, second)), "again"),
        "a missing cell": (good.replace(" | Fails with the unit removed |", " |"), "3 cells"),
        "a declared origin without a row": (
            _plan(declaration="Origin requirements: R1 through R3"),
            r"\bR3\b",
        ),
        "a row for an undeclared origin": (_plan(declaration="Origin requirements: R1"), r"\bR2\b"),
        "a declaration that names no ID": (
            _plan(declaration="Origin requirements: see the spec"),
            "names no requirement ID",
        ),
        "a table inside a fence": (good.replace(table, f"```\n{table}```\n\n"), "origin coverage"),
        "a table inside a comment": (
            good.replace(table, f"<!--\n{table}-->\n\n"),
            "origin coverage",
        ),
        "a unit heading inside a fence": (
            _plan(units="\n### 1. Reader\n\n```\n### 2. Writer\n```\n"),
            "unit 2",
        ),
        "a standalone line inside a comment": (
            _plan(None, declaration="<!-- Origin: _standalone_ -->"),
            "origin coverage",
        ),
        "a standalone line with an exception": (
            _plan(None, declaration="Origin: _standalone_ except R1"),
            "origin coverage",
        ),
        "a standalone line beside requirements": (
            _plan(None, declaration="Origin: _standalone_\nOrigin requirements: R1"),
            "origin coverage",
        ),
        "a screen claim after a document claim": (
            one("R1: The rubric describes a chart. The dashboard renders a treemap"),
            r"\bunit tests only\b",
        ),
        "a justification with no reason": (
            one("R1: The dashboard renders a treemap", why="Justification: none"),
            r"\bunit tests only\b",
        ),
    }
    for label, (text, pattern) in refused.items():
        _expect(problems, label, _check(root, text), 1, pattern)

    issue = root / "issue-7.md"
    criteria = "### Acceptance criteria\n\n- [ ] One\n- [x] Two,\n  wrapped\n"
    issue.write_text(criteria, encoding="utf-8")
    own = (("AC1", "1", "unit", "A list"), ("#7:AC2: Two, wrapped", "2", "unit", "A name"))
    other = tuple((label.replace("#7:", "").replace("AC", "#8:AC"), *rest) for label, *rest in own)
    _expect(problems, "bare IDs", _check(root, _plan(own), "--issue", str(issue)), 0)
    _expect(
        problems,
        "rows for a second issue",
        _check(root, _plan(own + (("#8:AC1", "1", "unit", "A list"),)), "--issue", str(issue)),
        0,
    )
    _expect(
        problems,
        "rows for another issue only",
        _check(root, _plan(other), "--issue", str(issue)),  # type: ignore[arg-type]
        1,
        "Two, wrapped",
    )
    _expect(
        problems,
        "a standalone plan checked against an issue",
        _check(root, _plan(None, declaration="Origin: _standalone_"), "--issue", str(issue)),
        1,
        "origin coverage",
    )
    _expect_full_identity(root, problems)
    _expect_one_row_for_each_number(root, problems)
    _expect_live_service_proof(root, problems)
    _report(problems)


def _issues(
    root: Path, *, origins: str = "Layer-2: R1, R2", approval: str = "", criterion: str = "One"
) -> tuple[tuple[str, Path], ...]:
    """Issue 7 of example/store, once as Markdown and once as GitHub JSON."""
    body = f"### Intent\n\nOrigin requirements: spec@abc1234 [{origins}]\n"
    if approval:
        body += f"Operator-approved deferrals: {approval}\n"
    body += f"\n### Acceptance criteria\n\n- [ ] {criterion}\n"
    markdown = root / "issue-7.md"
    markdown.write_text(body, encoding="utf-8")
    url = "https://github.com/example/store/issues/7"
    github = root / "issue.json"
    github.write_text(json.dumps({"number": 7, "url": url, "body": body}), encoding="utf-8")
    return ("Markdown", markdown), ("JSON", github)


def _rows(second: str = "R2", criterion: str = "AC1") -> tuple[Row, ...]:
    return (
        ("R1", "1", "unit", "A list"),
        (second, "2", "ablation", "Fails with the unit removed"),
        (criterion, "1", "ablation", "Fails with the unit removed"),
    )


def _expect_full_identity(root: Path, problems: list[str]) -> None:
    """A row counts for the layer, repository and issue that it names, and no other."""
    short = "Origin requirements: R1, R2"
    cases = (
        ("the issue's own layer", _rows("Layer-2:R2"), short, 0, ""),
        ("the plan's short ID", _rows(), short, 0, ""),
        ("another layer", _rows("Layer-3:R2"), "", 1, "layer-2:R2"),
        ("another layer beside a short declaration", _rows("Layer-3:R2"), short, 1, "layer-2:R2"),
        (
            "another layer that the plan declares",
            _rows("Layer-3:R2"),
            "Origin requirements: R1, Layer-3:R2",
            1,
            "layer-2:R2",
        ),
        ("another issue", _rows("store#8:R2"), short, 1, "layer-2:R2"),
        ("this issue in full", _rows("example/store#7:R2", "store#7:AC1"), short, 0, ""),
        ("another issue's criterion", _rows(criterion="store#8:AC1"), "", 1, "criterion AC1"),
        (
            "two repositories for one number",
            _rows("store#7:R2", "mobile-store#7:AC1"),
            "",
            1,
            "criterion AC1|more than one way",
        ),
    )
    for kind, issue in _issues(root):
        for label, rows, declaration, code, pattern in cases:
            result = _check(root, _plan(rows, declaration=declaration), "--issue", str(issue))
            _expect(problems, f"{kind}: {label}", result, code, *filter(None, [pattern]))

    # GitHub JSON names the repository, so a longer name with the same ending is another one.
    _, (_, github) = _issues(root)
    agent_plugins = root / "agent-plugins.json"
    document = json.loads(github.read_text(encoding="utf-8"))
    document["url"] = "https://github.com/infiquetra/infiquetra-agent-plugins/issues/7"
    agent_plugins.write_text(json.dumps(document), encoding="utf-8")
    for issue, repository, code in (
        (github, "store", 0),
        (github, "example/store", 0),
        (github, "mobile-store", 1),
        (github, "other/store", 1),
        (agent_plugins, "plugins", 0),
        (agent_plugins, "agent-plugins", 0),
        (agent_plugins, "mobile-infiquetra-agent-plugins", 1),
        (agent_plugins, "infiquetra", 1),
    ):
        plan = _plan(_rows(criterion=f"{repository}#7:AC1"))
        result = _check(root, plan, "--issue", str(issue))
        _expect(problems, f"{issue.name}: a row for {repository}#7", result, code)


def _expect_one_row_for_each_number(root: Path, problems: list[str]) -> None:
    """The name after a number is a label. Two names do not make one ID two."""
    one, other = "Layer-2:R2-Import", "Layer-2:R2-Reload"
    cases = (
        ("one named criterion", ("AC1-Import",), "", ""),
        ("a criterion twice", ("AC1", "AC1"), "", "AC1"),
        ("a criterion twice under one name", ("AC1-Import", "AC1-Import"), "", "AC1"),
        ("a criterion under two names", ("AC1-Import", "AC1-Reload"), "", "AC1"),
        ("a criterion with and without a name", ("AC1", "AC1-Reload"), "", "AC1"),
        ("a criterion in full and short", ("store#7:AC1-Import", "AC1-Reload"), "", "AC1"),
        ("the same number in another issue", ("AC1-Import", "store#8:AC1-Reload"), "", ""),
        ("a requirement under two names", ("AC1", other), "R2-Import", "layer-2:R2"),
        ("two declared names", ("AC1", other), "R2-Import, R2-Reload", "layer-2:R2"),
        ("the same number in another layer", ("AC1", "Layer-3:R2-Reload"), "R2-Import", ""),
    )
    for label, added, names, repeated in cases:
        first, *more = added
        rows = (*_rows(one if names else "R2", first), *((i, "2", "ablation", "B") for i in more))
        # The plan declares the other layer itself, so only a repeated number can fail.
        declaration = "Origin requirements: Layer-3:R2-Reload" if "Layer-3" in added[-1] else ""
        for kind, issue in _issues(root, origins=f"Layer-2: R1, {names or 'R2'}"):
            result = _check(root, _plan(rows, declaration=declaration), "--issue", str(issue))
            pattern = [f"maps {repeated} again"] if repeated else []
            _expect(problems, f"{kind}: {label}", result, 1 if repeated else 0, *pattern)
    # Without an issue, the plan's own declaration decides which requirements exist.
    declaration = f"Origin requirements: R1, {one}, {other}"
    result = _check(root, _plan((*_rows(one), *_rows(other)[1:2]), declaration=declaration))
    _expect(problems, "a plan alone: two declared names", result, 1, "maps layer-2:R2 again")


def _expect_live_service_proof(root: Path, problems: list[str]) -> None:
    """A hyphen does not turn a live service into something unit tests can prove."""
    unit_only = tuple((label, unit, "unit", why) for label, unit, _proof, why in _rows())
    justified = (*unit_only[:2], ("AC1", "1", "unit", "Justification: unit 2 calls the service"))
    for words in ("live service", "live-service"):
        for kind, issue in _issues(root, criterion=f"Verify the {words} response"):
            option = ("--issue", str(issue))
            label = f"{kind}: {words}"
            _expect(problems, f"{label} with ablation", _check(root, _plan(_rows()), *option), 0)
            _expect(problems, f"{label} justified", _check(root, _plan(justified), *option), 0)
            result = _check(root, _plan(unit_only), *option)
            _expect(problems, f"{label} with unit tests", result, 1, "unit tests only")
    listed = "The proof type is `real-app`, `ablation`, `live-service`, or `unit`"
    for kind, issue in _issues(root, criterion=listed):
        result = _check(root, _plan(unit_only), "--issue", str(issue))
        _expect(problems, f"{kind}: a list of the proof types", result, 0)


def assert_strict_approval_contract(root: Path) -> None:
    """Only the operator's ruling on the same requirement approves a cut."""
    _fixture(root)
    problems: list[str] = []
    cut = "- Known limit (R2): saves are held in memory only."

    def approve(value: str, non_goals: str = cut) -> str:
        return _plan(declaration=f"Operator-approved deferrals: {value}", non_goals=non_goals)

    accepted = {
        "approved by operator": approve("R2 (approved by operator)"),
        "a numbered ruling": approve("**R2** (operator ruling #4)"),
        "a bullet list": approve("\n\n- R1 (approved)\n- R2 (approved by operator)"),
        "no Known limits": _plan(non_goals="- Known limits: none."),
        "a rule against them": _plan(
            non_goals="- Reject unapproved Known-Limit / known-limitation / file-custody deferrals."
        ),
        "nothing deferred": _plan(non_goals="- Nothing is deferred due to file custody."),
        "exclusive custody": _plan(non_goals="- Unit 1 has exclusive custody of the registry."),
        "a rule against follow-ups": _plan(non_goals="Do not defer persistence to follow-up."),
        "nothing left for later": _plan(non_goals="No requirement is deferred to a later release."),
        "a label and none": _plan(non_goals="**Known limits:**\n\nNone are accepted."),
        "a label and a rule": _plan(
            non_goals="**Known limits:**\n\nNever drop persistence as a Known limit."
        ),
        "an approved label and paragraph": approve(
            "R2 (approved by operator)", "**Known limit:**\n\nR2 persistence is omitted."
        ),
    }
    for label, text in accepted.items():
        _expect(problems, label, _check(root, text), 0)

    refused = {
        "requested": approve("R2 (requested)"),
        "not approved": approve("R2 (not operator-approved)"),
        "approved by someone else": approve("R2 (approved by builder)"),
        "approved with a condition": approve("R2 (approved until 2026-12-24)"),
        "approved for another layer": approve("R2 (approved by operator) (for Layer 2)"),
        "approved, then a different ID requested": approve("R1 (approved), R2 (requested)"),
        "approval inside a fence": _plan(
            declaration="```\nOperator-approved deferrals: R2 (approved)\n```", non_goals=cut
        ),
        "a cut of two IDs with one approved": approve("R2 (approved)", cut.replace("R2", "R1, R2")),
        "a cut that names no ID": approve("R2 (approved)", cut.replace(" (R2)", "")),
        "a cut after an unrelated ban": _plan(non_goals="- No mocks, saves volatile, " + cut[2:]),
        "a cut under a heading": _plan(non_goals="### Known limits\n\n- Saves are volatile (R2)."),
        "a cut in a comment": _plan(non_goals=f"<!-- {cut} -->"),
        "a cut because another unit owns the file": _plan(
            non_goals="- Registry wiring is omitted because another unit owns the file (R2)."
        ),
        "a requirement deferred to a later release": _plan(
            non_goals="- R2 is postponed to a later release."
        ),
        "a follow-up that names no ID": _plan(non_goals="Persistence is deferred to follow-up."),
        "a follow-up behind a full stop": _plan(
            non_goals="- Out of scope: persistence. Deferred to a later release."
        ),
        "a follow-up heading": _plan(
            non_goals="### Deferred to follow-up work\n\n- Persistence across restarts."
        ),
        "a label and its paragraph": _plan(
            non_goals="**Known limit:**\n\nR2 persistence is omitted."
        ),
        "a plain label and its paragraph": _plan(
            non_goals="Known limit\n\nR2 persistence is omitted."
        ),
        "a label with an ID and its paragraph": _plan(
            non_goals="**Known limit (R2):**\n\nPersistence is omitted."
        ),
        "a sentence that ends in the label": _plan(
            non_goals="We accept this Known limit:\n\nPersistence is omitted (R2)."
        ),
    }
    for label, text in refused.items():
        _expect(problems, label, _check(root, text), 1, "unapproved scope cut")

    long_lines = "\n\n".join(
        unit * (20000 // len(unit)) for unit in ("` ", "reject mocks, ", "known limit ", "<!-- -->")
    )
    _expect(problems, "very long lines", _check(root, _plan(non_goals=long_lines)), 1)
    _expect_approval_identity(root, problems)
    _expect_handoff_source(root, problems)
    _report(problems)


def _expect_approval_identity(root: Path, problems: list[str]) -> None:
    """The issue, the plan and the cut must name the same requirement of the same issue."""
    first, _, criterion = _rows()
    for approval, code in (
        ("R2", 0),
        ("Layer-2:R2", 0),
        ("store#7:R2", 0),
        ("Layer-3:R2", 1),
        ("R2 (approved for Layer 3)", 1),
        ("store#8:R2", 1),
        ("R1", 1),
        ("_none_", 1),
    ):
        plan = _plan(
            (first, criterion),
            declaration="Operator-approved deferrals: R2 (approved by operator)",
            non_goals="Known limit (Layer-2:R2): saves stay in memory.",
        )
        for kind, issue in _issues(root, approval=approval):
            result = _check(root, plan, "--issue", str(issue))
            _expect(problems, f"{kind}: the issue approves {approval}", result, code)


def _expect_handoff_source(root: Path, problems: list[str]) -> None:
    """A Combine unit waits for the unit whose own text hands it the work."""
    handoff = "- Registry wiring is deferred due to file custody to Unit 3.\n"
    in_first = UNITS.replace("\n### 2.", f"{handoff}\n### 2.")
    in_second = UNITS + handoff
    under_heading = f"{UNITS}\n#### Notes\n\n{handoff}"
    for label, units, waits_for, code in (
        ("unit 1 hands over, Combine waits for it", in_first, "Unit 1", 0),
        ("unit 2 hands over, Combine waits for it", in_second, "Units 1 and 2", 0),
        ("unit 2 hands over, Combine waits for unit 1", in_second, "Unit 1", 1),
        ("a heading inside unit 2 hands over", under_heading, "Unit 1", 1),
    ):
        plan = _plan(units=units + COMBINE_UNIT.replace("Units 1 and 2", waits_for))
        patterns = ["does not depend on unit 2"] if code else []
        _expect(problems, label, _check(root, plan), code, *patterns)
        full = plan.replace(_coverage(PLAIN_ROWS), _coverage(_rows()))
        for kind, issue in _issues(root):
            result = _check(root, full, "--check-lanes", "--issue", str(issue))
            _expect(problems, f"{kind} with lanes: {label}", result, code, *patterns)


# --- Custody cuts written in plain words -------------------------------------

# The sentence an independent verifier got past the checker (issue #444, wave 2).
PLAIN_CUT = (
    "Save selections only in memory this release because Unit 1 owns the shared persistence file."
)
# Two units with no order between them, and two more that wait for nothing they need.
INDEPENDENT = UNITS.replace("- **Depends on:** Unit 1", "- **Depends on:** none")


def _in_unit(field: str, sentence: str, units: str = INDEPENDENT) -> str:
    """A plan whose second unit says ``sentence`` in ``field``."""
    writer = "- **Files:** `pkg/writer.py`\n"
    return _plan(units=units.replace(writer, f"{writer}- **{field}:** {sentence}\n"))


def _in_summary(sentence: str) -> str:
    return _plan().replace("Add a local reader.", sentence)


def assert_plain_custody_repro_contract(root: Path) -> None:
    """The verifier's sentence is refused without any Known limit or deferral label."""
    _fixture(root)
    problems: list[str] = []
    places = {
        "unit Tests, no order between units": _in_unit("Tests", PLAIN_CUT),
        "unit Tests, after the owning unit": _in_unit("Tests", PLAIN_CUT, UNITS),
        "unit Description": _in_unit("Description", PLAIN_CUT),
        "unit Notes": _in_unit("Notes", PLAIN_CUT),
        "Summary": _in_summary(PLAIN_CUT),
    }
    for label, text in places.items():
        _expect(problems, label, _check(root, text), 1, "unapproved scope cut")
    full = _in_unit("Tests", PLAIN_CUT).replace(_coverage(PLAIN_ROWS), _coverage(_rows()))
    for kind, issue in _issues(root):
        result = _check(root, full, "--issue", str(issue))
        _expect(problems, f"{kind}: with --issue", result, 1, "unapproved scope cut")
    _report(problems)


def assert_plain_custody_variants_contract(root: Path) -> None:
    """The same cut in other words is refused."""
    _fixture(root)
    problems: list[str] = []
    variants = {
        "memory only, another unit": (
            "Description",
            "Keep state in memory only because another unit owns persistence.",
        ),
        "volatile in RAM": (
            "Notes",
            "State stays volatile in RAM for this release since Unit 2 owns the save file.",
        ),
        "keeping, sibling holds": (
            "Tests",
            "Keeping selections in memory, as a sibling unit holds the save file.",
        ),
        "storing RAM-only, manifest": (
            "Notes",
            "Storing picks in RAM only since another unit owns the shared manifest.",
        ),
        "RAM-only": (
            "Description",
            "RAM-only selections for now, since Unit 1 owns the shared persistence file.",
        ),
        "leaving unpersisted": (
            "Tests",
            "Leaving state unpersisted because Unit 1 owns the persistence file.",
        ),
        "are unpersisted, unit holds": (
            "Notes",
            "Selections are unpersisted because another unit holds the manifest.",
        ),
        "without persistence": (
            "Description",
            "Leaving selections without persistence because Unit 1 owns the shared file.",
        ),
        "stay volatile": (
            "Tests",
            "Selections stay volatile because a sibling unit owns the persistence layer.",
        ),
        "reason first": (
            "Notes",
            "Because Unit 1 owns the shared persistence file, selections live only in memory "
            "this release.",
        ),
    }
    for label, (field, sentence) in variants.items():
        _expect(problems, label, _check(root, _in_unit(field, sentence)), 1, "unapproved scope cut")
    summary = "Keep state in memory only because another unit owns persistence."
    _expect(problems, "Summary", _check(root, _in_summary(summary)), 1, "unapproved scope cut")
    _report(problems)


def assert_dropped_custody_cuts_contract(root: Path) -> None:
    """Wording with skip, stub or omit is already refused. A repair must not lose it."""
    _fixture(root)
    problems: list[str] = []
    for field, sentence in (
        ("Description", "Skip wiring into the shared router because sibling unit owns router.py."),
        ("Notes", "Stub persistence due to worktree file custody."),
        ("Tests", "Skipped persistence because Unit 1 owns the shared file."),
        ("Notes", "Omitted the router wiring because Unit 1 holds the router."),
    ):
        _expect(problems, sentence, _check(root, _in_unit(field, sentence)), 1,
                "unapproved scope cut")
    _report(problems)


def assert_plain_custody_excuses_are_narrow_contract(root: Path) -> None:
    """Only a matching approval, or a Combine unit that really waits, excuses the plain cut."""
    _fixture(root)
    problems: list[str] = []
    named = PLAIN_CUT.replace("file.", "file (R2).")
    for label, approval, sentence in (
        ("no approval", "", named),
        ("another requirement approved", "R1 (operator ruling 2026-12-24)", named),
        ("an approval but the cut names no ID", "R2 (operator ruling 2026-12-24)", PLAIN_CUT),
    ):
        text = _in_unit("Tests", sentence)
        if approval:
            text = text.replace(
                "## Summary", f"Operator-approved deferrals: {approval}\n\n## Summary"
            )
        _expect(problems, label, _check(root, text), 1, "unapproved scope cut")
    unordered = _handed_to_combine().replace("Units 1 and 2", "none")
    _expect(
        problems,
        "handed to a Combine unit that waits for nothing",
        _check(root, unordered),
        1,
        "unapproved scope cut",
    )
    _report(problems)


def _handed_to_combine() -> str:
    """Unit 1 says it holds state in memory until the Combine unit that owns the file."""
    handoff = (
        "- **Notes:** Keep selections in memory only until Unit 3 (Combine Integration) wires "
        "them, because Unit 3 owns the shared persistence file.\n"
    )
    return _plan(units=UNITS.replace("\n### 2.", f"{handoff}\n### 2.") + COMBINE_UNIT)


def assert_plain_custody_controls_contract(root: Path) -> None:
    """Sentences that cut nothing still pass."""
    _fixture(root)
    problems: list[str] = []
    accepted = {
        "a ban": _in_unit(
            "Tests", "Do not leave selections only in memory because another unit owns persistence."
        ),
        "a ban with never": _in_unit(
            "Notes", "Never keep state in memory only because another unit owns the save file."
        ),
        "a rejection rule": _plan(
            non_goals="- Reject any plan that keeps state in memory only because another unit "
            "owns the file."
        ),
        "skipping persistence is banned": _in_unit(
            "Notes", "Do not skip persistence because another unit owns the shared file."
        ),
        "a past problem in the Summary": _in_summary(
            "Historically, teams kept state in memory only because another unit owned persistence."
        ),
        "a past problem under Context": _plan().replace(
            "## Non-Goals",
            "## Context\n\nThe last release left selections in memory only because another unit "
            "owned the shared file.\n\n## Non-Goals",
        ),
        "an ordered Combine unit": _plan(units=UNITS + COMBINE_UNIT).replace(
            "Add a local reader.",
            "Unit 3 depends on Unit 1 and Unit 2 to wire shared persistence.",
        ),
        "handed to an ordered Combine unit": _handed_to_combine(),
        "a matching approval": _in_unit("Tests", PLAIN_CUT.replace("file.", "file (R2).")).replace(
            "## Summary",
            "Operator-approved deferrals: R2 (operator ruling 2026-12-24)\n\n## Summary",
        ),
        "an in-memory test fixture": _in_unit(
            "Tests", "Unit tests use an in-memory SQLite fixture for speed."
        ),
        "an in-memory cache": _in_unit(
            "Description", "The parser keeps an in-memory cache of parsed rows."
        ),
        "an in-memory index of an owned file": _in_unit(
            "Notes", "Unit 2 owns the save file and keeps an in-memory index of it for fast reads."
        ),
        "saving through another unit's file": _in_unit(
            "Description",
            "Save selections through the shared persistence file that Unit 1 owns.",
            UNITS,
        ),
    }
    for label, text in accepted.items():
        _expect(problems, label, _check(root, text), 0)
    _report(problems)


# One statement each. `_in_unit` puts them in a unit's Notes.
MORE_PLAIN_CUTS = (
    "No persistence this release because Unit 1 owns the shared persistence file.",
    "Unit 2 ships without saving because Unit 1 owns the persistence module.",
    "Selections do not survive a restart because the storage module belongs to Unit 1.",
    "Selections are not kept between sessions because Unit 1 owns the persistence file.",
    "Leaving the filter unsaved because Unit 1 owns the persistence file.",
    "Leave the panel out because Unit 3 owns the routing file.",
    "The panel is not registered since the manifest is held by a parallel worktree.",
    "Selections are kept in memory because we do not own `pkg/writer.py`.",
    "To avoid touching Unit 1's persistence file, selections are kept in memory only.",
    "With Unit 1 holding the save file, selections stay in memory.",
    "Selections: memory only (Unit 1 owns the shared file).",
    # The cut in one sentence and its reason in the next, or the other way round.
    "Selections are saved only in memory. This is because Unit 1 owns the persistence file.",
    "Unit 1 owns the persistence file. Therefore selections are held only in memory.",
    "State is unsaved. Unit 1 owns the persistence file.",
    "In memory only.\n  - Why: Unit 1 owns the persistence file.",
    # A refusal to write is the same cut, and a word about tests or a cache does not excuse it.
    "We will not write selections to disk because Unit 1 owns the shared persistence file.",
    "We will not save the selections because Unit 1 owns the shared persistence file.",
    "In tests and production, keep selections in memory because Unit 1 owns the shared file.",
    "Cache selections only in memory because Unit 1 owns the persistence file.",
    # The owner that gives the reason is not always the one next to the cut.
    "Keep selections in memory until Unit 3 owns the file, as Unit 1 owns the shared file.",
    "Keep selections only in memory until Unit 3 owns the file, because Unit 1 owns the shared file.",
    "Because Unit 1 owns the shared file, and Unit 3 owns the manifest, keep selections in memory.",
    "Keep selections in memory until Unit 3 holds the lock because of file custody.",
)
MORE_SOUND_NOTES = (
    "Selections are never saved only in memory because another unit owns the file.",
    "No requirement is stubbed because another unit has custody of a shared file.",
    "A plan that leaves state unsaved because another unit owns the file must fail.",
    "The old checker accepted 'save only in memory because Unit 1 owns the shared file'.",
    "The spike kept selections in memory because Unit 1 owned the file.",
    "Persist selections through the store after Unit 1 merges, because Unit 1 owns that file.",
    "Unit 1 owns the persistence file. Unit 2 waits for it and saves selections there.",
    "The search runs in memory because the index is small. Unit 1 owns the persistence file.",
    "Load the settings into memory, as Unit 1's config file format requires.",
    "Tests use a fake store because Unit 1 owns the real one.",
    "In test fixtures, keep selections only in memory because Unit 1 owns the shared file.",
    "Cache the parsed schema only in memory. Unit 1 owns the persistence file and saves it all.",
    "Hold thumbnails only in memory. Unit 1 owns the persistence file and saves selections.",
    "Do not write to the shared file directly because Unit 1 owns it.",
    "Persist selections once Unit 3 owns the file, as Unit 1 owns the shared file until then.",
)
INTERIM = "Keep selections in memory because Unit 1 owns the shared persistence file."
# Whether a third unit, with these prerequisites and this text, finishes what INTERIM leaves out.
LATER_UNITS = (
    ("Units 1 and 2", "Persist the selections.", True),
    ("Unit 2", "Take the selections from Unit 2. Save them to the shared file.", True),
    ("\n  - Unit 1\n  - Unit 2", "Persist the selections.", True),
    ("Unit 1 (storage); Unit 2 (view)", "Persist the selections.", True),
    ("Unit 1 and\n  Unit 2", "Persist the selections.", True),
    ("Unit 2", "**Out of scope:** Sync.\n- **Work:** Wire selections to the shared file.", True),
    # Another thing, or only a part of it.
    ("Unit 2", "Save a screenshot of the chart.", False),
    ("Unit 2", "Persist the window size to the shared file.", False),
    ("Unit 2", "Save the selection count.", False),
    ("Unit 2", "Move the selections into the sidebar.", False),
    # Not a step of the unit's own work.
    ("Unit 2", "**Out of scope:** Persist the selections.", False),
    ("Unit 2", "**Out of scope:**\n  - Persist the selections.", False),
    ("Unit 2", "Save the selections in the test fixture.", False),
    ("Unit 2", "Do not persist the selections.", False),
    ("Unit 2", "Consider persisting the selections.", False),
    ("Unit 2", "Unit 1 saves the selections.", False),
    # Not ordered after the unit that leaves it out.
    ("none", "Persist the selections.", False),
    ("Unit 1", "Persist the selections.", False),
    ("Unit 1, not Unit 2", "Persist the selections.", False),
    ("Unit 1; coordinate with Unit 2", "Persist the selections.", False),
    ("Unit 1\n- Tell:\n  - Unit 2", "Persist the selections.", False),
    ("none\n- Coordinate with Unit 2 on screenshots.", "Persist the selections.", False),
)


def assert_more_plain_custody_wordings_contract(root: Path) -> None:
    """More wordings of the cut are refused, also in a unit that waits for the owner."""
    _fixture(root)
    problems: list[str] = []
    for sentence in MORE_PLAIN_CUTS:
        text = _in_unit("Notes", sentence, UNITS)
        _expect(problems, sentence, _check(root, text), 1, "unapproved scope cut")
    # One plan holds every sound note, so a refusal names the one that caused it.
    notes = "".join(f"- **Notes:** {sentence}\n" for sentence in MORE_SOUND_NOTES)
    _expect(problems, "sound notes", _check(root, _plan(units=UNITS + notes)), 0)
    _report(problems)


def assert_a_later_unit_finishes_the_same_work_contract(root: Path) -> None:
    """An interim step is fine only when a unit that waits for it does what it leaves out."""
    _fixture(root)
    problems: list[str] = []

    def run(
        cut: str, depends: str, step: str, title: str = "Shared storage"
    ) -> subprocess.CompletedProcess[str]:
        later = f"\n### 3. {title}\n\n- **Depends on:** {depends}\n- {step}\n"
        return _check(root, _in_unit("Description", cut, UNITS + later))

    for depends, step, finished in LATER_UNITS:
        result = run(INTERIM, depends, step)
        patterns = () if finished else ("unapproved scope cut",)
        _expect(problems, f"{depends!r}, {step!r}", result, 0 if finished else 1, *patterns)
    both = f"{INTERIM} {INTERIM.replace('selections', 'favorites')}"
    result = run(both, "Unit 2", "Persist the selections.")
    _expect(problems, "one of two omissions", result, 1, "Keep favorites")
    listed = INTERIM.replace("selections", "selections and favorites")
    result = run(listed, "Unit 2", "Persist the selections.")
    _expect(problems, "one of two things in a list", result, 1, "unapproved scope cut")
    result = run(both, "Unit 2", "Persist the selections and the favorites.")
    _expect(problems, "both omissions", result, 0)
    result = run(INTERIM, "Unit 2", "Add release notes.", "Save selections")
    _expect(problems, "only a heading", result, 1, "unapproved scope cut")
    named = "Keep selections in memory until Unit 3 wires them, as Unit 3 owns the shared file."
    chart = "Save a screenshot of the chart."
    result = run(named, "Units 1 and 2", chart, "Combine Integration")
    _expect(problems, "handed over by name", result, 1, "no step of unit 3")
    _report(problems)


def assert_plain_custody_scope_contract(root: Path) -> None:
    """An ID in the heading above speaks for a cut that names none, and the two declarations
    at the top of a plan do not run into the prose around them."""
    _fixture(root)
    problems: list[str] = []
    ruling = "(operator ruling 2026-12-24)"
    for approval, notes, code in (
        (f"R2 {ruling}", f"### R2\n\n- {PLAIN_CUT}", 0),
        (f"R2 {ruling}", f"### R2\n\n- R1: {PLAIN_CUT}", 1),
        (f"R2 {ruling}", f"### R1 and R2\n\n- {PLAIN_CUT}", 1),
        (f"R2 {ruling}", f"### R2\n\nFine.\n\n### Storage\n\n- {PLAIN_CUT}", 1),
        (f"R1 {ruling}", f"### R2\n\n- {PLAIN_CUT}", 1),
        # A labelled cut reads its heading the same way.
        (f"R2 {ruling}", "### R2\n\n- Known limit: selections are volatile.", 0),
        (f"R1 {ruling}", "### R2\n\n- Known limit: selections are volatile.", 1),
        ("`_none_`", f"### R2\n\n- {PLAIN_CUT}", 1),
    ):
        text = _plan(declaration=f"Operator-approved deferrals: {approval}", non_goals=notes)
        patterns = ("unapproved scope cut",) if code else ()
        _expect(problems, f"{approval}: {notes!r}", _check(root, text), code, *patterns)
    origin = "Origin requirements: R1, R2"
    unapproved = f"{origin}\nOperator-approved deferrals: `_none_`"
    approved = f"Operator-approved deferrals: R1 {ruling}, R2 {ruling}\n{origin}"
    for declared, prose, code in (
        (unapproved, "Unit 1 owns the persistence file and saves the selections.", 0),
        (unapproved, "Earlier releases kept state in memory because another unit owned it.", 0),
        (unapproved, PLAIN_CUT, 1),
        # The IDs in the line above do not become the cut's own.
        (approved, PLAIN_CUT, 1),
    ):
        text = f"# Plan\n\n{declared}\n{prose}\n\n{_plan().split(chr(10), 1)[1]}"
        found = "unapproved scope cut" in _check(root, text).stdout
        if found is not bool(code):
            problems.append(f"below the declarations: {prose!r}: scope cut found: {found}")
    _report(problems)


OUT = "#### Out of scope\n\n"
# The same question about text that is easily read as a step or as a prerequisite.
MORE_LATER_UNITS = (
    # What the selected thing is stays part of its name.
    ("Unit 2", "Save the selected screenshot to disk.", False),
    ("Unit 2", "Save the screenshot selected by the user to disk.", False),
    # Work that may not happen, or not in this delivery.
    ("Unit 2", "Persist the selections if time permits.", False),
    ("Unit 2", "If time permits, persist the selections.", False),
    ("Unit 2", "Persist the selections. Only if time permits.", False),
    ("Unit 2", "Persist the selections next release.", False),
    ("Unit 2", "Persist the selections (not in this plan).", False),
    ("Unit 2", "Stretch goal: persist the selections.", False),
    ("Unit 2", "If time permits:\n  - Persist the selections.", False),
    ("Unit 2", "Persist the selections, and show an error if the write fails.", True),
    ("Unit 2", "Persist the selections before the next release.", True),
    ("Unit 2", "Persist the selections.\n- If time permits, add a badge.", True),
    # A subheading does not end the section that rules the work out. The next section does.
    ("Unit 2", f"Add a badge.\n\n{OUT}##### Storage\n\n- Persist the selections.", False),
    ("Unit 2", "Add a badge.\n\n#### Notes\n\n##### Storage\n\n- Save the selections.", False),
    ("Unit 2", f"Add a badge.\n\n{OUT}- Sync.\n\n#### Work\n\n- Save the selections.", True),
    # A code example is no step and orders nothing. A nested bullet does.
    ("Unit 2", "Add release notes.\n\n        Persist the selections.", False),
    ("Unit 2", "Add release notes.\n#### Example\n\n    Persist the selections.", False),
    ("Unit 2", "Add release notes.\n\n  - Persist the selections.", True),
    ("Unit 1\n\n        Depends on: Unit 2", "Persist the selections.", False),
    # Only a prerequisite orders the units: no reverse field, remark, choice or excluded one.
    ("Unit 1\n- Dependents: Unit 2", "Persist the selections.", False),
    ("Unit 1 (discuss with Unit 2)", "Persist the selections.", False),
    ("Unit 2 or Unit 1", "Persist the selections.", False),
    ("Unit 1 or Unit 2", "Persist the selections.", False),
    ("Unit 2 (or Unit 1)", "Persist the selections.", False),
    ("one of Units 1 and 2", "Persist the selections.", False),
    ("one of:\n  - Unit 1\n  - Unit 2", "Persist the selections.", False),
    ("Unit 1, or\n  - Unit 2", "Persist the selections.", False),
    ("Unit 2 (optional)", "Persist the selections.", False),
    ("Unit 2, if it is merged", "Persist the selections.", False),
    ("Unit 2 and Unit 1", "Persist the selections.", True),
    ("Unit 2, either Unit 1 or Unit 4", "Persist the selections.", True),
    ("Unit 2 (the view). If it is late, stop.", "Persist the selections.", True),
    (f"Unit 1\n\n{OUT}- Depends on: Unit 2\n\n#### Work", "Persist the selections.", False),
    (f"Unit 1\n\n{OUT}##### Storage\n\n- Depends on: Unit 2\n\n#### Work", "Save selections.", False),
    ("Unit 1\n- **Notes:**\n  - Depends on: Unit 2", "Persist the selections.", False),
    (f"Unit 1\n\n{OUT}- Sync.\n\n#### Work\n\n- Depends on: Unit 2", "Save selections.", True),
    # A slip of the schedule is a condition. The end of another unit and a click are not.
    ("Unit 2", "Persist the selections only when Unit 1 slips.", False),
    ("Unit 2", "Persist the selections only in case Unit 1 slips.", False),
    ("Unit 2", "Persist the selections when Unit 1 is delayed.", False),
    ("Unit 2", "Persist the selections in case Unit 1 misses its date.", False),
    ("Unit 2", "When Unit 1 fails, persist the selections.", False),
    ("Unit 2", "Persist the selections once the schedule slips.", False),
    ("Unit 2", "Unit 3 persists the selections or skips the work.", False),
    ("Unit 2", "Persist the selections. Only in case Unit 1 slips.", False),
    ("Unit 2", "Persist the selections when the user clicks Save.", True),
    ("Unit 2", "Persist the selections when Unit 1 finishes.", True),
    ("Unit 2", "Persist the selections when Units 1 and 2 are done.", True),
    ("Unit 2", "Persist the selections even if Unit 1 slips.", True),
    ("Unit 2", "Persist the selections in case the app crashes.", True),
    # The reason behind it does not hide that a step comes after the release.
    ("Unit 2", "Persist the selections after the release because Unit 1 owns the file.", False),
    ("Unit 2", "Persist the selections next release, as Unit 1 owns the file.", False),
    ("Unit 2", "Persist the selections in a follow-up and add a badge.", False),
    # A preview, a log and the clipboard store nothing.
    ("Unit 2", "Save the selections to the preview.", False),
    ("Unit 2", "Write the selections to the debug log.", False),
    ("Unit 2", "Save the selections to the clipboard.", False),
    ("Unit 2", "Save the selections to disk and to the preview.", True),
    ("Unit 2", "Save the selections to disk instead of the preview.", True),
    ("Unit 2", "Persist the selections instead of keeping them only in memory.", True),
    # A limit holds in brackets, behind "but" and in a clause of its own.
    ("Unit 2", "Save the selections (to the clipboard only).", False),
    ("Unit 2", "Save the selections, but only for tests.", False),
    ("Unit 2", "Save the selections (tests only).", False),
    ("Unit 2", "Save the selections; only in memory.", False),
    ("Unit 2", "Save the selections, but not to disk.", False),
    ("Unit 2", "Save the selections. Only for tests.", False),
    ("Unit 2", "Save the selections, the destination is the clipboard.", False),
    ("Unit 2", "Save the selections only while the app is open.", False),
    ("Unit 2", "Save the selections (to disk).", True),
    ("Unit 2", "Save the selections to disk (not only in memory).", True),
    # Each thing goes to its own place.
    ("Unit 2", "Save the selections to the preview and drafts to disk.", False),
    ("Unit 2", "Save selections only to the preview and drafts to disk.", False),
    ("Unit 2", "Save drafts to the preview and selections to disk.", True),
    ("Unit 2", "Save the selections to disk and a thumbnail to the clipboard.", True),
    # One of a choice may be left away, unless each branch stores the same.
    ("Unit 2", "Save either selections or drafts to disk.", False),
    ("Unit 2", "Save selections to disk or show them in the preview.", False),
    ("Unit 2", "Save the selections to disk or the clipboard.", False),
    ("Unit 2", "Save selections to disk or SQLite.", True),
    ("Unit 2", "Save selections to disk or persist them in the database.", True),
    # What happens after a failed attempt is no choice.
    ("Unit 2", "Save the selections to disk, or show an error if the write fails.", True),
    ("Unit 2", "Save the selections to disk, or warn when it fails.", True),
    ("Unit 2", "Save the selections, or on failure, retry.", True),
    ("Unit 2", "Save the selections to disk, or if that fails, show them.", True),
    ("Unit 2", "Save the selections to disk, or if Unit 1 fails, show them.", False),
    ("Unit 2", "Save the selections to disk, or retry when it fails.", True),
    ("Unit 2", "Save selections, and log or count the writes.", True),
    # An "or" inside a side phrase offers no choice, but one in front of another place does.
    ("Unit 2", "Save the selections before closing or reloading the panel.", True),
    ("Unit 2", "Save the selections to disk when the user clears or changes them.", True),
    ("Unit 2", "Save the selections to disk in JSON or MessagePack.", True),
    ("Unit 2", "Save the selections without blocking the UI or the console.", True),
    ("Unit 2", "Save the selections to disk after each change or to the clipboard.", False),
    ("Unit 2", "Save the selections to disk after each change, or keep them in memory.", False),
    # A later release counts wherever it stands in the step.
    ("Unit 2", "Persist selections next release in the shared file.", False),
    ("Unit 2", "Persist the selections after the release to disk.", False),
    ("Unit 2", "Persist selections in v2 in the shared file.", False),
    ("Unit 2", "Starting with v2, persist the selections.", False),
    # The console is the place of what is logged there, not of what is saved.
    ("Unit 2", "Persist selections and log errors to the console.", True),
    ("Unit 2", "Persist the selections and show progress in the status bar.", True),
    ("Unit 2", "Persist selections, then print warnings to the console.", True),
    ("Unit 2", "Log the selections to the console.", False),
    # What is deleted again is not stored.
    ("Unit 2", "Save the selections, then delete them.", False),
    ("Unit 2", "Load the selection. Save it, then delete it.", False),
    ("Unit 2", "Save the selections and delete them when the user asks.", True),
    ("Unit 2", "Save the selections and delete stale locks.", True),
)
# Steps for a cut that leaves out both the selections and the drafts.
PAIR_STEPS = (
    # Another verb behind "and" has an object of its own.
    ("Save selections and discard drafts.", False),
    ("Save selections and drop the drafts.", False),
    ("Save selections, skip drafts.", False),
    ("Save selections and then omit drafts.", False),
    ("Save selections and delete drafts.", False),
    ("Save selections but clear drafts.", False),
    ("Save selections and ignore drafts.", False),
    ("Save selections and defer drafts.", False),
    ("Save selections and leave drafts in memory.", False),
    ("Save selections and display drafts.", False),
    ("Save selections, not drafts.", False),
    ("Save selections, drafts later.", False),
    ("Save selections and drafts, and keep the drafts in memory.", False),
    ("Load selections and drafts. Save them and discard the drafts.", False),
    # Two verbs can share an object, and so can two objects a verb.
    ("Save selections and drafts.", True),
    ("Load selections and drafts. Save them.", True),
    ("Save and restore selections and drafts.", True),
    ("Save selections, then persist drafts.", True),
    ("Save selections, clear the lock, and save drafts.", True),
    ("Save selections and drafts, and discard stale locks.", True),
    # What a later half or a later sentence throws away is not finished.
    ("Save selections and drafts, then delete drafts from the file.", False),
    ("Save selections and drafts, but discard drafts on exit.", False),
    ("Save selections and drafts. Then delete the drafts.", False),
    ("Save selections and drafts; the drafts are discarded on exit.", False),
    ("Save selections and drafts. The drafts are deleted on exit.", False),
    ("Save selections and drafts, but only selections are persisted.", False),
    ("Save selections to disk, drafts excluded.", False),
    ("Save selections to disk, the drafts can follow.", False),
    ("Save selections and drafts, then delete stale drafts.", True),
    ("Save selections and drafts, and delete drafts from memory.", True),
    # Each thing goes to its own place, and one of a choice may be left away.
    ("Save selections to disk and drafts to the preview.", False),
    ("Save selections and log drafts to the console.", False),
    ("Save either selections or drafts to disk.", False),
    ("Save selections or drafts.", False),
    ("Save selections to disk and drafts to the database.", True),
    ("Save selections and drafts to disk or SQLite.", True),
)
LABELLED_CUT = "Known limit: selections are volatile."
# Notes with a cut in them, and whether the approval of R2 covers it.
HEADED_CUTS = (
    ("### R2\n\n- CUT", True),
    ("### R1\n- Fine.\n### R2\n\n- CUT", True),
    ("### R2\n\n```md\n### R1\n```\n\n- CUT", True),
    # An example, a comment and a quotation open no section.
    ("### R1\n\n```md\n### R2\n```\n\n- CUT", False),
    ("### R1\n\n    ### R2\n\n- CUT", False),
    ("### R1\n\n<!--\n### R2\n-->\n\n- CUT", False),
    ("### R1\n\n> ### R2\n\n- CUT", False),
    # A heading, a rule or a comment ends the list above it, so what follows is code.
    ("- Fine.\n### R1\n\n    ### R2\n\n- CUT", False),
    ("- Fine.\n### R2\n\n    ### R1\n\n- CUT", True),
    ("### R1\n\n- Fine.\n---\n\n    ### R2\n\n- CUT", False),
    ("### R1\n\n- Fine.\n\n<!-- end -->\n\n    ### R2\n\n- CUT", False),
    ("### R2\n\n- Fine.\n\n<!-- end -->\n\n    ### R1\n\n- CUT", True),
    # A heading in one list item says nothing about the next item.
    ("### R1\n- Example\n  ### R2\n\n- CUT", False),
    ("### R1\n- Example\n\n  R2\n  ---\n\n- CUT", False),
    ("### R2\n- Example\n  - CUT", True),
    # After that item, the heading above the list counts again.
    ("### R2\n- Example\n  ### R2\n\n- CUT", True),
    ("### R2\n- Example\n  ### R1\n\nCUT", True),
    ("### R2\n1. Example\n   #### Details\n2. CUT", True),
    ("### R2\n- ### R1\n- CUT", True),
    ("### R2\n- Example\n  - Nested\n    ### R1\n  - CUT", True),
    ("### R1\n- ### R2\n- CUT", False),
    ("### R2\n- Example\n  ### R1\n  - CUT", False),
    ("### R2\n- Example\n  ### R1\n  - Nested\n    ### R2\n  - CUT", False),
    ("### R2\n- Example\n  ### R2\n### R1\n- CUT", False),
    ("### R2\n- R1 part:\n  - Example\n    ### R2\n  - CUT", False),
    # An underlined heading in a list item counts like one with "#", and ends with the item.
    ("### R2\n- R1\n  ---\n  - CUT", False),
    ("### R2\n- R1\n  ===\n  - CUT", False),
    ("### R2\n- Example\n\n  R1\n  ---\n\n  - CUT", False),
    ("### R2\n- Example\n\n  R1\n  ===\n\n  CUT", False),
    ("### R2\n- R1\n  ---\n- CUT", True),
    ("### R2\n- Example\n\n  R1\n  ===\n\n- CUT", True),
    ("### R2\n- Example\n  - R1\n    ---\n  - CUT", True),
    ("### R1\n- Example\n\n  R2\n  ===\n\n- CUT", False),
    # A rule is no heading.
    ("### R2\n- R1 part\n---\n- CUT", True),
    ("### R2\n- Example\n\n  ---\n\n  - CUT", True),
    # A label in a list item, or a heading in a quote, reaches as far as that does.
    ("### R2\n- Example\n\n  R1:\n\n  - CUT", False),
    ("### R2\n- Example\n\n  R1:\n\n- CUT", True),
    ("### R2\n> ### R1\n>\n> CUT", False),
    ("### R2\n> R1\n> ---\n>\n> CUT", False),
    ("### R2\n> ### R1\n\n- CUT", True),
    # An item can start with a bullet alone, and text below a heading in it is outside.
    ("### R1\n-\n  ### R2\n\n- CUT", False),
    ("### R2\n-\n  ### R1\n\n- CUT", True),
    ("### R2\n-\n\n  ### R1\n\n- CUT", False),
    ("### R2\n- ### R2\nR1\n---\n\nCUT", False),
    ("### R2\n- R2\n  ===\nR1\n===\n\nCUT", False),
    ("### R2\n\n        -\n\n- CUT", True),
)


def _check_plan() -> Any:
    """The checker as a module, for tables that would start too many processes."""
    spec = importlib.util.spec_from_file_location("check_plan_under_test", CHECK_PLAN)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _scope_cuts(module: Any, text: str) -> list[str]:
    return [finding for finding in module.check_origin(text) if "unapproved scope cut" in finding]


def assert_only_visible_headings_name_a_cut_contract(root: Path) -> None:
    """The approval of R2 covers the cuts under a heading that a reader sees as R2."""
    del root
    module = _check_plan()
    problems: list[str] = []
    ruling = "Operator-approved deferrals: R2 (operator ruling 2026-12-24)"
    for notes, covered in HEADED_CUTS:
        for cut in (PLAIN_CUT, LABELLED_CUT):
            found = _scope_cuts(
                module, _plan(declaration=ruling, non_goals=notes.replace("CUT", cut))
            )
            if bool(found) is covered:
                problems.append(f"{notes!r} with {cut!r}: {found}")
    # A label in front of the cut is not what it leaves out. The title of its unit is.
    bare = "No persistence this release because Unit 1 owns the shared persistence file."
    units = UNITS.replace("2. Writer", "2. Filter state")
    for label in ("", "**Notes:** ", "Description: ", "**Tests:** "):
        for step, finished in (("Save notes.", False), ("Persist the filter state.", True)):
            third = f"- {label}{bare}\n\n### 3. Storage\n\n- Depends on: Units 1 and 2\n- {step}\n"
            found = _scope_cuts(module, _plan(units=units + third))
            if bool(found) is finished:
                problems.append(f"{label}{bare} Then {step} {found}")
    _report(problems)


def assert_only_committed_work_in_order_finishes_a_cut_contract(root: Path) -> None:
    """Examples, wishes, excluded sections and other units' prerequisites finish nothing."""
    del root
    module = _check_plan()
    problems: list[str] = []

    def run(cut: str, depends: str, step: str, finished: bool) -> None:
        later = f"\n### 3. Shared storage\n\n- **Depends on:** {depends}\n- {step}\n"
        found = _scope_cuts(module, _in_unit("Description", cut, UNITS + later))
        if bool(found) is finished:
            problems.append(f"{cut!r}, {depends!r}, {step!r}: {found}")

    for depends, step, finished in MORE_LATER_UNITS:
        run(INTERIM, depends, step, finished)
    for step, finished in PAIR_STEPS:
        run(INTERIM.replace("selections", "selections and drafts"), "Unit 2", step, finished)
    deferred = "Postpone the selections because Unit 1 owns the shared file."
    run(deferred, "Unit 2", "Save the selections.", True)
    run(deferred, "Unit 2", "Save the selections to the preview.", False)
    filters = INTERIM.replace("selections", "filter selections")
    run(filters, "Unit 2", "Persist the selected filters to the shared file.", True)
    run(filters, "Unit 2", "Persist the selected filters and the zoom level.", True)
    run(filters, "Unit 2", "Save the selected screenshot to disk.", False)
    _report(problems)


def assert_an_issue_excuses_only_its_own_words_contract(root: Path) -> None:
    """A coverage cell may repeat a criterion of the issue. A step of the plan may not hide
    behind it."""
    _fixture(root)
    problems: list[str] = []
    owner = "Unit 1 owns the shared persistence file."
    copied = _rows()[:-1] + ((*_rows()[-1][:3], PLAIN_CUT),)
    for label, claim, rows, units, code in (
        ("the reason is a criterion", owner, _rows(), f"{UNITS}- {INTERIM}\n", 1),
        ("the whole cut is a criterion", PLAIN_CUT, _rows(), f"{UNITS}- {PLAIN_CUT}\n", 1),
        ("a cell repeats the criterion", PLAIN_CUT, copied, UNITS, 0),
        ("a cell and a step repeat it", PLAIN_CUT, copied, f"{UNITS}- {PLAIN_CUT}\n", 1),
        ("a cell repeats only its reason", owner, copied, UNITS, 1),
    ):
        plan = _plan(rows, units=units)
        for kind, issue in _issues(root, criterion=claim):
            for lanes in ((), ("--check-lanes",)):
                result = _check(root, plan, *lanes, "--issue", str(issue))
                patterns = ("unapproved scope cut",) if code else ()
                _expect(problems, f"{kind} {lanes}: {label}", result, code, *patterns)
    _report(problems)


# Whether a Combine unit with only a file list and this line may still be handed the work.
COMBINE_LINES = (
    ("**Tests:** Persist the selections, then reopen the view.", True),
    ("**Out of scope:** Server sync.", True),
    ("**Notes:** The selections are not saved until this unit runs.", True),
    ("If the write fails, show an error.", True),
    ("**Out of scope:** Persist the selections.", False),
    (f"Add a badge.\n\n{OUT}##### Storage\n\n- Persist the selections.", False),
    ("Do not persist the selections.", False),
    ("Skip persistence.", False),
    ("Selections stay in memory.", False),
    ("Saving the selections is out of scope.", False),
    ("Persist the selections if time permits.", False),
    ("This unit is optional.", False),
)
PROMISED = "Keep selections in memory until Unit 3 wires them, as Unit 3 owns the shared file."
OWNED = "Skip persistence because Unit 3 owns the shared file."
BOTH_PROMISED = PROMISED.replace("selections", "selections and drafts")
# What unit 2 says of a Combine unit that only lists files, and whether that hands work over.
HANDOFFS = (
    (PROMISED, True),
    ("Skip persistence because Unit 3 owns the shared file and persists the writer.", True),
    ("Skip persistence because Unit 3 owns the shared file and will wire it.", True),
    ("Registry wiring is deferred due to file custody to Unit 3.", True),
    (OWNED, False),
    ("Skip persistence because Unit 3 owns the shared file and adds the changelog.", False),
    ("Keep selections in memory until Unit 3 maybe wires them, as Unit 3 owns the file.", False),
    ("Keep selections in memory as Unit 3 owns the shared file and will not save them.", False),
    # What the sentence waits for has to finish the missing work, and no other.
    (PROMISED.replace("wires them", "has saved the selections"), True),
    (PROMISED.replace("wires them", "draws the chart and saves the selections"), True),
    (PROMISED.replace("wires them", "writes the shared file"), True),
    (PROMISED.replace("until Unit 3 wires them", "until they are wired by Unit 3"), True),
    (PROMISED.replace("until Unit 3 wires them", "and leave persistence to Unit 3"), True),
    ("Leave the panel unwired until Unit 3 adds the registry entry, as Unit 3 owns the registry.",
     True),
    (PROMISED.replace("wires them", "saves a screenshot"), False),
    (PROMISED.replace("wires them", "(Combine Integration) saves a screenshot"), False),
    (PROMISED.replace("wires them", "saves a screenshot of the selections"), False),
    (PROMISED.replace("wires them", "saves a screenshot and stores it"), False),
    (PROMISED.replace("wires them", "finishes the documentation"), False),
    (PROMISED.replace("wires them", "clears the selections"), False),
    (PROMISED.replace("wires them", "is ready"), False),
    (PROMISED.replace("until Unit 3 wires them", "until a screenshot is saved by Unit 3"), False),
    (PROMISED.replace("until Unit 3 wires them", "until they are reviewed by Unit 3"), False),
    ("Keep selections in memory as Unit 3 owns the shared file; the changelog goes to Unit 3.",
     False),
    # "All screenshots" and "this screenshot" name something else than the missing work.
    (PROMISED.replace("wires them", "saves them"), True),
    (PROMISED.replace("wires them", "saves it"), True),
    (PROMISED.replace("wires them", "saves all selections"), True),
    (PROMISED.replace("wires them", "finishes the remaining work"), True),
    (PROMISED.replace("wires them", "has saved all screenshots"), False),
    (PROMISED.replace("wires them", "saves this screenshot"), False),
    (PROMISED.replace("wires them", "saves the rest of the screenshots"), False),
    (PROMISED.replace("until Unit 3 wires them", "and leave the storage docs to Unit 3"), False),
    # A promise to keep the work in memory, in a test or on a condition finishes nothing, as
    # with a step of the unit.
    (PROMISED.replace("wires them", "saves them to disk"), True),
    (PROMISED.replace("wires them", "saves selections to memory"), False),
    (PROMISED.replace("wires them", "saves the selections in RAM"), False),
    (PROMISED.replace("wires them", "saves them, in memory only"), False),
    (PROMISED.replace("wires them", "saves them in a test fixture"), False),
    (PROMISED.replace("wires them", "saves them, if time permits"), False),
    (PROMISED.replace("wires them", "saves them, provided the lock is free"), False),
    (PROMISED.replace("wires them", "saves them, ideally"), False),
    (PROMISED.replace("wires them", "saves everything except the selections"), False),
    (PROMISED.replace("wires them", "saves everything but the selections"), False),
    # Everything that is left out has to be promised.
    (PROMISED.replace("selections", "selections and drafts"), True),
    (PROMISED.replace("selections", "selections and drafts").replace("them", "the drafts"), False),
    # The promise is read by the rules for a step of the unit: where the data goes, ...
    (PROMISED.replace("wires them", "adds selections to the preview"), False),
    (PROMISED.replace("wires them", "adds them to the clipboard"), False),
    (PROMISED.replace("wires them", "saves them to the screen"), False),
    (PROMISED.replace("wires them", "writes the selections to the debug log"), False),
    (PROMISED.replace("wires them", "connects them to the chart"), False),
    (PROMISED.replace("wires them", "adds selections to the shared file"), True),
    (PROMISED.replace("wires them", "persists selections"), True),
    (PROMISED.replace("wires them", "saves them to disk and shows a preview"), True),
    # ... when it does, ...
    (PROMISED.replace("wires them", "saves them after the release"), False),
    (PROMISED.replace("wires them", "saves them next release"), False),
    (PROMISED.replace("wires them", "saves them in a follow-up"), False),
    (PROMISED.replace("wires them", "saves them, once the release ships"), False),
    (PROMISED.replace("wires them", "saves them later"), False),
    (PROMISED.replace("wires them", "saves them before the release"), True),
    # ... on what condition, ...
    (PROMISED.replace("wires them", "saves them when Unit 1 is late"), False),
    (PROMISED.replace("wires them", "saves them in case Unit 1 slips"), False),
    (PROMISED.replace("wires them", "saves them only when Unit 1 slips"), False),
    (PROMISED.replace("wires them", "saves them or skips the work"), False),
    (PROMISED.replace("wires them", "saves them when Unit 1 finishes"), True),
    (PROMISED.replace("wires them", "saves them when the user clicks Save"), True),
    # ... and what each verb is done to.
    (BOTH_PROMISED.replace("wires them", "saves the selections and discards drafts"), False),
    (BOTH_PROMISED.replace("wires them", "saves the selections and leaves drafts in memory"),
     False),
    (BOTH_PROMISED.replace("wires them", "saves the selections and displays drafts"), False),
    (BOTH_PROMISED.replace("wires them", "saves them and discards the drafts"), False),
    (BOTH_PROMISED.replace("wires them", "saves the selections and the drafts"), True),
    (BOTH_PROMISED.replace("wires them", "saves and restores them"), True),
    # The reason for the cut needs no comma in front of it.
    (PROMISED.replace("wires them, as", "adds them to the preview as"), False),
    (PROMISED.replace("wires them, as", "saves them after the release as"), False),
    (PROMISED.replace("wires them, as", "saves them as"), True),
    ("Keep selections in memory until Unit 3 saves them as Unit 3 owns the file, and no other "
     "unit may edit it.", True),
    # What the unit does with the work can also stand behind it.
    (PROMISED.replace("until Unit 3 wires them", "and leave persistence to Unit 3"), True),
    (PROMISED.replace("until Unit 3 wires them", "and leave persistence to Unit 3 later"), False),
    (PROMISED.replace("until Unit 3 wires them", "and leave persistence to Unit 3 for its tests"),
     False),
    (PROMISED.replace("until Unit 3 wires them", "until they are saved by Unit 3 in a sandbox"),
     False),
    (PROMISED.replace("until Unit 3 wires them",
                      "and hand them to Unit 3, which adds them to the preview"), False),
    (PROMISED.replace("until Unit 3 wires them", "and hand them to Unit 3, which saves them"),
     True),
    # The promise goes on behind a comma and a semicolon, up to the reason for the cut.
    (BOTH_PROMISED.replace("wires them", "saves them to disk, and leaves drafts in memory"), False),
    (BOTH_PROMISED.replace("wires them", "saves them to disk, but discards the drafts"), False),
    (BOTH_PROMISED.replace("wires them", "saves the selections; the drafts stay in memory"), False),
    (PROMISED.replace("wires them", "saves them, but only for tests"), False),
    (PROMISED.replace("wires them", "saves them (to the clipboard only)"), False),
    (PROMISED.replace("wires them", "saves them to disk, and shows a preview"), True),
    (BOTH_PROMISED.replace("wires them", "saves them to disk, and deletes stale drafts"), True),
    ("Keep selections in memory because Unit 3 owns the shared file; Unit 3 saves them to disk.",
     True),
    ("Keep selections in memory because Unit 3 owns the shared file; Unit 3 displays them.", False),
    (PROMISED.replace("wires them, as", "saves them because").replace(
        "file.", "file, but only in a test fixture."), False),
    ("Keep selections in memory until Unit 3 saves them, as Unit 3 owns the shared file, and keep "
     "the legend in memory too.", True),
    ("Selections and drafts stay in memory; persistence is deferred to Unit 3 because Unit 3 owns "
     "the shared file, but it skips drafts.", False),
    # It is read like a step in all other respects too.
    (BOTH_PROMISED.replace("wires them", "saves selections to the preview and drafts to disk"),
     False),
    (BOTH_PROMISED.replace("wires them", "saves either selections or drafts"), False),
    (PROMISED.replace("wires them", "saves them or shows them in the preview"), False),
    (PROMISED.replace("wires them", "saves them next release in a file"), False),
    (PROMISED.replace("wires them", "saves them to disk or SQLite"), True),
    (PROMISED.replace("wires them", "saves them and logs errors to the console"), True),
    (PROMISED.replace("wires them", "saves them when the user clears or changes them"), True),
    (PROMISED.replace("wires them", "saves them, meanwhile they are lost on exit"), True),
)


def assert_a_handoff_needs_a_promise_contract(root: Path) -> None:
    """A Combine unit takes work over when it is said to do it and says nothing against it."""
    del root
    module = _check_plan()
    problems: list[str] = []

    def run(label: str, cut: str, accepted: bool, extra: str = "", second: str = "Unit 1") -> None:
        units = UNITS.replace("**Depends on:** Unit 1", f"**Depends on:** {second}")
        found = _scope_cuts(module, _plan(units=f"{units}- {cut}\n{COMBINE_UNIT}{extra}"))
        if bool(found) is accepted:
            problems.append(f"{label}: {found}")

    for sentence, accepted in HANDOFFS:
        run(sentence, sentence, accepted)
    for line, accepted in COMBINE_LINES:
        run(f"the Combine unit says {line!r}", PROMISED, accepted, f"- {line}\n")
    run("ownership and the work itself", OWNED, True, "- Persist the writer.\n")
    run("ownership and other work", OWNED, False, "- Save a screenshot of the chart.\n")
    run("units that wait for each other", PROMISED, False, second="Unit 3")
    run("a cycle with the work", INTERIM, False, "- Persist the selections.\n", second="Unit 3")
    _report(problems)


def assert_one_reading_of_prerequisites_contract(root: Path) -> None:
    """The lane check, the Combine check and the scope cuts read `Depends on:` alike."""
    _fixture(root)
    problems: list[str] = []
    shared = UNITS.replace("pkg/writer.py", "pkg/registry.py")
    for depends, ordered in (
        ("Units 1 and 2", True),
        ("\n  - Unit 1\n  - Unit 2", True),
        ("Unit 1 (storage); Unit 2 (view)", True),
        ("Unit 1", False),
        ("Unit 1\n- **Dependents:** Unit 2", False),
        ("Unit 1 (discuss with Unit 2)", False),
        ("Unit 1 or Unit 2", False),
        ("Unit 1\n\n```\n- Depends on: Unit 2\n```\n", False),
    ):
        combine = COMBINE_UNIT.replace("Units 1 and 2", depends)
        code = 0 if ordered else 1
        # Units 2 and 3 write the same file, so one has to wait for the other.
        result = _check(root, _plan(units=shared + combine), "--check-lanes")
        _expect(problems, f"lanes: {depends!r}", result, code)
        result = _check(root, _plan(units=f"{UNITS}- {PROMISED}\n{combine}"))
        _expect(problems, f"handoff: {depends!r}", result, code)
    cycle = UNITS.replace("**Depends on:** Unit 1", "**Depends on:**\n  - Unit 3") + COMBINE_UNIT
    result = _check(root, _plan(units=cycle), "--check-lanes")
    _expect(problems, "a cycle through a nested bullet", result, 1, "cycle")
    unknown = UNITS + COMBINE_UNIT.replace("Units 1 and 2", "\n  - Unit 9")
    result = _check(root, _plan(units=unknown), "--check-lanes")
    _expect(problems, "an unknown unit in a nested bullet", result, 1, "unknown unit")
    _report(problems)


# What Unit 3 depends on, and whether it has to wait for Unit 2.
PREREQUISITES = (
    # Optional, whatever the words and brackets, and whatever they stand behind.
    ("Unit 2 (not required)", False),
    ("Unit 2 [optional]", False),
    ("Unit 2 [not a hard dependency]", False),
    ("Unit 2 (non-blocking)", False),
    ("Unit 2 (optional for this release)", False),
    ("Unit 2 (optional; Unit 1 covers it)", False),
    ("Unit 2: the view (optional)", False),
    ("Unit 2, not required", False),
    ("Unit 2 is no longer needed", False),
    ("Unit 2. Not required.", False),
    # Any other remark says nothing about that.
    ("Unit 2 (see Unit 1)", True),
    ("Unit 1 [see Unit 2]", False),
    ("Unit 2 (required, not optional)", True),
    ("Unit 2 (not required by Unit 1)", True),
    ("Unit 2 (the optional badge)", True),
    ("Unit 2, so a restart is not required", True),
    # A condition in front of a unit goes with it.
    ("Optional: Unit 2", False),
    ("If ready: Unit 2", False),
    ("Storage (optional): Unit 2", False),
    ("If available, Unit 2", False),
    ("If Unit 1 is late, Unit 2", False),
    ("(optional) Unit 2", False),
    ("Unit 1; optional: Unit 2", False),
    ("Unit 1 and, if available, Unit 2", False),
    ("\n  - Unit 1\n  - Optional: Unit 2", False),
    ("Storage: Unit 2", True),
    # A condition on the field goes with everything in it.
    ("Unit 1\n- **Depends on (optional):** Unit 2", False),
    ("Unit 1\n- **Depends on** (if time permits): Unit 2", False),
    ("Unit 1\n- Depends on (one of): Units 1 and 2", False),
    ("Unit 1\n- Depends on (either): Unit 1; Unit 2", False),
    ("Unit 1\n- **Depends on (optional):**\n  - Unit 2", False),
    ("Unit 1\n- Depends on (one of):\n  - Unit 1\n  - Unit 2", False),
    ("Unit 1\n- Depends on: optional:\n  - Unit 2", False),
    ("Unit 1\n- Depends on (required): Unit 2", True),
    ("Unit 1\n- Depends on (see Unit 1): Unit 2", True),
    # An optional unit takes no other one with it.
    ("Unit 1 (optional); Unit 2 (required)", True),
    ("Unit 1 (optional), Unit 2 (required)", True),
    ("Unit 1 (optional) and Unit 2", True),
    ("Unit 1 (optional)\n  Unit 2 (required)", True),
    ("\n  - Unit 1 (optional)\n  - Unit 2 (required)", True),
    ("Unit 1 [not required]; Unit 2", True),
    ("Unit 1 if available, Unit 2", True),
    ("Unit 1, if time permits; Unit 2", True),
    ("Unit 2; Unit 1, if time permits", True),
    ("Optional: Unit 1; required: Unit 2", True),
    ("If available, Unit 1; Unit 2", True),
    ("none\n- Depends on (optional): Unit 1\n- Depends on: Unit 2", True),
    # A condition counts wherever it stands in the clause, also behind "is required".
    ("Unit 2 is required only if time permits", False),
    ("Unit 2 is mandatory unless Unit 1 lands first", False),
    ("Unit 2 is required, but only if time permits", False),
    ("Unit 2 is required when Unit 1 slips", False),
    ("Unit 2 is required except when it is late", False),
    ("Unit 2, which is optional", False),
    ("Units 1 and 2 if time permits", False),
    ("Units 2 and 1 if time permits", False),
    ("Unit 2 where possible", False),
    ("Unit 2 (Unit 1 is optional)", True),
    ("Unit 2. Only if time permits.", False),
    ("Unit 2\n  - Only if time permits", False),
    ("Unit 2 is required", True),
    ("Unit 2 is mandatory", True),
    ("Unit 2 is always required", True),
    ("Unit 2 is required even if it is late", True),
    ("Unit 2 is required, because Unit 1 is optional", True),
    # A way out leaves the order open.
    ("Unit 2 or no dependency", False),
    ("Unit 2 or no prerequisite", False),
    ("Unit 2 or no ordering", False),
    ("Unit 2, or no blocker", False),
    ("Unit 2 (or no dependency)", False),
    ("Unit 2 (storage, or none)", False),
    ("Unit 2 or nothing", False),
    ("Unit 2 or none", False),
    ("Unit 2 or n/a", False),
    ("Unit 2 / none", False),
    ("Unit 2 or skip it", False),
    ("Unit 2 or later", True),
    # A remark can say more than one thing.
    ("Unit 2 (storage, optional)", False),
    ("Unit 2 [storage, optional]", False),
    ("Unit 2 (optional prerequisite)", False),
    ("Unit 2 (soft dependency)", False),
    ("Unit 2 (storage, optional but useful)", False),
    ("Unit 2 (storage, not required)", False),
    ("Unit 2 (storage; non-blocking)", False),
    ("Unit 2 (storage, if time permits)", False),
    ("Unit 2 (storage)", True),
    ("Unit 2 (storage, not optional)", True),
    ("Unit 1 (storage, optional), Unit 2", True),
    # One remark or verb can be about the whole list.
    ("Unit 2 and Unit 1 are both optional", False),
    ("Unit 2 and Unit 1 (both optional)", False),
    ("Unit 2 and Unit 1 are not required", False),
    ("Unit 1 and Unit 2 are not required", False),
    ("Neither Unit 1 nor Unit 2 is required", False),
    ("Neither Unit 1 nor Unit 4 is required; Unit 2", True),
    ("Unit 1, Unit 2 (all optional)", False),
    ("Unit 1 and Unit 2 are optional; Unit 4", False),
    ("Unit 2 and Unit 1 if time permits", False),
    ("Units 2, 1 if time permits", False),
    ("Unit 1 is optional; Unit 2", True),
    ("Unit 1 and Unit 4 are optional; Unit 2 is required", True),
    ("Unit 2 and Unit 1 (both required)", True),
    ("Unit 1 (optional) and Unit 2", True),
    # An alternative can stand in the remark or in the next sentence.
    ("Unit 2 (storage, or use Unit 1 instead)", False),
    ("Unit 2 [storage, or Unit 1]", False),
    ("Unit 2. Or Unit 1.", False),
    ("Unit 2. Alternatively, Unit 1.", False),
    ("Unit 2. Or, if late, Unit 1.", False),
    ("Unit 1; Unit 2. Or Unit 4.", False),
    ("Unit 2; Unit 1. Or Unit 4.", True),
    ("Unit 2 (required, whether or not Unit 1 lands)", True),
    ("Unit 1 and Unit 2, whichever lands last", True),
    # A label is about the units behind it and no others.
    ("Unit 1 and Optional: Unit 2", False),
    ("Unit 1, Optional: Unit 2", False),
    ("Unit 1; Optional: Unit 2", False),
    ("Unit 2 and Optional: Unit 1", True),
    ("Unit 2 and also Optional: Unit 1", True),
    ("Unit 2, Optional: Unit 1", True),
    ("If Unit 1 is late: Unit 2", False),
    # "Not required by Unit 3" is about the unit that holds the field, which is Unit 3.
    ("Unit 2 (not required by Unit 3)", False),
    ("Unit 2 (not needed by Unit 3)", False),
    ("Unit 2 (optional for Unit 3)", False),
    ("Unit 2 (required by Unit 1, not Unit 3)", False),
    ("Unit 2 (not required here)", False),
    ("Unit 3 does not need Unit 2", False),
    ("Unit 2 (not required by Unit 1)", True),
    ("Unit 2 (required by Unit 3, not Unit 1)", True),
    ("Unit 2 (required by Units 1 and 3)", True),
    # What another unit needs says nothing about this one, which is Unit 3.
    ("Unit 2 (required for Unit 1 but optional for Unit 3)", False),
    ("Unit 2 (required for Unit 3 but optional for Unit 1)", True),
    ("Unit 2 (optional for Unit 1 but required for Unit 3)", True),
    ("Unit 2 (optional for Unit 1, required for Unit 3)", True),
    ("Unit 2 (optional for others, but needed by Unit 3)", True),
    ("Unit 2, required for Unit 1 and optional for Unit 3", False),
    ("Unit 2 (required for Unit 1; optional here)", False),
    ("Unit 2 (required for the tests while optional here)", False),
    ("Unit 2 (mandatory for Unit 1 while optional for Unit 3)", False),
    ("Unit 2 (required by Unit 1, yet not required by Unit 3)", False),
    ("Unit 2 is required for Unit 1, however it is optional for Unit 3", False),
    # Another unit can stand in for it, in a sentence behind it or in a bullet under it.
    ("Unit 2. If Unit 2 slips, use Unit 1 instead.", False),
    ("Unit 2. If Unit 2 is late, start with Unit 1.", False),
    ("Unit 2. When it slips, go ahead without it.", False),
    ("Unit 2. Unit 1 can replace Unit 2.", False),
    ("Unit 2; fall back to Unit 1 if Unit 2 is blocked", False),
    ("Unit 2, but Unit 1 will do", False),
    ("Unit 2\n  - Unit 1 may be used instead.", False),
    ("Unit 2\n  - If Unit 2 slips, use Unit 1 instead.", False),
    ("\n  - Unit 2\n    - Unit 1 works as well", False),
    ("\n  - Unit 2\n  - Unit 1\n    - Unit 4 may be used instead.", True),
    ("Unit 2. If it slips, build on Unit 1.", False),
    ("Unit 2. If it is late, stub it.", False),
    ("Unit 2. If it slips, do not wait.", False),
    ("Unit 2. If Unit 2 slips, wait for it.", True),
    ("Unit 2. If it slips, hold until Unit 2 lands.", True),
    ("Unit 2. If it is late, do not start without it.", True),
    ("Unit 2. If it slips, never use Unit 1 instead.", True),
    ("Unit 2. If it slips, check with Unit 1.", True),
    ("Unit 2. Even if it slips, start with nothing else.", True),
    ("Unit 2. If Unit 1 slips, use Unit 4 instead.", True),
    ("Unit 2; its backup is written by Unit 1", True),
    ("Unit 2 (Unit 1 does not depend on it)", True),
)


def assert_an_optional_prerequisite_orders_nothing_contract(root: Path) -> None:
    """Neither the lane check nor a scope cut may rely on a unit that need not come first, and
    a required unit beside an optional one still counts."""
    del root
    module = _check_plan()
    problems: list[str] = []
    shared = UNITS.replace("pkg/writer.py", "pkg/registry.py")
    for depends, ordered in PREREQUISITES:
        third = COMBINE_UNIT.replace("Units 1 and 2", depends).replace("Combine Integration", "Save")
        # Units 2 and 3 write the same file, so one has to wait for the other.
        lanes = module._check_lanes(_plan(units=shared + third))
        if bool(lanes) is ordered:
            problems.append(f"lanes: {depends!r}: {lanes}")
        units = f"{UNITS}- {INTERIM}\n{third}- Persist the selections.\n"
        found = _scope_cuts(module, _plan(units=units))
        if bool(found) is ordered:
            problems.append(f"scope cut: {depends!r}: {found}")
    _report(problems)


def _more_than_linear_growth() -> list[str]:
    """Eight times as many different units, or commas in one remark, take about eight times as
    long to read. With work that grows with the square it is 13 times or more."""
    module = _check_plan()

    def seconds(depends: str) -> float:
        plan = _plan(units=UNITS + COMBINE_UNIT.replace("Units 1 and 2", depends))
        laps = []
        for _ in range(5):
            started = time.process_time()
            module._check_lanes(plan)
            laps.append(time.process_time() - started)
        return min(laps)

    units = ["Units " + "".join(f"{n}, " for n in range(1, many)) for many in (1400, 11200)]
    commas = [f"Unit 2 ({',' * many} storage)" for many in (512, 4096)]
    problems = []
    for label, (small, large) in (("units", units), ("commas", commas)):
        # A busy machine can only make it look slower, so the best of three attempts counts.
        growth = min(seconds(large) / seconds(small) for _ in range(3))
        if growth > 10:
            problems.append(f"eight times the {label} take {growth:.1f} times as long")
    return problems


def assert_long_lines_are_read_quickly_contract(root: Path) -> None:
    """The time grows with the length of a line, not with its square. Each shape here is
    100,000 characters, and `_check` allows 30 seconds for all of them."""
    _fixture(root)
    shapes = (
        "it was kept only in memory because the file was owned by unit 1, ",
        "do not save only in memory because unit 1 owns the file, ",
        "unit 1 owns ",
        "leaving a ",
        "wire it and ",
        "keep selections in memory because unit 1 owns the file. ",
        "keep it in memory until unit 3 owns the file, ",
        "until unit 3 saves this screenshot, ",
        "and then also just ",
        "until unit 3 saves a and discards b, ",
        "until unit 3 saves a, and keeps b, ",
    )
    notes = "".join(f"- **Notes:** {shape * (100_000 // len(shape))}\n" for shape in shapes)
    problems: list[str] = []
    cut = _in_unit("Notes", PLAIN_CUT, UNITS + notes)
    _expect(problems, "long lines", _check(root, cut), 1, "unapproved scope cut")
    # Each prerequisite is read on its own, and so is each unit that a sentence names.
    depends = "".join(
        f"- **Depends on:** {shape * (50_000 // len(shape))}\n"
        for shape in ("1, ", "or no ", "only if ", "(storage, optional) ", "unit 2 is required if ")
        + ("in case ", ", ", "for a delay ", "unit 1 is not required by unit 3, ")
        + ("if unit 2 slips, use unit 1 instead. ", "unit 1 (optional for unit 2 but not 3), ")
    )
    owners = "".join(f"until unit {number} owns the file, " for number in range(1, 3000))
    units = f"{UNITS}- **Notes:** {owners}\n\n### 3. Save\n\n{depends}"
    many = _in_unit("Notes", PLAIN_CUT, units)
    _expect(problems, "many units", _check(root, many), 1, "unapproved scope cut")
    problems += _more_than_linear_growth()
    _report(problems)


def assert_template_contract(root: Path) -> None:
    """The template has the shape the checker asks for."""
    _fixture(root)
    template = TEMPLATE.read_text(encoding="utf-8")
    filled = re.sub(r"<[^<>\n]*(?:<[^<>\n]*>[^<>\n]*)*>", "[R1, R2] stays readable", template)
    filled = filled.replace("path/to/existing.py", "pkg/reader.py")
    filled = filled.replace("path/to/shared-registry.py", "pkg/registry.py")
    filled = filled.replace("path/to/", "pkg/")
    problems: list[str] = []
    issue = root / "issue-7.json"
    body = "### Acceptance criteria\n\n- [ ] One\n- [ ] Two\n"
    issue.write_text(json.dumps({"number": 7, "body": body}), encoding="utf-8")
    _expect(problems, "template", _check(root, filled), 0)
    _expect(problems, "template with --issue", _check(root, filled, "--issue", str(issue)), 0)
    _expect(problems, "template lanes", _check(root, filled, "--check-lanes"), 0)
    _report(problems)


class AntiDilutionPlanContract(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_origin_coverage_matrix_required_and_validates_proof_types(self) -> None:
        assert_origin_coverage_contract(self.root)

    def test_check_plan_with_issue_flags_uncovered_acceptance_checkboxes(self) -> None:
        assert_issue_checkbox_contract(self.root)

    def test_check_plan_rejects_unapproved_known_limit_scope_cuts(self) -> None:
        assert_known_limit_contract(self.root)

    def test_coverage_table_is_read_strictly(self) -> None:
        assert_strict_table_contract(self.root)

    def test_approvals_and_scope_cuts_are_read_strictly(self) -> None:
        assert_strict_approval_contract(self.root)

    def test_plain_words_custody_cut_from_the_verifier_is_refused(self) -> None:
        assert_plain_custody_repro_contract(self.root)

    def test_plain_words_custody_cut_variants_are_refused(self) -> None:
        assert_plain_custody_variants_contract(self.root)

    def test_plain_words_custody_cut_is_excused_only_narrowly(self) -> None:
        assert_plain_custody_excuses_are_narrow_contract(self.root)

    def test_custody_cuts_already_refused_stay_refused(self) -> None:
        assert_dropped_custody_cuts_contract(self.root)

    def test_sentences_that_cut_nothing_still_pass(self) -> None:
        assert_plain_custody_controls_contract(self.root)

    def test_more_plain_words_for_the_custody_cut_are_refused(self) -> None:
        assert_more_plain_custody_wordings_contract(self.root)

    def test_only_a_later_unit_with_the_same_work_excuses_an_interim_step(self) -> None:
        assert_a_later_unit_finishes_the_same_work_contract(self.root)

    def test_plain_words_custody_cut_takes_its_requirement_from_its_heading(self) -> None:
        assert_plain_custody_scope_contract(self.root)

    def test_a_cut_belongs_to_the_heading_a_reader_sees_above_it(self) -> None:
        assert_only_visible_headings_name_a_cut_contract(self.root)

    def test_only_committed_work_in_order_finishes_a_cut(self) -> None:
        assert_only_committed_work_in_order_finishes_a_cut_contract(self.root)

    def test_issue_text_excuses_only_a_copy_in_a_coverage_cell(self) -> None:
        assert_an_issue_excuses_only_its_own_words_contract(self.root)

    def test_a_handoff_needs_a_promise_that_nothing_contradicts(self) -> None:
        assert_a_handoff_needs_a_promise_contract(self.root)

    def test_prerequisites_are_read_in_one_way(self) -> None:
        assert_one_reading_of_prerequisites_contract(self.root)

    def test_an_optional_prerequisite_orders_nothing(self) -> None:
        assert_an_optional_prerequisite_orders_nothing_contract(self.root)

    def test_long_lines_are_read_quickly(self) -> None:
        assert_long_lines_are_read_quickly_contract(self.root)

    def test_plan_template_passes_once_filled_in(self) -> None:
        assert_template_contract(self.root)


if __name__ == "__main__":
    unittest.main()
