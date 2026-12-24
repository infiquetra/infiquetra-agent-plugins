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

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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

    def test_plan_template_passes_once_filled_in(self) -> None:
        assert_template_contract(self.root)


if __name__ == "__main__":
    unittest.main()
