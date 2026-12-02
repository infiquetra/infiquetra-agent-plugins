"""Catalog-wide limits plus boundary cases for the repository gate."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_repo  # noqa: E402
import port_config  # noqa: E402


class SkillContextBudgetTests(unittest.TestCase):
    def test_global_implicit_skill_descriptions_under_6000_chars(self) -> None:
        listing = []
        for doc in (ROOT / "plugins").glob("*/skills/*/SKILL.md"):
            name = doc.parent.name
            pkg = doc.parents[2].name
            config = port_config.load(pkg, ROOT)
            content = doc.read_text()
            self.assertLessEqual(len(content.splitlines()), check_repo.MAX_SKILL_LINES, doc)
            if pkg == "mission-control":
                self.assertLessEqual(len(content.splitlines()), 250, doc)
            if config.installation_scope != "repo" and name not in config.explicit_only_skills:
                fields = check_repo.read_frontmatter(content)
                self.assertIsNotNone(fields, doc)
                listing.append((name, fields["description"]))
        size = len("\n".join(f"- {name}: {desc}" for name, desc in sorted(listing)))
        self.assertTrue(listing)
        print(f"Tier-1 global implicit listing: {size} characters across {len(listing)} skills")
        self.assertLess(size, 6000)

    def test_exclusive_budget_counts_folded_lines(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill = root / "plugins/example/skills/sample/SKILL.md"
            skill.parent.mkdir(parents=True)
            for size in (5999, 6000):
                prefix = "- sample: first "
                skill.write_text("---\nname: sample\ndescription: >-\n  first\n  "
                                 + "x" * (size - len(prefix)) + "\n---\n")
                errors = check_repo.check_skill_frontmatter(root)
                if size == 5999:
                    self.assertEqual(errors, [])
                else:
                    self.assertTrue(any("6000 characters" in e for e in errors), errors)

    def test_skill_descriptions_contain_no_sibling_skill_names(self) -> None:
        self.assertEqual(check_repo.check_skill_frontmatter(ROOT), [])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            doc = root / "plugins/example/skills/plan/SKILL.md"
            doc.parent.mkdir(parents=True)
            description = "Plan /plan pre-plan brainstormer pre_ideate my-strategy."
            for text, collisions in ((description, 0), (description + " /Brainstorm and DOC-REVIEW.", 2)):
                doc.write_text(f"---\nname: plan\ndescription: {text}\n---\n")
                self.assertEqual(len(check_repo.check_skill_frontmatter(root)), collisions)

    def test_repository_scope_and_explicit_invocation_exclude_long_descriptions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill = root / "plugins/example/skills/desk/SKILL.md"
            skill.parent.mkdir(parents=True)
            port = root / "ports/example.json"
            port.parent.mkdir()
            fields = ["credential_prefixes", "package_scripts", "mutating_operations", "entrypoints"]
            doc = {
                "schema_version": "5", "package": "example", "package_root": "plugins/example",
                "assessment": {**dict.fromkeys(fields, []), "declared_none": fields},
            }
            body = "---\nname: desk\ndescription: " + "plan " * 1250 + "\n"
            for installation, switch in (
                ({"scope": "repo", "target_repos": ["example/repo"]}, ""),
                ({"explicit_only_skills": ["desk"]}, "disable-model-invocation: true\n"),
            ):
                doc["installation"] = {"tiers": ["full"], **installation}
                port.write_text(json.dumps(doc))
                skill.write_text(body + switch + "---\n")
                self.assertEqual(check_repo.check_skill_frontmatter(root), [])
            skill.write_text(body + "---\n")
            errors = check_repo.check_skill_frontmatter(root)
            self.assertTrue(any("disagrees with explicit_only_skills" in e for e in errors))

    def test_line_limit_applies_to_the_entire_document(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for pkg, limit in (("mission-control", 250), ("other", 400)):
                doc = root / "plugins" / pkg / "skills/desk/SKILL.md"
                doc.parent.mkdir(parents=True)
                at_limit = "---\nname: desk\ndescription: example\n---\n" + "text\n" * (limit - 4)
                doc.write_text(at_limit)
                self.assertEqual(check_repo.check_skill_frontmatter(root), [])
                doc.write_text(at_limit + "one extra line\n")
                self.assertIn(f"{doc.relative_to(root)} exceeds {limit} lines",
                              check_repo.check_skill_frontmatter(root))
                doc.write_text(at_limit)

    def test_tier2_explicit_skills_emit_disable_implicit_metadata(self) -> None:
        required = {
            "strategy", "ideate", "agent-launcher", "deploy-state", "review-setup",
            "security-review", "visual-review", "board-admin", "unifi-network",
            "unifi-protect", "inventory-sync", "monitoring-guard",
        }
        declared = set()
        for config in port_config.load_all(ROOT):
            for name in config.explicit_only_skills:
                skill = config.package_directory / "skills" / name
                fields = check_repo.read_frontmatter((skill / "SKILL.md").read_text())
                self.assertEqual(fields["disable-model-invocation"], "true", skill)
                self.assertEqual((skill / "agents/openai.yaml").read_bytes(),
                                 b"policy:\n  allow_implicit_invocation: false\n")
                declared.add(name)
        self.assertTrue(required <= declared, required - declared)
        ideation = port_config.load("ideate", ROOT)
        self.assertEqual(list(ideation.explicit_only_skills), ["ideate"])
        self.assertNotEqual(ideation.installation_scope, "repo")
        research = ideation.package_directory / "skills/deep-research"
        fields = check_repo.read_frontmatter((research / "SKILL.md").read_text())
        self.assertNotIn("disable-model-invocation", fields)
        self.assertFalse((research / "agents/openai.yaml").exists())
        self.assertEqual(check_repo.check_codex_packaging_manifest(ROOT), [])

    def test_no_unbundled_fleet_commons_modules_or_saga_residue(self) -> None:
        self.assertEqual(check_repo.check_fleet_consumers_and_retirements(ROOT), [])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            modules = root / "plugins/fleet-core/scripts/fleet_commons"
            modules.mkdir(parents=True)
            (modules / "__init__.py").touch()
            (modules / "unused.py").touch()
            (root / "plugins/saga").mkdir()
            errors = check_repo.check_fleet_consumers_and_retirements(root)
            self.assertEqual(len(errors), 2, errors)
            self.assertTrue(any("unused.py" in e for e in errors))
            self.assertTrue(any("plugins/saga" in e for e in errors))
