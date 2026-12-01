"""Standalone package contract for investigate."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
REPO = PACKAGE.parents[1]

def _joined(*parts: str) -> str:
    return "".join(parts)


FORBIDDEN = (
    _joined("plugins", "/saga"),
    _joined("orches", "trate"),
    _joined("engine_", "offer.py"),
    _joined("redis-", "channel"),
    _joined("/", "office-hours"),
    _joined("/", "spec"),
    _joined("/", "founder-review"),
    _joined("/", "work"),
    _joined("saga", ".py"),
    _joined(".claude", "/saga"),
    _joined(".orches", "trate"),
    _joined("handoff_", "envelope"),
)


def authored_files() -> list[Path]:
    found: list[Path] = []
    for path in PACKAGE.rglob("*"):
        if not path.is_file():
            continue
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if "_bundled" in path.parts:
            continue
        found.append(path)
    return found


class InvestigateContractTests(unittest.TestCase):
    def test_flight_bundle_forensics_workflow_and_graceful_fallback(self) -> None:
        root = PACKAGE / "skills" / "investigate"
        skill = (root / "SKILL.md").read_text(encoding="utf-8")
        method = (root / "references/methodology.md").read_text(encoding="utf-8")
        report = (root / "references/debug-report.md").read_text(encoding="utf-8")
        for name in (
            "flight_list_bundles", "flight_bundle_summary", "flight_causal_slice",
            "flight_query_sql", "flight_get_snapshot", "flight_get_blob",
        ):
            with self.subTest(tool=name):
                self.assertIn(name, skill)
                self.assertIn(name, method)
        for command in ("ls", "summary", "causal", "slice"):
            self.assertIn(f"<app> flight {command}", method)
        phase_one = skill.split("## Phase 1 — Investigate", 1)[1].split("## Phase 2", 1)[0]
        instructions = " ".join(phase_one.split()).lower()
        self.assertIn("never dump raw event-log files directly into context", instructions)
        self.assertIn("no usable flight store", instructions)
        self.assertIn("neither reader is available", instructions)
        self.assertIn("silently skip", instructions)
        evidence = report.split("## Evidence\n", 1)[1].split("## Regression test", 1)[0]
        self.assertIn("flight_id=<32-hex> seq=<start>..<end> snapshot=<seq> blob=sha256:<64-hex>", evidence)

        port = json.loads((REPO / "ports/investigate.json").read_text(encoding="utf-8"))
        self.assertCountEqual(port["installation"]["tiers"], ("full", "lean"))
        fields = ("credential_prefixes", "package_scripts", "mutating_operations", "entrypoints")
        self.assertCountEqual(port["assessment"]["declared_none"], fields)
        for field in fields:
            self.assertEqual(port["assessment"][field], [])

    def test_forbidden_couplings_are_absent(self) -> None:
        hits: list[str] = []
        for path in authored_files():
            text = path.read_text(encoding="utf-8")
            lowered = text.lower()
            for needle in FORBIDDEN:
                if needle.lower() in lowered:
                    hits.append(f"{path.relative_to(PACKAGE)}: {needle}")
        self.assertEqual(hits, [])

    def test_skill_frontmatter_names_the_directory(self) -> None:
        document = PACKAGE / "skills" / "investigate" / "SKILL.md"
        self.assertTrue(document.is_file())
        lines = document.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "---")
        self.assertIn("name: investigate", lines)
        self.assertTrue(any(line.startswith("description:") for line in lines))

    def test_there_is_no_command_wrapper_beside_the_skill(self) -> None:
        commands = PACKAGE / "com.infiquetra.claude" / "commands"
        self.assertFalse(commands.exists())

    def test_portable_and_claude_manifests_agree_on_name(self) -> None:
        portable = json.loads((PACKAGE / "plugin.json").read_text(encoding="utf-8"))
        claude = json.loads((PACKAGE / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(portable["name"], "investigate")
        self.assertEqual(claude["name"], "investigate")
        self.assertEqual(claude.get("skills"), "./skills/")
        self.assertNotIn("commands", claude)

    def test_defects_route_through_mission_control_or_gh(self) -> None:
        skill = (PACKAGE / "skills" / "investigate" / "SKILL.md").read_text(encoding="utf-8")
        report = (PACKAGE / "skills" / "investigate" / "references" / "debug-report.md").read_text(encoding="utf-8")
        for text in (skill, report):
            self.assertIn("mission-control", text)
            self.assertIn("gh issue create", text)
            self.assertNotIn(_joined("handoff_", "envelope"), text)
            self.assertIn("docs/investigations/", text)

